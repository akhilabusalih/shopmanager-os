import { expect, test, type Page } from '@playwright/test';
import { installStartupProbe, mockStartupApi } from '../startup-fixture.mjs';

async function openDashboard(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect(page.getByText("Today's Sales", { exact: true })).toBeVisible({ timeout: 20_000 });
}

test.beforeEach(async ({ page }) => {
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await installStartupProbe(page);
});

test('dashboard and module routes share the same sidebar, header, and toast host', async ({ page }) => {
  const calls = await mockStartupApi(page, { delay: 0 });
  await page.route(/\/api\/customers(?:\?.*)?$/, route =>
    route.fulfill({ json: { items: [], total: 0, total_pages: 0 } }));
  await page.route('**/api/invoices/next-number', route =>
    route.fulfill({ json: { invoice_no: 'INV-001' } }));
  await openDashboard(page);

  const sidebar = page.locator('#root > div > aside');
  const header = page.locator('#root > div > div > header');
  const toaster = page.locator('#root > div > section[aria-live="polite"]');
  const shell = {
    sidebar: await sidebar.elementHandle(),
    header: await header.elementHandle(),
    toaster: await toaster.elementHandle(),
  };
  const expectSameShell = async (active: string) => {
    await expect(sidebar.getByRole('button', { name: active, exact: true })).toHaveAttribute('aria-current', 'page');
    await expect(sidebar.locator('[aria-current="page"]')).toHaveCount(1);
    expect(await page.evaluate(({ sidebar, header, toaster }) =>
      sidebar === document.querySelector('#root > div > aside') &&
      header === document.querySelector('#root > div > div > header') &&
      toaster === document.querySelector('#root > div > section[aria-live="polite"]'), shell)).toBe(true);
  };

  const width = await sidebar.evaluate(element => element.getBoundingClientRect().width);
  const edge = await sidebar.locator('.cursor-col-resize').boundingBox();
  expect(edge).not.toBeNull();
  await page.mouse.move(edge!.x + 1, edge!.y + 60);
  await page.mouse.down();
  await page.mouse.move(280, edge!.y + 60);
  await page.mouse.up();
  expect(await sidebar.evaluate(element => element.getBoundingClientRect().width)).toBeGreaterThan(width);

  const modules = [
    [/^Customers Manage/, '/customers', 'Customers'],
    [/^Primary Billing Create/, '/billing', 'Billing'],
    [/^Products Manage/, '/products', 'Inventory'],
    [/^Invoice History View/, '/history', 'Invoice History'],
    [/^Reports Sales/, '/reports', 'Reports'],
    [/^Settings Configure/, '/settings', 'Settings'],
  ] as const;
  const main = page.getByRole('main');
  await expectSameShell('Dashboard');
  for (const [card, path, active] of modules) {
    await main.getByRole('button', { name: card }).click();
    await expect(page).toHaveURL(new RegExp(path + '$'));
    await expectSameShell(active);
    await sidebar.getByRole('button', { name: 'Dashboard' }).click();
    await expectSameShell('Dashboard');
    await expect(main.getByRole('heading', { name: 'Modules' })).toBeVisible();
    expect(await sidebar.evaluate(element => element.getBoundingClientRect().width)).toBe(280);
  }
  expect(calls.filter(path => path === '/auth/bootstrap')).toHaveLength(1);

  const palette = page.getByPlaceholder('Search customers, products, invoices, or navigate...');
  await header.getByRole('button', { name: /Search customers, products, invoices/ }).click();
  await expect(palette).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(palette).toBeHidden();
  await page.keyboard.press('Control+k');
  await expect(palette).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(palette).toBeHidden();

  await header.getByTitle('Power').click();
  await expect(page.getByRole('button', { name: /Lock Session/ })).toBeVisible();
  await expect(page.getByRole('button', { name: /Shut Down System/ })).toBeVisible();
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(page.getByRole('button', { name: /Lock Session/ })).toBeHidden();
});

test('dashboard keeps populated invoice and stock details and their original actions', async ({ page }) => {
  await mockStartupApi(page, { delay: 0 });
  await page.route('**/api/analytics/dashboard', route =>
    route.fulfill({ json: {
      today: { total_revenue: 240, total_invoices: 2 },
      all_time: { total_revenue: 620, total_invoices: 4, customer_count: 3 },
      low_stock_count: 2,
      recent_invoices: [
        { id: 'paid', invoice_no: 'INV-101', customer_name: 'Sample Customer', invoice_date: '2026-11-29', total: 180, status: 'Paid' },
        { id: 'draft', invoice_no: 'INV-102', customer_name: null, invoice_date: '2026-11-28', total: 60, status: 'Draft' },
      ],
      shop: { businessName: 'Fixture Paper Shop', ownerName: 'Casey Operator' },
    } }));
  await openDashboard(page);

  const main = page.getByRole('main');
  await expect(main.getByText('Fixture Paper Shop')).toBeVisible();
  await expect(main.getByRole('heading', { name: /Good (morning|afternoon|evening), Casey/ })).toBeVisible();
  for (const value of ['₹240', '₹620', '2 invoices', '4 invoices total', 'in database', '2 products need restocking']) {
    await expect(main.getByText(value, { exact: true })).toBeVisible();
  }
  const recent = main.locator('section').filter({ has: page.getByRole('heading', { name: 'Recent Invoices' }) });
  for (const value of ['INV-101', 'Sample Customer', '₹180', 'Paid', 'INV-102', 'Walk-In', '₹60', 'Draft']) {
    await expect(recent.getByText(value, { exact: true })).toBeVisible();
  }
  await recent.getByText('INV-101').click();
  await expect(page).toHaveURL(/\/history$/);
  const dashboard = page.getByRole('navigation').getByRole('button', { name: 'Dashboard' });
  await dashboard.click();
  await recent.getByRole('button', { name: 'View All' }).click();
  await expect(page).toHaveURL(/\/history$/);
  await dashboard.click();
  await main.getByText('Low Stock Alert').click();
  await expect(page).toHaveURL(/\/products$/);
});

test('both New Invoice actions, the empty invoice action, and the other quick actions still navigate', async ({ page }) => {
  await mockStartupApi(page, { delay: 0 });
  await page.route(/\/api\/customers(?:\?.*)?$/, route => route.fulfill({ json: [] }));
  await page.route('**/api/invoices/next-number', route =>
    route.fulfill({ json: { invoice_no: 'INV-001' } }));
  await openDashboard(page);

  const main = page.getByRole('main');
  const quickActions = main.locator('section').filter({ has: page.getByRole('heading', { name: 'Quick Actions' }) });
  const dashboard = page.getByRole('navigation').getByRole('button', { name: 'Dashboard' });
  await expect(main.getByText('No invoices yet', { exact: true })).toBeVisible();
  for (const [action, path] of [
    [main.getByRole('button', { name: 'New Invoice', exact: true }).first(), '/billing'],
    [quickActions.getByRole('button', { name: 'New Invoice' }), '/billing'],
    [quickActions.getByRole('button', { name: 'Add Customer' }), '/customers'],
    [quickActions.getByRole('button', { name: 'Add Product' }), '/products'],
    [main.getByRole('button', { name: 'Create First Invoice' }), '/billing'],
  ] as const) {
    await action.click();
    await expect(page).toHaveURL(new RegExp(path + '$'));
    await dashboard.click();
    await expect(main.getByRole('heading', { name: 'Quick Actions' })).toBeVisible();
  }
});
