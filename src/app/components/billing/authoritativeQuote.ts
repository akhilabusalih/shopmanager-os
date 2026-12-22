import { useEffect, useRef, useState } from "react";
import { ApiError, fetchApi } from "../../../lib/api";
import type { InvoiceItem } from "./billingTypes";

export type PriceBasis = "exclusive" | "inclusive";
export type PriceOverride = { amount: string; basis: PriceBasis; reason: string };
export type Supply = "store" | "customer_delivery";
export type BillingReadinessIssue = "release_disabled" | "policy_missing" | "policy_incomplete" | "replica_set_required"
  | "primary_required" | "seller_state_required" | "owner_required";
export type CheckoutStatus = {
  active: boolean; profiles: { id: string; name: string }[]; can_override?: boolean; can_configure?: boolean;
  default_profile_id?: string | null;
  can_enter_manual_rate?: boolean; checkout_blocked?: boolean; issues?: BillingReadinessIssue[]; unverified_products?: number | null;
};

type QuoteLine = {
  id: string; rate: string; taxable_amt: string; total_amt: string; gst_rate: string;
  calculation: { discount: string; pricing: {
    rate: { amount: string; basis: PriceBasis };
    source: "catalog" | "profile" | "catalog_fallback" | "manual" | "override";
    profile_name: string | null; prior_rate: { amount: string; basis: PriceBasis } | null;
  } };
};

export type QuoteBreakdown = {
  subtotal: string; cgst: string; sgst: string; igst: string; total: string; items: QuoteLine[];
  amount_in_words: string;
  calculation: { discount_total: string; tax_context: { place_of_supply: string } };
};

type Quote = { quote_ref: string; expires_at?: string; breakdown: QuoteBreakdown };

export function useCheckoutStatus(readiness = false) {
  const [status, setStatus] = useState<CheckoutStatus>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    fetchApi(`/v2/billing/status${readiness ? "?readiness=true" : ""}`, { signal: controller.signal, timeoutMs: 5000 })
      .then(setStatus)
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        if (failure instanceof ApiError && failure.status === 404 && !readiness) setStatus({ active: false, profiles: [] });
        else setError(failure instanceof Error ? failure.message : "Billing status could not be loaded.");
      });
    return () => controller.abort();
  }, [readiness, retry]);
  return { status, error, retry: () => { setError(""); setRetry(count => count + 1); } };
}

export function useAuthoritativeQuote(input: string | null, operation?: string) {
  const [response, setResponse] = useState<{ key: string; quote?: Quote; error?: string }>();
  const prior = useRef<{ operation?: string; quote: Quote }>();
  const [retry, setRetry] = useState(0);
  const key = input ? `${retry}:${input}` : "";
  useEffect(() => {
    if (!input) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      fetchApi("/v2/invoice-quotes", { method: "POST", body: JSON.parse(input), signal: controller.signal, timeoutMs: 5000, operation })
        .then((quote: Quote) => {
          if (controller.signal.aborted) return;
          prior.current = { operation, quote };
          setResponse({ key, quote });
        })
        .catch((failure: unknown) => {
          if (!controller.signal.aborted) setResponse({ key, error: failure instanceof Error ? failure.message : "Quote unavailable." });
        });
    }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [input, key, operation]);
  const current = response?.key === key ? response : undefined;
  useEffect(() => {
    if (!current?.quote?.expires_at) return;
    const expires = Date.parse(current.quote.expires_at);
    const timer = setTimeout(() => setResponse({ key, error: "This quote expired. Get a fresh quote before saving." }),
      Math.max(0, expires - Date.now()));
    return () => clearTimeout(timer);
  }, [current?.quote?.expires_at, key]);
  const expired = current?.quote?.expires_at && Date.parse(current.quote.expires_at) <= Date.now();
  return { quote: expired ? undefined : current?.quote, error: expired ? "This quote expired. Get a fresh quote before saving." : current?.error,
    stalePayable: input && prior.current?.operation === operation ? prior.current?.quote.breakdown.total : undefined,
    refresh: () => setRetry(count => count + 1) };
}

export function quoteTotals(quote: QuoteBreakdown) {
  return {
    totalTaxable: Number(quote.subtotal), totalCGST: Number(quote.cgst), totalSGST: Number(quote.sgst),
    totalIGST: Number(quote.igst), grandTotal: Number(quote.total), discount: Number(quote.calculation.discount_total),
    amountInWords: quote.amount_in_words,
  };
}

export function quoteItems(items: InvoiceItem[], quote?: QuoteBreakdown) {
  const quoted = new Map(quote?.items.map(line => [line.id, line]));
  return items.map(item => {
    const line = quoted.get(item.id);
    return line ? { ...item, rate: Number(line.rate), gstRate: Number(line.gst_rate), quoted: line.calculation.pricing,
      amounts: { taxable: Number(line.taxable_amt), amount: Number(line.total_amt) } } : item;
  });
}
