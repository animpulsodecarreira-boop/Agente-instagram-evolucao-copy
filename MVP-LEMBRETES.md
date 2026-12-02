# Lembretes do MVP

- Antes de concluir o projeto para produção, trocar e revogar todas as credenciais usadas no MVP (Gemini, Telegram, Instagram, Cloudflare, GitHub e webhook) e atualizar os Secrets da cópia.
- A chave Gemini enviada para configurar o MVP ficou registrada nesta conversa; substituí-la e revogá-la antes de continuar usando em produção.
- Esta cópia já usa um bot dedicado (@AgenteEvoBot) em `TELEGRAM_BOT_TOKEN`; o bot antigo (@an_impulso_agente_bot) segue no projeto original. O token do bot novo foi enviado pelo chat e deve ser trocado com `/revoke` no BotFather antes de produção.
- A aprovação pode ser instantânea com o Worker `cloudflare/telegram-worker.js` (fila `tg/updates/*` no KV + disparo do workflow `poll.yml`). Sem o Worker, o poll de 5 em 5 minutos continua funcionando como reserva.
- A camada gratuita da Gemini tem cotas limitadas e pode usar o conteúdo enviado para melhorar produtos; não enviar dados de clientes ou informações confidenciais.
