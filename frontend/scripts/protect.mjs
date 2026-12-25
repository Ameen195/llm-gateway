// Runs after `next build` and adds a strict Content-Security-Policy to every page.
//
// Next.js puts a few small scripts into each page. The policy lists a fingerprint of each one, so
// they run and nothing else does: not a script inside a model's answer, and nothing from another
// site. The rest of the policy is in vercel.json, because browsers ignore `frame-ancestors` here.
import { createHash } from "node:crypto";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

const OUT = new URL("../out/", import.meta.url);

const files = (await readdir(OUT, { recursive: true })).filter((name) => name.endsWith(".html"));
if (files.length === 0) throw new Error("There are no pages in out/.");

for (const name of files) {
  const path = new URL(name.replaceAll("\\", "/"), OUT);
  const html = await readFile(path, "utf8");

  const fingerprints = new Set();
  for (const [, attributes, code] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)) {
    if (/\bsrc=/.test(attributes)) continue;
    fingerprints.add(`'sha256-${createHash("sha256").update(code).digest("base64")}'`);
  }
  // The policy would block these without a word, and the page would look broken.
  const markup = html.replace(/<script\b[\s\S]*?<\/script>/g, "");
  const inline = markup.match(/<style\b|<[^>]+\s(?:style|on\w+)=/);
  if (inline) throw new Error(`${name} has an inline style or handler: ${inline[0].slice(0, 200)}`);

  const policy = [
    "default-src 'none'",
    `script-src 'self' ${[...fingerprints].join(" ")}`.trim(),
    "style-src 'self'",
    "font-src 'self'",
    "img-src 'self'",
    "connect-src 'self'",
    "manifest-src 'self'",
    "base-uri 'none'",
    "form-action 'self'",
  ].join("; ");
  if (!html.includes("<head>")) throw new Error(`${name} has no <head>.`);
  const tag = `<meta http-equiv="Content-Security-Policy" content="${policy}"/>`;
  await writeFile(path, html.replace("<head>", `<head>${tag}`));
  console.log(`${join("out", name)}: ${fingerprints.size} scripts allowed`);
}
