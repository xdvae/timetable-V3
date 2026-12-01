// Static hosts without rewrite rules (e.g. a Render static site) return 404
// for client-side routes such as /import on refresh. Emit a copy of
// index.html at every static route path (served with 200) plus 404.html as
// the catch-all for parameterised routes (/timetable/section/3).
import { copyFileSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(root, "dist");
const index = join(dist, "index.html");
const router = readFileSync(join(root, "src/app/router.jsx"), "utf8");

const paths = new Set();
for (const m of router.matchAll(/path:\s*"([^"]+)"/g)) {
  let p = m[1];
  if (p === "*" || p.includes(":")) continue;
  p = p.replace(/^\//, "");
  if (p) paths.add(p);
}
for (const p of paths) {
  const dir = join(dist, p);
  mkdirSync(dir, { recursive: true });
  copyFileSync(index, join(dir, "index.html"));
}
copyFileSync(index, join(dist, "404.html"));
console.log(`spa-fallback: ${paths.size} route entry points + 404.html`);
