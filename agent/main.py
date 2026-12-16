"""Uso:
  python -m agent.main reel-direto [--etapa topo|meio|fundo] [--tema "assunto"] [--modelo lista|mito|pare|erro|pov|...]   # Reel sem carrossel
  python -m agent.main generate [--funnel topo|meio|fundo|leve] [--saida post|reel] [--tema "assunto"] [--outro ID]   # gera post + story, renderiza e manda pro Telegram
  python -m agent.main poll                                  # lê aprovações e publica
  python -m agent.main approve --post-id ID [--action ap|po|rj|rs|re|rr]   # aprova/reprocessa um post (ou o Reel dele) pelo GitHub
  python -m agent.main storage-test   # confere o armazenamento externo (KV)
  python -m agent.main reel --post-id ID [--modo texto|slides] [--enviar]   # monta o Reel do post (--enviar: só manda ao Telegram)
  python -m agent.main preview [--mock] [--theme escuro] [--variant 0|1|2] [--story digitar|riscar|chat|checklist|nota|pergunta|teaser|all]   # teste local
"""
import argparse
import json
import os
import re
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from . import storage
from . import telegram_io as tg
from .config import PILLARS, QUEUE, STATE_FILE, STORY_FORMATS, THEMES
from .estilo import avisos_cta
from .generate import generate_post, pick_theme, pick_variant, record_theme, save_history
from .render_v2 import render_all
from .video import make_reel_from_frames, make_reel_video, make_story_video

TZ = ZoneInfo("America/Sao_Paulo")
T0 = time.monotonic()


def _log(msg):
    """Marca a etapa com o tempo decorrido (flush: aparece no log do GitHub mesmo se o passo for derrubado)."""
    print(f"[{time.monotonic() - T0:4.0f}s] {msg}", flush=True)

MOCK = {
    "topic": "Teste de layout", "funnel": "topo",
    "slides": [
        {"kind": "cover", "title": "Seu LinkedIn diz o que você faz ou só o seu cargo?", "body": "Pequenos ajustes mudam a percepção do recrutador."},
        {"kind": "content", "title": "Cargo não é posicionamento.", "body": "“Analista Administrativo” descreve uma função, mas não mostra a área em que você atua.", "highlight": "Clareza vence quantidade."},
        {"kind": "versus", "title": "Como escrever o seu título", "left": "Analista Administrativo", "right": "Analista Administrativo | Rotinas financeiras e processos"},
        {"kind": "list", "title": "3 ajustes rápidos no Sobre", "items": ["Diga quem você é em uma frase", "Mostre no que você é bom", "Feche com o tipo de oportunidade que busca"]},
        {"kind": "quote", "title": "Recrutador não lê o perfil. Ele escaneia.", "body": "Nos primeiros segundos, o título decide se ele continua."},
        {"kind": "cta", "title": "Quer saber o que está enfraquecendo o seu LinkedIn?", "body": "Salva para conferir depois.\n\nManda para quem precisa ver."},
    ],
    "stories": [
        {"kind": "riscar", "title": "Título do LinkedIn", "antes": "Analista Administrativo",
         "depois": "Analista Administrativo | Rotinas financeiras e processos"},
    ],
    "caption": "Seu LinkedIn diz o que você faz? 👀\n\nDesliza e confere.\n\nSalva este post e manda para quem precisa.",
    "hashtags": ["#LinkedIn", "#Carreira", "#PosicionamentoProfissional"],
}

# Um exemplo de cada formato de story (para `preview --story ...`)
STORY_SAMPLES = {
    "digitar": {"kind": "digitar", "title": "Seu perfil fala por você quando você não está na sala.", "highlight": "não está na sala"},
    "riscar": {"kind": "riscar", "title": "Título do LinkedIn", "antes": "Analista Administrativo",
               "depois": "Analista Administrativo | Rotinas financeiras e processos"},
    "chat": {"kind": "chat", "title": "Entrevista", "messages": [
        {"quem": "outro", "texto": "Me conta um pouco sobre você."},
        {"quem": "voce", "texto": "Trabalho há 6 anos com rotinas financeiras e quero migrar para análise de dados."},
        {"quem": "outro", "texto": "E o que você já fez nessa direção?"}]},
    "checklist": {"kind": "checklist", "title": "Antes de mandar o currículo:",
                  "items": ["Revisei o título do perfil", "Conferi datas e cargos", "Salvei em PDF"], "body": "Marca aí o que você já faz."},
    "nota": {"kind": "nota", "title": "Lembrete", "items": ["Você não é o seu cargo.", "Seu perfil é um resumo, não um currículo.", "Clareza vale mais que volume."]},
    "pergunta": {"kind": "pergunta", "title": "Qual foi o último ajuste que você fez no seu perfil?", "body": "Me conta por DM, eu respondo."},
    "teaser": {"kind": "teaser", "title": "Cargo não é posicionamento.", "body": "Veja o novo post no feed agora."},
}


def full_caption(post):
    return post["caption"].strip() + "\n\n" + " ".join(post["hashtags"])


def _motivos_cta(post_id, meta, tipo="post"):
    """Chamadas antigas com palavra-chave não podem ser publicadas: o texto já está na mídia renderizada.
    Devolve os motivos (lista vazia quando a chamada é uma ação simples)."""
    textos = [meta.get("caption") or ""]
    if tipo == "reel":
        arquivo = QUEUE / post_id / "reel_roteiro.json"
        if arquivo.exists():
            try:
                r = json.loads(arquivo.read_text(encoding="utf-8")).get("roteiro") or {}
                textos.append(r.get("chamada") or "")
                for c in r.get("cenas") or []:
                    textos += [c.get("texto") or "", c.get("fala") or ""]
            except Exception:
                pass
    else:
        arquivo = QUEUE / post_id / "conteudo.json"
        if arquivo.exists():
            try:
                c = json.loads(arquivo.read_text(encoding="utf-8"))
                for s in c.get("slides") or []:
                    textos += [str(s.get(k) or "") for k in ("title", "body", "highlight", "note")]
                    textos += [str(x) for x in (s.get("items") or [])]
            except Exception:
                pass
    motivos = []
    for t in textos:
        motivos += avisos_cta(t)
    return list(dict.fromkeys(motivos))


def reel_caption(meta):
    """Legenda do Reel = legenda do post, trocando 'desliza' (que só faz sentido no carrossel)."""
    cap = meta["caption"]
    for pat, rep in ((r"\bDesliza\b", "Assiste"), (r"\bdesliza\b", "assiste"), (r"\bDeslize\b", "Assista"),
                     (r"\bdeslize\b", "assista"), (r"\bdeslizar\b", "assistir")):
        cap = re.sub(pat, rep, cap)
    return cap


def raw_url(post_id, filename):
    """URL pública do arquivo do post: no armazenamento externo (KV) se o post foi para lá; senão, no GitHub."""
    try:
        base = json.loads((QUEUE / post_id / "post.json").read_text(encoding="utf-8")).get("media_base")
    except Exception:
        base = None
    if base:
        return f"{base}/{filename}"
    repo = os.environ["GITHUB_REPOSITORY"]
    branch = os.getenv("REPO_BRANCH", "main")
    return f"https://raw.githubusercontent.com/{repo}/{branch}/queue/{post_id}/{filename}"


def funnel_by_hour(hour, weekday=0):
    """Seg a sex: 08h topo, 12h30 meio, 18h fundo. Sábado e domingo: leve (usado quando você roda sem escolher)."""
    if weekday >= 5:
        return "leve"
    return "topo" if hour < 11 else "meio" if hour < 16 else "fundo"


def prune(days=10):
    """Remove pastas antigas já resolvidas (mantém o repositório leve)."""
    if not QUEUE.exists():
        return
    limit = datetime.now(TZ) - timedelta(days=days)
    for d in QUEUE.iterdir():
        meta = d / "post.json"
        if not d.is_dir() or d.name.startswith("_") or not meta.exists():
            continue
        try:
            when = datetime.strptime(d.name[:13], "%Y%m%d-%H%M").replace(tzinfo=TZ)
        except ValueError:
            continue
        info = json.loads(meta.read_text(encoding="utf-8"))
        # Preserva tudo que ainda pode virar publicação: carrossel pendente e Reel pendente
        # (inclusive posts "reel_only", que têm status próprio).
        vivos = ("pending", "publishing", "unknown")
        if when < limit and info.get("status") not in vivos and info.get("reel_status") not in vivos:
            if (info.get("media_base") or info.get("reel_url")) and storage.enabled():
                try:
                    storage.delete_post(d.name)  # as mídias saem também do armazenamento externo
                except Exception as e:
                    print(f"[armazenamento] não consegui apagar {d.name}: {e}", flush=True)
            shutil.rmtree(d, ignore_errors=True)


