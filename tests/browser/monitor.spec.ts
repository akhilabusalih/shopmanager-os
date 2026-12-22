import { randomBytes, scryptSync } from 'node:crypto';
import { spawn, type ChildProcess } from 'node:child_process';
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises';
import { gzipSync } from 'node:zlib';
import { createServer } from 'node:net';
import path from 'node:path';
import { expect, test } from '@playwright/test';

test('the frontend monitor address redirects to the standalone dashboard', async ({ request }) => {
  const target = process.env.SHOP_MONITOR_DEV_TARGET || 'http://127.0.0.1:8765';
  for (const path of ['/monitor', '/monitor/']) {
    const response = await request.get(path, {maxRedirects: 0});
    expect(response.status()).toBe(302);
    expect(response.headers().location).toBe(new URL('/monitor/', target).href);
  }
});

test('standalone monitoring serves authenticated real telemetry with POS and MongoDB offline', async ({ page }) => {
  const python = process.env.MONITOR_TEST_PYTHON;
  test.skip(!python, 'Set MONITOR_TEST_PYTHON to the project Python executable');
  const parent = path.resolve('test-results', 'monitor-browser');
  await mkdir(parent, { recursive: true });
  const root = await mkdtemp(path.join(parent, 'isolated-'));
  await mkdir(path.join(root, 'state'));
  const salt = randomBytes(24);
  const password = 'monitor-browser-fixture-passphrase';
  await writeFile(path.join(root, 'state', 'administrator.json'), JSON.stringify({
    salt: salt.toString('hex'), hash: scryptSync(password, salt, 64).toString('hex'), generation: 'browser-test',
  }));
  const archivedAt = Date.now() / 1000 - 86400;
  const day = new Date(archivedAt * 1000).toISOString().slice(0, 10).replaceAll('-', '');
  const archiveId = `${day}-${'1'.repeat(20)}-${'a'.repeat(32)}`;
  const archivePath = path.join(root, 'logs', 'backend', 'error');
  await mkdir(archivePath, {recursive: true});
  await writeFile(path.join(archivePath, `${archiveId}.jsonl.gz`), gzipSync(JSON.stringify({
    schema: 1, id: 'b'.repeat(32), operation: 'c'.repeat(32), at: archivedAt, producer: 'backend',
    category: 'business', level: 'ERROR', module: 'backend.fixture', event: 'fixture.archived_error',
  }) + '\n'));
  const socket = createServer();
  await new Promise<void>(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = (socket.address() as {port:number}).port;
  await new Promise<void>((resolve, reject) => socket.close(error => error ? reject(error) : resolve()));
  const url = `http://127.0.0.1:${port}`;
  let child: ChildProcess | undefined;
  try {
    child = spawn(python!, ['-m', 'backend.monitoring', 'serve'], {
      windowsHide: true, stdio: 'ignore',
      env: {...process.env, SHOP_MONITOR_HOME: root, SHOP_MONITOR_PORT: String(port),
        SHOP_MONITOR_BACKEND_PORT: '29998', SHOP_MONITOR_MONGO_URI: 'mongodb://127.0.0.1:29997',
        SHOP_MONITOR_MONGO_DATABASE: 'isolated', SHOP_MONITOR_ORIGINS: 'http://127.0.0.1:5193'},
    });
    await expect.poll(async () => (await fetch(url + '/monitor/').catch(() => null))?.status, {timeout: 10000}).toBe(200);
    await page.goto(url + '/monitor/');
    await expect(page.getByLabel('Shop Manager username')).toBeVisible();
    await expect(page.getByLabel('Shop Manager password')).toBeVisible();
    await page.getByRole('button', {name:'Use offline monitoring password'}).click();
    await page.getByLabel('Offline monitoring password').fill(password);
    await page.getByRole('button', { name: 'Sign in' }).click();
    await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible();
    await expect(page.getByText('Backend API', { exact:true })).toBeVisible();
    await page.getByRole('link', {name:'Billing Health', exact:true}).click();
    await expect(page.getByRole('heading', {name:'Billing Health', exact:true})).toBeVisible();
    await expect(page.getByText('Waiting for an observation', {exact:true})).toBeVisible();
    await page.getByRole('link', {name:'Last 6 h', exact:true}).click();
    await expect(page.getByRole('heading', {name:'Transaction and lifecycle counts', exact:true})).toBeVisible();
    const response = await fetch(url + '/__shop_telemetry', { method: 'POST',
      headers: {'Content-Type':'application/json', Origin:'http://127.0.0.1:5193'},
      body: JSON.stringify({events:[{name:'frontend.entry_failed',stage:'html'}]}),
    });
    expect(response.status).toBe(204);
    await page.getByRole('link', {name:'Logs'}).click();
    await expect(page.getByText('Application entry failed', { exact:true })).toBeVisible({timeout: 8000});
    await page.getByRole('link', {name:'Retained files', exact:true}).click();
    await page.getByRole('link', {name:archiveId}).click();
    await expect(page.getByText('fixture.archived_error', {exact:true})).toBeVisible();
    await page.getByText('Details', {exact:true}).click();
    await page.getByRole('link', {name:'Find operation in this file'}).click();
    await expect(page.getByLabel('Operation or request ID')).toHaveValue('c'.repeat(32));
    await page.getByRole('link', {name:'Database'}).click();
    await expect(page.getByText('Disconnected', {exact:true})).toBeVisible();
    await page.getByRole('button', {name:'Sign out'}).click();
    await expect(page.getByRole('heading', {name:'Sign in to monitoring'})).toBeVisible();
  } finally {
    if (child?.pid && child.exitCode === null) {
      // Windows Python virtual environments may use a launcher with a child process.
      if (process.platform === 'win32') {
        const terminator = spawn('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], {windowsHide: true});
        await new Promise(resolve => terminator.once('exit', resolve));
      } else child.kill();
    }
  }
});
