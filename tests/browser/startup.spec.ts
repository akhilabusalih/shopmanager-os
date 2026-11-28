import { test, expect } from '@playwright/test';
import { mockStartupApi, installStartupProbe } from '../startup-fixture.mjs';

test.beforeEach(async ({page}) => {
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
});

test('HTML feedback is visible before delayed application scripts or styles', async ({page}) => {
  await page.route(/\/(src|node_modules|assets)\/.*\.(tsx?|jsx?|css)(\?.*)?$/, async route => {
    await new Promise(resolve => setTimeout(resolve, 2000));
    if (!page.isClosed()) await route.continue();
  });
  await page.goto('/', {waitUntil:'commit'});
  await expect(page.locator('#startup-shell')).toBeVisible({timeout:1000});
  await expect(page.locator('#startup-message')).toContainText('Starting your shop workspace');
  await expect(page.locator('#root')).toBeEmpty();
});

test('authenticated startup has two API requests and preserves reload', async ({page}) => {
  await installStartupProbe(page);
  const calls = await mockStartupApi(page);
  await page.goto('/');
  await expect(page.getByText("Today's Sales", {exact:true})).toBeVisible();
  expect(calls).toEqual(['/auth/bootstrap', '/analytics/dashboard']);
  await expect(page.locator('#startup-shell')).toBeHidden();
  await page.reload();
  await expect(page.getByText("Today's Sales", {exact:true})).toBeVisible();
  expect(calls).toEqual(['/auth/bootstrap', '/analytics/dashboard', '/auth/bootstrap', '/analytics/dashboard']);
});

test('slow authentication shows a real stage and no protected UI', async ({page}) => {
  await installStartupProbe(page);
  const calls = await mockStartupApi(page, {pathDelays:{'/auth/bootstrap':1800}});
  await page.goto('/');
  await expect(page.locator('#startup-message')).toContainText('Restoring operator session');
  await expect(page.getByText("Today's Sales", {exact:true})).toHaveCount(0);
  expect(calls).toEqual(['/auth/bootstrap']);
  await expect(page.getByText("Today's Sales", {exact:true})).toBeVisible();
});

test('bootstrap failure has recovery and retry succeeds', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {failPath:'/auth/bootstrap'});
  await page.goto('/');
  await expect(page.getByRole('button', {name:'Retry Connection'})).toBeVisible();
  await expect(page.getByText("Today's Sales", {exact:true})).toHaveCount(0);
  await page.unroute('**/api/**');
  await mockStartupApi(page);
  await page.getByRole('button', {name:'Retry Connection'}).click();
  await expect(page.getByText("Today's Sales", {exact:true})).toBeVisible();
});

test('hung bootstrap shows slow feedback then a bounded timeout with retry', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {neverPath:'/auth/bootstrap'});
  await page.goto('/');
  await expect(page.locator('#startup-slow')).toBeVisible({timeout:9500});
  await expect(page.getByRole('button', {name:'Retry Connection'})).toBeVisible({timeout:4000});
  await expect(page.getByRole('alert')).toContainText('taking too long');
});

test('dashboard data has its own loading state and failure recovery', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {failPath:'/analytics/dashboard', pathDelays:{'/analytics/dashboard':1500}});
  await page.goto('/');
  await expect(page.getByText('Loading sales summary and recent invoices…')).toBeVisible();
  await expect(page.getByText('No invoices yet', {exact:true})).toHaveCount(0);
  await expect(page.getByRole('button', {name:'Retry dashboard'})).toBeVisible();
  await page.unroute('**/api/**');
  await mockStartupApi(page);
  await page.getByRole('button', {name:'Retry dashboard'}).click();
  await expect(page.getByText("Today's Sales", {exact:true})).toBeVisible();
});

test('locked startup does not fetch dashboard or render protected route', async ({page}) => {
  await installStartupProbe(page);
  const calls = await mockStartupApi(page, {session:'locked'});
  await page.goto('/products');
  await expect(page.getByRole('heading', {name:'Session Locked'})).toBeVisible();
  expect(calls).toEqual(['/auth/bootstrap']);
  await expect(page.locator('#startup-shell')).toBeHidden();
});

test('expired session goes to full sign-in without dashboard requests', async ({page}) => {
  await installStartupProbe(page);
  const calls = await mockStartupApi(page, {session:'expired'});
  await page.goto('/');
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole('heading', {name:'Operator Sign In'})).toBeVisible();
  expect(calls).toEqual(['/auth/bootstrap']);
});