def _saida_ci(post_id, saida):
    """No GitHub Actions, avisa os próximos passos do workflow qual é o post e se a saída é carrossel ou só Reel."""
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"post_id={post_id}\nsaida={saida}\n")


def _gerar_so_reel(post, funnel, theme, variant, post_id, out, prev, prev_file, outro):
    """Posts de Reel: só o conteúdo-base é gerado e guardado (sem slides nem stories). O vídeo é montado em seguida pelo
    comando `reel` e vai ao Telegram com os botões Aprovar Reel + story / Só o Reel / Descartar."""
    out.mkdir(parents=True, exist_ok=True)
    rc, src = post["recipe"], post["story_recipe"]
    meta = {"id": post_id, "status": "reel_only", "saida": "reel", "funnel": funnel, "theme": theme, "variant": variant,
            "topic": post["topic"], "caption": full_caption(post), "slides": 0, "stories": 0,
            "pillar": post["pillar"], "angle": post.get("angle")}
    (out / "post.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "conteudo.json").write_text(json.dumps({"topic": post["topic"], "funnel": funnel, "theme": theme,
                                                   "keyword": rc.get("keyword"), "slides": post["slides"]},
                                                  ensure_ascii=False, indent=2), encoding="utf-8")
    save_history(post["topic"], funnel, theme, {
        "variant": variant, "format": rc["format"], "hook": rc["hook"], "cta": rc["cta"], "keyword": rc["keyword"],
        "cover": post["cover"], "opener": post["opener"],
        "story_format": src["format"], "story_mode": src["mode"], "story_title": post["stories"][0]["title"][:90],
        "pillar": post["pillar"], "angle": post.get("angle")})
    if post.get("angle"):
        record_theme(post["pillar"], post["angle"], post["topic"])
    if prev is not None and prev.get("status") in ("pending", "reel_only"):   # "Gerar outro": o anterior sai da fila
        prev["status"] = "rejected"
        if prev.get("reel_status") == "pending":
            prev["reel_status"] = "rejected"
        prev_file.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")
    _saida_ci(post_id, "reel")
    print(f"Post {post_id} gerado só para Reel ({funnel}, pilar {post['pillar']}): {post['topic']}", flush=True)


def cmd_generate(args):
    now = datetime.now(TZ)
    # "Gerar outro": --outro traz o número do post a substituir. A etapa vem dele, e ele só é rejeitado depois que o novo chega.
    outro = (args.outro or "").strip()
    prev_file, prev = None, None
    if re.fullmatch(r"\d{8}-\d{4}", outro):
        prev_file = QUEUE / outro / "post.json"
        if prev_file.exists():
            prev = json.loads(prev_file.read_text(encoding="utf-8"))
    funnel = args.funnel or (prev or {}).get("funnel") or funnel_by_hour(now.hour, now.weekday())
    saida = "reel" if (args.saida or (prev or {}).get("saida") or "post") == "reel" else "post"
    tema = " ".join((args.tema or "").split())[:200] or None  # assunto sugerido pela dona da marca
    post_id = now.strftime("%Y%m%d-%H%M")
    try:
        prune()
        _log(f"gerando o texto com o Gemini (etapa {funnel}" + (f", tema sugerido: {tema}" if tema else "") + ")")
        post = generate_post(funnel, tema=tema)
        from .revisao import formatar_avisos, revisar_post, revisar_roteiro
        avisos = revisar_post(post)   # corrige o que é seguro (ex.: "Finji" -> "Fingi") e guarda os avisos para o Telegram
        if avisos:
            _log(f"revisão do texto: {len(avisos)} aviso(s)")
        theme, variant = pick_theme(funnel), pick_variant(funnel)
        out = QUEUE / post_id
        if saida == "reel":
            _log("texto pronto; post de Reel (sem slides nem stories)")
            _gerar_so_reel(post, funnel, theme, variant, post_id, out, prev, prev_file, outro)
            return
        _log("texto pronto; renderizando slides e stories")
        # no modo leve a logo grande some do feed (a marca fica só no rodapé e no story)
        paths, clips = render_all(post["slides"], post["stories"], out, theme, variant, brand_logo=funnel != "leve")
        _log("imagens prontas; montando os vídeos dos stories")
        videos = [make_story_video(c, out / f"story{i}.mp4", f"{post_id}-{i}") for i, c in enumerate(clips, 1)]
        _log("vídeos prontos; enviando ao Telegram")
        shutil.rmtree(out / "_frames", ignore_errors=True)  # quadros intermediários não vão para o repositório
        media_base = _subir_midia(post_id, out)  # PNGs e vídeos vão para o KV (se configurado); senão ficam no GitHub
        cap = full_caption(post)
        src = post["story_recipe"]
        meta = {"id": post_id, "status": "pending", "funnel": funnel, "theme": theme, "variant": variant, "topic": post["topic"],
                "caption": cap, "slides": len(paths), "stories": len(videos),
                "story_format": src["format"], "story_mode": src["mode"], "pillar": post["pillar"], "angle": post.get("angle"),
                **({"media_base": media_base} if media_base else {})}
        (out / "post.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        rc = post["recipe"]
        # o conteúdo dos slides fica guardado: o Reel de texto reaproveita o roteiro, o tema e as palavras-chave do post
        (out / "conteudo.json").write_text(json.dumps({"topic": post["topic"], "funnel": funnel, "theme": theme,
                                                       "keyword": rc.get("keyword"), "slides": post["slides"]},
                                                      ensure_ascii=False, indent=2), encoding="utf-8")
        save_history(post["topic"], funnel, theme, {
            "variant": variant, "format": rc["format"], "hook": rc["hook"], "cta": rc["cta"], "keyword": rc["keyword"],
            "cover": post["cover"], "opener": post["opener"],
            "story_format": src["format"], "story_mode": src["mode"], "story_title": post["stories"][0]["title"][:90],
            "pillar": post["pillar"], "angle": post.get("angle")})
        label = f"{funnel} · {PILLARS[post['pillar']]['nome']}" + (" · 💡 tema sugerido" if tema else "")
        if os.getenv("SKIP_TELEGRAM") != "1":
            try:
                tg.send_for_approval(post_id, paths, cap, label, theme, videos)
            except Exception:
                if media_base:
                    _apagar_sobras(post_id)
                raise
            if avisos:
                try:
                    tg.notify(f"Post {post_id}\n" + formatar_avisos(avisos))
                except Exception as e:
                    print(f"[telegram] aviso não enviado: {e}", flush=True)
        _log("enviado ao Telegram" if os.getenv("SKIP_TELEGRAM") != "1" else "envio ao Telegram pulado (teste operacional)")
        if media_base:
            _limpar_midia_local(out)
        if post.get("angle"):  # tema sugerido não entra na contagem de ângulos
            record_theme(post["pillar"], post["angle"], post["topic"])  # só conta depois que o post chegou ao Telegram
        if prev is not None and prev.get("status") == "pending":  # "Gerar outro": o post anterior sai da fila
            prev["status"] = "rejected"
            if prev.get("reel_status") == "pending":
                prev["reel_status"] = "rejected"
            prev_file.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[outro] post {outro} marcado como rejeitado (substituído por {post_id})", flush=True)
        _saida_ci(post_id, "post")
        print(f"Post {post_id} gerado ({funnel}, pilar {post['pillar']}, formato {post['recipe']['format']}, estilo {theme}/v{variant}, "
              f"story {src['format']}/{src['mode']}): {post['topic']}")
    except Exception:
        err = tg.redact(traceback.format_exc())
        print(err, file=sys.stderr)
        if os.getenv("SKIP_TELEGRAM") != "1":
            tg.notify(f"⚠️ O agente falhou ao gerar o post ({funnel}):\n{err[-800:]}")
        sys.exit(1)


def publish_stories(post_id, n):
    """Publica os stories em sequência. Tenta vídeo; se falhar, tenta a imagem. Retorna (ok, relatório)."""
    from .instagram import publish_story
    done, notes = 0, []
    for i in range(1, n + 1):
        try:
            publish_story(video_url=raw_url(post_id, f"story{i}.mp4"))
            print(f"[poll] story {i} publicado em vídeo")
            done += 1
            continue
        except Exception as e:
            print(f"[poll] story {i}: vídeo falhou ({e}); tentando imagem")
            video_err = str(e)[:200]
        try:
            publish_story(image_url=raw_url(post_id, f"story{i}.png"))
            print(f"[poll] story {i} publicado como imagem (sem música)")
            done += 1
            notes.append(f"story {i}: saiu como imagem (vídeo falhou: {video_err})")
        except Exception as e:
            print(f"[poll] story {i} FALHOU: {e}")
            notes.append(f"story {i}: falhou ({str(e)[:200]})")
    return done, notes


def _report(chat, msg, text):
    """Atualiza o cartão do Telegram (ou manda uma mensagem nova). Nunca derruba o fluxo:
    o estado real fica no post.json, não na conversa."""
    text = tg.redact(text)
    if chat is not None and msg is not None:
        try:
            tg.mark_message(chat, msg, text)
            return
        except Exception as e:  # mensagem antiga/apagada não pode derrubar o robô
            print(f"[poll] não consegui editar a mensagem do Telegram ({e}); enviando aviso novo")
    try:
        tg.notify(text)
    except Exception as e:
        print(f"[poll] não consegui avisar no Telegram ({e})")


def _save_meta(meta_file, meta):
    """Grava o post.json de forma atômica: um job interrompido não deixa JSON pela metade."""
    tmp = meta_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, meta_file)


