import { test, expect } from '@playwright/test';
import { installStartupProbe, mockStartupApi, settings } from '../startup-fixture.mjs';
import { enterCatalogItem } from './billing-cart-fixture';

test('print failures offer a retry for the saved invoice without another sale', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {delay: 0});
  await page.route('**/api/settings', route => route.fulfill({
    json: { settings: { ...settings, print: { printBehavior: 'auto' } } },
  }));
  await page.addInitScript(() => {
    const getWindow = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'contentWindow')!.get!;
    let calls = 0;
    Object.defineProperty(HTMLIFrameElement.prototype, 'contentWindow', {
      configurable: true,
      get() {
        const child = getWindow.call(this) as Window | null;
        if (child && this.srcdoc) {
          child.print = () => {
            if (++calls === 1) throw new Error('Print dialog unavailable');
            child.dispatchEvent(new Event('afterprint'));
          };
        }
        return child;
      },
    });
  });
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
    return route.fulfill({headers, contentType: 'text/html', body: '<p>Fixture invoice</p>'});
  });

  await page.goto('/billing');
  await page.getByRole('button', {name: 'Walk-In', exact: true}).click();
  await page.getByPlaceholder('Walk-in customer name').fill('Print test');
  await enterCatalogItem(page, 'Fixture item');
  await page.getByRole('button', {name: 'Save Invoice', exact: true}).click();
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

test('draft, checkout and history open the PDF returned by the A4 renderer', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {delay: 0});
  await page.route('**/api/settings', route => route.fulfill({
    json: {settings: {...settings, print: {printBehavior: 'auto'}}},
  }));
  await page.route('**/api/customers?*', route => route.fulfill({json: []}));
  await page.route('**/api/products?*', route => route.fulfill({json: [{
    id: 'b7c815b1-e1f0-4f79-8fd5-2436df67b483', name: 'Fixture item', hsn: '1000',
    price: 100, stock: 50, unit: 'pcs', gst_rate: 0,
  }]}));
  await page.route('**/api/invoices/next-number', route => route.fulfill({json: {invoice_no: 'FIXTURE-1'}}));
  const invoice = {
    id: 'fixture-invoice', invoice_no: 'FIXTURE-1', invoice_date: '2026-12-24',
    customer_name: 'Print test', items: [], subtotal: 100, total: 100, cgst: 0, sgst: 0, igst: 0, status: 'Paid',
  };
  let saved = 0;
  await page.route('**/api/invoices', route => {
    if (route.request().method() !== 'POST') return route.fallback();
    saved += 1;
    return route.fulfill({status: 201, json: invoice});
  });
  await page.route('**/api/invoices?page=*', route => route.fulfill({json: {items: [invoice], total_pages: 1}}));
  const requests: string[] = [];
  for (const path of ['templates/billing/preview', 'invoices/fixture-invoice/html']) {
    await page.route(`**/api/${path}?template_type=a4`, route => {
      requests.push(path);
      return route.fulfill({contentType: 'application/pdf', body: '%PDF-1.7\nfixture'});
    });
  }

  const checkPdf = async (name: string) => {
    const dialog = page.getByRole('dialog', {name});
    await expect(dialog).toBeVisible();
    await expect(dialog.locator('iframe')).toHaveAttribute('src', /^blob:/);
    await dialog.getByRole('button', {name: 'Close'}).click();
  };
  await page.goto('/billing');
  await page.getByRole('button', {name: 'Walk-In', exact: true}).click();
  await page.getByPlaceholder('Walk-in customer name').fill('Print test');
  await enterCatalogItem(page, 'Fixture item');
  await page.getByRole('button', {name: 'Save Draft', exact: true}).click();
  await expect(page.getByText('Draft saved successfully')).toBeVisible();
  expect(requests).toEqual([]);
  await page.getByRole('button', {name: 'Print Draft', exact: true}).click();
  await checkPdf('Print A4 draft');
  expect(saved).toBe(0);
  await page.getByRole('button', {name: 'Save Invoice', exact: true}).click();
  await checkPdf('Print A4 invoice');
  await page.goto('/history');
  await page.getByRole('button', {name: 'Print/Reprint'}).click();
  await checkPdf('Print A4 invoice');
  expect(saved).toBe(1);
  expect(requests).toEqual(['templates/billing/preview', 'invoices/fixture-invoice/html', 'invoices/fixture-invoice/html']);
});
