import test from 'node:test';
import assert from 'node:assert/strict';
import { createSessionController, sessionDestination } from '../src/lib/session.ts';

function storage() {
  const values = new Map();
  return {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key)};
}
const error = (status, message) => Object.assign(new Error(message), {status});

function fixture({startup = false} = {}) {
  const local = storage(), tab = storage(), calls = [];
  let state = 'active';
  const request = async (path, options) => {
    calls.push(path);
    if (state === 'expired' || state === 'revoked') throw error(401, 'Session expired or revoked');
    if (path === '/auth/bootstrap') return {needs_setup:false, valid:true, locked:state === 'locked', user:{username:'grandpa'}, settings: state === 'locked' ? null : {security:{requirePasswordOnStartup:startup}}};
    if (path === '/settings') return {settings:{security:{requirePasswordOnStartup:startup}}};
    if (path === '/auth/lock') { state = 'locked'; return {}; }
    if (path === '/auth/logout') { state = 'revoked'; return {}; }
    if (path === '/auth/unlock') {
      if (options.body.password !== 'correct') throw error(403, 'Incorrect passcode');
      state = 'active'; return {valid:true, locked:false, user:{username:'grandpa'}};
    }
    throw new Error('Unexpected request: ' + path);
  };
  const session = createSessionController(request, local, tab);
  session.completeLogin({access_token:'original-session-token', user:{username:'grandpa'}});
  return {session, local, tab, calls, request, setState: value => {state = value;}};
}

test('unlock authenticates the route guard synchronously and preserves the original session', async () => {
  const {session, local, calls} = fixture();
  await session.lock('/billing?draft=1');
  assert.equal(sessionDestination(session.getSnapshot().status, '/billing'), '/lock');
  const destination = await session.unlock('correct');
  assert.equal(destination, '/billing?draft=1');
  assert.equal(sessionDestination(session.getSnapshot().status, destination), null);
  assert.equal(local.getItem('shopmanager_token'), 'original-session-token');
  assert.equal(calls.includes('/auth/login'), false);
});

test('incorrect passcode stays locked, retains the token and supports retry', async () => {
  const {session, local} = fixture();
  await session.lock('/reports');
  await assert.rejects(session.unlock('wrong'), /Incorrect passcode/);
  assert.equal(session.getSnapshot().status, 'locked');
  assert.equal(local.getItem('shopmanager_token'), 'original-session-token');
  assert.equal(await session.unlock('correct'), '/reports');
});

test('expired session routes to full sign-in rather than another unlock attempt', async () => {
  const {session, local, setState} = fixture();
  await session.lock('/billing');
  setState('expired');
  await assert.rejects(session.unlock('correct'));
  assert.equal(local.getItem('shopmanager_token'), null);
  assert.equal(sessionDestination(session.getSnapshot().status, '/lock'), '/login');
});

test('repeated lock/unlock cycles and startup policy do not bounce to sign-in', async () => {
  const {session, local} = fixture({startup:true});
  for (let count = 0; count < 3; count++) {
    await session.lock('/products');
    await session.unlock('correct');
    await session.initialize();
    assert.equal(session.getSnapshot().status, 'authenticated');
    assert.equal(local.getItem('shopmanager_token'), 'original-session-token');
  }
});

test('locked reload remains locked even if the browser flag was removed', async () => {
  const {session, local, tab, request} = fixture();
  await session.lock('/reports');
  local.removeItem('shopmanager_locked');
  const reloaded = createSessionController(request, local, tab);
  await reloaded.initialize();
  assert.equal(reloaded.getSnapshot().status, 'locked');
  assert.equal(sessionDestination(reloaded.getSnapshot().status, '/'), '/lock');
});

test('explicit logout revokes remotely, clears local state and cannot unlock', async () => {
  const {session, local, tab, calls} = fixture();
  await session.lock('/billing');
  await session.logout();
  assert.ok(calls.includes('/auth/logout'));
  assert.equal(local.getItem('shopmanager_token'), null);
  assert.equal(local.getItem('shopmanager_locked'), null);
  assert.equal(tab.getItem('startup_authenticated'), null);
  await assert.rejects(session.unlock('correct'), /Session ended/);
  assert.equal(sessionDestination(session.getSnapshot().status, '/billing'), '/login');
});

test('stale startup validation cannot undo a newer lock', async () => {
  const local = storage(), tab = storage();
  let finish;
  const request = async path => path === '/auth/bootstrap'
    ? await new Promise(resolve => {finish = resolve;}) : {};
  const session = createSessionController(request, local, tab);
  session.completeLogin({access_token:'token', user:{username:'grandpa'}});
  const checking = session.initialize();
  await session.lock('/billing');
  finish({valid:true, locked:false, user:{username:'grandpa'}, settings:{security:{}}});
  await checking;
  assert.equal(session.getSnapshot().status, 'locked');
});

test('fresh browser session still respects requirePasswordOnStartup', async () => {
  const {local, request} = fixture({startup:true});
  const freshTab = storage();
  const session = createSessionController(request, local, freshTab);
  await session.initialize();
  assert.equal(session.getSnapshot().status, 'anonymous');
});

test('bootstrap alone determines first-run setup for anonymous startup', async () => {
  const calls = [];
  const session = createSessionController(async path => {calls.push(path); return {needs_setup:true};}, storage(), storage());
  await session.initialize();
  assert.equal(session.getSnapshot().status, 'anonymous');
  assert.equal(sessionDestination('anonymous', '/', '/', session.getSnapshot().needsSetup), '/onboarding');
  assert.deepEqual(calls, ['/auth/bootstrap']);
});

test('failed bootstrap retains the token and never grants protected access', async () => {
  const local = storage(), tab = storage();
  local.setItem('shopmanager_token', 'valid-token');
  const session = createSessionController(async () => {throw error(503, 'Unavailable');}, local, tab);
  await assert.rejects(session.initialize(), /Unavailable/);
  assert.equal(session.getSnapshot().status, 'checking');
  assert.equal(local.getItem('shopmanager_token'), 'valid-token');
});
