// Makes the latest screenshots the baseline the next run is compared with (local use;
// in GitHub Actions the workflow updates the baseline itself after sending).
//
//   node accept.mjs [--current .out/current] [--baseline .out/baseline]

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { arg, listPngs } from './lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CURRENT = path.resolve(arg('--current', path.join(HERE, '.out', 'current')));
const BASELINE = path.resolve(arg('--baseline', path.join(HERE, '.out', 'baseline')));

const files = await listPngs(CURRENT);
if (files.length === 0) {
  console.error(`No screenshots in ${CURRENT}: run capture.mjs first.`);
  process.exit(1);
}
await fs.rm(BASELINE, { recursive: true, force: true });
await fs.mkdir(BASELINE, { recursive: true });
for (const f of files) await fs.copyFile(path.join(CURRENT, f), path.join(BASELINE, f));
console.log(`${files.length} screenshots are now the baseline (${BASELINE}).`);