def _load_state():
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(**mudancas):
    """Guarda o offset do Telegram (e o que mais precisar sobreviver entre execuções)."""
    data = _load_state()
    data.update(mudancas)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def _url_publica(url, tentativas=2):
    """Confere se a mídia ainda está no ar antes de pedir a publicação. Evita marcar como
    'failed' um post cuja mídia só expirou no armazenamento externo."""
    detalhe = "sem resposta"
    for i in range(tentativas):
        try:
            r = requests.get(url, timeout=60, stream=True, allow_redirects=True,
                             headers={"User-Agent": "agente-instagram/1.0"})
        except requests.exceptions.RequestException as e:
            detalhe = f"falha de conexão ({type(e).__name__})"
        else:
            try:
                ctype = r.headers.get("Content-Type", "")
                # 200 já basta; o GitHub entrega arquivos binários como application/octet-stream.
                if r.status_code == 200 and not ctype.startswith("text/"):
                    return True, f"HTTP 200, {ctype or 'sem tipo'}"
                detalhe = f"HTTP {r.status_code} ({ctype or 'sem tipo'})"
            finally:
                r.close()
        if i + 1 < tentativas:
            time.sleep(3)
    return False, detalhe


def _dispatch_workflow(workflow, inputs):
    """Dispara outro workflow do Actions (botões "Gerar outro" e "Criar Reel").
    Usa o GITHUB_TOKEN do job: o workflow que chama precisa da permissão actions: write."""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if not repo or not token:
        raise RuntimeError("este job não tem GITHUB_TOKEN com permissão actions: write para disparar outro workflow")
    r = requests.post(
        f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches",
        json={"ref": os.getenv("REPO_BRANCH", "main"), "inputs": inputs},
        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
        timeout=30,
    )
    if r.status_code not in (201, 204):
        raise RuntimeError(f"GitHub Actions: HTTP {r.status_code} {r.text[:200]}")


def _apagar_sobras(post_id):
    """Se o envio não ficou utilizável, não deixa arquivos órfãos no armazenamento."""
    try:
        storage.delete_post(post_id)
    except Exception:
        pass


def _subir_midia(post_id, folder):
    """Sobe slides, stories e Reel para o armazenamento externo (KV). Devolve a URL-base pública, ou None:
    nesse caso tudo continua no GitHub, como antes."""
    if not storage.enabled():
        if storage.required():
            raise RuntimeError("Armazenamento externo obrigatório, mas faltam segredos: " + ", ".join(storage.faltando()))
        return None
    try:
        nomes = storage.upload_post(post_id, folder)
        ok, info = storage.verify_public(post_id, "slide1.png")
        if not ok:
            msg = f"{len(nomes)} arquivos subiram, mas a URL pública não serve direito ({info})"
            print(f"[armazenamento] {msg}" + ("; geração interrompida" if storage.required() else "; mantendo no GitHub"), flush=True)
            _apagar_sobras(post_id)
            if storage.required():
                raise RuntimeError(f"A URL pública da mídia falhou na validação: {info}")
            return None
        _log(f"{len(nomes)} arquivos no armazenamento externo")
        return storage.media_base(post_id)
    except Exception:
        print(tg.redact(traceback.format_exc()), file=sys.stderr)
        print("[armazenamento] falhou" + ("; geração interrompida" if storage.required() else "; mantendo os arquivos no GitHub"), flush=True)
        _apagar_sobras(post_id)
        if storage.required():
            raise
        return None


def _limpar_midia_local(folder):
    """Depois de subir para fora, apaga os PNGs e vídeos locais: o repositório fica só com os JSONs pequenos."""
    for pat in storage.PADROES:
        for p in folder.glob(pat):
            p.unlink(missing_ok=True)


def _story_reel_payload(meta, roteiro=None):
    """Story simples que acompanha o Reel: mesmo modelo de teaser do carrossel (sem narração)."""
    gancho = ""
    if roteiro:
        gancho = str(roteiro.get("gancho") or "").strip()
    gancho = gancho or str(meta.get("topic") or "").strip() or "Novo por aqui"
    # mesmo formato do story teaser do carrossel, no modo mais simples: só o gancho + seta "Novo no feed"
    return {"kind": "teaser", "title": gancho[:90]}


def _montar_story_reel(out, post_id, meta, roteiro=None):
    """Gera um story simples (teaser) para acompanhar o Reel. Se falhar, avisa em meta['story_erro'] e o Reel segue."""
    # Só cria para posts de Reel (reel direto / saída só Reel). Não sobrescreve o story de um carrossel.
    if meta.get("saida") not in ("reel", "reel_direto"):
        return None
    # Uma regeneração não pode herdar o story (nem a URL) da tentativa anterior.
    for chave in ("stories", "story_format", "story_mode", "story_url", "stories_published", "story_erro"):
        meta.pop(chave, None)
    try:
        from .render_v2 import render_all
        story = _story_reel_payload(meta, roteiro)
        theme = meta.get("theme") or "escuro"
        _log("montando o story que acompanha o Reel")
        _, clips = render_all([], [story], out, theme, int(meta.get("variant") or 0), brand_logo=False)
        if not clips:
            return None
        video = make_story_video(clips[0], out / "story1.mp4", f"{post_id}-reel-story")
        shutil.rmtree(out / "_frames", ignore_errors=True)
        meta["stories"] = 1
        meta["story_format"] = "teaser"
        meta["story_mode"] = "reel"
        return video
    except Exception as e:
        print(tg.redact(traceback.format_exc()), file=sys.stderr)
        print("[story-reel] falha ao montar o story do Reel; seguindo sem story", flush=True)
        shutil.rmtree(out / "_frames", ignore_errors=True)
        meta["story_erro"] = tg.redact(str(e))[:300]
        return None


