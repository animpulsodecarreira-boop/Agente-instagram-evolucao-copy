"""Comandos de texto do Telegram: controlam o agente sem abrir o GitHub.

O workflow "Verificar aprovações" (poll) chama `handle()` quando chega uma mensagem.
Tudo o que faz trabalho pesado é disparado como workflow do GitHub Actions; aqui só
validamos o comando e respondemos no Telegram.
"""
import json
import os
import re

from . import telegram_io as tg
from .config import QUEUE

FUNIS = ("topo", "meio", "fundo", "leve")
ETAPAS_REEL = ("topo", "meio", "fundo")
MODOS_REEL = ("texto", "slides")
POST_ID = re.compile(r"\d{8}-\d{4}")

AJUDA = """🤖 *Comandos do agente*

*Gerar conteúdo*
/post [topo|meio|fundo|leve] [tema] — carrossel (sem etapa: escolhe pela hora)
/reel [topo|meio|fundo] [tema] — Reel direto, sem carrossel
/reelpost <número> [texto|slides] — Reel a partir de um post
/roteiros [1|2|3] — roteiros para você gravar

*Testes e manutenção*
/status — posts pendentes e se o Instagram está configurado
/teste — testar o armazenamento (Cloudflare KV)
/verificar — conferir a instalação do agente
/renovar — renovar o token do Instagram
/monitor — resumo do dia agora
/insights [tudo|coletar|relatorio] — métricas do Instagram
/limpar — simular a limpeza de mídias antigas (não apaga)

/ajuda — esta mensagem

Os botões das prévias continuam iguais: Aprovar, Só o post, Rejeitar, Gerar outro e Criar Reel."""


def _responder(text, message_id=None):
    try:
        tg.reply(text, message_id)
    except Exception as e:
        print(f"[comandos] não consegui responder no Telegram ({tg.redact(e)})")


def _disparar(dispatch, workflow, inputs, message_id, ok_text):
    try:
        dispatch(workflow, inputs)
    except Exception as e:
        _responder(f"⚠️ Não consegui iniciar `{workflow}`:\n{str(e)[:300]}\n\n"
                   f"Plano B: abra o GitHub → Actions.", message_id)
        return False
    _responder(ok_text, message_id)
    return True


def _texto_status():
    total, pendentes, reels, ultimo = 0, [], [], ""
    for pasta in sorted(QUEUE.iterdir() if QUEUE.exists() else [], key=lambda p: p.name, reverse=True):
        meta_file = pasta / "post.json"
        if not pasta.is_dir() or not meta_file.exists():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        total += 1
        if meta.get("status") == "pending":
            pendentes.append(pasta.name)
        if meta.get("reel_status") == "pending":
            reels.append(pasta.name)
        if meta.get("status") == "published" and not ultimo:
            ultimo = pasta.name
    linhas = [f"📋 {total} posts no repositório"]
    if pendentes:
        linhas.append(f"⏳ Carrosséis aguardando aprovação ({len(pendentes)}): "
                      + ", ".join(pendentes[:8]) + ("…" if len(pendentes) > 8 else ""))
    else:
        linhas.append("✅ Nenhum carrossel pendente")
    if reels:
        linhas.append(f"🎞 Reels aguardando publicação ({len(reels)}): "
                      + ", ".join(reels[:8]) + ("…" if len(reels) > 8 else ""))
    if ultimo:
        linhas.append(f"📌 Último post publicado: {ultimo}")
    ig = os.getenv("IG_ACCESS_TOKEN", "").strip() and os.getenv("IG_USER_ID", "").strip()
    linhas.append("📷 Instagram: " + ("configurado" if ig else "NÃO configurado (não publica no feed)"))
    linhas.append("\nUse os botões das prévias ou /ajuda.")
    return "\n".join(linhas)


