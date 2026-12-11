// Posts the screens that changed to a Microsoft Teams channel as an Adaptive Card.
//
//   TEAMS_WEBHOOK_URL=... node notify-teams.mjs --report .out/report --image-base https://.../runs/42 [--dry-run]
//
// TEAMS_WEBHOOK_URL is the URL of a Teams "Workflows" webhook (Teams channel ->
// ... -> Workflows -> "Post to a channel when a webhook request is received").
// --image-base is the public URL the report folder is served from: Teams fetches the
// images itself, so they must be reachable without signing in.
//
// Optional context shown on the card, read from the environment:
//   SNAPSHOT_NOTE      a note from whoever started the run
//   SNAPSHOT_COMMIT    commit SHA          SNAPSHOT_COMMIT_URL  link to the commit
//   SNAPSHOT_SUBJECT   commit subject      SNAPSHOT_BRANCH      branch name
//   SNAPSHOT_ACTOR     who started it      SNAPSHOT_RUN_URL     link to the CI run
//   SNAPSHOT_BROWSE_URL  link to a page listing every image of this run

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { arg, flag } from './lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPORT = path.resolve(arg('--report', path.join(HERE, '.out', 'report')));
const IMAGE_BASE = (arg('--image-base', '') || '').replace(/\/+$/, '');
const DRY_RUN = flag('--dry-run');

// Teams refuses cards over about 28 KB, so very long change lists are cut short and
// the rest are reachable through the "See every screenshot" link
const MAX_SCREENS = 12;

const env = (name) => (process.env[name] || '').trim();
const img = (dir, file) => `${IMAGE_BASE}/${dir}/${encodeURIComponent(file)}`;

function image(url, altText) {
  return { type: 'Image', url, altText, size: 'Stretch', selectAction: { type: 'Action.OpenUrl', url } };
}

function changedBlock(c) {
  const detail = c.size
    ? `Size ${c.size.before.join('×')} → ${c.size.after.join('×')}`
    : `${c.changedPixels.toLocaleString('en-GB')} pixels changed`;
  return {
    type: 'Container',
    separator: true,
    spacing: 'Large',
    items: [
      { type: 'TextBlock', text: c.label, weight: 'Bolder', wrap: true },
      { type: 'TextBlock', text: `${detail} · [Highlighted diff](${img('diff', c.file)})`, isSubtle: true, spacing: 'None', wrap: true },
      {
        type: 'ColumnSet',
        columns: ['before', 'after'].map((dir) => ({
          type: 'Column',
          width: 'stretch',
          items: [
            { type: 'TextBlock', text: dir === 'before' ? 'Before' : 'After', size: 'Small', isSubtle: true },
            image(img(dir, c.file), `${c.label}, ${dir}`),
          ],
        })),
      },
    ],
  };
}

function addedBlock(c) {
  return {
    type: 'Container',
    separator: true,
    spacing: 'Large',
    items: [
      { type: 'TextBlock', text: `${c.label} (new screen)`, weight: 'Bolder', wrap: true },
      image(img('after', c.file), c.label),
    ],
  };
}

