// Full-page screenshots at desktop (1280 px) and mobile (390 px) widths, both at 2x.
//
//   node screenshot.js <out-dir> <name>=<url> [<name>=<url> ...]
//   -> <out-dir>/<name>-desktop.png and <out-dir>/<name>-mobile.png
//
// Uses the pre-installed Playwright + Chromium. Requests to anything but the local site go
// through $HTTPS_PROXY (the theme loads Google Fonts); TLS verification stays on.
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const VIEWPORTS = {
  desktop: { viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 },
  mobile: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};

async function main([outDir, ...jobs]) {
  if (!outDir || jobs.length === 0) {
    throw new Error('usage: node screenshot.js <out-dir> <name>=<url> [...]');
  }
  fs.mkdirSync(outDir, { recursive: true });
  const proxy = process.env.HTTPS_PROXY
    ? { server: process.env.HTTPS_PROXY, bypass: '127.0.0.1,localhost' }
    : undefined;
  const browser = await chromium.launch({ proxy });
  try {
    for (const job of jobs) {
      const separator = job.indexOf('=');
      const [name, url] = [job.slice(0, separator), job.slice(separator + 1)];
      for (const [label, options] of Object.entries(VIEWPORTS)) {
        const context = await browser.newContext(options);
        const page = await context.newPage();
        const response = await page.goto(url, { waitUntil: 'networkidle', timeout: 30000 });
        if (!response || response.status() !== 200) {
          throw new Error(`${url} answered HTTP ${response ? response.status() : 'none'}`);
        }
        await page.evaluate(() => document.fonts.ready);
        const file = path.join(outDir, `${name}-${label}.png`);
        await page.screenshot({ path: file, fullPage: true });
        console.log(file);
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }
}

main(process.argv.slice(2)).catch((error) => {
  console.error(error.message);
  process.exit(1);
});
