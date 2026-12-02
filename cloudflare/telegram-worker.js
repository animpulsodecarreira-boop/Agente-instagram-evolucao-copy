// Webhook do Telegram para esta cópia do agente.
//
// Recebe o update, guarda em tg/updates/<update_id> no KV e dispara o workflow
// "Verificar aprovações" (poll.yml) na hora. O workflow lê a fila, trata no Python
// (mesmos botões e comandos do polling) e apaga cada item. O cron de 5 minutos
// continua como reserva: se o disparo ao GitHub falhar, o próximo poll pega a fila.
//
// Variáveis de ambiente do Worker:
//   MIDIA            binding do KV (o mesmo namespace das mídias)
//   GITHUB_REPO      animpulsodecarreira-boop/Agente-instagram-evolucao-copy
//   GITHUB_TOKEN     PAT com permissão Actions: Read and write neste repositório
//   WEBHOOK_SECRET   o mesmo valor do secret WEBHOOK_SECRET no GitHub
//   WEBHOOK_PATH     opcional, padrão /tg (é o caminho da URL do webhook)
//   GITHUB_REF       opcional, padrão main

const QUEUE_PREFIX = "tg/updates/";

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("ok", { status: 200 });
    }

    const url = new URL(request.url);
    const path = env.WEBHOOK_PATH || "/tg";
    if (url.pathname !== path) {
      return new Response("not found", { status: 404 });
    }

    const secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
    if (!env.WEBHOOK_SECRET || secret !== env.WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("bad request", { status: 400 });
    }
    if (!update || typeof update.update_id !== "number") {
      return new Response("bad request", { status: 400 });
    }

    const key = `${QUEUE_PREFIX}${String(update.update_id).padStart(16, "0")}`;
    try {
      await env.MIDIA.put(key, JSON.stringify(update), { expirationTtl: 86400 });
    } catch (e) {
      console.log("KV put falhou:", e);
      return new Response("storage error", { status: 500 }); // o Telegram tenta de novo
    }

    // Dispara o poll na hora. Se falhar, o cron de 5 min encontra a fila.
    try {
      const repo = env.GITHUB_REPO;
      const token = env.GITHUB_TOKEN;
      if (repo && token) {
        const r = await fetch(
          `https://api.github.com/repos/${repo}/actions/workflows/poll.yml/dispatches`,
          {
            method: "POST",
            headers: {
              "Accept": "application/vnd.github+json",
              "Authorization": `Bearer ${token}`,
              "User-Agent": "agente-instagram-webhook",
            },
            body: JSON.stringify({ ref: env.GITHUB_REF || "main" }),
          },
        );
        if (r.status !== 204 && r.status !== 201) {
          console.log("disparo do poll falhou:", r.status, (await r.text()).slice(0, 200));
        }
      } else {
        console.log("sem GITHUB_REPO/GITHUB_TOKEN; o cron de 5 min vai pegar a fila");
      }
    } catch (e) {
      console.log("disparo do poll falhou:", e);
    }

    return new Response("ok", { status: 200 });
  },
};
