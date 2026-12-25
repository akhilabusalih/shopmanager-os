import { mkdir, writeFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';

import { enterCatalogItem } from './billing-cart-fixture';

const demo = process.env.STARTUP_BASE_URL === 'http://127.0.0.1:5180';

test('five-line cashier input coalesces and renders quotes on a shaped browser connection', async ({ page, context, browser }) => {
  test.skip(!demo, 'Run against the loopback browser demo on port 5180');
  test.setTimeout(90000);
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await page.goto('/login');
  await page.getByPlaceholder('Enter operator ID').fill('staging-cashier');
  await page.getByPlaceholder('Enter passcode').fill('Billing-Staging-2026!');
  await page.getByRole('button', { name: 'Access Terminal' }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto('/billing');
  await expect(page.getByLabel('Pricing profile')).toBeVisible();
  await page.getByRole('button', { name: 'Walk-In', exact: true }).press('Enter');
  await page.getByPlaceholder('Walk-in customer name').fill('Responsiveness fixture');
  for (let line = 1; line <= 5; line++) await enterCatalogItem(page, 'Staging tea');
  const save = page.getByRole('button', { name: 'Save Invoice', exact: true });
  await expect(save).toBeEnabled();
  const openLastEditor = () => page.getByRole('button', { name: 'Edit Staging tea', exact: true }).last().click();
  await openLastEditor();
  const quantity = page.getByRole('spinbutton', { name: 'Quantity', exact: true });
  const update = page.getByRole('button', { name: 'Update Item', exact: true });
  const timing = await page.evaluateHandle(() => {
    const state = { paintMs: [] as number[], lastInput: 0 };
    document.addEventListener('input', event => {
      if (!(event.target instanceof HTMLInputElement) || event.target.getAttribute('aria-label') !== 'Quantity') return;
      const at = performance.now();
      state.lastInput = at;
      requestAnimationFrame(() => requestAnimationFrame(() => state.paintMs.push(performance.now() - at)));
    }, true);
    return state;
  });
  let quoteRequests = 0;
  page.on('request', request => { if (request.url().endsWith('/api/v2/invoice-quotes')) quoteRequests++; });
  const edit = await quantity.elementHandle();
  await edit!.evaluate(async (element) => {
    const input = element as HTMLInputElement;
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
    for (let value = 2; value <= 11; value++) {
      set.call(input, String(value));
      input.dispatchEvent(new InputEvent('input', { bubbles: true }));
      await new Promise(resolve => window.setTimeout(resolve, 40));
    }
  });
  expect(quoteRequests).toBe(0);
  await update.click();
  await expect(page.getByText('₹1,770.00', { exact: true }).first()).toBeVisible();
  expect(quoteRequests).toBe(1);
  const burstPaint = await timing.evaluate(state => state.paintMs);
  const session = await context.newCDPSession(page);
  await session.send('Network.enable');
  await session.send('Network.emulateNetworkConditionsByRule', { offline: false, matchedNetworkConditions: [
    { urlPattern: '', latency: 80, downloadThroughput: 12_500_000, uploadThroughput: 12_500_000 },
  ] });
  const shapedMs: number[] = [];
  for (let value = 12; value < 32; value++) {
    await openLastEditor();
    const response = page.waitForResponse(reply => reply.url().endsWith('/api/v2/invoice-quotes'));
    await quantity.fill(String(value));
    await update.click();
    const quote = await response;
    expect(quote.ok()).toBe(true);
    const total = Number((await quote.json()).breakdown.total).toLocaleString('en-IN', { style: 'currency', currency: 'INR' });
    await expect(page.getByText(total, { exact: true }).first()).toBeVisible();
    shapedMs.push(await timing.evaluate(state => performance.now() - state.lastInput));
  }
  const p95 = (samples: number[]) => Number(samples.toSorted((a, b) => a - b)[Math.ceil(samples.length * .95) - 1].toFixed(2));
  const result = { browser: browser.version(), invoiceLines: 5, burst: { edits: 10, intervalMs: 40, quoteRequests: quoteRequests - shapedMs.length },
                   browserPaintProxy: { ms: burstPaint, p95: p95(burstPaint) },
                   shapedBrowser: { configuredLatencyMs: 80, editToQuoteMs: shapedMs, p95: p95(shapedMs) } };
  await mkdir('test-results/billing-ui-timings', { recursive: true });
  await writeFile('test-results/billing-ui-timings/summary.json', JSON.stringify(result, null, 2));
  expect(result.browserPaintProxy.p95).toBeLessThanOrEqual(50);
  expect(result.shapedBrowser.p95).toBeLessThanOrEqual(500);
  await page.route('**/api/v2/invoice-quotes', route => route.abort('internetdisconnected'));
  await openLastEditor();
  await quantity.fill('34');
  await update.click();
  await expect(page.getByRole('button', { name: 'Refresh quote', exact: true })).toBeVisible();
  await expect(page.getByRole('row', { name: /Staging tea.*34/ })).toBeVisible();
  await expect(save).toBeDisabled();
  await page.unroute('**/api/v2/invoice-quotes');
  await page.getByRole('button', { name: 'Refresh quote', exact: true }).press('Enter');
  await expect(save).toBeEnabled();
});