def handle(text, message_id, dispatch):
    """Processa um comando. Devolve True se o comando foi reconhecido."""
    partes = (text or "").strip().split()
    if not partes:
        return False
    cmd = partes[0].split("@")[0].lower()
    args = partes[1:]

    if cmd in ("/start", "/ajuda", "/help", "/comandos"):
        _responder(AJUDA, message_id)
        return True

    if cmd in ("/post", "/gerar"):
        funil = args[0].lower() if args and args[0].lower() in FUNIS else ""
        tema = " ".join(args[1:] if funil else args).strip()[:300]
        return _disparar(dispatch, "generate.yml",
                         {"funnel": funil, "tema": tema, "outro": ""}, message_id,
                         f"🔄 Gerando carrossel{f' ({funil})' if funil else ''}"
                         f"{f' sobre “{tema}”' if tema else ''}. A prévia chega aqui quando ficar pronta.")

    if cmd == "/reel":
        etapa = args[0].lower() if args and args[0].lower() in ETAPAS_REEL else "topo"
        tema = " ".join(args[1:] if args and args[0].lower() in ETAPAS_REEL else args).strip()[:300]
        return _disparar(dispatch, "reel-direto.yml",
                         {"etapa": etapa, "modelo": "", "tema": tema}, message_id,
                         f"🎞 Gerando Reel direto ({etapa})"
                         f"{f' sobre “{tema}”' if tema else ''}. A prévia chega aqui quando ficar pronta.")

    if cmd in ("/reelpost", "/reel-do-post"):
        if not args or not POST_ID.fullmatch(args[0]):
            _responder("Use: /reelpost 20261202-1443 [texto|slides]\n"
                       "O número do post aparece na prévia do Telegram.", message_id)
            return True
        post_id = args[0]
        if not (QUEUE / post_id / "post.json").exists():
            _responder(f"⚠️ Não encontrei o post {post_id} no repositório.", message_id)
            return True
        modo = args[1].lower() if len(args) > 1 and args[1].lower() in MODOS_REEL else "texto"
        return _disparar(dispatch, "reel.yml", {"post_id": post_id, "modo": modo}, message_id,
                         f"🎞 Criando o Reel do post {post_id} ({modo}). A prévia chega aqui quando ficar pronta.")

    if cmd == "/roteiros":
        qtd = args[0] if args and args[0] in ("1", "2", "3") else "1"
        return _disparar(dispatch, "roteiros.yml", {"qtd": qtd}, message_id,
                         f"📝 Gerando {qtd} roteiro(s) de vídeo. Chegam aqui em alguns minutos.")

    if cmd == "/status":
        _responder(_texto_status(), message_id)
        return True

    if cmd in ("/teste", "/armazenamento"):
        return _disparar(dispatch, "armazenamento.yml", {}, message_id,
                         "🧪 Testando o armazenamento (Cloudflare KV). O resultado chega aqui.")

    if cmd == "/verificar":
        return _disparar(dispatch, "verificar.yml", {}, message_id,
                         "🔎 Verificando a instalação do agente. O resultado aparece no GitHub Actions "
                         "(e um aviso chega aqui se falhar).")

    if cmd == "/renovar":
        if not os.getenv("IG_ACCESS_TOKEN", "").strip():
            _responder("⚠️ O token do Instagram ainda não está configurado nesta cópia "
                       "(falta o segredo IG_ACCESS_TOKEN).", message_id)
            return True
        if not os.getenv("GH_PAT_SECRETS", "").strip():
            _responder("⚠️ Para renovar sozinho eu preciso do segredo GH_PAT_SECRETS "
                       "(um token do GitHub com permissão de Secrets). Sem ele, renove pelo GitHub.", message_id)
            return True
        return _disparar(dispatch, "renovar-token.yml", {}, message_id,
                         "🔑 Renovando o token do Instagram. O resultado chega aqui.")

    if cmd == "/monitor":
        return _disparar(dispatch, "monitor.yml", {"acao": "resumo"}, message_id,
                         "📊 Montando o resumo do dia. Chega aqui em alguns minutos.")

    if cmd == "/insights":
        acao = args[0].lower() if args and args[0].lower() in ("tudo", "coletar", "relatorio") else "tudo"
        return _disparar(dispatch, "insights.yml", {"acao": acao}, message_id,
                         f"📈 Rodando insights ({acao}). O resultado chega aqui.")

    if cmd == "/limpar":
        return _disparar(dispatch, "limpar-midias.yml", {"simular": "true", "manter_ultimos": "5"}, message_id,
                         "🧹 Simulando a limpeza de mídias antigas (não apaga nada). O relatório chega aqui.")

    _responder("Comando não reconhecido. Use /ajuda para ver a lista.", message_id)
    return True
