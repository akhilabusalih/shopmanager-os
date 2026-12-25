import { expect, test, type Page } from '@playwright/test';

import { enterCatalogItem } from './billing-cart-fixture';

const acceptance = process.env.STARTUP_BASE_URL === 'http://127.0.0.1:5181';
const password = 'Billing-Staging-2026!';
test.use({ actionTimeout: 12000 });

async function signIn(page: Page, username: string) {
  await page.goto('/login');
  await page.getByPlaceholder('Enter operator ID').fill(username);
  await page.getByPlaceholder('Enter passcode').fill(password);
  await page.getByRole('button', { name: 'Access Terminal' }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

async function openSettings(page: Page) {
  await page.goto('/settings');
  await page.getByRole('button', { name: 'Billing & Pricing', exact: true }).click();
}

async function activate(page: Page) {
  await page.getByRole('button', { name: 'Save draft', exact: true }).click();
  await page.getByRole('button', { name: 'Preview and review changes' }).click();
  await page.getByRole('button', { name: 'Approve reviewed configuration' }).click();
  await page.getByRole('button', { name: 'Activate approved configuration' }).click();
  await expect(page.getByText('Billing and pricing configuration activated for new quotes.')).toBeVisible();
}

async function openSale(page: Page) {
  await page.goto('/billing');
  await expect(page.getByLabel('Pricing profile')).toBeVisible();
  await page.getByRole('button', { name: 'Walk-In', exact: true }).press('Enter');
  await page.getByPlaceholder('Walk-in customer name').fill('Staging sale');
}

async function saveInvoice(page: Page) {
  const response = page.waitForResponse(reply => reply.url().endsWith('/api/v2/invoices') && reply.status() === 201);
  await page.getByRole('button', { name: 'Save Invoice', exact: true }).press('Enter');
  const { invoice } = await (await response).json();
  await expect(page.getByText(new RegExp(`Invoice ${invoice.invoice_no} saved successfully`))).toBeVisible();
  return invoice;
}

test('catalog-only checkout issues and cancels a sale for a zero-balance product', async ({ page }) => {
  test.skip(!acceptance || process.env.CATALOG_ONLY_FIXTURE !== '1', 'Requires the isolated zero-balance catalog fixture');
  await signIn(page, 'staging-owner');
  await openSale(page);
  await enterCatalogItem(page, 'Staging tea', '10');
  await expect(page.getByText('₹1,180.00', { exact: true }).first()).toBeVisible();
  const invoice = await saveInvoice(page);
  const token = await page.evaluate(() => localStorage.getItem('shopmanager_token'));
  const headers = { Authorization: `Bearer ${token}` };
  const productUrl = `/api/products/${invoice.items[0].product_id}`;
  expect((await (await page.request.get(productUrl, { headers })).json()).stock).toBe(0);
  const cancellation = await page.request.post(`/api/invoices/${invoice.id}/cancel`, { headers });
  expect(cancellation.ok()).toBe(true);
  expect((await cancellation.json()).status).toBe('Cancelled');
  expect((await (await page.request.get(productUrl, { headers })).json()).stock).toBe(0);
});

test('P07–P09 through ShopManager Settings and Billing', async ({ browser, page }) => {
  test.skip(!acceptance, 'Run against the isolated acceptance launcher on port 5181');
  test.setTimeout(150000);
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await signIn(page, 'staging-owner');
  await openSale(page);
  await enterCatalogItem(page, 'Staging tea', '10');
  await page.getByRole('button', { name: /Invoice Details/ }).click();
  await page.getByLabel('Transport Mode', { exact: true }).fill('Road');
  await page.getByLabel('Vehicle Number', { exact: true }).fill('KL 01 AB 1234');
  await expect(page.getByText('₹1,180.00', { exact: true }).first()).toBeVisible();
  const draftResponse = page.waitForResponse(response => response.url().includes('/templates/billing/preview'));
  await page.getByRole('button', { name: 'Print Draft' }).click();
  const draft = await (await draftResponse).json();
  expect(draft.html).toContain('KL 01 AB 1234');
  expect(draft.html).toContain('1180.00');
  const historical = await saveInvoice(page);
  const issuingToken = await page.evaluate(() => localStorage.getItem('shopmanager_token'));
  const print = await page.request.get(`/api/invoices/${historical.id}/html?template_type=a4`, {
    headers: { Authorization: `Bearer ${issuingToken}` },
  });
  expect(await print.text()).toContain('KL 01 AB 1234');
  expect(await print.text()).toContain('staging-owner');

  await openSettings(page);
  await page.getByRole('button', { name: 'Duplicate active configuration' }).click();
  await page.getByRole('button', { name: 'Add profile', exact: true }).click();
  await page.getByLabel('Profile name 1').fill('Local Offer');
  await page.getByRole('button', { name: 'Add product rate', exact: true }).click();
  await page.getByLabel('Product for profile rate', { exact: true }).selectOption({ label: 'Staging tea (₹100)' });
  await page.getByLabel('Rate (₹)').fill('88');
  await page.getByRole('button', { name: 'Duplicate profile', exact: true }).click();
  await page.getByLabel('Profile name 2').fill('Outside Market');
  await page.getByLabel('Rate (₹)').nth(1).fill('94');
  await page.getByLabel('Default pricing profile').selectOption({ label: 'Local Offer' });
  await activate(page);

  const cashier = await browser.newPage({ baseURL: process.env.STARTUP_BASE_URL });
  await cashier.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await signIn(cashier, 'staging-cashier');
  await openSettings(cashier);
  await expect(cashier.getByText(/An authorized billing administrator/)).toBeVisible();
  const cashierToken = await cashier.evaluate(() => localStorage.getItem('shopmanager_token'));
  const cashierHeaders = { Authorization: `Bearer ${cashierToken}` };
  expect((await cashier.request.get('/api/v2/billing/pricing', { headers: cashierHeaders })).status()).toBe(403);
  expect((await cashier.request.get('/api/backup/export', { headers: cashierHeaders })).status()).toBe(403);
  await openSale(cashier);
  await enterCatalogItem(cashier, 'Staging tea', '10');
  const profile = cashier.getByLabel('Pricing profile');
  await expect(profile.locator('option:checked')).toHaveText('Local Offer');
  await expect(cashier.getByText('₹1,038.40', { exact: true }).first()).toBeVisible();
  const [restrictedProfile] = await profile.selectOption({ label: 'Outside Market' });
  await expect(cashier.getByText(/Outside Market · ₹94/)).toBeVisible();
  await expect(cashier.getByText('₹1,109.20', { exact: true }).first()).toBeVisible();
  await profile.selectOption({ label: 'Local Offer' });
  await expect(cashier.getByText(/Local Offer · ₹88/)).toBeVisible();
  await expect(cashier.getByText('₹1,038.40', { exact: true }).first()).toBeVisible();
  await enterCatalogItem(cashier, 'Staging coffee', '1');
  await expect(cashier.getByText(/Catalog fallback · ₹50/)).toBeVisible();
  await expect(cashier.getByText('₹1,097.40', { exact: true }).first()).toBeVisible();

  const ownerToken = await page.evaluate(() => localStorage.getItem('shopmanager_token'));
  const ownerHeaders = { Authorization: `Bearer ${ownerToken}` };
  const products = await (await page.request.get('/api/products', { headers: ownerHeaders })).json();
  const tea = products.find((product: { name: string }) => product.name === 'Staging tea');
  const quoteData = { checkout_attempt_id: crypto.randomUUID(), cart_revision: 1, invoice_date: '2026-12-15', payment_method: 'cash',
    supply: 'store', walkin_name: 'Staging quote', items: [{ id: crypto.randomUUID(), product_id: tea.id, qty: 10 }] };
  const override = { ...quoteData, items: [{ ...quoteData.items[0], override: { rate: { amount: '85', basis: 'exclusive' }, reason: 'Approved staging example' } }] };
  expect((await cashier.request.post('/api/v2/invoice-quotes', { headers: cashierHeaders, data: override })).status()).toBe(422);
  const authorized = await page.request.post('/api/v2/invoice-quotes', { headers: ownerHeaders, data: override });
  expect(authorized.ok()).toBe(true);
  expect((await authorized.json()).breakdown.total).toBe('1003.00');

  await page.getByRole('button', { name: 'Duplicate active configuration' }).click();
  await page.getByLabel('When a profile has no product rate').selectOption('block');
  await page.getByLabel('Who can select this profile').nth(1).selectOption('administrators');
  await page.getByRole('button', { name: 'Advanced view' }).click();
  await expect(page.getByText('Multiply the pre-tax unit rate by quantity.')).toBeVisible();
  await page.getByLabel('Pre-tax line discount method').selectOption('pre_tax_percentage');
  await page.getByLabel('Line discount (%)').fill('5');
  await page.getByLabel('Test rate source').selectOption('manual');
  await page.getByLabel('Test item description').fill('Manual delivery example');
  await page.getByLabel('Test unit rate (₹)').fill('100');
  await page.getByLabel('Test GST (%)').fill('18');
  await page.getByLabel('Test place of supply').fill('27');
  await page.getByRole('button', { name: 'Preview test invoice' }).click();
  await expect(page.getByText('₹17.10 IGST')).toBeVisible();
  await page.getByLabel('Test rate source').selectOption('catalog');
  await page.getByLabel('Test place of supply').clear();
  await page.getByRole('combobox', { name: 'Test product', exact: true }).selectOption({ label: 'Staging tea' });
  await page.getByLabel('Test quantity').fill('10');
  await page.getByLabel('Test pricing profile').selectOption({ label: 'Local Offer' });
  await page.getByRole('button', { name: 'Preview test invoice' }).click();
  await expect(page.getByText('₹1038.40 payable')).toBeVisible();
  await expect(page.getByText('₹986.48 payable')).toBeVisible();
  await page.getByLabel('Line discount (%)').fill('10');
  await page.getByRole('button', { name: 'Preview test invoice' }).click();
  await expect(page.getByText('₹934.56 payable')).toBeVisible();
  await expect(page.getByText('₹71.28 CGST · ₹71.28 SGST')).toBeVisible();
  await page.getByRole('region', { name: 'Test a bill' }).screenshot({ path: test.info().outputPath('owner-calculation.png') });
  await activate(page);

  await cashier.reload();
  await expect(cashier.getByText(/The selected profile has no rate for this product/)).toBeVisible();
  await expect(cashier.getByRole('button', { name: 'Save Invoice', exact: true })).toBeDisabled();
  const deniedSelection = await cashier.request.post('/api/v2/invoice-quotes', { headers: cashierHeaders, data: { ...quoteData, profile_id: restrictedProfile } });
  expect(deniedSelection.status()).toBe(422);
  await cashier.close();

  await openSale(page);
  await enterCatalogItem(page, 'Staging tea', '10');
  await page.getByLabel('Pricing profile').selectOption({ label: 'Local Offer' });
  await expect(page.getByText('₹934.56', { exact: true }).first()).toBeVisible();
  await page.getByRole('button', { name: 'Thermal Receipt', exact: true }).click();
  await expect(page.getByText('₹934.56', { exact: true }).first()).toBeVisible();
  const issued = await saveInvoice(page);
  expect([issued.total, issued.subtotal, issued.cgst, issued.sgst, issued.discount_total]).toEqual([934.56, 792, 71.28, 71.28, 88]);
  expect(issued.items[0].applied_rate).toBe('88');
  const token = await page.evaluate(() => localStorage.getItem('shopmanager_token'));
  const headers = { Authorization: `Bearer ${token}` };
  const exact = await page.request.get(`/api/v2/invoices/${issued.id}`, { headers });
  expect(exact.ok()).toBe(true);
  expect((await exact.json()).total).toBe('934.56');
  for (const type of ['a4', 'thermal']) {
    const print = await page.request.get(`/api/invoices/${issued.id}/html?template_type=${type}`, { headers });
    expect(print.ok()).toBe(true);
    expect(await print.text()).toContain('934.56');
  }
  const product = await page.request.get(`/api/products/${issued.items[0].product_id}`, { headers });
  expect((await product.json()).stock).toBe(process.env.STOCK_TRACKING_ENABLED === 'true' ? 9980 : 10000);
  const older = await page.request.get(`/api/invoices/${historical.id}`, { headers });
  expect((await older.json()).total).toBe(1180);
  await page.goto('/products');
  const inventoryRow = page.getByRole('row').filter({ hasText: 'Staging tea' });
  await expect(inventoryRow.getByText('9980 pcs', { exact: true })).toBeVisible();
  await page.goto('/history');
  await expect(page.getByRole('cell', { name: '1180.00', exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: '934.56', exact: true })).toBeVisible();
  await page.goto('/reports');
  await page.getByRole('button', { name: /GST Reports/ }).click();
  await expect(page.getByText('Original Taxable Value', { exact: true })).toBeVisible();
  await expect(page.getByText(/^₹1,?792\.00$/, { exact: true }).first()).toBeVisible();
  const backup = await page.request.get('/api/backup/export', { headers });
  expect(backup.ok()).toBe(true);
  expect((await backup.json()).metadata.backup_version).toBe('3.0');
  const restore = await page.request.post('/api/backup/import', { headers, multipart: {
    file: { name: 'staging-p09.json', mimeType: 'application/json', buffer: await backup.body() },
  } });
  expect(restore.ok(), await restore.text()).toBe(true);
  await openSettings(page);
  await page.getByRole('button', { name: 'Restore as draft' }).nth(1).click();
  await expect(page.getByText(/Earlier settings copied to a new draft/)).toBeVisible();
  await expect(page.getByLabel('Pre-tax line discount method')).toHaveValue('none');
  await expect(page.getByRole('button', { name: 'Save draft', exact: true })).toBeEnabled();
  await page.setViewportSize({ width: 430, height: 900 });
  await expect(page.getByLabel('Settings section')).toHaveValue('pricing');
  await expect(page.getByLabel('Pricing configuration')).toBeVisible();
  await expect.poll(() => page.getByLabel('Pricing configuration').evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
});

test('the restarted staging app retains the policy, invoices and Billing Health evidence', async ({ page }) => {
  test.skip(!acceptance || process.env.BILLING_PERSISTENCE !== '1', 'Restart the passing P07–P09 acceptance database first');
  await signIn(page, 'staging-owner');
  await openSettings(page);
  await expect(page.getByText('Active line discount 10%')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Restore as draft' })).toHaveCount(2);
  await page.goto('/history');
  await expect(page.getByRole('cell', { name: '1180.00', exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: '934.56', exact: true })).toBeVisible();
  await openSale(page);
  await enterCatalogItem(page, 'Staging tea', '10');
  await page.getByLabel('Pricing profile').selectOption({ label: 'Local Offer' });
  await expect(page.getByText('₹934.56', { exact: true }).first()).toBeVisible();
  await page.goto('/monitor/');
  await page.getByLabel('Shop Manager username').fill('staging-owner');
  await page.getByLabel('Shop Manager password').fill(password);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('link', { name: 'Billing Health', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Billing Health', exact: true })).toBeVisible();
  await expect(page.getByText('billing.sale_committed', { exact: true }).first()).toBeVisible();
});

test('an earlier approved revision is reactivated through a newly approved draft', async ({ page }) => {
  test.skip(!acceptance || process.env.BILLING_RESTORE_TEST !== '1', 'Run after the P07–P09 and restart scenarios');
  await signIn(page, 'staging-owner');
  await openSettings(page);
  await page.getByRole('button', { name: 'Restore as draft' }).nth(1).click();
  await page.getByLabel('Test product').selectOption({ label: 'Staging tea' });
  await page.getByLabel('Test quantity').fill('10');
  await page.getByLabel('Test pricing profile').selectOption({ label: 'Local Offer' });
  await page.getByRole('button', { name: 'Preview test invoice' }).click();
  await expect(page.getByText('₹934.56 payable')).toBeVisible();
  await expect(page.getByText('₹1038.40 payable')).toBeVisible();
  await activate(page);
  await openSale(page);
  await enterCatalogItem(page, 'Staging tea', '10');
  await page.getByLabel('Pricing profile').selectOption({ label: 'Local Offer' });
  await expect(page.getByText('₹1,038.40', { exact: true }).first()).toBeVisible();
  await page.goto('/history');
  await expect(page.getByRole('cell', { name: '934.56', exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: '1180.00', exact: true })).toBeVisible();
});
