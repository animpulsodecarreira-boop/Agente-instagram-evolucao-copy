# Lembretes do MVP

- Antes de concluir o projeto para produção, trocar e revogar todas as credenciais usadas no MVP (Gemini, Telegram, Instagram, Cloudflare, GitHub e webhook) e atualizar os Secrets da cópia.
- A chave Gemini enviada para configurar o MVP ficou registrada nesta conversa; substituí-la e revogá-la antes de continuar usando em produção.
- Esta cópia já usa um bot dedicado (@AgenteEvoBot) em `TELEGRAM_BOT_TOKEN`; o bot antigo (@an_impulso_agente_bot) segue no projeto original. O token do bot novo foi enviado pelo chat e deve ser trocado com `/revoke` no BotFather antes de produção.
- A aprovação é instantânea com o Worker `agente-copy-telegram` (`cloudflare/telegram-worker.js`): ele grava o update em `tg/updates/*` no KV e dispara o workflow `poll.yml`. Sem o Worker, o poll de 5 em 5 minutos continua funcionando como reserva.
- `TELEGRAM_DISPATCH_TOKEN` (secret do GitHub) guarda temporariamente o token OAuth do `gh`, que tem escopos `repo` e `workflow` e acesso a **todos** os repositórios. Ele está dentro do Worker. Trocar por um PAT fine-grained só deste repositório (Actions: Read and write) e revogar o token OAuth antigo.
- `WEBHOOK_SECRET` foi gerado automaticamente no MVP. Trocar junto com o bot novo e reativar o webhook (**Telegram webhook → ativar**).
- O `CF_API_TOKEN` usado no MVP precisa da permissão **Workers Scripts: Edit** além de **Workers KV Storage: Edit** para publicar o Worker. Conferir/rotacionar esse token antes de produção.
- A camada gratuita da Gemini tem cotas limitadas e pode usar o conteúdo enviado para melhorar produtos; não enviar dados de clientes ou informações confidenciais.
