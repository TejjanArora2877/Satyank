// Screenshots every screen of the app (frontend/dist, with /api answered by fixtures.mjs)
// and every section of the landing page, at desktop and mobile sizes.
//
//   node capture.mjs [--out .out/current]
//
// Build the frontend first (cd frontend && npm run build).

import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import { answer } from './fixtures.mjs';
import { arg } from './lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const APP_DIR = path.join(ROOT, 'frontend', 'dist');
const LANDING_DIR = path.join(ROOT, 'landing');
const OUT = path.resolve(arg('--out', path.join(HERE, '.out', 'current')));

const VIEWPORTS = {
  desktop: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
  mobile: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};

// The app's sections: the sidebar label to click, and what to do once it is open
const APP_SCREENS = [
  { name: 'app-materials', nav: 'Reference materials', ready: 'text=Biology for Year 10' },
  { name: 'app-assessments', nav: 'Assessments & rubrics', ready: '.detail-title' },
  { name: 'app-grade', nav: 'Grade answers' },
  {
    name: 'app-results',
    nav: 'Results & review',
    after: async (page) => {
      await page.locator('.record-open').first().click();
      await page.locator('.detail-title').waitFor();
    },
  },
  { name: 'app-school', nav: 'Connect your school', ready: '.connector-card' },
  { name: 'app-classroom', nav: 'Host a classroom', ready: 'text=Your classroom is open' },
];

// Landing page sections, each saved as its own screenshot so a change in one
// section doesn't flag the whole page. The first one is the top of the page as a
// visitor first sees it, nav bar included.
const LANDING_SECTIONS = [
  ['landing-1-hero', null],
  ['landing-2-product', '#product'],
  ['landing-3-how', '#how'],
  ['landing-4-evidence', '#evidence'],
  ['landing-5-privacy', '#privacy'],
  ['landing-6-install', '#install'],
  ['landing-7-questions', '#questions'],
  ['landing-8-footer', 'footer'],
];

const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript',
  '.mjs': 'text/javascript',
  '.css': 'text/css',
  '.json': 'application/json',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
  '.ico': 'image/x-icon',
};

// Serves the landing page under /landing/ and the built app everywhere else
// (unknown app paths fall back to index.html, as a single-page app expects)
function startServer() {
  const server = http.createServer(async (req, res) => {
    const { pathname } = new URL(req.url, 'http://localhost');
    const [base, rel] = pathname.startsWith('/landing/')
      ? [LANDING_DIR, pathname.slice('/landing/'.length)]
      : [APP_DIR, pathname.slice(1)];
    let file = path.join(base, decodeURIComponent(rel || 'index.html'));
    if (!file.startsWith(base)) {
      res.writeHead(403).end();
      return;
    }
    try {
      if ((await fs.stat(file)).isDirectory()) file = path.join(file, 'index.html');
    } catch {
      if (base === LANDING_DIR) {
        res.writeHead(404).end();
        return;
      }
      file = path.join(APP_DIR, 'index.html');
    }
    try {
      const body = await fs.readFile(file);
      res.writeHead(200, { 'Content-Type': TYPES[path.extname(file).toLowerCase()] || 'application/octet-stream' });
      res.end(body);
    } catch {
      res.writeHead(404).end();
    }
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server)));
}

async function settle(page) {
  await page.waitForLoadState('networkidle');
  await page.evaluate(() => document.fonts.ready);
  // Let the last layout and image decodes land
  await page.waitForTimeout(300);
}

async function shoot(target, file, options = {}) {
  await target.screenshot({ path: file, animations: 'disabled', caret: 'hide', ...options });
  console.log(`  ${path.relative(OUT, file)}`);
}

async function captureApp(context, origin, size) {
  const page = await context.newPage();
  const missing = new Set();
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const found = answer(req.method(), req.url());
    if (!found) missing.add(`${req.method()} ${new URL(req.url()).pathname}`);
    const { status, body } = found || { status: 404, body: { detail: 'No fixture for this request' } };
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  });

  await page.goto(`${origin}/`);
  await settle(page);

  for (const screen of APP_SCREENS) {
    const menu = page.getByRole('button', { name: 'Open menu' });
    if (await menu.isVisible()) await menu.click();
    await page.locator('nav[aria-label="Sections"]').getByRole('button', { name: screen.nav, exact: true }).click();
    if (screen.ready) await page.locator(screen.ready).first().waitFor();
    if (screen.after) await screen.after(page);
    await settle(page);
    await shoot(page, path.join(OUT, `${screen.name}.${size}.png`), { fullPage: true });
  }

  if (missing.size) console.warn(`  warning: no fixture for ${[...missing].join(', ')}`);
  await page.close();
}

async function captureLanding(context, origin, size) {
  const page = await context.newPage();
  await page.goto(`${origin}/landing/index.html`);
  await settle(page);

  // Scroll through once so anything revealed on scroll has appeared
  await page.evaluate(async () => {
    for (let y = 0; y < document.body.scrollHeight; y += window.innerHeight / 2) {
      window.scrollTo(0, y);
      await new Promise((r) => setTimeout(r, 60));
    }
    window.scrollTo(0, 0);
  });
  await settle(page);

  for (const [name, selector] of LANDING_SECTIONS) {
    const file = path.join(OUT, `${name}.${size}.png`);
    if (!selector) {
      await shoot(page, file);
      // The fixed nav and mobile action bar would sit over every later section
      await page.addStyleTag({ content: '.nav, body > nav.actionbar { visibility: hidden !important; }' });
      continue;
    }
    // Cut from a full-page render at whole-pixel page coordinates rather than scrolled
    // to: text drawn at a fractional scroll offset anti-aliases differently each run
    const clip = await page.evaluate((sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const top = Math.floor(r.top + window.scrollY);
      return { x: 0, y: top, width: document.documentElement.clientWidth, height: Math.ceil(r.bottom + window.scrollY) - top };
    }, selector);
    if (!clip) {
      console.warn(`  warning: ${selector} not found on the landing page, skipped`);
      continue;
    }
    await shoot(page, file, { fullPage: true, clip });
  }
  await page.close();
}

async function main() {
  try {
    await fs.access(path.join(APP_DIR, 'index.html'));
  } catch {
    console.error('frontend/dist is missing: build the frontend first (cd frontend && npm run build).');
    process.exit(1);
  }

  await fs.rm(OUT, { recursive: true, force: true });
  await fs.mkdir(OUT, { recursive: true });

  const server = await startServer();
  const origin = `http://127.0.0.1:${server.address().port}`;
  // Plain greyscale text at whole-pixel positions. Chromium turns LCD (coloured-fringe)
  // anti-aliasing on or off per layer depending on timing, and subpixel glyph
  // positions can land on either of two pixel phases: both read as a change.
  const browser = await chromium.launch({
    args: ['--disable-lcd-text', '--disable-font-subpixel-positioning', '--font-render-hinting=none'],
  });
  try {
    for (const [size, device] of Object.entries(VIEWPORTS)) {
      console.log(`${size}:`);
      const context = await browser.newContext({
        ...device,
        locale: 'en-GB',
        timezoneId: 'UTC',
        reducedMotion: 'reduce',
        colorScheme: 'light',
      });
      // A fixed clock, so relative dates and "today" never change between runs
      await context.clock.setFixedTime(new Date('2026-12-11T09:00:00Z'));
      await captureApp(context, origin, size);
      await captureLanding(context, origin, size);
      await context.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  console.log(`Saved to ${OUT}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
