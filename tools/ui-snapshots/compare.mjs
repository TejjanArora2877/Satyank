// Compares fresh screenshots with the last ones sent and writes what changed.
//
//   node compare.mjs [--baseline .out/baseline] [--current .out/current] [--out .out/report]
//
// The report folder gets before/, after/ and diff/ images for each changed screen,
// after/ images for new screens, and changes.json listing them all.

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PNG } from 'pngjs';
import pixelmatch from 'pixelmatch';
import { arg, label, listPngs } from './lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const BASELINE = path.resolve(arg('--baseline', path.join(HERE, '.out', 'baseline')));
const CURRENT = path.resolve(arg('--current', path.join(HERE, '.out', 'current')));
const OUT = path.resolve(arg('--out', path.join(HERE, '.out', 'report')));

// How different two pixels must be to count (0 to 1). Below 0.25 the faint, varying
// anti-aliasing at the edge of a letter shows up as a change; a changed word, colour
// or layout is far above it.
const PIXEL_THRESHOLD = Number(process.env.UI_SNAPSHOT_PIXEL_THRESHOLD || 0.25);
// A screen counts as changed when more pixels than this differ
const MIN_CHANGED_PIXELS = Number(process.env.UI_SNAPSHOT_MIN_PIXELS || 40);

async function readPng(file) {
  return PNG.sync.read(await fs.readFile(file));
}

// Copies an image onto a white canvas of the given size, so two screenshots of
// different heights can still be compared pixel by pixel
function padTo(png, width, height) {
  if (png.width === width && png.height === height) return png;
  const out = new PNG({ width, height });
  out.data.fill(255);
  PNG.bitblt(png, out, 0, 0, png.width, png.height, 0, 0);
  return out;
}

async function main() {
  const before = await listPngs(BASELINE);
  const after = await listPngs(CURRENT);
  if (after.length === 0) {
    console.error(`No screenshots in ${CURRENT}: run capture.mjs first.`);
    process.exit(1);
  }

  await fs.rm(OUT, { recursive: true, force: true });
  for (const dir of ['before', 'after', 'diff']) await fs.mkdir(path.join(OUT, dir), { recursive: true });

  const changes = { firstRun: before.length === 0, changed: [], added: [], removed: [], unchanged: 0 };

  for (const file of after) {
    if (!before.includes(file)) {
      await fs.copyFile(path.join(CURRENT, file), path.join(OUT, 'after', file));
      changes.added.push({ file, label: label(file) });
      continue;
    }
    const a = await readPng(path.join(BASELINE, file));
    const b = await readPng(path.join(CURRENT, file));
    const width = Math.max(a.width, b.width);
    const height = Math.max(a.height, b.height);
    const diff = new PNG({ width, height });
    const pixels = pixelmatch(padTo(a, width, height).data, padTo(b, width, height).data, diff.data, width, height, {
      threshold: PIXEL_THRESHOLD,
      includeAA: false,
      alpha: 0.2,
    });
    const resized = a.width !== b.width || a.height !== b.height;
    if (pixels < MIN_CHANGED_PIXELS && !resized) {
      changes.unchanged += 1;
      continue;
    }
    await fs.copyFile(path.join(BASELINE, file), path.join(OUT, 'before', file));
    await fs.copyFile(path.join(CURRENT, file), path.join(OUT, 'after', file));
    await fs.writeFile(path.join(OUT, 'diff', file), PNG.sync.write(diff));
    changes.changed.push({
      file,
      label: label(file),
      changedPixels: pixels,
      changedPercent: Math.round((pixels / (width * height)) * 10000) / 100,
      ...(resized ? { size: { before: [a.width, a.height], after: [b.width, b.height] } } : {}),
    });
  }

  for (const file of before) {
    if (!after.includes(file)) changes.removed.push({ file, label: label(file) });
  }

  await fs.writeFile(path.join(OUT, 'changes.json'), `${JSON.stringify(changes, null, 2)}\n`);

  if (changes.firstRun) {
    console.log(`No earlier screenshots: ${after.length} screens recorded as the starting point.`);
  } else {
    console.log(
      `${changes.changed.length} changed, ${changes.added.length} new, ${changes.removed.length} removed, ${changes.unchanged} unchanged.`
    );
    for (const c of changes.changed) console.log(`  changed  ${c.label}: ${c.changedPixels} px (${c.changedPercent}%)`);
    for (const c of changes.added) console.log(`  new      ${c.label}`);
    for (const c of changes.removed) console.log(`  removed  ${c.label}`);
  }
  console.log(`Report in ${OUT}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
