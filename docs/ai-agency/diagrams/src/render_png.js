const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
// Renders lotus-architecture.html to lotus-architecture.png (2x). Run: node render_png.js (needs Playwright + Chromium).
const DIR = path.resolve(__dirname, '..');
(async () => {
  const body = fs.readFileSync(path.join(DIR, 'lotus-architecture.html'), 'utf8');
  const doc = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>body{margin:0}</style></head><body>${body}</body></html>`;
  const b = await chromium.launch();
  for (const [scheme, dpr, out] of [['light', 2, path.join(DIR, 'lotus-architecture.png')]]) {
    const p = await b.newPage({ viewport: { width: 1632, height: 900 }, deviceScaleFactor: dpr, colorScheme: scheme });
    await p.setContent(doc, { waitUntil: 'networkidle' });
    await p.evaluate(() => document.fonts.ready);
    const el = await p.$('svg');
    await el.screenshot({ path: out });
    await p.close();
  }
  await b.close();
})();