def _subir_story_reel(post_id, out, meta):
    """Sobe o story do Reel (vídeo + imagem de reserva) para o armazenamento externo, se houver."""
    story_mp4 = out / "story1.mp4"
    if not story_mp4.exists() and not (out / "story1.png").exists():
        return
    meta.pop("story_url", None)
    if not storage.enabled():
        if storage.required():
            raise RuntimeError("Armazenamento externo obrigatório, mas faltam segredos: " + ", ".join(storage.faltando()))
        return
    subiu = False
    for nome in ("story1.mp4", "story1.png"):
        p = out / nome
        if not p.exists():
            continue
        try:
            storage.upload_file(p, f"posts/{post_id}/{nome}")
            ok, info = storage.verify_public(post_id, nome)
            if not ok:
                print(f"[armazenamento] {nome} do story não ficou público ({info}); mantendo no GitHub", flush=True)
                if storage.required():
                    _apagar_sobras(post_id)
                    raise RuntimeError(f"A URL pública do story falhou na validação: {info}")
                continue
            meta.setdefault("media_base", storage.media_base(post_id))
            if nome == "story1.mp4":
                meta["story_url"] = f"{storage.media_base(post_id)}/{nome}"
            p.unlink(missing_ok=True)
            subiu = True
        except Exception:
            print(tg.redact(traceback.format_exc()), file=sys.stderr)
            if storage.required():
                _apagar_sobras(post_id)
                raise
    if subiu:
        _log("Story do Reel no armazenamento externo")


def _subir_reel(post_id, out, meta):
    """Sobe o reel.mp4 para o armazenamento externo e guarda a URL em meta['reel_url']; se falhar, ele fica no GitHub."""
    meta.pop("reel_url", None)
    meta.pop("reel_capa_url", None)
    if not storage.enabled():
        if storage.required():
            raise RuntimeError("Armazenamento externo obrigatório, mas faltam segredos: " + ", ".join(storage.faltando()))
        return
    try:
        capa = out / "reel_capa.png"
        if capa.exists():   # a capa é um extra: se falhar, o Reel sai sem ela
            try:
                storage.upload_file(capa, f"posts/{post_id}/reel_capa.png")
                ok_c, info_c = storage.verify_public(post_id, "reel_capa.png")
                if ok_c:
                    meta["reel_capa_url"] = f"{storage.media_base(post_id)}/reel_capa.png"
                    capa.unlink(missing_ok=True)
                else:
                    print(f"[armazenamento] a capa subiu, mas a URL pública não serve direito ({info_c}); capa fica no GitHub", flush=True)
            except Exception as e:
                print(f"[armazenamento] não consegui subir a capa do Reel ({str(e)[:200]}); capa fica no GitHub", flush=True)
        storage.upload_file(out / "reel.mp4", f"posts/{post_id}/reel.mp4")
        ok, info = storage.verify_public(post_id, "reel.mp4")
        if not ok:
            print(f"[armazenamento] a URL pública do Reel não serve direito ({info})" +
                  ("; geração interrompida" if storage.required() else "; mantendo no GitHub"), flush=True)
            if storage.required():
                _apagar_sobras(post_id)
                raise RuntimeError(f"A URL pública do Reel falhou na validação: {info}")
            return
        meta["reel_url"] = f"{storage.media_base(post_id)}/reel.mp4"
        (out / "reel.mp4").unlink(missing_ok=True)
        _log("Reel no armazenamento externo")
    except Exception:
        print(tg.redact(traceback.format_exc()), file=sys.stderr)
        print("[armazenamento] falhou" + ("; geração interrompida" if storage.required() else "; o Reel fica no GitHub"), flush=True)
        if storage.required():
            _apagar_sobras(post_id)
            raise


def _montar_reel_video(roteiro, formato, theme, frames_dir, out, post_id, mostrar_link=False):
    """Monta o vídeo do Reel a partir do roteiro: estilo "palco" (cubos 3D, com narração) e, se falhar, o Reel de gancho (cenas de texto,
    sem narração). REEL_ESTILO=gancho força o estilo simples; NARRACAO=0 desliga a voz.
    Devolve (estilo usado, roteiro usado, situação da narração)."""
    from .reel_gancho import limpar_campos_formato
    roteiro = limpar_campos_formato(roteiro, formato)
    if os.getenv("REEL_ESTILO", "palco") == "palco":
        audios, narr = None, "desligada"
        try:
            from .reel_palco import escolher_animacao, render_reel_palco
            animacao = os.getenv("REEL_ANIMACAO", "").strip() or escolher_animacao(roteiro)
            if animacao.startswith("cena_"):
                frames, dur, dados = render_reel_palco(roteiro, formato, frames_dir, capa=out / "reel_capa.png",
                                                      mostrar_link=mostrar_link, audios=None, animacao=animacao)
                _log(f"{len(frames)} quadros prontos (palco); montando o vídeo")
                cronas = dados.get("cronas") or []
                cronas = sorted(cronas, key=lambda c: c.get("ini") or 0)
                texts = [str(c.get("texto") or "") for c in cronas if c.get("texto")]
                from .narracao import gerar_clipes_seq
                if texts:
                    audios = gerar_clipes_seq(texts, out / "_voz")
                    narr = f"voz {audios.get('modelo')}"
                elif os.getenv("NARRACAO", "1").strip() != "0":
                    _log("a cena nao informou a linha do tempo; o Reel vai sair sem narracao")
                    narr = "sem narração: a cena não informou a linha do tempo"
                voz = []
                clips = (audios or {}).get("clips") or []
                fim_fala = 0.0
                for c, cl in zip(cronas, clips):
                    t0 = float(c.get("ini") or 0)
                    # a cena agenda pelo texto; se a voz real passou do espaço, empurra a próxima fala
                    # em vez de deixar duas vozes falando juntas (o mix soma as duas, sem abafar)
                    if voz and t0 < fim_fala + 0.05:
                        t0 = fim_fala + 0.05
                    voz.append({"path": str(cl["path"]), "t0": round(t0, 3)})
                    fim_fala = t0 + float(cl.get("dur") or 0)
                make_reel_from_frames(frames, out / "reel.mp4", post_id, fade_in=0.0, animado=True, voz=voz)
            else:
                if os.getenv("NARRACAO", "1").strip() != "0" and os.getenv("GEMINI_API_KEY"):
                    from .narracao import gerar_narracao
                    _log("gerando a narração (voz do Gemini)")
                    audios = gerar_narracao(roteiro, out / "_voz")
                    narr = f"voz {audios['voz']} ({audios['modelo']})"
                frames, _seg, dados = render_reel_palco(roteiro, formato, frames_dir, capa=out / "reel_capa.png",
                                                        mostrar_link=mostrar_link, audios=audios, animacao=animacao)
                _log(f"{len(frames)} quadros prontos (palco); montando o vídeo")
                try:
                    make_reel_from_frames(frames, out / "reel.mp4", post_id, fade_in=0.0, animado=True, voz=dados.get("voz") if audios else None)
                except Exception:
                    if not audios:
                        raise
                    print(tg.redact(traceback.format_exc()), file=sys.stderr)
                    _log("não consegui misturar o áudio; montando o vídeo sem narração")
                    narr = "sem narração: erro ao misturar o áudio"
                    make_reel_from_frames(frames, out / "reel.mp4", post_id, fade_in=0.0, animado=True)
            return "palco", roteiro, narr
        except Exception:
            print(tg.redact(traceback.format_exc()), file=sys.stderr)
            _log("o estilo palco falhou; usando o Reel de gancho")
            shutil.rmtree(frames_dir, ignore_errors=True)
            (out / "reel_capa.png").unlink(missing_ok=True)
        finally:
            shutil.rmtree(out / "_voz", ignore_errors=True)
        narr = "sem narração: estilo simples (o palco falhou)"
    else:
        narr = "sem narração: estilo simples"
    from .reel_gancho import render_reel_gancho
    frames, _seg, usado = render_reel_gancho(roteiro, theme, frames_dir, capa=out / "reel_capa.png",
                                             mostrar_link=mostrar_link, formato=formato)
    _log(f"{len(frames)} quadros prontos; montando o vídeo")
    make_reel_from_frames(frames, out / "reel.mp4", post_id, fade_in=0.0)
    return "gancho", usado, narr


