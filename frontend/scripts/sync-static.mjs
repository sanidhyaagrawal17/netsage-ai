// Mirrors the Vite build output (frontend/dist) into the FastAPI static dir (<repo>/static).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const dist = path.resolve(here, '..', 'dist');
const target = path.resolve(here, '..', '..', 'static');

if (!fs.existsSync(path.join(dist, 'index.html'))) {
  console.error(`[sync-static] ${dist} has no index.html - run "vite build" first.`);
  process.exit(1);
}
fs.rmSync(target, { recursive: true, force: true });
fs.cpSync(dist, target, { recursive: true });
console.log(`[sync-static] ${dist} -> ${target}`);
