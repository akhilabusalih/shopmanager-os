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
  id: string;
  name: string;
  hsn: string;
  price: number;
  stock: number;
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

export function computeItemTotals(item: InvoiceItem) {
  const round = (v: number) => Math.round((v + Number.EPSILON) * 100) / 100;
  const taxable = round(item.qty * item.rate);
  const gstAmount = taxable * (item.gstRate / 100);
  const cgst = round(gstAmount / 2);
  const sgst = cgst;
  return { taxable, cgst, sgst, amount: round(taxable + cgst + sgst) };
}

export function computeInvoiceTotals(items: InvoiceItem[], interstate = false) {
  let totalTaxable = 0;
  let totalCGST = 0;
  let totalSGST = 0;
  for (const item of items) {
    const t = computeItemTotals(item);
    totalTaxable += t.taxable;
    totalCGST += t.cgst;
    totalSGST += t.sgst;
  }
  return { totalTaxable, totalCGST: interstate ? 0 : totalCGST, totalSGST: interstate ? 0 : totalSGST, totalIGST: interstate ? totalCGST + totalSGST : 0, grandTotal: Math.round((totalTaxable + totalCGST + totalSGST) * 100) / 100 };
}
