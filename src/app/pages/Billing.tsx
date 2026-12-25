import { operationId, reportEvent } from "../../lib/telemetry";
import { useState, useEffect, useRef } from "react";
import {
  Calculator, FileText, Printer, Save, X, Search, UserPlus,
  ChevronDown, ChevronUp, FileCheck,
  User, Phone, MapPin, Hash, Building2,
  Banknote, Smartphone, AlertCircle,
} from "lucide-react";
import { motion, AnimatePresence } from "motion/react";
import { toast } from "sonner";
import type {
  Customer, Product, InvoiceItem, InvoiceDetails,
  CustomerMode, OutputMode, PaymentMethod,
} from "../components/billing/billingTypes";
import { computeInvoiceTotals } from "../components/billing/billingTypes";
import { fmt, numberToWords, nextInvoiceNo, todayDate } from "../components/billing/billingUtils";
import { NewCustomerModal } from "../components/billing/NewCustomerModal";
import { CartItemEditor, CartLines, ProductCatalog } from "../components/billing/ProductTable";
import { ApiError, fetchApi, listItems, allInvoices, printInvoice, printInvoiceDocument } from "../../lib/api";
import { quoteItems, quoteTotals, useAuthoritativeQuote, useCheckoutStatus } from "../components/billing/authoritativeQuote";
import type { Supply } from "../components/billing/authoritativeQuote";

const SESSION_DRAFT = "shopmanager_checkout_draft";
const PENDING_CHECKOUT = "shopmanager_checkout_pending";
type SaleOutcome = { status: "processing" | "review" | "rejected" | "abandoned"; message?: string; checkout_attempt_id: string }
  | { status: "committed"; invoice: { id: string; invoice_no: string } };

function newItem(): InvoiceItem {
  const defaults = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").productDefaults || {};
  return { id: crypto.randomUUID(), description: "", hsn: "", qty: 1, unit: defaults.defaultUnit || "pcs", rate: 0, gstRate: defaults.defaultGSTRate ?? 18 };
}

const PAYMENT_OPTIONS = [
  { id: "cash", label: "Cash", icon: Banknote },
  { id: "upi", label: "UPI", icon: Smartphone },
] as const;
const FOOTER_BUTTON = "inline-flex items-center gap-1.5 whitespace-nowrap rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50";

