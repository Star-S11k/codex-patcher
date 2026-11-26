// cloudflare/worker.js
// codex-ru: TCP-туннель через WebSocket для Cloudflare Workers.
// deploy: wrangler deploy  (нужен custom domain или workers.dev)
// секрет: wrangler secret put TOKEN

import { connect } from "cloudflare:sockets";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/tunnel") {
      return new Response("codex-ru tunnel\n", { status: 200 });
    }
    if ((request.headers.get("Upgrade") || "").toLowerCase() !== "websocket") {
      return new Response("expected websocket", { status: 426 });
    }
    if (env.TOKEN) {
      const got = url.searchParams.get("token") || request.headers.get("x-token");
      if (got !== env.TOKEN) return new Response("forbidden", { status: 403 });
    }

    const pair = new WebSocketPair();
    const client = pair[0];
    const server = pair[1];
    server.accept();

    let socket = null;
    let writer = null;
    let closed = false;

    const shutdown = () => {
      if (closed) return;
      closed = true;
      try { writer && writer.close(); } catch (_) {}
      try { server.close(1000, "closing"); } catch (_) {}
    };

    server.addEventListener("message", async (event) => {
      try {
        if (!socket) {
          const buf =
            event.data instanceof ArrayBuffer
              ? new Uint8Array(event.data)
              : new Uint8Array(await new Response(event.data).arrayBuffer());
          if (buf.length < 4 || buf[0] !== 1) throw new Error("bad handshake");
          const port = (buf[1] << 8) | buf[2];
          const host = new TextDecoder().decode(buf.slice(3));
          if (!/^[a-z0-9.\-]+$/i.test(host)) throw new Error("bad host");

          socket = connect({ hostname: host, port });
          writer = socket.writable.getWriter();
          socket.readable
            .pipeTo(
              new WritableStream({
                write(chunk) {
                  if (!closed) server.send(chunk);
                },
                close() {
                  if (!closed) server.close(1000, "upstream closed");
                },
                abort() {
                  shutdown();
                },
              })
            )
            .catch(() => shutdown());
          return;
        }
        const data =
          event.data instanceof ArrayBuffer
            ? new Uint8Array(event.data)
            : new Uint8Array(await new Response(event.data).arrayBuffer());
        await writer.write(data);
      } catch (err) {
        try { server.close(1011, String(err)); } catch (_) {}
        shutdown();
      }
    });

    server.addEventListener("close", shutdown);
    server.addEventListener("error", shutdown);

    return new Response(null, { status: 101, webSocket: client });
  },
};
