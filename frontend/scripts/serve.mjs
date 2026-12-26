// Serves the finished site on this computer, with the same headers as on Vercel: they are read
// from vercel.json. `npm start`, then open http://127.0.0.1:3000.
//
// Like Vercel, it also passes /api/admin on to the gateway, so that the browser only ever talks to one
// address. The rule is read from vercel.json too, but it goes to the gateway at API_URL, and not to
// the public one.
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

const { headers, rewrites } = JSON.parse(await readFile(new URL("../vercel.json", import.meta.url), "utf8"));
const everywhere = headers.find((rule) => rule.source === "/(.*)").headers;
// "/api/admin/:path*" to "https://.../admin/:path*"
const [rule] = rewrites;
const FROM = rule.source.replace(":path*", "");
const TO = new URL(rule.destination).pathname.replace(":path*", "");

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
    // About what Vercel says: a text that is not from the gateway.
    response.writeHead(502, { "Content-Type": "text/plain", "x-vercel-error": "ROUTER_EXTERNAL_TARGET_CONNECTION_ERROR" });
    response.end("An error occurred with this application.");
  };
  const forwarded = ask(
    {
      hostname: API.hostname,
      port: API.port,
      method: request.method,
      path: TO + request.url.slice(FROM.length),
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
  if (request.url.startsWith(FROM)) return passOn(request, response);
  const found = await find(request.url).catch(() => null);
  const file = found ?? join(OUT, "404.html");
  for (const { key, value } of everywhere) response.setHeader(key, value);
  response.setHeader("Content-Type", TYPES[extname(file)] ?? "application/octet-stream");
  response.writeHead(found ? 200 : 404);
  createReadStream(file).pipe(response);
}).listen(PORT, "127.0.0.1", () => console.log(`Open http://127.0.0.1:${PORT}`));
