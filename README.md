# Agente de Instagram — AN Impulso de Carreira

Todo dia útil às 08:00 (Brasília) o agente:
1. escolhe a etapa do funil (topo / meio / fundo) pela agenda da semana (`agent/config.py`);
2. pede ao **Gemini** o carrossel e a legenda (sem repetir temas já usados);
3. gera as imagens 1080x1350 com a sua marca (sem IA de imagem);
4. envia tudo para o seu **Telegram** com os botões **✅ Aprovar** e **❌ Rejeitar**;
5. ao aprovar, publica o carrossel no Instagram (verificação a cada ~10 min).

Tudo roda grátis no GitHub Actions. Nada fica ligado no seu computador.

---

## Configuração (uma vez só, ~40 min)

### 1) Repositório no GitHub (precisa ser PÚBLICO)
O Instagram só publica a partir de links públicos das imagens. Crie um repositório **público**,
suba esta pasta e ative **Settings → Actions → General → Workflow permissions → Read and write**.
> Atenção: as artes dos posts ficam visíveis no repositório. Não coloque nada confidencial aqui.

### 2) Chave do Gemini (grátis)
Entre em https://aistudio.google.com → **Get API key**. Guarde a chave.
Os nomes de modelos do Gemini mudam rápido; por isso o agente usa os aliases
`gemini-flash-latest` e `gemini-flash-lite-latest`. Se der erro de modelo, troque pelos nomes
atuais da sua conta na variável `GEMINI_MODELS`.
No plano gratuito o Google pode usar o que você envia para melhorar os produtos dele.
Como só enviamos instruções de marca e temas públicos, isso não é problema; **nunca coloque dados de clientes**.

### 3) Bot do Telegram (grátis)
1. No Telegram, fale com **@BotFather** → `/newbot` → guarde o **token**.
2. Abra uma conversa com o seu bot e mande qualquer mensagem (ex.: "oi").
3. Descubra o seu **chat id** abrindo `https://api.telegram.org/bot<TOKEN>/getUpdates`
   e copiando o número em `"chat":{"id": ...}`.

### 4) Instagram (a parte mais chata, mas é só uma vez)
- A conta precisa ser **Profissional** (Comercial ou Criador) e **ligada a uma Página do Facebook**.
- Crie um app em https://developers.facebook.com (tipo Business) e adicione **Instagram Graph API**.
- Gere um token com as permissões `instagram_basic`, `instagram_content_publish`,
  `pages_show_list` e `pages_read_engagement`.
- Troque por um token de longa duração e use o **token da Página** (esse não expira).
  O token de usuário comum dura ~60 dias; se usar esse, lembre de renovar.
- Pegue o **IG User ID** (id da conta do Instagram) pela Graph API Explorer.
- Enquanto o app estiver em modo de desenvolvimento, funciona para contas que você administra.

### 5) Segredos no GitHub
**Settings → Secrets and variables → Actions → New repository secret**:

Para manter imagens e vídeos fora do repositório público, configure primeiro o Cloudflare Workers KV:

1. Crie um namespace KV chamado `MIDIA` e um Worker usando [`cloudflare/worker.js`](cloudflare/worker.js).
2. No Worker, vincule o namespace ao binding `MIDIA` e publique-o em `workers.dev`.
3. Crie um token da API com permissão **Workers KV Storage: Edit**.
4. Cadastre os quatro secrets abaixo. `MIDIA_PUBLIC_URL` é o endereço do Worker seguido de `/m`, por exemplo
   `https://meu-worker.minha-conta.workers.dev/m`.

| Nome | Valor |
|---|---|
| `CF_ACCOUNT_ID` | ID da conta Cloudflare |
| `CF_KV_NAMESPACE_ID` | ID do namespace KV `MIDIA` |
| `CF_API_TOKEN` | token com permissão de edição do Workers KV |
| `MIDIA_PUBLIC_URL` | URL pública do Worker terminada em `/m` |

O fluxo de geração exige esses secrets e para se o upload ou a validação pública falhar. Assim, uma falha não grava a mídia no repositório como alternativa.

Para geração de texto, cadastre também `GEMINI_API_KEY`. Telegram e Instagram podem ser configurados depois.

| Nome | Valor |
|---|---|
| `GEMINI_API_KEY` | chave do passo 2 (geração de texto e narração) |
| `TELEGRAM_BOT_TOKEN` | token do passo 3 |
| `TELEGRAM_CHAT_ID` | seu chat id |
| `IG_ACCESS_TOKEN` | token do passo 4 |
| `IG_USER_ID` | id da conta do Instagram |

`TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` são necessários para a revisão pelo Telegram. `IG_ACCESS_TOKEN` e `IG_USER_ID` só são necessários para publicar no Instagram.

