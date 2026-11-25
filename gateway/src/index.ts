import cors from "@fastify/cors";
import httpProxy from "@fastify/http-proxy";
import websocket from "@fastify/websocket";
import Fastify from "fastify";
import { createClient } from "redis";
import WebSocket, { type WebSocket as WsClient } from "ws";

const port = Number(process.env.PORT ?? 3000);
const redisUrl = process.env.REDIS_URL ?? "redis://127.0.0.1:6379";
const progressChannel = "download:progress:all";
const allowedOrigins = (
  process.env.CORS_ORIGINS ??
  "http://localhost:5173,http://127.0.0.1:5173"
)
  .split(",")
  .map((origin) => origin.trim())
  .filter(Boolean);

const app = Fastify({ logger: true });
const redisSubscriber = createClient({
  url: redisUrl,
  socket: {
    reconnectStrategy: (retries: number) => (retries > 2 ? false : 1000),
  },
});
const websocketClients = new Set<WsClient>();

redisSubscriber.on("error", (error: Error) => {
  app.log.warn({ err: error.message }, "Redis indisponível (modo local sem Pub/Sub)");
});

function broadcastProgress(message: string): void {
  for (const client of websocketClients) {
    if (client.readyState !== WebSocket.OPEN) {
      continue;
    }

    try {
      client.send(message);
    } catch (error) {
      app.log.warn({ err: error }, "Could not send progress to WebSocket client");
      websocketClients.delete(client);
      client.terminate();
    }
  }
}

const serviceProxies = [
  {
    upstream: process.env.MS_SEARCH_URL ?? "http://127.0.0.1:8001",
    prefix: "/api/search",
    rewritePrefix: "/search",
  },
  {
    // Porta padrão do ms-downloader: 8012 (sobrescreva com MS_DOWNLOADER_URL se necessário)
    upstream: process.env.MS_DOWNLOADER_URL ?? "http://127.0.0.1:8012",
    prefix: "/api/download",
    rewritePrefix: "/download",
  },
  {
    upstream: process.env.MS_STORAGE_URL ?? "http://127.0.0.1:8003",
    prefix: "/api/library",
    rewritePrefix: "/library",
  },
  {
    upstream: process.env.MS_DJ_BRIDGE_URL ?? "http://127.0.0.1:8004",
    prefix: "/api/dj",
    rewritePrefix: "/",
  },
];

app.addHook("onClose", async () => {
  if (redisSubscriber.isOpen) {
    await redisSubscriber.quit();
  }
});

// Evita que "/api/download/" vire "/download/" e cause 404/307 no FastAPI
app.addHook("onRequest", async (request) => {
  if (request.url.length > 1 && request.url.endsWith("/")) {
    request.raw.url = request.url.slice(0, -1);
  }
});

async function start(): Promise<void> {
  await app.register(cors, { origin: allowedOrigins });
  await app.register(websocket);

  app.get("/health", async () => ({
    status: "ok",
    service: "gateway",
    redisConnected: redisSubscriber.isOpen,
    websocketClients: websocketClients.size,
  }));

  app.get("/ws", { websocket: true }, (socket: WsClient) => {
    websocketClients.add(socket);
    app.log.info({ clients: websocketClients.size }, "WebSocket client connected");

    socket.on("close", () => {
      websocketClients.delete(socket);
      app.log.info({ clients: websocketClients.size }, "WebSocket client disconnected");
    });
    socket.on("error", (error: Error) => {
      app.log.warn({ err: error }, "WebSocket client error");
      websocketClients.delete(socket);
    });
  });

  app.post("/internal/progress", async (request, reply) => {
    broadcastProgress(JSON.stringify(request.body));
    return reply.code(200).send({ ok: true });
  });

  for (const serviceProxy of serviceProxies) {
    await app.register(httpProxy, {
      ...serviceProxy,
      replyOptions: {
        onError: (reply, { error }) => {
          app.log.error({ err: error, upstream: serviceProxy.upstream }, "Erro no proxy do microserviço");
          reply.code(502).send({
            detail: `Microserviço indisponível em ${serviceProxy.upstream}`,
          });
        },
      },
    });
  }

  try {
    await redisSubscriber.connect();
    await redisSubscriber.subscribe(progressChannel, (message: string) => {
      broadcastProgress(message);
    });
    app.log.info("Conectado ao Redis Pub/Sub com sucesso.");
  } catch {
    app.log.warn("Iniciando Gateway sem Redis (usando fallback HTTP para progresso).");
  }

  await app.listen({ host: "0.0.0.0", port });
}

start().catch(async (error: unknown) => {
  app.log.error({ err: error }, "Gateway startup failed");
  await app.close();
  process.exitCode = 1;
});