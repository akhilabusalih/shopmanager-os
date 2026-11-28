import { chromium } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import { mockStartupApi, installStartupProbe } from '../tests/startup-fixture.mjs';

const [label = 'baseline', baseURL = 'http://127.0.0.1:5175'] = process.argv.slice(2);
const browser = await chromium.launch({channel:process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless:true});
const results = [];
try {
  for (const fontsDelay of [0, 3000]) {
    for (let run = 0; run < 3; run++) {
      const context = await browser.newContext();
      const page = await context.newPage();
      await installStartupProbe(page);
      const calls = await mockStartupApi(page);
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, async route => {
        await new Promise(resolve => setTimeout(resolve, fontsDelay));
        await route.abort();
      });
      for (const navigation of ['first', 'reload']) {
        if (navigation === 'first') await page.goto(baseURL, {waitUntil:'domcontentloaded'});
        else await page.reload({waitUntil:'domcontentloaded'});
        await page.getByText("Today's Sales", {exact:true}).waitFor({timeout:30000});
        const measured = await page.evaluate(() => ({
          firstFeedback: window.__startupProbe.firstFeedback,
          dashboardData: performance.now(),
          fcp: performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null,
          resources: performance.getEntriesByType('resource').map(r => ({name: new URL(r.name).pathname, duration:r.duration, bytes:r.transferSize})),
          phases: performance.getEntriesByType('measure').filter(m => m.name.startsWith('shopmanager:')).map(m => ({name:m.name, duration:m.duration})),
        }));
        results.push({label, baseURL, browserVersion: browser.version(), fontsDelay, run, navigation, ...measured, calls:[...calls], errors:[...errors]});
        calls.length = 0;
      }
      await context.close();
    }
  }
} finally { await browser.close(); }
await mkdir('test-results/startup', {recursive:true});
await writeFile(`test-results/startup/${label}.json`, JSON.stringify(results, null, 2));
console.log(JSON.stringify(results.map(({resources, phases, errors, ...r}) => ({...r, errors})), null, 2));
