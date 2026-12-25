// Serves the finished site on this computer, with the same headers as on Vercel: they are read
// from vercel.json. `npm start`, then open http://127.0.0.1:3000.
//
// Like Vercel later, it also passes /api/admin on to the gateway, so that the browser only ever talks
// to one address. Only the live pages need that. API_URL says where the gateway is.
import { createReadStream } from "node:fs";
import { readFile, stat } from "node:fs/promises";
import { createServer, request as ask } from "node:http";
import { extname, join, normalize, sep } from "node:path";
import { fileURLToPath } from "node:url";

const OUT = fileURLToPath(new URL("../out", import.meta.url));
const PORT = Number(process.env.PORT ?? 3000);
const API = new URL(process.env.API_URL ?? "http://127.0.0.1:8000");
const TYPES = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".woff2": "font/woff2",
};

const { headers } = JSON.parse(await readFile(new URL("../vercel.json", import.meta.url), "utf8"));
const everywhere = headers.find((rule) => rule.source === "/(.*)").headers;

async function find(url) {
  const path = normalize(join(OUT, decodeURIComponent(new URL(url, "http://x").pathname)));
  if (path !== OUT && !path.startsWith(OUT + sep)) return null;
  for (const option of [path, `${path}.html`, join(path, "index.html")]) {
    if (await stat(option).then((found) => found.isFile(), () => false)) return option;
  }
  return null;
}

function passOn(request, response) {
  const refuse = () => {
    if (response.headersSent) return response.destroy();
    const message = "The gateway does not answer.";
    response.writeHead(502, { "Content-Type": "application/json", "Cache-Control": "no-store" });
    response.end(JSON.stringify({ error: { code: "unreachable", message } }));
  };
  const forwarded = ask(
    {
      hostname: API.hostname,
      port: API.port,
      method: request.method,
      path: request.url.slice("/api".length),
      headers: {
        ...request.headers,
        host: API.host,
        "x-forwarded-host": request.headers.host,
        "x-forwarded-for": request.socket.remoteAddress,
      },
    },
    (reply) => {
      response.writeHead(reply.statusCode, reply.headers);
      reply.pipe(response);
    },
  );
  forwarded.on("error", refuse);
  request.pipe(forwarded);
}

createServer(async (request, response) => {
  // Nothing else of the gateway can be reached this way.
  if (/^\/api\/admin\//.test(request.url)) return passOn(request, response);
  const found = await find(request.url).catch(() => null);
  const file = found ?? join(OUT, "404.html");
  for (const { key, value } of everywhere) response.setHeader(key, value);
  response.setHeader("Content-Type", TYPES[extname(file)] ?? "application/octet-stream");
  response.writeHead(found ? 200 : 404);
  createReadStream(file).pipe(response);
}).listen(PORT, "127.0.0.1", () => console.log(`Open http://127.0.0.1:${PORT}`));