def _reel_texto(out, meta, post_id):
    """Reel de texto animado (cenas no estilo dos stories). Devolve 'texto' se deu certo, ou None para usar o plano B."""
    frames_dir = out / "_reel_frames"
    try:
        from .reel_texto import render_reel_text, slides_from_caption
        cont_file = out / "conteudo.json"
        conteudo = json.loads(cont_file.read_text(encoding="utf-8")) if cont_file.exists() else {}
        slides = conteudo.get("slides") or slides_from_caption(meta.get("caption", ""), meta.get("topic", ""))
        # 1) Reel de gancho: roteiro próprio do Gemini em formatos conhecidos (lista, mito, pare de..., etc.)
        try:
            from .reel_gancho import criar_roteiro, render_reel_gancho
            formato, roteiro = criar_roteiro(slides, meta, post_id)
            from .revisao import revisar_roteiro
            _, meta["revisao"] = revisar_roteiro(roteiro)
            _log(f"montando o Reel de gancho (formato {formato})")
            estilo, roteiro_usado, narr = _montar_reel_video(roteiro, formato, meta.get("theme", "escuro"), frames_dir, out, post_id)
            (out / "reel_roteiro.json").write_text(json.dumps({"formato": formato, "estilo": estilo, "roteiro": roteiro_usado},
                                                              ensure_ascii=False, indent=1), encoding="utf-8")
            meta["reel_formato"] = formato
            meta["reel_estilo"] = estilo
            meta["reel_narracao"] = narr
            return "gancho"
        except Exception:
            print(tg.redact(traceback.format_exc()), file=sys.stderr)
            _log("o Reel de gancho falhou; usando o Reel de texto de sempre")
            shutil.rmtree(frames_dir, ignore_errors=True)
            (out / "reel_capa.png").unlink(missing_ok=True)
        # 2) Reel de texto (plano B): os slides do carrossel viram cenas
        _log("montando o Reel de texto a partir do " + ("conteúdo do post" if conteudo.get("slides") else "texto da legenda (post antigo)"))
        frames = render_reel_text(slides, meta.get("theme", "escuro"), frames_dir, capa=out / "reel_capa.png")
        _log(f"{len(frames)} quadros prontos; montando o vídeo")
        make_reel_from_frames(frames, out / "reel.mp4", post_id)
        meta["reel_formato"] = "texto"
        return "texto"
    except Exception:
        print(tg.redact(traceback.format_exc()), file=sys.stderr)
        _log("o Reel de texto falhou; usando o carrossel em vídeo")
        return None
    finally:
        shutil.rmtree(frames_dir, ignore_errors=True)


