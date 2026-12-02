# Lembretes do MVP

- Antes de concluir o projeto para produção, trocar e revogar todas as credenciais usadas no MVP (Gemini, Telegram, Instagram, Cloudflare, GitHub e webhook) e atualizar os Secrets da cópia.
- A chave Gemini enviada para configurar o MVP ficou registrada nesta conversa; substituí-la e revogá-la antes de continuar usando em produção.
- O token do Telegram usado no MVP é do bot do projeto original (@an_impulso_agente_bot), que já tem um webhook apontando para o Worker `agente-instagram-aprovacao`. Enquanto os dois projetos compartilharem esse bot, os botões de um projeto não podem ser atendidos pelo outro. Criar um bot dedicado no BotFather e trocar `TELEGRAM_BOT_TOKEN`.
- A camada gratuita da Gemini tem cotas limitadas e pode usar o conteúdo enviado para melhorar produtos; não enviar dados de clientes ou informações confidenciais.
