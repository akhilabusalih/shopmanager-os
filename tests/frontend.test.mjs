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