def cmd_reel(args):
    """Monta o Reel a partir dos slides do post. Com --enviar, só manda o Reel pronto ao Telegram."""
    post_id = args.post_id.strip()
    out = QUEUE / post_id
    meta_file = out / "post.json"
    try:
        if not re.fullmatch(r"\d{8}-\d{4}", post_id) or not meta_file.exists():
            raise RuntimeError(f"Não encontrei o post {post_id} no repositório.")
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if args.enviar:
            _log("enviando o Reel ao Telegram")
            baixados = []
            reel_local = out / "reel.mp4"
            if not reel_local.exists() and meta.get("reel_url"):
                storage.download_url(meta["reel_url"], reel_local)  # o vídeo está no armazenamento externo
                baixados.append(reel_local)
            nota = "ℹ️ Não consegui montar a versão em texto animado; este é o carrossel em vídeo." if meta.get("reel_modo") == "slides" else ""
            from .revisao import formatar_avisos
            nota = (nota + "\n" + formatar_avisos(meta.get("revisao") or [])).strip()
            if str(meta.get("reel_narracao") or "").startswith("sem"):
                nota = (nota + "\n🔇 " + meta["reel_narracao"]).strip()
            if meta.get("story_erro"):
                nota = (nota + "\n⚠️ Não consegui gerar o story deste Reel: " + str(meta["story_erro"])[:180]).strip()
            # O story sobe para o KV e sai do repositório: baixa de novo só para a prévia do Telegram.
            story_paths = []
            for i in range(1, int(meta.get("stories") or 0) + 1):
                p = next((x for x in (out / f"story{i}.mp4", out / f"story{i}.png") if x.exists()), None)
                if p is None:
                    for nome in (f"story{i}.mp4", f"story{i}.png"):
                        url = meta.get("story_url") if (i == 1 and nome == "story1.mp4") else None
                        url = url or raw_url(post_id, nome)
                        destino = out / nome
                        try:
                            storage.download_url(url, destino)
                        except Exception as e:
                            print(f"[telegram] não consegui baixar o story {i} ({tg.redact(e)})", flush=True)
                            continue
                        baixados.append(destino)
                        p = destino
                        break
                if p:
                    story_paths.append(p)
                else:
                    nota = (nota + f"\n⚠️ Não consegui preparar a prévia do story {i}; ele pode não ter sido gerado.").strip()
            try:
                tg.send_reel_for_approval(post_id, reel_local, reel_caption(meta), nota, story_paths)
            finally:
                for p in baixados:
                    p.unlink(missing_ok=True)
            return
        if meta.get("status") == "rejected":
            raise RuntimeError(f"O post {post_id} foi rejeitado; não criei o Reel.")
        if meta.get("reel_status") == "published":
            raise RuntimeError(f"O Reel do post {post_id} já foi publicado.")
        baixados = []
        (out / "reel_capa.png").unlink(missing_ok=True)   # nada de capa velha de um Reel anterior
        meta.pop("reel_formato", None)
        meta.pop("revisao", None)
        try:
            usado = _reel_texto(out, meta, post_id) if (args.modo or "texto") == "texto" else None
            if usado is None:
                if not list(out.glob("slide*.png")) and meta.get("media_base"):  # os slides estão no armazenamento externo
                    for i in range(1, int(meta.get("slides", 0)) + 1):
                        baixados.append(storage.download_url(f"{meta['media_base']}/slide{i}.png", out / f"slide{i}.png"))
                slides = sorted(out.glob("slide*.png"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
                _log(f"montando o Reel do post {post_id} com {len(slides)} slides (carrossel em vídeo)")
                make_reel_video(slides, out / "reel.mp4", post_id)
                usado = "slides"
                meta["reel_formato"] = "slides"
        finally:
            for p in baixados:  # os slides baixados não voltam para o repositório
                p.unlink(missing_ok=True)
        meta["reel_status"], meta["reel_modo"] = "pending", usado
        roteiro_story = None
        rr = out / "reel_roteiro.json"
        if rr.exists():
            try:
                roteiro_story = (json.loads(rr.read_text(encoding="utf-8")) or {}).get("roteiro")
            except Exception:
                roteiro_story = None
        if _montar_story_reel(out, post_id, meta, roteiro_story):
            _subir_story_reel(post_id, out, meta)
        _subir_reel(post_id, out, meta)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        _log("Reel pronto")
    except Exception:
        err = tg.redact(traceback.format_exc())
        print(err, file=sys.stderr)
        if os.getenv("SKIP_TELEGRAM") != "1":
            tg.notify(f"⚠️ Não consegui criar o Reel do post {post_id}:\n{err[-600:]}")
        sys.exit(1)


def cmd_reel_direto(args):
    """Reel direto, sem carrossel: escolhe tema e modelo, o Gemini preenche as lacunas (ou entra o banco de reserva), monta o
    vídeo e sobe para o armazenamento. O envio ao Telegram é o passo seguinte do workflow (comando reel --enviar)."""
    now = datetime.now(TZ)
    post_id = now.strftime("%Y%m%d-%H%M")
    etapa = args.etapa or "topo"
    out = QUEUE / post_id
    frames_dir = out / "_reel_frames"
    tema = " ".join((args.tema or "").split())[:200] or None
    try:
        prune()
        from .reel_direto import criar_reel_direto
        from .reel_gancho import render_reel_gancho
        _log(f"criando o Reel direto (etapa {etapa}" + (f", tema sugerido: {tema}" if tema else "") + ")")
        d = criar_reel_direto(etapa, post_id, tema=tema, modelo=args.modelo)
        from .revisao import revisar_roteiro
        d["caption"], avisos_rev = revisar_roteiro(d["roteiro"], d["caption"])
        _log(f"roteiro pronto ({d['origem']}, modelo {d['formato']}, pilar {d['pillar']}); montando as cenas")
        out.mkdir(parents=True, exist_ok=True)
        estilo, usado, narr = _montar_reel_video(d["roteiro"], d["formato"], d["theme"], frames_dir, out, post_id, mostrar_link=d["mostrar_link"])
        (out / "reel_roteiro.json").write_text(json.dumps({"formato": d["formato"], "origem": d["origem"], "estilo": estilo, "roteiro": usado},
                                                          ensure_ascii=False, indent=1), encoding="utf-8")
        meta = {"id": post_id, "status": "reel_only", "saida": "reel_direto", "funnel": etapa, "theme": d["theme"],
                "variant": d["variant"], "topic": d["topic"], "caption": d["caption"], "slides": 0, "stories": 0,
                "pillar": d["pillar"], "angle": d["angle"], "reel_status": "pending", "reel_modo": "direto",
                "reel_formato": d["formato"], "reel_origem": d["origem"], "reel_estilo": estilo, "reel_narracao": narr, "revisao": avisos_rev}
        if _montar_story_reel(out, post_id, meta, usado):
            _subir_story_reel(post_id, out, meta)
        _subir_reel(post_id, out, meta)
        (out / "post.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        save_history(d["topic"], etapa, d["theme"], {"variant": d["variant"], "pillar": d["pillar"], "angle": d["angle"],
                                                     "reel_formato": d["formato"], "cover": d["roteiro"]["gancho"]})
        if d["angle"] and not tema:   # tema sugerido (e roteiro de reserva) não entram na contagem de ângulos
            record_theme(d["pillar"], d["angle"], d["topic"])
        _saida_ci(post_id, "reel")
        _log("Reel direto pronto")
    except Exception:
        err = tg.redact(traceback.format_exc())
        print(err, file=sys.stderr)
        if os.getenv("SKIP_TELEGRAM") != "1":
            tg.notify(f"⚠️ Não consegui criar o Reel direto ({etapa}):\n{err[-700:]}")
        sys.exit(1)
    finally:
        shutil.rmtree(frames_dir, ignore_errors=True)


def cmd_storage_test(_args):
    """Confere o armazenamento externo: sobe um arquivinho, confere a URL pública e apaga. O resultado vai para o Telegram."""
    def say(ok, texto):
        print(("OK: " if ok else "FALHA: ") + texto, flush=True)
        if os.getenv("SKIP_TELEGRAM") != "1":
            tg.notify(("✅ " if ok else "⚠️ ") + "Teste do armazenamento: " + texto)
    if not storage.enabled():
        say(False, "faltam estes segredos no GitHub: " + ", ".join(storage.faltando()))
        sys.exit(1)
    ok, info = storage.self_test(".")
    say(ok, info)
    if not ok:
        sys.exit(1)


def process_reel(action, post_id, chat=None, msg=None, cb_id=None):
    """Publica só o Reel (re), o Reel com story (rs) ou descarta (rr). Estado do Reel é separado do post."""
    from .instagram import permalink, publish_reel
    if action not in ("re", "rs", "rr"):
        print(f"[reel] ação desconhecida: {action!r}")
        if cb_id:
            tg.answer(cb_id, "Ação desconhecida.")
        _report(chat, msg, f"⚠️ Ação {action} não é válida para o Reel {post_id}.")
        return
    com_stories = action == "rs"
    meta_file = QUEUE / post_id / "post.json"
    if not meta_file.exists():
        print(f"[reel] post {post_id} NÃO existe em queue/")
        if cb_id:
            tg.answer(cb_id, "Post não encontrado.")
        _report(chat, msg, f"⚠️ Não encontrei o post {post_id} no repositório.")
        return
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    state = meta.get("reel_status")
    if action in ("re", "rs") and meta.get("status") == "pending":
        if cb_id:
            tg.answer(cb_id, "Aprove o post antes.")
        _report(chat, msg, f"ℹ️ O carrossel {post_id} ainda está pendente.\n"
                           f"Aprove ou rejeite o post primeiro; depois o Reel pode ser publicado.")
        return
    if state not in ("pending", "failed"):
        print(f"[reel] Reel do post {post_id} está '{state}', nada a fazer")
        if cb_id:
            tg.answer(cb_id, f"Reel já processado ({state}).")
        _report(chat, msg, f"ℹ️ O Reel do post {post_id} está '{state or 'não criado'}'. Nada foi feito.")
        return
    if action == "rr":
        meta["reel_status"] = "rejected"
        _save_meta(meta_file, meta)
        if cb_id:
            tg.answer(cb_id, "Reel descartado.")
        _report(chat, msg, f"🗑 Reel do post {post_id} descartado. Nada foi publicado.")
        return
    motivos = _motivos_cta(post_id, meta, "reel")
    if motivos:
        meta["reel_status"], meta["reel_erro"] = "rejected", "chamada antiga: " + ", ".join(motivos)
        _save_meta(meta_file, meta)
        if cb_id:
            tg.answer(cb_id, "Chamada antiga: gere outro Reel.")
        _report(chat, msg, f"🚫 O Reel de {post_id} não foi publicado: a chamada antiga pedia comentário em troca de algo "
                           f"({', '.join(motivos)}).\nUse 🎞 Criar Reel novamente para gerar um Reel com a chamada nova.")
        return
    if cb_id:
        tg.answer(cb_id, "Publicando o Reel..." + (" e o story" if com_stories else ""))
    if not meta.get("reel_url") and not (QUEUE / post_id / "reel.mp4").exists():
        _report(chat, msg, f"⚠️ O arquivo reel.mp4 do post {post_id} não está no repositório (espere um instante e tente de novo).")
        return
    video_url = meta.get("reel_url") or raw_url(post_id, "reel.mp4")
    ok, detalhe = _url_publica(video_url)
    if not ok:
        meta["reel_status"], meta["reel_erro"] = "expired", f"vídeo indisponível: {detalhe}"
        _save_meta(meta_file, meta)
        _report(chat, msg, f"⚠️ O vídeo do Reel {post_id} não está mais disponível ({detalhe}).\n"
                           f"Use 🎞 Criar Reel novamente para gerar outro.")
        return
    # Marca antes de publicar: um job interrompido não faz o poll publicar o Reel duas vezes.
    meta["reel_status"] = "publishing"
    meta["reel_publish_started_at"] = datetime.now(TZ).isoformat(timespec="seconds")
    _save_meta(meta_file, meta)
    try:
        capa = meta.get("reel_capa_url") or (f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}/{os.getenv('REPO_BRANCH', 'main')}/queue/{post_id}/reel_capa.png" if (QUEUE / post_id / "reel_capa.png").exists() else None)
        media_id = publish_reel(video_url, reel_caption(meta), cover_url=capa)
    except Exception as e:
        meta["reel_status"] = "failed"
        _save_meta(meta_file, meta)
        print(f"[reel] FALHA ao publicar: {e}")
        _report(chat, msg, f"⚠️ Falha ao publicar o Reel de {post_id}:\n{str(e)[:700]}\n\n"
                           f"Se o Instagram não mostra o Reel, tente de novo: Actions → Aprovar post → informe {post_id} e escolha rs (Reel + story) ou re (só o Reel).")
        return
    meta["reel_status"], meta["reel_media_id"] = "published", media_id
    _save_meta(meta_file, meta)
    try:
        link = permalink(media_id)
    except Exception as e:
        print(f"[reel] Reel publicado, mas não consegui o link: {e}")
        link = ""
    report = f"✅ Reel do post {post_id} publicado!" + (f"\n{link}" if link else "")
    # O story só sai quando a pessoa escolheu "Reel + story" (rs).
    if com_stories:
        story_n = int(meta.get("stories") or 0)
        if story_n <= 0:
            report += "\n⚠️ Este Reel não tem story; publiquei só o vídeo."
        elif meta.get("stories_published"):
            report += f"\nℹ️ Story {meta['stories_published']}/{story_n} já estava publicado."
        else:
            done, notes = publish_stories(post_id, story_n)
            meta["stories_published"] = done
            _save_meta(meta_file, meta)
            report += (f"\n🎬 Stories: {done}/{story_n} publicados" if done == story_n
                       else f"\n⚠️ Story: {done}/{story_n} publicado")
            if notes:
                report += "\n" + "\n".join(notes)
    _report(chat, msg, report)


def _process_dispatch(action, post_id, chat, msg, cb_id):
    """Botões que criam trabalho: "Gerar outro" (generate.yml) e "Criar Reel" (reel.yml)."""
    meta_file = QUEUE / post_id / "post.json"
    if not meta_file.exists():
        print(f"[poll] post {post_id} NÃO existe em queue/")
        if cb_id:
            tg.answer(cb_id, "Post não encontrado.")
        _report(chat, msg, f"⚠️ Não encontrei o post {post_id} no repositório.")
        return
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    if action == "gn":
        if meta.get("gn_at"):
            if cb_id:
                tg.answer(cb_id, "Já pedi um post novo.")
            _report(chat, msg, f"ℹ️ Já pedi um post novo no lugar de {post_id}. Aguarde a prévia.")
            return
        if meta.get("status") not in ("pending", "failed", "expired"):
            if cb_id:
                tg.answer(cb_id, f"Já processado ({meta.get('status')}).")
            _report(chat, msg, f"ℹ️ O post {post_id} está '{meta.get('status')}'. Nada foi feito.")
            return
        try:
            _dispatch_workflow("generate.yml", {"outro": post_id})
        except Exception as e:
            print(f"[poll] não consegui disparar a geração: {e}")
            if cb_id:
                tg.answer(cb_id, "Não consegui gerar outro.")
            _report(chat, msg, f"⚠️ Não consegui gerar outro post no lugar de {post_id}:\n{str(e)[:400]}\n\n"
                               f"Plano B: Actions → Gerar post → informe {post_id} em 'outro'.")
            return
        meta["gn_at"] = datetime.now(TZ).isoformat(timespec="seconds")
        _save_meta(meta_file, meta)
        if cb_id:
            tg.answer(cb_id, "Gerando outro post...")
        _report(chat, msg, f"🔄 Gerando um post novo no lugar de {post_id}. A prévia chega aqui quando ficar pronta.")
        return
    state = meta.get("reel_status")
    if meta.get("gr_at"):
        if cb_id:
            tg.answer(cb_id, "O Reel já está sendo criado.")
        _report(chat, msg, f"ℹ️ O Reel do post {post_id} já está sendo criado. Aguarde a prévia.")
        return
    if meta.get("status") == "rejected":
        if cb_id:
            tg.answer(cb_id, "Post rejeitado.")
        _report(chat, msg, f"ℹ️ O post {post_id} foi rejeitado; não vou criar o Reel.")
        return
    if state in ("pending", "published", "publishing"):
        if cb_id:
            tg.answer(cb_id, f"Reel já processado ({state}).")
        _report(chat, msg, f"ℹ️ O Reel do post {post_id} está '{state}'. Nada foi feito.")
        return
    try:
        _dispatch_workflow("reel.yml", {"post_id": post_id})
    except Exception as e:
        print(f"[poll] não consegui disparar o Reel: {e}")
        if cb_id:
            tg.answer(cb_id, "Não consegui criar o Reel.")
        _report(chat, msg, f"⚠️ Não consegui criar o Reel de {post_id}:\n{str(e)[:400]}\n\n"
                           f"Plano B: Actions → Criar Reel → informe {post_id}.")
        return
    meta["gr_at"] = datetime.now(TZ).isoformat(timespec="seconds")
    _save_meta(meta_file, meta)
    if cb_id:
        tg.answer(cb_id, "Criando o Reel...")
    _report(chat, msg, f"🎞 Criando o Reel do post {post_id}. A prévia chega aqui quando ficar pronta.")


def process_action(action, post_id, chat=None, msg=None, retry=False, cb_id=None):
    """Aplica aprovar/só post/rejeitar a um post. retry=True permite reprocessar um post que falhou.
    Os botões "Gerar outro" (gn) e "Criar Reel" (gr) só disparam o workflow correspondente."""
    if not re.fullmatch(r"\d{8}-\d{4}", post_id or ""):
        print(f"[poll] post_id inválido: {post_id!r}")
        if cb_id:
            tg.answer(cb_id, "Post inválido.")
        _report(chat, msg, f"⚠️ Número de post inválido: {post_id}")
        return
    if action in ("gn", "gr"):
        return _process_dispatch(action, post_id, chat, msg, cb_id)
    if action in ("re", "rs", "rr"):
        return process_reel(action, post_id, chat, msg, cb_id)
    from .instagram import permalink, publish_carousel
    meta_file = QUEUE / post_id / "post.json"
    if not meta_file.exists():
        existing = sorted(d.name for d in QUEUE.iterdir() if d.is_dir() and not d.name.startswith("_")) if QUEUE.exists() else []
        print(f"[poll] post {post_id} NÃO existe em queue/. Existentes: {existing}")
        if cb_id:
            tg.answer(cb_id, "Post não encontrado.")
        _report(chat, msg, f"⚠️ Não encontrei o post {post_id} no repositório (pode ter sido removido ou não foi salvo).")
        return
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    ok_states = ("pending", "failed") if retry else ("pending",)
    if meta["status"] not in ok_states:
        print(f"[poll] post {post_id} está '{meta['status']}', nada a fazer")
        if cb_id:
            tg.answer(cb_id, f"Já processado ({meta['status']}).")
        if meta["status"] == "publishing":
            _report(chat, msg, f"⏳ O post {post_id} começou a ser publicado, mas o job terminou antes de confirmar.\n"
                               f"Confira o Instagram. Se não saiu, edite queue/{post_id}/post.json e troque "
                               f"\"status\" para \"pending\" (ou use 🔄 Gerar outro).")
        else:
            _report(chat, msg, f"ℹ️ O post {post_id} já está '{meta['status']}'. Nada foi feito.")
        return
    if action == "rj":
        meta["status"] = "rejected"
        _save_meta(meta_file, meta)
        print(f"[poll] post {post_id} rejeitado")
        if cb_id:
            tg.answer(cb_id, "Rejeitado.")
        _report(chat, msg, f"❌ Post {post_id} rejeitado. Nada foi publicado.")
        return
    if action not in ("ap", "po"):
        print(f"[poll] ação desconhecida para post: {action!r}")
        if cb_id:
            tg.answer(cb_id, "Ação desconhecida.")
        return
    motivos = _motivos_cta(post_id, meta, "post")
    if motivos:
        meta["status"], meta["erro"] = "rejected", "chamada antiga: " + ", ".join(motivos)
        _save_meta(meta_file, meta)
        if cb_id:
            tg.answer(cb_id, "Chamada antiga: gere outro post.")
        _report(chat, msg, f"🚫 O post {post_id} não foi publicado: a chamada antiga pedia comentário em troca de algo "
                           f"({', '.join(motivos)}).\nUse 🔄 Gerar outro para criar um post com a chamada nova.")
        return
    if cb_id:
        tg.answer(cb_id, "Aprovado! Publicando...")
    urls = [raw_url(post_id, f"slide{i}.png") for i in range(1, meta["slides"] + 1)]
    ok, detalhe = _url_publica(urls[0])
    if not ok:
        meta["status"], meta["erro"] = "expired", f"mídia indisponível: {detalhe}"
        _save_meta(meta_file, meta)
        print(f"[poll] mídia do post {post_id} indisponível: {detalhe}")
        _report(chat, msg, f"⚠️ A mídia do post {post_id} não está mais disponível ({detalhe}).\n\n"
                           f"Use 🔄 Gerar outro para criar um post novo com essa mesma ideia.")
        return
    # "publishing" fica gravado ANTES da chamada que publica: se o job morrer no meio,
    # nenhum poll seguinte publica o mesmo post de novo.
    meta["status"] = "publishing"
    meta["publish_started_at"] = datetime.now(TZ).isoformat(timespec="seconds")
    _save_meta(meta_file, meta)
    try:
        print(f"[poll] publicando {len(urls)} imagens, primeira: {urls[0]}")
        media_id = publish_carousel(urls, meta["caption"])
    except Exception as e:
        meta["status"] = "failed"
        _save_meta(meta_file, meta)
        print(f"[poll] FALHA ao publicar: {e}")
        _report(chat, msg, f"⚠️ Falha ao publicar {post_id}:\n{str(e)[:700]}\n\n"
                           f"Se o Instagram não mostra o post, tente de novo: Actions → Aprovar post → informe {post_id}.")
        return
    # Salva o resultado da publicação antes de qualquer coisa que possa falhar (permalink, stories, Telegram).
    meta["status"], meta["media_id"] = "published", media_id
    _save_meta(meta_file, meta)
    try:
        link = permalink(media_id)
    except Exception as e:
        print(f"[poll] post publicado, mas não consegui o link: {e}")
        link = ""
    report = f"✅ Post {post_id} publicado!" + (f"\n{link}" if link else "")
    if action == "ap" and meta.get("stories"):
        done, notes = publish_stories(post_id, meta["stories"])
        meta["stories_published"] = done
        _save_meta(meta_file, meta)
        report += f"\n🎬 Stories: {done}/{meta['stories']} publicados"
        if notes:
            report += "\n" + "\n".join(notes)
    _report(chat, msg, report)


def cmd_poll(_args):
    me = tg.get_me()
    print(f"[poll] bot: @{me.get('username')}")
    posts = {}
    for p in sorted(QUEUE.glob("*/post.json")):
        try:
            posts[p.parent.name] = json.loads(p.read_text(encoding="utf-8")).get("status")
        except Exception:
            posts[p.parent.name] = "ilegível"
    print(f"[poll] posts no repositório: {posts or 'nenhum'}")
    state = _load_state()
    bot_id = me.get("id")
    offset = int(state.get("offset") or 0)
    if state.get("bot_id") not in (None, bot_id):
        # Outro bot (por exemplo, um bot novo no BotFather): os update_id recomeçam do zero.
        print("[poll] o bot mudou; recomeçando o offset do zero")
        offset = 0
        state.pop("last_command_msg", None)
        _save_state(bot_id=bot_id, offset=offset, last_command_msg=0)
    else:
        _save_state(bot_id=bot_id, offset=offset)
    print(f"[poll] offset salvo: {offset}")

    # O próprio Telegram diz se o bot está em modo webhook. Com webhook, a fonte é a fila do KV
    # (gravada pelo Worker); sem webhook, é o getUpdates a cada 5 minutos.
    info = tg.webhook_info()
    webhook = (info or {}).get("url") or ""
    if webhook:
        print(f"[poll] webhook ativo: {webhook}")
        if info.get("last_error_message"):
            print(f"[poll] último erro do webhook: {info['last_error_message']}")

    fila = None
    if webhook and storage.queue_enabled():
        try:
            fila = storage.list_updates()
            print(f"[poll] fila do webhook: {len(fila)} atualização(ões) "
                  f"(ids: {[u['update_id'] for _, u in fila]})")
        except Exception as e:
            print(f"[poll] não consegui ler a fila do KV: {e}")
    if fila is None:
        if webhook:
            print("[poll] o bot está com webhook ativo e a fila do KV não está disponível. "
                  "Nada a fazer (configure o Worker do Telegram ou desative o webhook).")
            return
        try:
            updates = tg.get_updates(offset)
        except RuntimeError as e:
            if "HTTP 409" in str(e):  # webhook ativo, mas a fila do KV não está disponível
                print("[poll] o bot está com webhook ativo e a fila do KV não está disponível. "
                      "Nada a fazer (configure o Worker do Telegram ou desative o webhook).")
                return
            raise
        fila = [(None, u) for u in updates]
        print(f"[poll] atualizações recebidas do Telegram: {len(fila)} "
              f"(ids: {[u['update_id'] for u in updates]})")

    last_cmd = int(state.get("last_command_msg") or 0)
    for chave, u in fila:
        uid = u["update_id"]
        cb = u.get("callback_query") or {}
        msg = u.get("message") or cb.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        data = cb.get("data") or ""
        try:
            if str(chat) != str(tg.chat_id()):
                print(f"[poll] update {uid} ignorado: chat {chat} não é o seu")
            elif cb:
                action, _, post_id = data.partition(":")
                print(f"[poll] toque encontrado: ação={action} post={post_id}")
                try:
                    tg.dismiss(chat, msg.get("message_id"), cb_id=cb.get("id"))
                except Exception as e:
                    print(f"[poll] falha ao remover os botoes na hora do toque {uid}: {e}")
                if action not in ("ap", "po", "rj", "rs", "re", "rr", "gn", "gr"):
                    print(f"[poll] ação desconhecida: {action!r}")
                else:
                    process_action(action, post_id, chat, msg.get("message_id"), cb_id=cb.get("id"))
            else:
                texto = (msg.get("text") or "").strip()
                mid = msg.get("message_id")
                if not texto.startswith("/"):
                    print(f"[poll] mensagem {mid} ignorada (não é comando)")
                elif mid and mid <= last_cmd:
                    print(f"[poll] comando {mid} repetido; ignorando")
                else:
                    print(f"[poll] comando: {texto[:80]}")
                    from . import commands
                    commands.handle(texto, mid, _dispatch_workflow)
                    if mid:
                        last_cmd = mid
                        _save_state(last_command_msg=mid)
        except Exception as e:
            print(f"[poll] update {uid} falhou: {e}")
            _report(chat, msg.get("message_id"), f"⚠️ Não consegui concluir este comando ({str(e)[:300]}).\n"
                                                 f"Tente de novo ou use o Plano B no GitHub.")
        finally:
            # Fila do KV: apaga só depois de tratar. Se o job morrer antes, o próximo poll reprocessa
            # (e os estados "publishing"/"published" + last_command_msg evitam repetição).
            # getUpdates: avança o offset, que é o "já tratei" do próprio Telegram.
            if chave:
                try:
                    storage.delete_update(chave)
                except Exception as e:
                    print(f"[poll] não consegui apagar o update {uid} da fila: {e}")
            else:
                _save_state(offset=uid + 1)
    print("[poll] fim")


def cmd_approve(args):
    """Aprovação manual pelo GitHub (Actions → Aprovar post). Também reprocessa posts que falharam."""
    print(f"[approve] post={args.post_id} ação={args.action}")
    process_action(args.action, args.post_id.strip(), retry=True)
    print("[approve] fim")


def cmd_preview(args):
    post = dict(MOCK if args.mock else generate_post(args.funnel or "topo"))
    if args.story:
        post["stories"] = list(STORY_SAMPLES.values()) if args.story == "all" else [STORY_SAMPLES[args.story]]
    funnel = args.funnel or "topo"
    theme = args.theme or pick_theme(funnel)
    variant = args.variant if args.variant is not None else pick_variant(funnel)
    out = QUEUE / "_preview"
    paths, clips = render_all(post["slides"], post["stories"], out, theme, variant, brand_logo=funnel != "leve")
    vids = [make_story_video(c, out / f"story{i}.mp4", f"prev-{i}") for i, c in enumerate(clips, 1)]
    shutil.rmtree(out / "_frames", ignore_errors=True)
    print("\n".join(map(str, paths + [c["png"] for c in clips] + vids)))
    print(f"\nEstilo: {theme}/v{variant}\n\n" + full_caption(post))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate"); g.add_argument("--funnel", choices=["topo", "meio", "fundo", "leve"]); g.add_argument("--saida", choices=["post", "reel"]); g.add_argument("--tema"); g.add_argument("--outro")
    sub.add_parser("poll")
    sub.add_parser("storage-test")
    rd_ = sub.add_parser("reel-direto"); rd_.add_argument("--etapa", choices=["topo", "meio", "fundo"], default="topo"); rd_.add_argument("--tema"); rd_.add_argument("--modelo")
    ap_ = sub.add_parser("approve"); ap_.add_argument("--post-id", required=True); ap_.add_argument("--action", choices=["ap", "po", "rj", "rs", "re", "rr"], default="ap")
    r_ = sub.add_parser("reel"); r_.add_argument("--post-id", required=True); r_.add_argument("--enviar", action="store_true"); r_.add_argument("--modo", choices=["texto", "slides"], default="texto")
    p = sub.add_parser("preview"); p.add_argument("--mock", action="store_true"); p.add_argument("--funnel", choices=["topo", "meio", "fundo", "leve"]); p.add_argument("--theme", choices=THEMES); p.add_argument("--variant", type=int, choices=[0, 1, 2]); p.add_argument("--story", choices=list(STORY_FORMATS) + ["all"])
    args = ap.parse_args()
    {"generate": cmd_generate, "poll": cmd_poll, "approve": cmd_approve, "preview": cmd_preview, "reel": cmd_reel,
     "reel-direto": cmd_reel_direto, "storage-test": cmd_storage_test}[args.cmd](args)


if __name__ == "__main__":
    # Encerra o processo assim que o trabalho termina. Evita que o job do GitHub fique pendurado
    # (processo filho ou conexão aberta) até estourar o limite de tempo, como aconteceu no generate.
    code = 0
    try:
        main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(code)