function buildCard(changes) {
  const total = changes.changed.length + changes.added.length + changes.removed.length;
  const commit = env('SNAPSHOT_COMMIT').slice(0, 7);
  const facts = [
    env('SNAPSHOT_BRANCH') && { title: 'Branch', value: env('SNAPSHOT_BRANCH') },
    commit && {
      title: 'Commit',
      value: env('SNAPSHOT_COMMIT_URL') ? `[${commit}](${env('SNAPSHOT_COMMIT_URL')})` : commit,
    },
    env('SNAPSHOT_SUBJECT') && { title: 'Message', value: env('SNAPSHOT_SUBJECT') },
    env('SNAPSHOT_ACTOR') && { title: 'Sent by', value: env('SNAPSHOT_ACTOR') },
  ].filter(Boolean);

  const body = [
    {
      type: 'TextBlock',
      size: 'Large',
      weight: 'Bolder',
      wrap: true,
      text: changes.firstRun ? 'UI screenshots: starting point recorded' : `UI changes: ${total} ${total === 1 ? 'screen' : 'screens'}`,
    },
  ];
  if (changes.firstRun) {
    body.push({
      type: 'TextBlock',
      wrap: true,
      text: `${changes.added.length} screens were captured. The next update shows what changed since these.`,
    });
  } else {
    const parts = [
      changes.changed.length && `${changes.changed.length} changed`,
      changes.added.length && `${changes.added.length} new`,
      changes.removed.length && `${changes.removed.length} removed`,
      changes.unchanged && `${changes.unchanged} unchanged`,
    ].filter(Boolean);
    body.push({ type: 'TextBlock', text: parts.join(' · '), isSubtle: true, spacing: 'None', wrap: true });
  }
  if (env('SNAPSHOT_NOTE')) body.push({ type: 'TextBlock', text: env('SNAPSHOT_NOTE'), wrap: true });
  if (facts.length) body.push({ type: 'FactSet', facts });

  if (!changes.firstRun) {
    const blocks = [...changes.changed.map(changedBlock), ...changes.added.map(addedBlock)];
    body.push(...blocks.slice(0, MAX_SCREENS));
    if (blocks.length > MAX_SCREENS) {
      body.push({
        type: 'TextBlock',
        wrap: true,
        separator: true,
        text: `${blocks.length - MAX_SCREENS} more changed screens are not shown here: open "See every screenshot".`,
      });
    }
    if (changes.removed.length) {
      body.push({
        type: 'TextBlock',
        wrap: true,
        separator: true,
        text: `No longer captured: ${changes.removed.map((c) => c.label).join(', ')}`,
      });
    }
  }

  const actions = [
    env('SNAPSHOT_BROWSE_URL') && { type: 'Action.OpenUrl', title: 'See every screenshot', url: env('SNAPSHOT_BROWSE_URL') },
    env('SNAPSHOT_RUN_URL') && { type: 'Action.OpenUrl', title: 'Open the CI run', url: env('SNAPSHOT_RUN_URL') },
  ].filter(Boolean);

  return {
    type: 'AdaptiveCard',
    $schema: 'http://adaptivecards.io/schemas/adaptive-card.json',
    version: '1.4',
    msteams: { width: 'Full' },
    body,
    ...(actions.length ? { actions } : {}),
  };
}

async function main() {
  const changes = JSON.parse(await fs.readFile(path.join(REPORT, 'changes.json'), 'utf8'));
  const nothing = !changes.firstRun && !changes.changed.length && !changes.added.length && !changes.removed.length;
  if (nothing) {
    console.log('No UI changes since the last update: nothing sent.');
    return;
  }
  if (!IMAGE_BASE) {
    console.error('--image-base is required: the public URL the report images are served from.');
    process.exit(1);
  }

  const payload = {
    type: 'message',
    attachments: [{ contentType: 'application/vnd.microsoft.card.adaptive', contentUrl: null, content: buildCard(changes) }],
  };
  const json = JSON.stringify(payload);

  if (DRY_RUN) {
    console.log(JSON.stringify(payload, null, 2));
    console.log(`\nDry run: nothing sent (${json.length} bytes).`);
    return;
  }

  const webhook = env('TEAMS_WEBHOOK_URL');
  if (!webhook) {
    console.error('TEAMS_WEBHOOK_URL is not set: add the Teams Workflows webhook URL as a secret.');
    process.exit(1);
  }
  const res = await fetch(webhook, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: json });
  if (!res.ok) {
    console.error(`Teams answered ${res.status} ${res.statusText}: ${(await res.text()).slice(0, 500)}`);
    process.exit(1);
  }
  console.log(`Sent to Teams (${res.status}).`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