export function Billing() {
  // ── Data ──────────────────────────────────────────────────────────────
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [products, setProducts] = useState<Product[]>([]);

  // ── Invoice state ──────────────────────────────────────────────────────
  const [outputMode, setOutputMode] = useState<OutputMode>("a4");
  const [customerMode, setCustomerMode] = useState<CustomerMode>("existing");
  const [details, setDetails] = useState<InvoiceDetails>({
    invoiceNo: "",
    invoiceDate: todayDate(),
    placeOfSupply: "",
    supplyDateTime: "",
    transportMode: "",
    vehicleNumber: "",
  });
  const [selectedCustomer, setSelectedCustomer] = useState<Customer | null>(null);
  const [walkinName, setWalkinName] = useState("");
  const [walkinPhone, setWalkinPhone] = useState("");
  const [items, setItems] = useState<InvoiceItem[]>([]);
  const [editor, setEditor] = useState<{ item: InvoiceItem; isNew: boolean }>();
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("cash");
  const [selectedProfileId, setProfileId] = useState<string>();
  const [supply, setSupply] = useState<Supply>("store");
  const [attemptId, setAttemptId] = useState(() => crypto.randomUUID());
  const [checkoutOperation, setCheckoutOperation] = useState(operationId);
  const [revision, setRevision] = useState(1);
  const [restored, setRestored] = useState(false);
  const [recovery, setRecovery] = useState<string | null>(() => sessionStorage.getItem(PENDING_CHECKOUT));
  const [recoveryMessage, setRecoveryMessage] = useState("");
  const [canAbandon, setCanAbandon] = useState(false);
  const [canResume, setCanResume] = useState(false);
  const [unresolved, setUnresolved] = useState<string[]>([]);
  const { status: checkout, error: checkoutError, retry: retryCheckout } = useCheckoutStatus();
  const profileId = selectedProfileId ?? checkout?.default_profile_id ?? "";
  const active = checkout?.active === true;

  // ── UI state ───────────────────────────────────────────────────────────
  const [showDetailsSection, setShowDetailsSection] = useState(false);
  const [customerSearch, setCustomerSearch] = useState("");
  const [showCustomerDrop, setShowCustomerDrop] = useState(false);
  const [showNewCustomer, setShowNewCustomer] = useState(false);
  const custSearchRef = useRef<HTMLDivElement>(null);
  const productSearchRef = useRef<HTMLInputElement>(null);
  const outputChosen = useRef(false);

  // ── Init & Backend Sync ───────────────────────────────────────────────
  const [loadErrors, setLoadErrors] = useState<string[]>([]);
  const [catalogReload, setCatalogReload] = useState(0);
  const [isSaving, setIsSaving] = useState(false);
  const [isPrinting, setIsPrinting] = useState(false);

  const loadNextNumber = async () => {
    try {
      const res = await fetchApi("/invoices/next-number");
      if (res?.next_invoice_number) {
        setDetails(d => ({ ...d, invoiceNo: res.next_invoice_number }));
      }
    } catch {
      setDetails(d => ({ ...d, invoiceNo: d.invoiceNo || nextInvoiceNo() }));
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    fetchApi("/settings", { signal: controller.signal, timeoutMs: 8000 }).then(result => {
      if (!outputChosen.current) setOutputMode(result.settings?.print?.defaultOutput === "thermal" ? "thermal" : "a4");
    }).catch(error => {
      if (!controller.signal.aborted) toast.error(error.message);
    });
    void loadNextNumber();

    // Restore draft if saved
    const savedDraft = sessionStorage.getItem(SESSION_DRAFT) ?? localStorage.getItem("shopmanager_billing_draft");
    if (savedDraft) {
      try {
        const draft = JSON.parse(savedDraft);
        if (draft.outputMode === "a4" || draft.outputMode === "thermal") {
          outputChosen.current = true;
          setOutputMode(draft.outputMode);
        }
        if (draft.customerMode) setCustomerMode(draft.customerMode);
        if (draft.selectedCustomer) setSelectedCustomer(draft.selectedCustomer);
        if (draft.walkinName) setWalkinName(draft.walkinName);
        if (draft.walkinPhone) setWalkinPhone(draft.walkinPhone);
        if (Array.isArray(draft.items)) {
          setItems(draft.items.filter((item: InvoiceItem) =>
            typeof item?.description === "string" && (item.description.trim() || item.productId || item.rate > 0)));
        }
        if (draft.paymentMethod) setPaymentMethod(draft.paymentMethod);
        if (draft.details) setDetails(d => ({ ...d, ...draft.details }));
        if (draft.attemptId) setAttemptId(draft.attemptId);
        if (draft.checkoutOperation) setCheckoutOperation(draft.checkoutOperation);
        if (draft.revision) setRevision(draft.revision);
        if (typeof draft.profileId === "string") setProfileId(draft.profileId);
        if (draft.supply) setSupply(draft.supply);
      } catch (e) {
        reportEvent("frontend.draft_failed");
      }
    }
    setRestored(true);
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal, timeoutMs: 8000 };
    const loadCustomers = fetchApi("/customers?per_page=100", options).then(response => {
      setCustomers(listItems(response).map(item => ({
        id: item.id, name: item.name, phone: item.phone, email: item.email || undefined,
        address: item.address, city: item.city || undefined, state: item.state, stateCode: item.state_code,
        pincode: item.pincode || undefined, gstin: item.gstin,
      })));
    });
    const loadProducts = fetchApi("/products?per_page=100", options).then(response => {
      setProducts(listItems(response).map(item => ({
        id: item.id, code: item.code, name: item.name, hsn: item.hsn, price: item.price,
        unit: item.unit || "pcs", gstRate: item.gst_rate ?? 18,
      })));
    });
    void Promise.allSettled([loadCustomers, loadProducts]).then(results => {
      if (!controller.signal.aborted) {
        setLoadErrors(["Customers", "Products"].filter((_, index) => results[index].status === "rejected"));
      }
    });
    return () => controller.abort();
  }, [catalogReload]);

  useEffect(() => {
    if (!active) return;
    fetchApi("/v2/checkout-attempts", { timeoutMs: 5000 })
      .then((rows: Array<{ checkout_attempt_id: string }>) => setUnresolved(rows.map(row => row.checkout_attempt_id)))
      .catch(() => {});
  }, [active]);

  const draft = { outputMode, customerMode, selectedCustomer, walkinName, walkinPhone, items, paymentMethod,
    details, profileId, supply, attemptId, revision, checkoutOperation };
  const sessionSnapshot = JSON.stringify(draft);
  useEffect(() => {
    if (!restored || !active) return;
    try { sessionStorage.setItem(SESSION_DRAFT, sessionSnapshot); }
    catch { reportEvent("frontend.draft_failed", {stage: "invoice"}); }
  }, [active, restored, sessionSnapshot]);

  // Close customer dropdown on outside click
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (custSearchRef.current && !custSearchRef.current.contains(e.target as Node)) {
        setShowCustomerDrop(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  // ── Computed ───────────────────────────────────────────────────────────
  const validLines = items.every(item => item.description.trim() && Number.isSafeInteger(item.qty) && item.qty > 0
    && Number.isFinite(item.rate) && item.rate >= 0 && Number.isFinite(item.gstRate) && item.gstRate >= 0 && item.gstRate <= 100);
  const readyToQuote = active && restored && !recovery && (customerMode === "walkin" ? walkinName.trim() : selectedCustomer)
    && items.length > 0 && validLines && items.every(item => (item.productId || (checkout?.can_enter_manual_rate ?? checkout?.can_override))
      && (!item.override || (checkout?.can_override && item.override.amount && item.override.reason.trim())));
  const transport = {
    transportation_mode: details.transportMode.trim() || null,
    vehicle_number: details.vehicleNumber.trim() || null,
    supply_datetime: details.supplyDateTime || null,
  };
  const quoteInput = readyToQuote ? JSON.stringify({
    ...transport,
    checkout_attempt_id: attemptId, cart_revision: revision, invoice_date: details.invoiceDate || todayDate(),
    payment_method: paymentMethod, supply, profile_id: profileId || null,
    ...(customerMode === "existing" ? { customer_id: selectedCustomer?.id } : { walkin_name: walkinName.trim(), walkin_phone: walkinPhone.trim() || null }),
    items: items.map(item => ({ id: item.id, qty: item.qty, ...(item.productId ? { product_id: item.productId,
      ...(item.override ? { override: { reason: item.override.reason, rate: { amount: item.override.amount, basis: item.override.basis } } } : {}) }
      : { manual: { description: item.description, hsn: item.hsn || "0000", unit: item.unit, rate: { amount: String(item.rate), basis: "exclusive" }, gst_percent: String(item.gstRate) } }) })),
  }) : null;
  const { quote, error: quoteError, stalePayable, refresh: refreshQuote } = useAuthoritativeQuote(quoteInput, checkoutOperation);
  const quotedTotals = quote ? quoteTotals(quote.breakdown) : undefined;
  const sellerState = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").gst?.stateCode ?? "32";
  const interstate = customerMode === "existing" && !!selectedCustomer?.stateCode && selectedCustomer.stateCode !== sellerState;
  const totals = active ? quotedTotals : computeInvoiceTotals(items, interstate);
  const displayedItems = active ? quoteItems(items, quote?.breakdown) : items;
  const supportedPayment = paymentMethod === "cash" || paymentMethod === "upi";
  const busy = isSaving || !!recovery;
  const checkoutBlockMessage = checkout?.issues?.includes("replica_set_required")
    ? "Invoice saving requires MongoDB configured as a replica set. Use Save Draft to keep this bill."
    : checkout?.issues?.includes("primary_required")
      ? "MongoDB has no writable primary for invoice saving. Use Save Draft to keep this bill."
      : "Invoice saving is temporarily unavailable. Check Settings → Billing & Pricing.";
  const canSave = !!checkout && !checkout.checkout_blocked && !busy && !editor && !isPrinting
    && items.length > 0 && validLines && supportedPayment && (!active || !!quote);
  const isUuid = (id?: string) => !!id && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id);
  const legacyDraft = {
    ...transport,
    invoice_date: details.invoiceDate || todayDate(),
    status: paymentMethod === "credit" ? "Credit" : "Paid",
    customer_id: customerMode === "existing" && isUuid(selectedCustomer?.id) ? selectedCustomer!.id : null,
    customer_name: customerMode === "walkin" ? walkinName : selectedCustomer?.name || "Walk-In",
    customer_phone: customerMode === "walkin" ? walkinPhone || null : selectedCustomer?.phone || null,
    customer_address: customerMode === "existing" ? selectedCustomer?.address || null : null,
    customer_gstin: customerMode === "existing" ? selectedCustomer?.gstin || null : null,
    customer_state: customerMode === "existing" ? selectedCustomer?.state || null : null,
    customer_state_code: customerMode === "existing" ? selectedCustomer?.stateCode || null : null,
    payment_method: paymentMethod,
    items: items.map(item => ({
      product_id: isUuid(item.productId) ? item.productId : null,
      description: item.description,
      hsn: item.hsn || "0000",
      qty: item.qty,
      unit: item.unit || "pcs",
      rate: item.rate,
      gst_rate: item.gstRate ?? 18,
    })),
  };
  const filteredCustomers = customers.filter(
    c =>
      (c.name ?? "").toLowerCase().includes(customerSearch.toLowerCase()) ||
      (c.phone ?? "").includes(customerSearch) ||
      (c.gstin ?? "").toLowerCase().includes(customerSearch.toLowerCase())
  );

  // ── Handlers ───────────────────────────────────────────────────────────
  const handleSelectCustomer = (c: Customer) => {
    setSelectedCustomer(c);
    setCustomerSearch("");
    setShowCustomerDrop(false);
    setDetails(d => ({ ...d, placeOfSupply: c.state || d.placeOfSupply }));
  };

  const handleNewCustomerCreated = (c: Customer) => {
    const updated = [...customers, c];
    setCustomers(updated);
    handleSelectCustomer(c);
  };

  const startProduct = (product: Product) => {
    const settings = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}");
    const gstRate = product.gstRate ?? 18;
    const legacyRate = settings.productDefaults?.priceIncludesGST
      ? Number((product.price / (1 + gstRate / 100)).toFixed(4)) : product.price;
    setEditor({ isNew: true, item: {
      ...newItem(), productId: product.id, description: product.name, hsn: product.hsn,
      rate: active ? 0 : legacyRate, unit: product.unit || "pcs", gstRate,
    } });
  };

  const closeEditor = () => {
    setEditor(undefined);
    productSearchRef.current?.focus();
  };

  const confirmItem = (item: InvoiceItem) => {
    if (!editor) return;
    const { quoted, amounts, ...line } = item;
    setItems(previous => editor.isNew ? [...previous, line] : previous.map(row => row.id === line.id ? line : row));
    closeEditor();
  };

  const clearInvoice = () => {
    setSelectedCustomer(null);
    setWalkinName("");
    setWalkinPhone("");
    setItems([]);
    setEditor(undefined);
    setPaymentMethod("cash");
    setAttemptId(crypto.randomUUID());
    setCheckoutOperation(operationId());
    setRevision(1);
    setProfileId(undefined);
    setSupply("store");
    setDetails(d => ({ ...d, invoiceDate: todayDate(), placeOfSupply: "", supplyDateTime: "", transportMode: "", vehicleNumber: "" }));
    try {
      localStorage.removeItem("shopmanager_billing_draft");
      sessionStorage.removeItem(SESSION_DRAFT);
    } catch {
      reportEvent("frontend.draft_failed", {stage: "invoice"});
    }
    loadNextNumber();
  };

  const handleClear = () => {
    clearInvoice();
    toast.info("Invoice cleared");
  };

  const validate = () => {
    const custOk = customerMode === "walkin" ? !!walkinName.trim() : !!selectedCustomer;
    if (!custOk) { toast.error("Please select or enter a customer"); return false; }
    if (!items.length || items.some(i => !i.description.trim())) { toast.error("Add at least one item with a description"); return false; }
    return true;
  };

  const handleSaveDraft = () => {
    const hasItems = items.some(i => i.description.trim() || i.rate > 0);
    const hasCustomer = customerMode === "walkin" ? !!walkinName.trim() : !!selectedCustomer;
    if (!hasItems && !hasCustomer) {
      toast.error("Add at least an item or customer before saving draft");
      return;
    }
    try {
      localStorage.setItem("shopmanager_billing_draft", sessionSnapshot);
      toast.success("Draft saved successfully");
    } catch { toast.error("Could not save this draft in browser storage."); }
  };

  const clearRecovery = () => {
    sessionStorage.removeItem(PENDING_CHECKOUT);
    sessionStorage.removeItem(`${SESSION_DRAFT}:submission`);
    setRecovery(null);
    setRecoveryMessage("");
    setCanAbandon(false);
    setCanResume(false);
  };

  const acknowledgeReceipt = (id: string) => {
    void fetchApi(`/v2/checkout-attempts/${id}/acknowledge`, { method: "POST", timeoutMs: 5000, operation: checkoutOperation })
      .catch(() => { /* The durable receipt remains available for the next sign-in. */ });
  };

  const resolveCheckout = async (id: string, action: "status" | "resume" | "abandon" = "status") => {
    setIsSaving(true);
    try {
      let result: SaleOutcome;
      try {
        const endpoint = `/v2/checkout-attempts/${id}`;
        result = await fetchApi(action === "status" ? endpoint : `${endpoint}/${action}`, {
          method: action === "status" ? "GET" : "POST", timeoutMs: 8000, operation: checkoutOperation,
        });
      } catch (error) {
        const saved = sessionStorage.getItem(`${SESSION_DRAFT}:submission`);
        if (!(error instanceof ApiError && error.status === 404 && id === recovery && saved)) throw error;
        if (action === "status") {
          setCanResume(true);
          setRecoveryMessage("The server has no record yet. Retry this checkout with the original confirmation or check again.");
          return;
        }
        if (action !== "resume") throw error;
        const submission = JSON.parse(saved);
        result = await fetchApi("/v2/invoices", { method: "POST", body: submission.body,
          headers: { "Idempotency-Key": submission.key }, timeoutMs: 8000, operation: checkoutOperation });
      }
      if (result.status === "committed") {
        clearRecovery();
        setUnresolved(rows => rows.filter(row => row !== id));
        if (id === attemptId) clearInvoice();
        toast.success(`Invoice ${result.invoice.invoice_no} saved. Reprint it from Invoice History.`);
        acknowledgeReceipt(id);
      } else if (result.status === "abandoned") {
        clearRecovery();
        setUnresolved(rows => rows.filter(row => row !== id));
        if (id === attemptId) clearInvoice();
        toast.success("Checkout closed. No invoice was issued.");
      } else if (result.status === "rejected") {
        clearRecovery();
        setUnresolved(rows => rows.filter(row => row !== id));
        if (id === attemptId) { setRevision(value => value + 1); refreshQuote(); }
        toast.error(result.message ?? "This checkout did not save. Review a fresh quote before retrying.");
      } else {
        setCanAbandon(result.status === "processing");
        setCanResume(result.status === "processing");
        setRecoveryMessage(result.status === "review" ? "This checkout was restored from backup. Reconcile it before taking payment again."
          : "The save result is still pending. Check this attempt again before taking payment.");
      }
    } catch (error) {
      if (error instanceof ApiError && error.data?.status === "rejected") {
        clearRecovery();
        if (id === attemptId) { setRevision(value => value + 1); refreshQuote(); }
        toast.error(error.message);
      } else setRecoveryMessage(error instanceof Error ? error.message : "Could not check the save result.");
    } finally { setIsSaving(false); }
  };

  const handleSaveInvoice = async () => {
    if (!canSave || !totals || !validate()) return;
    setIsSaving(true);
    const operation = active ? checkoutOperation : operationId();
    let saved: { id: string; invoice_no?: string };
    try {
      if (active && quote && quoteInput) {
        const key = crypto.randomUUID();
        const body = { sale: JSON.parse(quoteInput), quote_ref: quote.quote_ref };
        sessionStorage.setItem(SESSION_DRAFT, sessionSnapshot);
        sessionStorage.setItem(`${SESSION_DRAFT}:submission`, JSON.stringify({ body, key }));
        sessionStorage.setItem(PENDING_CHECKOUT, attemptId);
        setRecovery(attemptId);
        const outcome: SaleOutcome = await fetchApi("/v2/invoices", { method: "POST", body,
          headers: { "Idempotency-Key": key }, operation, timeoutMs: 8000 });
        if (outcome.status !== "committed") {
          setRecoveryMessage("The save result is pending. Check the existing checkout before taking payment.");
          return;
        }
        saved = outcome.invoice;
        clearRecovery();
      } else {
      const payload = {
        ...legacyDraft,
        subtotal: totals.totalTaxable,
        cgst: totals.totalCGST,
        sgst: totals.totalSGST,
        igst: totals.totalIGST,
        total: totals.grandTotal,
      };

      reportEvent("frontend.invoice_save", {stage: "invoice", outcome: "requested", operation});
      saved = await fetchApi("/invoices", {
        method: "POST",
        body: payload,
        operation,
      });
      }
    } catch (err: any) {
      if (active && err instanceof ApiError && err.data?.status === "rejected") {
        clearRecovery();
        setRevision(value => value + 1);
        refreshQuote();
      }
      toast.error(err.message || "Failed to save invoice");
      return;
    } finally {
      setIsSaving(false);
    }

    reportEvent("frontend.invoice_save", {stage: "invoice", outcome: "saved", operation});
    toast.success(`Invoice ${saved.invoice_no || details.invoiceNo} saved successfully`);
    if (active) acknowledgeReceipt(attemptId);
    clearInvoice();
    let behavior: string | undefined;
    try {
      behavior = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").print?.printBehavior;
    } catch {
      reportEvent("frontend.print_failed", {stage: "invoice", reason: "settings", operation});
    }
    if (behavior === "auto" || (behavior === "ask" && confirm("Invoice saved. Print it now?"))) {
      let printing = false;
      const printToast = `invoice-print-${saved.id}`;
      const printSavedInvoice = async () => {
        if (printing) return;
        printing = true;
        try {
          await printInvoice(saved.id, outputMode, operation);
          toast.dismiss(printToast);
        } catch (error) {
          const message = error instanceof Error ? error.message : "Printing failed";
          toast.error(`Invoice saved. ${message}.`, {
            id: printToast,
            description: "Try printing again or reprint the saved invoice from Invoice History.",
            duration: 10000,
            action: {label: "Retry printing", onClick: event => {
              event.preventDefault();
              void printSavedInvoice();
            }},
          });
        } finally {
          printing = false;
        }
      };
      await printSavedInvoice();
    }
  };

  const handlePrintDraft = async () => {
    if (isPrinting || busy || editor || !items.length || !validLines || (active && (!quote || !quoteInput))) return;
    setIsPrinting(true);
    const operation = operationId();
    try {
      const body = active && quote && quoteInput
        ? { invoice_no: "DRAFT", quote: { sale: JSON.parse(quoteInput), quote_ref: quote.quote_ref } }
        : { invoice_no: "DRAFT", draft: {
            ...legacyDraft, customer_name: legacyDraft.customer_name.trim() || "Walk-In",
          } };
      const document: Blob = await fetchApi(`/templates/billing/preview?template_type=${outputMode}`, {
        method: "POST", body, timeoutMs: 25000, operation, responseType: "blob",
      });
      await printInvoiceDocument(document, { draft: true, operation });
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not print the draft");
    } finally {
      setIsPrinting(false);
    }
  };

  const canManual = !active || !!(checkout?.can_enter_manual_rate ?? checkout?.can_override);
  const canPrintDraft = !!checkout && !busy && !isPrinting && !editor && items.length > 0 && validLines
    && (!active || !!quote);
  const totalsRows = totals ? [
    { label: "Taxable Amount", amount: totals.totalTaxable },
    ...(quotedTotals?.discount ? [{ label: "Pre-tax discount included", amount: quotedTotals.discount }] : []),
    { label: "CGST", amount: totals.totalCGST },
    { label: "SGST", amount: totals.totalSGST },
    ...(totals.totalIGST ? [{ label: "IGST", amount: totals.totalIGST }] : []),
  ] : [];

  return (
    <div className="flex h-full min-h-0 flex-col overflow-auto bg-slate-100 min-[1080px]:overflow-hidden">
      <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b border-slate-200 bg-white px-3 py-2">
        <h1 className="flex items-center gap-2 text-sm font-bold text-slate-800">
          <Calculator className="h-4 w-4 text-blue-600" />New Invoice
        </h1>
        <span className="font-mono text-xs font-semibold text-slate-600">{details.invoiceNo}</span>
        <span className="text-xs text-slate-500">{details.invoiceDate
          ? new Date(details.invoiceDate + "T00:00:00").toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : ""}</span>
        {loadErrors.length > 0 && <p role="status" className="text-xs font-medium text-amber-800">
          Could not load {loadErrors.join(" and ").toLowerCase()}.{" "}
          <button type="button" className="underline" onClick={() => setCatalogReload(value => value + 1)}>Retry</button>
        </p>}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div className="flex overflow-hidden rounded-md border border-slate-200" role="group" aria-label="Invoice output">
            {([{ mode: "a4", label: "A4 GST Invoice", icon: FileText }, { mode: "thermal", label: "Thermal Receipt", icon: Printer }] as const)
              .map(({ mode, label, icon: Icon }) => (
                <button type="button" key={mode} aria-pressed={outputMode === mode} disabled={busy || isPrinting}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-semibold ${outputMode === mode ? "bg-blue-600 text-white" : "text-slate-600 hover:bg-slate-50"}`}
                  onClick={() => { outputChosen.current = true; setOutputMode(mode); }}><Icon className="h-3.5 w-3.5" />{label}</button>
              ))}
          </div>
          <button type="button" className={FOOTER_BUTTON} disabled={busy || isPrinting} onClick={handleClear}><X className="h-3.5 w-3.5" />Clear</button>
        </div>
      </div>
          {(checkoutError || checkout?.checkout_blocked || recovery || unresolved.length > 0) &&
            <section className="border-b border-amber-200 bg-amber-50 px-5 py-3 text-xs text-slate-800" aria-label="Checkout recovery">
              {checkoutError && <p role="alert">{checkoutError} <button className="font-semibold underline" onClick={retryCheckout}>Retry</button></p>}
              {checkout?.checkout_blocked && <p role="alert">{checkoutBlockMessage}{" "}
                <button className="font-semibold underline" onClick={retryCheckout}>Retry checkout check</button></p>}
              {recovery && <div className="flex flex-wrap items-center gap-2" role="status">
                <span>{recoveryMessage || "Checking the previous save keeps this sale from being submitted twice."}</span>
                <button className="font-semibold underline" disabled={isSaving} onClick={() => void resolveCheckout(recovery)}>Check previous save</button>
                {canResume && <button className="font-semibold underline" disabled={isSaving} onClick={() => void resolveCheckout(recovery, "resume")}>Resume checkout</button>}
                {canAbandon && <button className="font-semibold underline" disabled={isSaving} onClick={() => {
                  if (confirm("Close this checkout if the server can confirm that no invoice was issued?")) void resolveCheckout(recovery, "abandon");
                }}>Close checkout</button>}
              </div>}
              {unresolved.filter(id => id !== recovery).map(id => <p key={id} className="mt-1">
                Unresolved checkout {id.slice(0, 8)} <button className="font-semibold underline" disabled={isSaving || !!recovery}
                  onClick={() => { setRecovery(id); setCanAbandon(false); setCanResume(false); void resolveCheckout(id); }}>Check status</button>
              </p>)}
            </section>}

      <fieldset disabled={busy} className="grid min-w-0 shrink-0 items-start border-b border-slate-200 bg-white min-[760px]:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
            <div className="border-b border-slate-100">
              <button
                onClick={() => setShowDetailsSection(v => !v)}
                className="w-full flex items-center justify-between px-3 py-2 hover:bg-slate-50 transition-colors"
              >
                <span className="text-[11px] font-bold text-slate-500 uppercase tracking-wider">Invoice Details</span>
                <div className="flex items-center gap-2">
                  {!showDetailsSection && (
                    <span className="text-[10px] text-slate-400">
                      {details.placeOfSupply || details.transportMode
                        ? [details.placeOfSupply, details.transportMode].filter(Boolean).join(" · ")
                        : "Optional fields"}
                    </span>
                  )}
                  {showDetailsSection ? (
                    <ChevronUp className="w-3.5 h-3.5 text-slate-400" />
                  ) : (
                    <ChevronDown className="w-3.5 h-3.5 text-slate-400" />
                  )}
                </div>
              </button>

              <AnimatePresence initial={false}>
                {showDetailsSection && (
                  <motion.div
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }}
                    transition={{ duration: 0.18 }}
                    className="overflow-hidden"
                  >
                    <div className="px-3 pb-2 grid grid-cols-2 min-[1350px]:grid-cols-3 gap-2">
                      {[
                        { key: "invoiceDate" as const, label: "Invoice Date", type: "date" },
                        { key: "placeOfSupply" as const, label: "Place of Supply", type: "text", placeholder: "Kerala" },
                        { key: "supplyDateTime" as const, label: "Supply Date/Time", type: "datetime-local" },
                        { key: "transportMode" as const, label: "Transport Mode", type: "text", placeholder: "Road / Rail / Air" },
                        { key: "vehicleNumber" as const, label: "Vehicle Number", type: "text", placeholder: "KL 01 AB 1234" },
                      ].filter(({key}) => !active || key !== "placeOfSupply").map(({ key, label, type, placeholder }) => (
                        <div key={key}>
                          <label htmlFor={`invoice-${key}`} className="block text-[10px] font-semibold text-slate-500 mb-1">{label}</label>
                          <input
                            id={`invoice-${key}`}
                            type={type}
                            value={(details as any)[key]}
                            maxLength={key === "transportMode" ? 40 : key === "vehicleNumber" ? 32 : undefined}
                            onChange={e => setDetails(d => ({ ...d, [key]: e.target.value }))}
                            placeholder={placeholder}
                            className="w-full px-2.5 py-1.5 text-xs border border-slate-200 rounded-lg bg-slate-50 focus:bg-white focus:ring-1 focus:ring-blue-400 focus:border-blue-400 outline-none transition-all"
                          />
                        </div>
                      ))}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            {/* ── Section 2: Customer ── */}
            <div className="px-3 py-2 space-y-1.5 min-w-0">
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-bold text-slate-500 uppercase tracking-wider">Customer</span>
                <div className="flex rounded-md border border-slate-200 overflow-hidden">
                  <button
                    onClick={() => setCustomerMode("existing")}
                    className={`px-3 py-1 text-[10px] font-semibold transition-colors ${customerMode === "existing" ? "bg-blue-600 text-white" : "bg-white text-slate-500 hover:bg-slate-50"}`}
                  >
                    Existing
                  </button>
                  <button
                    onClick={() => setCustomerMode("walkin")}
                    className={`px-3 py-1 text-[10px] font-semibold transition-colors border-l border-slate-200 ${customerMode === "walkin" ? "bg-blue-600 text-white" : "bg-white text-slate-500 hover:bg-slate-50"}`}
                  >
                    Walk-In
                  </button>
                </div>
              </div>

              <AnimatePresence mode="wait">
                {customerMode === "existing" ? (
                  <motion.div
                    key="existing"
                    initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
                    transition={{ duration: 0.12 }}
                    className="space-y-2"
                  >
                    <div ref={custSearchRef} className="relative">
                      <div className="flex gap-2">
                        <div className="flex-1 relative">
                          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-slate-400 pointer-events-none" />
                          <input
                            type="text"
                            value={customerSearch}
                            onChange={e => { setCustomerSearch(e.target.value); setShowCustomerDrop(true); }}
                            onFocus={() => setShowCustomerDrop(true)}
                            placeholder={selectedCustomer ? "Change customer..." : "Search by name, phone or GSTIN"}
                            className="w-full pl-8 pr-3 py-2 text-xs border border-slate-200 rounded-lg bg-slate-50 focus:bg-white focus:ring-1 focus:ring-blue-400 focus:border-blue-400 outline-none transition-all"
                          />
                        </div>
                        <button
                          onClick={() => setShowNewCustomer(true)}
                          className="flex items-center gap-1.5 px-3 py-2 text-xs font-semibold text-blue-600 bg-blue-50 hover:bg-blue-100 rounded-lg border border-blue-200 transition-colors flex-shrink-0"
                        >
                          <UserPlus className="w-3.5 h-3.5" />
                          New
                        </button>
                      </div>

                      <AnimatePresence>
                        {showCustomerDrop && (
                          <motion.div
                            initial={{ opacity: 0, y: -4 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={{ opacity: 0, y: -4 }}
                            transition={{ duration: 0.1 }}
                            className="absolute top-full left-0 right-0 z-20 mt-1 bg-white border border-slate-200 rounded-lg shadow-xl overflow-hidden"
                          >
                            <div className="max-h-48 overflow-y-auto">
                              {filteredCustomers.length === 0 ? (
                                <div className="px-3 py-4 text-xs text-slate-400 text-center">No customers found</div>
                              ) : (
                                filteredCustomers.map(c => (
                                  <button
                                    key={c.id}
                                    type="button"
                                    onClick={() => handleSelectCustomer(c)}
                                    className="w-full text-left px-3 py-2.5 hover:bg-blue-50 transition-colors border-b border-slate-50 last:border-0"
                                  >
                                    <div className="text-xs font-semibold text-slate-800">{c.name}</div>
                                    <div className="text-[10px] text-slate-400 mt-0.5">{c.phone} · {c.gstin || "No GSTIN"} · {c.state}</div>
                                  </button>
                                ))
                              )}
                            </div>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </div>

                    <AnimatePresence>
                      {selectedCustomer && (
                        <motion.div
                          initial={{ opacity: 0, height: 0 }}
                          animate={{ opacity: 1, height: "auto" }}
                          exit={{ opacity: 0, height: 0 }}
                          transition={{ duration: 0.15 }}
                          className="overflow-hidden"
                        >
                          <div className="bg-blue-50 border border-blue-200 rounded-md px-2 py-1.5 relative">
                            <button
                              onClick={() => { setSelectedCustomer(null); setCustomerSearch(""); }}
                              className="absolute top-2 right-2 p-0.5 text-slate-400 hover:text-slate-600 transition-colors"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                            <div className="pr-5 flex flex-wrap items-start gap-x-3 gap-y-1">
                              <div className="flex items-center gap-1.5">
                                <User className="w-3 h-3 text-blue-500 flex-shrink-0" />
                                <span className="text-xs font-bold text-slate-800">{selectedCustomer.name}</span>
                              </div>
                              <div className="flex items-center gap-1.5">
                                <Phone className="w-3 h-3 text-slate-400 flex-shrink-0" />
                                <span className="text-xs text-slate-600">{selectedCustomer.phone}</span>
                              </div>
                              {selectedCustomer.gstin && (
                                <div className="flex items-center gap-1.5">
                                  <Hash className="w-3 h-3 text-slate-400 flex-shrink-0" />
                                  <span className="text-xs text-slate-600 font-mono">{selectedCustomer.gstin}</span>
                                </div>
                              )}
                              <div className="flex items-center gap-1.5">
                                <Building2 className="w-3 h-3 text-slate-400 flex-shrink-0" />
                                <span className="text-xs text-slate-600">
                                  {selectedCustomer.state}{selectedCustomer.stateCode ? ` (${selectedCustomer.stateCode})` : ""}
                                </span>
                              </div>
                              {selectedCustomer.address && (
                                <div className="flex items-start gap-1.5">
                                  <MapPin className="w-3 h-3 text-slate-400 flex-shrink-0 mt-0.5" />
                                  <span className="text-xs text-slate-600">{selectedCustomer.address}</span>
                                </div>
                              )}
                            </div>
                          </div>
                        </motion.div>
                      )}
                    </AnimatePresence>

                    {!selectedCustomer && !showCustomerDrop && (
                      <div className="flex items-center gap-1.5 px-2 py-1.5 text-[10px] text-slate-400">
                        <AlertCircle className="w-3 h-3" />
                        No customer selected
                      </div>
                    )}
                  </motion.div>
                ) : (
                  <motion.div
                    key="walkin"
                    initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
                    transition={{ duration: 0.12 }}
                    className="grid grid-cols-2 gap-3"
                  >
                    <div>
                      <label className="block text-[10px] font-semibold text-slate-500 mb-1">Customer Name *</label>
                      <input
                        type="text"
                        value={walkinName}
                        onChange={e => setWalkinName(e.target.value)}
                        placeholder="Walk-in customer name"
                        className="w-full px-2.5 py-2 text-xs border border-slate-200 rounded-lg bg-slate-50 focus:bg-white focus:ring-1 focus:ring-blue-400 focus:border-blue-400 outline-none transition-all"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] font-semibold text-slate-500 mb-1">Phone (optional)</label>
                      <input
                        type="tel"
                        value={walkinPhone}
                        onChange={e => setWalkinPhone(e.target.value)}
                        placeholder="+91 — — — — —"
                        className="w-full px-2.5 py-2 text-xs border border-slate-200 rounded-lg bg-slate-50 focus:bg-white focus:ring-1 focus:ring-blue-400 focus:border-blue-400 outline-none transition-all"
                      />
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>


      </fieldset>

      {active && <fieldset disabled={busy} className="flex shrink-0 flex-wrap items-center gap-2 border-b border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-700">
        <label className="flex items-center gap-1.5">Pricing profile
          <select className="rounded-md border border-slate-200 bg-white px-2 py-1"
            value={profileId} onChange={event => setProfileId(event.target.value)}>
            <option value="">Catalog</option>
            {profileId && !checkout?.profiles.some(profile => profile.id === profileId) && <option value={profileId} disabled>Profile unavailable</option>}
            {checkout?.profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.name}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5">Place of supply
          <select className="rounded-md border border-slate-200 bg-white px-2 py-1"
            value={supply} onChange={event => setSupply(event.target.value === "customer_delivery" ? "customer_delivery" : "store")}>
            <option value="store">Collected at this shop</option>
            <option value="customer_delivery">Deliver to customer address</option>
          </select>
        </label>
      </fieldset>}

      <div className="grid gap-2 p-2 min-[1080px]:min-h-0 min-[1080px]:flex-1 min-[1080px]:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
        <div className="grid min-h-0 min-w-0 rounded-md border border-slate-200 bg-white">
          <ProductCatalog products={products} disabled={busy} editing={!!editor} canAddManual={canManual}
            searchRef={productSearchRef} onAdd={startProduct} onManual={() => setEditor({ isNew: true, item: newItem() })} />
        </div>
        <section aria-label="Cart" className="flex min-h-0 min-w-0 flex-col rounded-md border border-slate-200 bg-white">
          <div className="flex shrink-0 items-center justify-between border-b border-slate-200 px-3 py-2">
            <h2 className="text-sm font-bold text-slate-800">Cart</h2>
            <span className="text-xs text-slate-500">{items.length} {items.length === 1 ? "item" : "items"}</span>
          </div>
          <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
            {editor && <CartItemEditor key={editor.item.id} editor={editor} authoritative={active} disabled={busy}
              canOverride={checkout?.can_override} canEnterManualRate={canManual} onCancel={closeEditor} onConfirm={confirmItem} />}
            <CartLines items={displayedItems} authoritative={active} disabled={busy || !!editor}
              onEdit={item => setEditor({ isNew: false, item })} onRemove={id => setItems(previous => previous.filter(item => item.id !== id))} />
          </div>
          <div className="shrink-0 border-t border-slate-200">
            {active && !totals && <div className="px-3 py-2 text-xs text-slate-600" role="status">
              {quoteError ? <>{quoteError} <button className="font-semibold underline" onClick={refreshQuote}>Refresh quote</button></>
                : readyToQuote ? "Updating quote…" : "Select a customer, place of supply and valid items to get a quote."}
              {stalePayable && <p className="mt-1">Previous quote {fmt(Number(stalePayable))} · out of date</p>}
            </div>}
            {totals && <div aria-label="Invoice Summary" className="bg-slate-50 px-3 py-2">
              <dl className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-slate-600">
                {totalsRows.map(({ label, amount }) => <div key={label} className="flex items-baseline gap-1">
                  <dt>{label}</dt><dd className="font-medium tabular-nums">{fmt(amount)}</dd>
                </div>)}
                <div className="ml-auto flex items-baseline gap-1.5 font-bold text-slate-900">
                  <dt>Grand Total</dt><dd className="text-base tabular-nums text-blue-700">{fmt(totals.grandTotal)}</dd>
                </div>
              </dl>
              {(quotedTotals?.amountInWords || totals.grandTotal > 0) && <p className="mt-0.5 text-[10px] italic text-slate-500">
                {quotedTotals?.amountInWords ?? numberToWords(totals.grandTotal)}
              </p>}
            </div>}
            {!validLines && <p role="status" className="px-3 pt-2 text-xs text-amber-800">Review cart items with missing descriptions or invalid quantities, rates, or GST.</p>}
            {!supportedPayment && <p role="status" className="px-3 pt-2 text-xs text-amber-800">This draft uses {paymentMethod === "bank" ? "Bank Transfer" : "Credit"}. Select Cash or UPI before saving the invoice.</p>}
            <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 px-3 py-2">
              <div role="group" aria-label="Payment method" className="flex gap-1">
                {PAYMENT_OPTIONS.map(({ id, label, icon: Icon }) => (
                  <button type="button" key={id} aria-pressed={paymentMethod === id} onClick={() => setPaymentMethod(id)} disabled={busy}
                    className={`inline-flex items-center gap-1 rounded-md border px-2 py-1.5 text-xs font-semibold disabled:opacity-50 ${paymentMethod === id
                      ? "border-blue-600 bg-blue-600 text-white" : "border-slate-200 bg-white text-slate-600 hover:bg-blue-50"}`}>
                    <Icon className="h-3.5 w-3.5" />{label}
                  </button>
                ))}
              </div>
              <div className="ml-auto flex flex-wrap items-center gap-1.5">
                <button type="button" onClick={handleSaveDraft} disabled={busy || !!editor} className={FOOTER_BUTTON}><Save className="h-3.5 w-3.5" />Save Draft</button>
                <button type="button" onClick={() => void handlePrintDraft()} disabled={!canPrintDraft} className={FOOTER_BUTTON}><Printer className="h-3.5 w-3.5" />{isPrinting ? "Printing draft…" : "Print Draft"}</button>
                <button type="button" onClick={() => void handleSaveInvoice()} disabled={!canSave}
                  className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-md bg-emerald-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50">
                  <FileCheck className="h-3.5 w-3.5" />Save Invoice
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>

      {/* New Customer Modal */}
      <NewCustomerModal
        isOpen={showNewCustomer}
        onClose={() => setShowNewCustomer(false)}
        onCreated={handleNewCustomerCreated}
      />
    </div>
  );
}
