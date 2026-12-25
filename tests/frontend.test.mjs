import test from 'node:test';
import assert from 'node:assert/strict';
import { computeInvoiceTotals, computeItemTotals } from '../src/app/components/billing/billingTypes.ts';
import { listItems, fetchApi, allInvoices, ApiError } from '../src/lib/api.ts';

globalThis.localStorage = {getItem: () => null, setItem: () => {}, removeItem: () => {}};
globalThis.window = {dispatchEvent: () => {}};

test('customer and product arrays are accepted alongside paginated invoices', () => {
  assert.deepEqual(listItems([{id: '1'}]), [{id: '1'}]);
  assert.deepEqual(listItems({items: [{id: '1'}]}), [{id: '1'}]);
});
test('rounded invoice components agree and interstate tax is isolated', () => {
  const item = {id:'1', description:'test', hsn:'1234', qty:1, rate:0.5, unit:'pcs', gstRate:18};
  const line = computeItemTotals(item);
  assert.equal(line.amount, 0.6);
  const invoice = computeInvoiceTotals([item], true);
  assert.equal(invoice.totalCGST, 0);
  assert.equal(invoice.totalSGST, 0);
  assert.equal(invoice.totalIGST, 0.1);
  assert.equal(invoice.grandTotal, 0.6);
});
test('legacy cart rounds the taxable base and GST halves independently', () => {
  const item = {id:'1', description:'Paper', hsn:'4819', qty:1, rate:100.055, unit:'pcs', gstRate:18};
  assert.deepEqual(computeItemTotals(item), {taxable:100.06, cgst:9, sgst:9, amount:118.06});
  const taxableTie = {...item, rate:0.055};
  assert.deepEqual(computeItemTotals(taxableTie), {taxable:0.06, cgst:0, sgst:0, amount:0.06});
  assert.equal(computeInvoiceTotals([item, taxableTie], true).grandTotal, 118.12);
});
test('plain-text HTTP errors preserve the error body', async () => {
  globalThis.fetch = async () => new Response('Server failed', {status:500});
  await assert.rejects(fetchApi('/test'), e => e instanceof ApiError && e.message === 'Server failed');
});
test('validation details become readable field messages', async () => {
  globalThis.fetch = async () => Response.json({detail:[{loc:['body','phone'],msg:'Too short'}]}, {status:422});
  await assert.rejects(fetchApi('/test'), /body.phone: Too short/);
});
test('reports load every invoice page', async () => {
  let calls = 0;
  globalThis.fetch = async () => { calls++; return Response.json({items: [{id:String(calls)}], total_pages:3}); };
  assert.equal((await allInvoices()).length, 3);
  assert.equal(calls, 3);
});

test('incorrect unlock passcode does not trigger session expiry interception', async () => {
  let token = 'locked-token';
  const events = [];
  globalThis.localStorage = {getItem: () => token, setItem: () => {}, removeItem: () => {token = null;}};
  globalThis.window = {dispatchEvent: event => events.push(event.type)};
  globalThis.fetch = async () => Response.json({error:'Incorrect passcode'}, {status:403});
  await assert.rejects(fetchApi('/auth/unlock', {method:'POST', body:{password:'wrong'}}), /Incorrect passcode/);
  assert.equal(token, 'locked-token');
  assert.deepEqual(events, []);
});

test('locked API response requests the lock screen without destroying the token', async () => {
  let token = 'locked-token';
  const events = [];
  globalThis.localStorage = {getItem: () => token, setItem: () => {}, removeItem: () => {token = null;}};
  globalThis.window = {dispatchEvent: event => events.push(event.type)};
  globalThis.fetch = async () => Response.json({detail:'Session is locked'}, {status:423});
  await assert.rejects(fetchApi('/products'), e => e.status === 423);
  assert.equal(token, 'locked-token');
  assert.deepEqual(events, ['shopmanager-session-locked']);
});

test('late 401 from an old token cannot sign out a newer login', async () => {
  let token = 'old-token', finish;
  const events = [];
  globalThis.localStorage = {getItem: () => token, setItem: () => {}, removeItem: () => {token = null;}};
  globalThis.window = {dispatchEvent: event => events.push(event.type)};
  globalThis.fetch = () => new Promise(resolve => {finish = resolve;});
  const pending = fetchApi('/products');
  token = 'new-token';
  finish(Response.json({detail:'Expired'}, {status:401}));
  await assert.rejects(pending);
  assert.equal(token, 'new-token');
  assert.deepEqual(events, []);
});

test('startup timeout aborts the request without discarding the current session', async () => {
  let token = 'valid-token';
  globalThis.localStorage = {getItem: () => token, setItem: () => {}, removeItem: () => {token = null;}};
  globalThis.fetch = async (_url, {signal}) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), {once:true});
  });
  await assert.rejects(fetchApi('/auth/bootstrap', {timeoutMs:10}), e => e.isConnectionError && /taking too long/.test(e.message));
  assert.equal(token, 'valid-token');
});
