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

test('dashboard and module routes share the headerless shell and sidebar power controls', async ({ page }) => {
  const calls = await mockStartupApi(page, { delay: 0 });
  await page.route(/\/api\/customers(?:\?.*)?$/, route =>
    route.fulfill({ json: { items: [], total: 0, total_pages: 0 } }));
  await page.route('**/api/invoices/next-number', route =>
    route.fulfill({ json: { invoice_no: 'INV-001' } }));
  await openDashboard(page);

  const sidebar = page.locator('#root > div > aside');
  const toaster = page.locator('#root > div > section[aria-live="polite"]');
  const shell = {
    sidebar: await sidebar.elementHandle(),
    toaster: await toaster.elementHandle(),
  };
  const expectSameShell = async (active: string) => {
    await expect(sidebar.getByRole('button', { name: active, exact: true })).toHaveAttribute('aria-current', 'page');
    await expect(sidebar.locator('[aria-current="page"]')).toHaveCount(1);
    await expect(page.getByRole('banner')).toHaveCount(0);
    expect(await page.evaluate(({ sidebar, toaster }) =>
      sidebar === document.querySelector('#root > div > aside') &&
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
  await sidebar.getByRole('button', { name: 'Analytics', exact: true }).click();
  await expect(page).toHaveURL(new RegExp('/analytics$'));
  await expectSameShell('Analytics');
  expect(calls.filter(path => path === '/auth/bootstrap')).toHaveLength(1);

  await expect(page.getByRole('button', { name: /Search customers, products, invoices/ })).toHaveCount(0);
  for (const modifier of [{ ctrlKey: true }, { metaKey: true }]) {
    expect(await page.evaluate(keys =>
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', cancelable: true, ...keys })), modifier)).toBe(true);
  }

  const power = sidebar.getByRole('button', { name: 'Power', exact: true });
  const options = page.getByRole('dialog', { name: 'Power options' });
  expect((await power.boundingBox())!.y).toBeLessThan((await sidebar.getByRole('button', { name: 'Settings' }).boundingBox())!.y);
  await power.click();
  await expect(options.getByRole('button', { name: /Lock Session/ })).toBeVisible();
  await options.getByRole('button', { name: /Shut Down System/ }).click();
  await expect(options.getByRole('heading', { name: 'Shut Down ShopManager OS?' })).toBeVisible();
  await options.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(options.getByRole('button', { name: /Lock Session/ })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(options).toHaveCount(0);
  await expect(power).toBeFocused();

  await page.setViewportSize({ width: 660, height: 730 });
  await expect(power).toBeInViewport();
  await power.click();
  await expect(options).toBeVisible();
  await options.getByRole('button', { name: 'Close power options' }).click();
  await expect(power).toBeFocused();

  let logouts = 0;
  await page.route('**/api/auth/logout', route => {
    logouts += 1;
    return route.fulfill({ json: { success: true } });
  });
  await power.click();
  await options.getByRole('button', { name: /Shut Down System/ }).click();
  expect(logouts).toBe(0);
  await options.getByRole('button', { name: 'Shut Down', exact: true }).click();
  await expect(page).toHaveURL(new RegExp('/login$'));
  expect(logouts).toBe(1);
});

test('dashboard keeps populated invoice and catalog navigation and their original actions', async ({ page }) => {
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
  for (const value of ['₹240', '₹620', '2 invoices', '4 invoices total', 'in database']) {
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
  await expect(main.getByText('Low Stock Alert')).toHaveCount(0);
  await main.getByRole('button', { name: /^Products Manage/ }).click();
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
