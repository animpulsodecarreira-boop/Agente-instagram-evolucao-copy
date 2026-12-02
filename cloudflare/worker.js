const TYPES = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  mp4: "video/mp4",
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method not allowed", { status: 405, headers: { Allow: "GET, HEAD" } });
    }

    const match = url.pathname.match(/^\/m\/posts\/([A-Za-z0-9_-]+)\/([A-Za-z0-9._-]+)$/);
    if (!match || match[2] === "." || match[2] === "..") {
      return new Response("Not found", { status: 404 });
    }

    const [, postId, filename] = match;
    const ext = filename.split(".").pop().toLowerCase();
    const contentType = TYPES[ext];
    if (!contentType) return new Response("Not found", { status: 404 });

    const object = await env.MIDIA.get(`posts/${postId}/${filename}`, {
      type: request.method === "HEAD" ? "stream" : "arrayBuffer",
    });
    if (object === null) return new Response("Not found", { status: 404 });

    return new Response(request.method === "HEAD" ? null : object, {
      headers: {
        "Content-Type": contentType,
        "Cache-Control": "public, max-age=3600",
        "X-Content-Type-Options": "nosniff",
        "Access-Control-Allow-Origin": "*",
      },
    });
  },
};
