import { expect, test } from '@playwright/test';

const fixtureToken = process.env.BILLING_STAGING_TEST_TOKEN;

test('Settings shows when the Billing & Pricing editor is unavailable', async ({ page }) => {
  test.skip(!fixtureToken, 'Requires an isolated running staging app with billing fixtures');
  await page.addInitScript(token => localStorage.setItem('shopmanager_token', token!), fixtureToken);
  let statusRequests = 0;
  await page.route('**/api/v2/billing/status?readiness=true', async route => {
    statusRequests += 1;
    if (statusRequests === 1) return route.fulfill({ status: 503, json: { detail: 'Unavailable' } });
    return route.fulfill({ json: { active: false, profiles: [], issues: ['replica_set_required', 'policy_missing'] } });
  });

  await page.goto('/settings', { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: 'Billing & Pricing', exact: true }).click();
  await expect(page.getByText('Could not check whether Billing & Pricing is available.')).toBeVisible();
  await page.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(page.getByText(/MongoDB is running standalone/)).toBeVisible();
  await expect(page.getByText(/No baseline pricing and calculation policy/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Duplicate active configuration' })).toHaveCount(0);

  await page.unroute('**/api/v2/billing/status?readiness=true');
  await page.route('**/api/v2/billing/status?readiness=true', route => route.fulfill({
    json: { active: true, profiles: [], can_override: false },
  }));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: 'Billing & Pricing', exact: true }).click();
  await expect(page.getByText(/An authorized billing administrator/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Duplicate active configuration' })).toHaveCount(0);
});

test('an owner configures a rate and calculation stage, then the cashier recovers the committed sale', async ({ page }) => {
  test.skip(!fixtureToken, 'Requires an isolated running staging app with billing fixtures');
  test.setTimeout(90000);

  await page.addInitScript(token => {
    localStorage.setItem('shopmanager_token', token!);
  }, fixtureToken);
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await page.goto('/billing', { waitUntil: 'domcontentloaded' });
  await expect(page.getByLabel('Pricing profile')).toHaveValue('');
  await page.getByRole('button', { name: 'Walk-In', exact: true }).press('Enter');
  await page.getByPlaceholder('Walk-in customer name').fill('Earlier customer');
  await page.getByPlaceholder('Product / Service description').focus();
  await page.getByPlaceholder(/Search by name or HSN/).fill('Staging tea');
  await page.getByPlaceholder(/Search by name or HSN/).press('Enter');
  await expect(page.getByText('₹106.20', { exact: true })).toHaveCount(4);
  const first = page.waitForResponse(response => response.url().endsWith('/api/v2/invoices') && response.status() === 201);
  await page.getByRole('button', { name: 'Save Invoice', exact: true }).press('Enter');
  const earlier = (await (await first).json()).invoice;
  await expect(page.getByText(`Invoice ${earlier.invoice_no} saved successfully`)).toBeVisible();

  let savedId = '';
  await page.route('**/api/v2/invoices', async route => {
    const response = await route.fetch();
    if (response.status() === 201) {
      savedId = (await response.json()).invoice.id;
      await route.abort();
    } else await route.fulfill({ response });
  });

  await page.goto('/settings', { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: 'Billing & Pricing', exact: true }).click();
  if (process.env.BILLING_STAGING_CATALOG_BASIS === '1') {
    await page.getByText('Verify a catalog price basis', { exact: true }).click();
    await page.getByLabel('Catalog product to verify').selectOption({ label: 'Staging unverified tea' });
    await page.getByRole('button', { name: 'Compare price bases' }).click();
    const basisReview = page.locator('details').filter({ hasText: 'Verify a catalog price basis' });
    await expect(basisReview.getByText('₹106.20 payable', { exact: true })).toBeVisible();
    await expect(basisReview.getByText('₹90.00 payable', { exact: true })).toBeVisible();
    await basisReview.getByRole('radio', { name: /GST included in the catalog price/ }).check();
    await page.getByRole('button', { name: 'Confirm price basis' }).click();
    await expect(basisReview.getByText('Price basis confirmed. GST included in the catalog price.')).toBeVisible();
  }
  await page.getByRole('button', { name: 'Duplicate active configuration' }).click();
  await page.getByLabel('Rate (₹)').fill('94');
  await page.getByLabel('Line discount (%)').fill('5');
  await page.getByLabel('Test product').selectOption({ label: 'Staging tea' });
  await page.getByLabel('Test quantity').fill('10');
  await page.getByLabel('Test pricing profile').selectOption({ label: 'Market' });
  await page.getByRole('button', { name: 'Preview test invoice' }).click();
  await expect(page.getByText('₹1053.74 payable')).toBeVisible();
  await page.getByRole('button', { name: 'Save draft', exact: true }).click();
  await page.getByRole('button', { name: 'Preview and review changes' }).click();
  await expect(page.getByText('₹93.46 payable')).toBeVisible();
  await expect(page.getByText('₹105.38 payable')).toBeVisible();
  await expect(page.getByText('₹934.56 payable')).toBeVisible();
  await expect(page.getByText('₹1053.74 payable')).toBeVisible();
  await page.getByRole('button', { name: 'Approve reviewed configuration' }).click();
  await page.getByRole('button', { name: 'Activate approved configuration' }).click();
  await expect(page.getByText('Billing and pricing configuration activated for new quotes.')).toBeVisible();

  await page.goto('/billing', { waitUntil: 'domcontentloaded' });
  await expect(page.getByLabel('Pricing profile')).toBeVisible();
  await page.getByRole('button', { name: 'Walk-In', exact: true }).press('Enter');
  await page.getByPlaceholder('Walk-in customer name').fill('Staging customer');
  await expect(page.getByPlaceholder('Product / Service description')).toHaveCount(1);
  await page.getByPlaceholder('Product / Service description').focus();
  await page.getByPlaceholder(/Search by name or HSN/).fill('Staging tea');
  await page.getByPlaceholder(/Search by name or HSN/).press('Enter');
  await expect(page.getByRole('spinbutton', { name: 'Quantity for line 1' })).toBeFocused();
  await page.getByRole('spinbutton', { name: 'Quantity for line 1' }).fill('10');
  await page.getByLabel('Pricing profile').selectOption({ label: 'Market' });
  await expect(page.getByText(/Market · ₹94/)).toBeVisible();
  await expect(page.getByText('₹1,053.74', { exact: true })).toHaveCount(4);
  await page.getByRole('button', { name: 'Thermal Receipt', exact: true }).click();
  await expect(page.getByText('₹1,053.74', { exact: true })).toHaveCount(4);
  await page.getByRole('button', { name: 'Save Invoice', exact: true }).press('Enter');
  await expect.poll(() => savedId).not.toBe('');
  await expect(page.getByRole('button', { name: 'Check previous save' })).toBeVisible();

  const newSession = await page.context().newPage();
  await newSession.goto('/billing', { waitUntil: 'domcontentloaded' });
  await expect(newSession.getByRole('button', { name: 'Check status', exact: true })).toBeVisible();
  await newSession.close();

  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('button', { name: 'Save Invoice', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Check previous save' }).press('Enter');
  await expect(page.getByText(/saved\. Reprint it from Invoice History/)).toBeVisible();

  const headers = { Authorization: `Bearer ${fixtureToken}` };
  const printed = await page.request.get(`/api/invoices/${savedId}/html`, { headers });
  expect(printed.ok()).toBe(true);
  expect(await printed.text()).toContain('1053.74');
  expect(await printed.text()).toContain('Indian Rupees One Thousand Fifty Three and Seventy Four Paise Only');
  const list = await page.request.get('/api/invoices', { headers });
  const savedInvoices = (await list.json()).items;
  const issued = savedInvoices.find((invoice: { id: string }) => invoice.id === savedId);
  expect(issued.total).toBe(1053.74);
  expect(issued.discount_total).toBe(47);
  expect(issued.items[0].applied_rate).toBe('94');
  expect(issued.calculation_revision_id).not.toBe(earlier.calculation_revision_id);
  expect(savedInvoices.find((invoice: { id: string }) => invoice.id === earlier.id).total).toBe(106.2);
  const exported = await page.request.get('/api/backup/export', { headers });
  expect((await exported.json()).metadata.backup_version).toBe('3.0');
  const restored = await page.request.post('/api/backup/import', { headers, multipart: {
    file: { name: 'staging-billing.json', mimeType: 'application/json', buffer: await exported.body() },
  } });
  expect(restored.ok(), await restored.text()).toBe(true);
  expect(await (await page.request.get(`/api/invoices/${savedId}/html`, { headers })).text()).toBe(await printed.text());
  await page.goto('/settings', { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: 'Billing & Pricing', exact: true }).click();
  await page.getByRole('button', { name: 'Open revision' }).first().click();
  await expect(page.getByText('₹1053.74 payable')).toBeVisible();
  const oldRestored = await page.request.get(`/api/invoices/${earlier.id}`, { headers });
  expect((await oldRestored.json()).total).toBe(106.2);
  await page.goto('/history', { waitUntil: 'domcontentloaded' });
  const issuedRow = page.getByRole('row').filter({ hasText: issued.invoice_no });
  await issuedRow.getByTitle('View Invoice').click();
  await expect(page.getByText('Pre-tax discount included', { exact: true })).toBeVisible();
  await expect(page.getByText('₹1053.74', { exact: true })).toHaveCount(2);
  const csv = await page.request.get('/api/invoices/export', { headers });
  expect(await csv.text()).toContain('1053.74,47.00,matched');
  await page.goto('/reports', { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: /GST Reports/ }).click();
  await expect(page.getByText('Original Taxable Value', { exact: true })).toBeVisible();
  await expect(page.getByText('₹983.00', { exact: true }).first()).toBeVisible();
  if (process.env.BILLING_STAGING_C13 === '1') {
    await expect(page.getByRole('heading', { name: 'Historical amounts without original line allocation' })).toBeVisible();
    await expect(page.getByText(/taxable ₹100.00.*IGST ₹18.00/)).toBeVisible();
    await expect(page.getByText(/CGST · Reconstructed · 1 lines · ₹9.00/)).toBeVisible();
  }
});

test('the approved C03 and C14 amounts are consistent despite stale browser GST settings', async ({ page }) => {
  test.skip(!fixtureToken || process.env.BILLING_STAGING_BASELINE !== '1', 'Requires the isolated baseline-policy fixture');
  await page.addInitScript(token => localStorage.setItem('shopmanager_token', token!), fixtureToken);
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await page.goto('/billing', { waitUntil: 'domcontentloaded' });
  await expect(page.getByLabel('Pricing profile')).toBeVisible();
  await page.evaluate(() => {
    localStorage.setItem('shopmanager_shop_data', JSON.stringify({ gst: { stateCode: '27' } }));
    localStorage.setItem('shopmanager_settings', JSON.stringify({ gst: { stateCode: '27' } }));
  });
  await page.getByPlaceholder('Search by name, phone or GSTIN').fill('Staging local customer');
  await page.getByRole('button', { name: /Staging local customer/ }).click();
  await page.getByPlaceholder('Product / Service description').focus();
  await page.getByPlaceholder(/Search by name or HSN/).fill('Staging tea');
  await page.getByPlaceholder(/Search by name or HSN/).press('Enter');
  await expect(page.getByText('₹118.06', { exact: true })).toHaveCount(4);
  await expect(page.getByText('₹9.00', { exact: true })).toHaveCount(4);
  await page.getByRole('button', { name: 'Thermal Receipt', exact: true }).click();
  await expect(page.getByText('₹118.06', { exact: true })).toHaveCount(4);
  await expect(page.getByText('₹9.00', { exact: true })).toHaveCount(4);

  const completed = page.waitForResponse(response => response.url().endsWith('/api/v2/invoices') && response.status() === 201);
  await page.getByRole('button', { name: 'Save Invoice' }).press('Enter');
  const { invoice } = await (await completed).json();
  expect([invoice.subtotal, invoice.cgst, invoice.sgst, invoice.igst, invoice.total]).toEqual([100.06, 9, 9, 0, 118.06]);
  const headers = { Authorization: `Bearer ${fixtureToken}` };
  for (const template of ['a4', 'thermal']) {
    const html = await page.request.get(`/api/invoices/${invoice.id}/html?template_type=${template}`, { headers });
    expect(html.ok()).toBe(true);
    const rendered = await html.text();
    expect(rendered).toContain('118.06');
    expect(rendered).toMatch(/CGST[^\n]*9\.00/);
    expect(rendered).toMatch(/SGST[^\n]*9\.00/);
  }
});