test('new shop routes to onboarding without an extra setup request', async ({page}) => {
  const calls = await mockStartupApi(page, {session:'setup'});
  await page.goto('/');
  await expect(page).toHaveURL(/\/onboarding$/);
  await expect(page.locator('#startup-shell')).toBeHidden();
  expect(calls).toEqual(['/auth/bootstrap']);
});

test('slow optional fonts cannot block application startup', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page);
  await page.unroute(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/);
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, async route => {
    await new Promise(resolve => setTimeout(resolve, 5000));
    if (!page.isClosed()) await route.abort();
  });
  await page.goto('/', {waitUntil:'domcontentloaded'});
  await expect(page.getByText("Today's Sales", {exact:true})).toBeVisible({timeout:2500});
});

test('missing application entry shows an HTML reload action', async ({page}) => {
  await page.route(/\/(src\/main\.tsx|assets\/index-[^/]+\.js)(\?.*)?$/, route => route.abort());
  await page.goto('/', {waitUntil:'domcontentloaded'});
  await expect(page.locator('#startup-message')).toContainText('Unable to load the application');
  await expect(page.locator('#startup-reload')).toBeVisible();
});

test('failed application styles have an HTML recovery action', async ({page}) => {
  await page.route(/\/(src\/styles\/index\.css|assets\/index-[^/]+\.css)(\?.*)?$/, route => route.abort());
  await page.goto('/', {waitUntil:'domcontentloaded'});
  await expect(page.locator('#startup-message')).toContainText('Unable to load the application');
  await expect(page.locator('#startup-reload')).toBeVisible();
});

test('failed initial route chunk has a readable recovery screen', async ({page}) => {
  await page.route(/\/(src\/app\/pages\/Dashboard\.tsx|assets\/Dashboard-[^/]+\.js)(\?.*)?$/, route => route.abort());
  await page.goto('/', {waitUntil:'domcontentloaded'});
  await expect(page.getByRole('heading', {name:'Unable to load this screen'})).toBeVisible();
  await expect(page.getByRole('button', {name:'Reload application'})).toBeVisible();
  await expect(page.locator('#startup-shell')).toBeHidden();
});

test('network refusal provides recovery without erasing the saved session', async ({page}) => {
  await installStartupProbe(page);
  await page.route('**/api/**', route => route.abort('connectionrefused'));
  await page.goto('/');
  await expect(page.getByRole('button', {name:'Retry Connection'})).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('shopmanager_token'))).toBe('browser-test-token');
});

test('JavaScript-disabled browsers receive an explanation instead of an endless spinner', async ({browser, baseURL}) => {
  const context = await browser.newContext({javaScriptEnabled:false});
  const page = await context.newPage();
  await page.route('https://fonts.googleapis.com/**', route => route.abort());
  await page.goto(baseURL!);
  await expect(page.locator('noscript p')).toBeVisible();
  await expect(page.locator('noscript p')).toContainText('ShopManager OS needs JavaScript.');
  await expect(page.locator('#startup-shell')).toBeHidden();
  await context.close();
});

test('first-run preparation starts real requests without a timed progress simulation', async ({page}) => {
  const calls = await mockStartupApi(page, {session:'setup', pathDelays:{'/auth/setup':800}});
  await page.goto('/');
  await page.getByRole('button', {name:'Get Started'}).click();
  await page.getByPlaceholder('admin', {exact:true}).fill('operator');
  await page.locator('input[type=password]').fill('passcode');
  await page.getByRole('button', {name:'Continue', exact:true}).click();
  await page.getByPlaceholder('e.g. Krishna General Stores').fill('Test Shop');
  await page.getByPlaceholder('e.g. Rajesh Kumar').fill('Test Owner');
  await page.getByPlaceholder('e.g. +91 98765 43210').fill('9876543210');
  await page.getByRole('button', {name:'Continue', exact:true}).click();
  await expect(page.getByRole('heading', {name:'Language Support'})).toBeVisible();
  await page.getByRole('button', {name:'Continue', exact:true}).click();
  await expect.poll(() => calls.includes('/auth/setup'), {timeout:2000}).toBe(true);
  await expect(page.getByText('Creating operator account...')).toBeVisible();
  await expect(page.getByRole('heading', {name:'Save your recovery key'})).toBeVisible();
});

test('hung dashboard request times out while module navigation remains available', async ({page}) => {
  await installStartupProbe(page);
  await mockStartupApi(page, {neverPath:'/analytics/dashboard'});
  await page.goto('/');
  await expect(page.getByRole('button', {name:'Primary Billing Create invoices, receipts and manage billing'})).toBeVisible();
  await expect(page.getByRole('button', {name:'Retry dashboard'})).toBeVisible({timeout:12000});
  await expect(page.getByRole('alert')).toContainText('taking too long');
});
