import { test, expect } from '@playwright/test';
import { installStartupProbe, mockStartupApi } from '../startup-fixture.mjs';

test('print failures offer a retry for the saved invoice without another sale', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {delay: 0});
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await page.route('**/api/customers?*', route => route.fulfill({json: []}));
  await page.route('**/api/products?*', route => route.fulfill({json: [{
    id: 'b7c815b1-e1f0-4f79-8fd5-2436df67b483', name: 'Fixture item', hsn: '1000',
    price: 100, stock: 50, unit: 'pcs', gst_rate: 0,
  }]}));
  await page.route('**/api/invoices/next-number', route => route.fulfill({json: {invoice_no: 'FIXTURE-2'}}));
  const saleOperations: string[] = [];
  const printOperations: string[] = [];
  const printEvents: Array<{name: string; reason?: string; operation?: string; request?: string}> = [];
  await page.route('**/__shop_telemetry', route => {
    printEvents.push(...route.request().postDataJSON().events.filter(event => event.name.startsWith('frontend.print')));
    return route.fulfill({status: 204});
  });
  await page.route('**/api/invoices', route => {
    if (route.request().method() !== 'POST') return route.fallback();
    saleOperations.push(route.request().headers()['x-shop-operation-id']);
    return route.fulfill({status: 201, json: {id: 'fixture-invoice', invoice_no: 'FIXTURE-1'}});
  });
  await page.route('**/api/invoices/fixture-invoice/html?*', route => {
    printOperations.push(route.request().headers()['x-shop-operation-id']);
    const headers = {'X-Request-ID': String(printOperations.length).repeat(32)};
    if (printOperations.length === 1) return route.fulfill({status: 500, headers});
    const body = printOperations.length === 2
      ? `<script>window.print = () => { throw new Error('Print dialog unavailable'); };</script>`
      : `<script>window.print = () => {};</script>`;
    return route.fulfill({headers, contentType: 'text/html', body});
  });

  await page.goto('/billing');
  await page.getByRole('button', {name: 'Walk-In', exact: true}).click();
  await page.getByPlaceholder('Walk-in customer name').fill('Print test');
  await page.getByPlaceholder('Product / Service description').click();
  await page.getByText('Fixture item', {exact: true}).click();
  await page.getByRole('button', {name: 'Print A4', exact: true}).click();
  await expect(page.getByText('Invoice FIXTURE-1 saved successfully')).toBeVisible();
  const loadFailure = page.locator('[data-sonner-toast]').filter({hasText: 'Invoice saved. Could not load the saved invoice.'});
  await loadFailure.getByRole('button', {name: 'Retry printing'}).click();
  const dialogFailure = page.locator('[data-sonner-toast]').filter({hasText: 'Invoice saved. Could not open the browser print dialog.'});
  await dialogFailure.getByRole('button', {name: 'Retry printing'}).click();
  await expect.poll(() => printEvents.map(({name, reason}) => [name, reason])).toEqual([
    ['frontend.print_failed', 'response'], ['frontend.print_failed', 'invocation'], ['frontend.print', undefined],
  ]);
  expect(saleOperations).toHaveLength(1);
  expect(saleOperations[0]).toMatch(/^[a-f0-9]{32}$/);
  expect(printOperations).toEqual(Array(3).fill(saleOperations[0]));
  expect(printEvents.map(event => event.operation)).toEqual(printOperations);
  expect(printEvents.map(event => event.request)).toEqual(['1', '2', '3'].map(digit => digit.repeat(32)));
});
