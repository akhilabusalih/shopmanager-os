export type CustomerMode = "existing" | "walkin";
export type OutputMode = "a4" | "thermal";
export type PaymentMethod = "cash" | "upi" | "bank" | "credit";
import type { PriceOverride, QuoteBreakdown } from "./authoritativeQuote";

export interface Customer {
  id: string;
  name: string;
  phone: string;
  email?: string;
  address?: string;
  city?: string;
  state?: string;
  stateCode?: string;
  pincode?: string;
  gstin?: string | null;
}

export interface Product {
  code?: string;
  id: string;
  name: string;
  hsn: string;
  price: number;
  unit?: string;
  gstRate?: number;
}

export interface InvoiceItem {
  id: string;
  productId?: string;
  description: string;
  hsn: string;
  qty: number;
  unit: string;
  rate: number;
  gstRate: number;
  override?: PriceOverride;
  quoted?: QuoteBreakdown["items"][number]["calculation"]["pricing"];
  amounts?: { taxable: number; amount: number };
}

export interface InvoiceDetails {
  invoiceNo: string;
  invoiceDate: string;
  placeOfSupply: string;
  supplyDateTime: string;
  transportMode: string;
  vehicleNumber: string;
}

function decimalParts(value: number) {
  const [decimal, exponent = "0"] = String(value).split("e");
  const [whole, fraction = ""] = decimal.split(".");
  const scale = fraction.length - Number(exponent);
  const digits = BigInt(whole + fraction);
  return scale < 0 ? [digits * 10n ** BigInt(-scale), 1n] : [digits, 10n ** BigInt(scale)];
}

function roundHalfUp(numerator: bigint, denominator: bigint) {
  return (numerator + denominator / 2n) / denominator;
}

function linePaise(item: InvoiceItem) {
  if (![item.qty, item.rate, item.gstRate].every(value => Number.isFinite(value) && value >= 0)) {
    return { taxable: 0n, taxHalf: 0n };
  }
  const [quantity, quantityScale] = decimalParts(item.qty);
  const [rate, rateScale] = decimalParts(item.rate);
  const [gst, gstScale] = decimalParts(item.gstRate);
  const base = quantity * rate;
  const scale = quantityScale * rateScale;
  // The server rounds taxable value and each GST half independently from the original base.
  return { taxable: roundHalfUp(base * 100n, scale), taxHalf: roundHalfUp(base * gst, scale * gstScale * 2n) };
}

export function computeItemTotals(item: InvoiceItem) {
  const { taxable, taxHalf } = linePaise(item);
  const component = Number(taxHalf) / 100;
  return { taxable: Number(taxable) / 100, cgst: component, sgst: component, amount: Number(taxable + 2n * taxHalf) / 100 };
}

export function computeInvoiceTotals(items: InvoiceItem[], interstate = false) {
  let taxable = 0n;
  let taxHalf = 0n;
  for (const item of items) {
    const amounts = linePaise(item);
    taxable += amounts.taxable;
    taxHalf += amounts.taxHalf;
  }
  const component = Number(taxHalf) / 100;
  return {
    totalTaxable: Number(taxable) / 100, totalCGST: interstate ? 0 : component, totalSGST: interstate ? 0 : component,
    totalIGST: interstate ? Number(2n * taxHalf) / 100 : 0, grandTotal: Number(taxable + 2n * taxHalf) / 100,
  };
}