> **Use um bot só deste projeto.** O Telegram aceita um único webhook por bot: se o mesmo bot já for usado por outro agente, os botões de um projeto caem no fluxo do outro. Esta cópia recebe os toques de dois jeitos:
>
> - **Com o Worker do webhook (recomendado):** o Worker recebe o update, grava na fila `tg/updates/*` do KV e dispara o workflow **Verificar aprovações**; a resposta chega em segundos.
> - **Sem Worker (reserva):** o mesmo workflow lê os toques pelo `getUpdates` a cada 5 minutos.
>
> Em ambos os casos a lógica é a mesma: `ap`/`po` publicam, `rj` rejeitam, `re` publicam o Reel, `rr` descartam o Reel, e os botões "Gerar outro" e "Criar Reel" disparam os workflows correspondentes.

### Aprovação instantânea com o Worker do Telegram (opcional)
1. No Cloudflare, crie um Worker (ex.: `agente-copy-telegram`) e cole [`cloudflare/telegram-worker.js`](cloudflare/telegram-worker.js).
2. Em **Settings → Bindings**, adicione um **KV Namespace** com o nome `MIDIA` apontando para o mesmo namespace das mídias.
3. Em **Settings → Variables and Secrets**, cadastre:

   | Nome | Valor |
   |---|---|
   | `GITHUB_REPO` | `animpulsodecarreira-boop/Agente-instagram-evolucao-copy` |
   | `GITHUB_TOKEN` | PAT fine-grained com **Actions: Read and write** neste repositório (secret) |
   | `WEBHOOK_SECRET` | o mesmo valor do secret `WEBHOOK_SECRET` no GitHub (secret) |
   | `WEBHOOK_PATH` | opcional, padrão `/tg` |

4. Crie o secret `WEBHOOK_SECRET` no GitHub (**Settings → Secrets and variables → Actions**) com um valor aleatório.
5. Rode **Actions → Telegram webhook → Run workflow** com `acao = ativar` e `url = https://SEU-WORKER.workers.dev/tg`.
6. Teste: mande `/status` no bot. Em segundos deve aparecer uma execução de **Verificar aprovações** e a resposta no chat.

Se o Worker falhar, o cron de 5 minutos continua pegando o que ficou na fila. Para voltar ao modo simples, rode **Telegram webhook → desativar**.

### Comandos no Telegram
Além dos botões, o bot atende comandos de texto (o `Verificar aprovações` também lê mensagens). Envie **/ajuda** para ver a lista atualizada:

| Comando | O que faz |
|---|---|
| `/post [topo\|meio\|fundo\|leve] [tema]` | gera um carrossel |
| `/reel [topo\|meio\|fundo] [tema]` | gera um Reel direto |
| `/reelpost <número> [texto\|slides]` | cria o Reel de um post existente |
| `/roteiros [1\|2\|3]` | gera roteiros para gravar |
| `/status` | mostra posts pendentes e se o Instagram está configurado |
| `/teste` | testa o armazenamento no Cloudflare KV |
| `/verificar` | confere a instalação do agente |
| `/renovar` | renova o token do Instagram (exige `GH_PAT_SECRETS`) |
| `/monitor` | monta o resumo do dia |
| `/insights [tudo\|coletar\|relatorio]` | coleta/mostra métricas |
| `/limpar` | simula a limpeza de mídias antigas (não apaga) |

Os comandos só são aceitos no seu `TELEGRAM_CHAT_ID` e disparam os mesmos workflows do GitHub. Com o Worker do webhook, a resposta é quase imediata; sem ele, o poll roda a cada 5 minutos e a resposta pode levar até 5 minutos.

> **Lembrete antes de produção:** substitua e revogue todas as credenciais provisórias usadas no MVP, incluindo `GEMINI_API_KEY` e `CF_API_TOKEN`.

### 6) Teste
Antes do Telegram, rode **Actions → Testar armazenamento → Run workflow**. O teste envia uma imagem de 1 pixel ao KV, confere a URL pública e apaga o arquivo.

Com o armazenamento funcionando e `GEMINI_API_KEY` cadastrado, rode **Actions → Gerar post → Run workflow**. Marque a opção de teste operacional para gerar sem Telegram; os metadados ficam em `queue/<id>` e a mídia no Cloudflare KV.

---

## Personalizar
Tudo em `agent/config.py`: agenda da semana (`WEEK_PLAN`), oferta do post de fundo (`OFFER`),
texto do botão (`LINK_LABEL`), cores e modelos. O tom de voz e as regras ficam em `agent/generate.py` (`SYSTEM`).

## Testar o visual no seu computador
```bash
pip install -r requirements.txt && playwright install chromium
python -m agent.main preview --mock      # gera imagens de exemplo em queue/_preview
```

## Limites e cuidados
- O GitHub pode atrasar execuções agendadas em alguns minutos.
- Repositórios públicos sem atividade por 60 dias têm os agendamentos pausados (os próprios posts contam como atividade).
- Revise sempre antes de aprovar: o agente é um rascunhador, a decisão final é sua.
- Se o plano gratuito do Gemini estourar a cota, o agente tenta o modelo seguinte e avisa no Telegram se falhar.
- No nível gratuito, a Google informa que pode usar o conteúdo enviado para melhorar seus produtos; não envie dados de clientes ou informações confidenciais.
