import { operationId, reportEvent } from "../../lib/telemetry";
import { useState, useEffect, useRef, useCallback } from "react";
import {
  Calculator, FileText, Printer, Save, X, Search, UserPlus,
  ChevronDown, ChevronUp, FileCheck, Download,
  User, Phone, MapPin, Hash, Building2, CreditCard,
  Banknote, Smartphone, Landmark, AlertCircle,
  ZoomIn, ZoomOut, Maximize2,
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
import { ProductTable } from "../components/billing/ProductTable";
import { InvoicePreviewA4 } from "../components/billing/InvoicePreviewA4";
import { InvoicePreviewThermal } from "../components/billing/InvoicePreviewThermal";
import { ApiError, fetchApi, listItems, allInvoices, printInvoice } from "../../lib/api";
import { quoteItems, quoteTotals, useAuthoritativeQuote, useCheckoutStatus } from "../components/billing/authoritativeQuote";
import type { PriceOverride, Supply } from "../components/billing/authoritativeQuote";

const SESSION_DRAFT = "shopmanager_checkout_draft";
const PENDING_CHECKOUT = "shopmanager_checkout_pending";
type SaleOutcome = { status: "processing" | "review" | "rejected" | "abandoned"; message?: string; checkout_attempt_id: string }
  | { status: "committed"; invoice: { id: string; invoice_no: string } };

function newItem(): InvoiceItem {
  const defaults = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").productDefaults || {};
  return { id: crypto.randomUUID(), description: "", hsn: "", qty: 1, unit: defaults.defaultUnit || "pcs", rate: 0, gstRate: defaults.defaultGSTRate ?? 18 };
}

const PAYMENT_OPTIONS: { id: PaymentMethod; label: string; icon: any }[] = [
  { id: "cash", label: "Cash", icon: Banknote },
  { id: "upi", label: "UPI", icon: Smartphone },
  { id: "bank", label: "Bank Transfer", icon: Landmark },
  { id: "credit", label: "Credit", icon: CreditCard },
];

const ZOOM_PRESETS = [50, 75, 100, 125, 150, 200];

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
  const [items, setItems] = useState<InvoiceItem[]>(() => [newItem()]);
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

  // ── Panel resize ───────────────────────────────────────────────────────
  const splitContainerRef = useRef<HTMLDivElement>(null);
  const [leftPanelPx, setLeftPanelPx] = useState<number | null>(null);
  const panelDragging = useRef(false);

  // ── Preview zoom ───────────────────────────────────────────────────────
  const previewScrollRef = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(100);

  // ── Init & Backend Sync ───────────────────────────────────────────────
  const [isOffline, setIsOffline] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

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
    fetchApi("/settings").then(r => {
      setOutputMode(r.settings.print?.defaultOutput || "a4");
    }).catch(e => toast.error(e.message));
    loadNextNumber();
    const isMigrated = true;

    // Fetch live customers with fallback
    fetchApi("/customers?per_page=100")
      .then(res => {
        if (Array.isArray(res) || res?.items) {
          const apiCusts: Customer[] = listItems(res).map((item: any) => ({
            id: item.id,
            name: item.name,
            phone: item.phone,
            email: item.email || undefined,
            address: item.address,
            city: item.city || undefined,
            state: item.state,
            stateCode: item.state_code,
            pincode: item.pincode || undefined,
            gstin: item.gstin,
          }));
          setCustomers(apiCusts);
          setIsOffline(false);
        }
      })
      .catch(() => {
        if (!isMigrated) {
          const c: Customer[] = JSON.parse(localStorage.getItem("customers") || "[]");
          setCustomers(c);
        }
        setIsOffline(true);
      });

    // Fetch live products with fallback
    fetchApi("/products?per_page=100")
      .then(res => {
        if (Array.isArray(res) || res?.items) {
          const apiProds: Product[] = listItems(res).map((item: any) => ({
            id: item.id,
            name: item.name,
            hsn: item.hsn,
            price: item.price,
            stock: item.stock,
            unit: item.unit || "pcs",
            gstRate: item.gst_rate ?? 18,
          }));
          setProducts(apiProds);
        }
      })
      .catch(() => {
        if (!isMigrated) {
          const p: Product[] = JSON.parse(localStorage.getItem("products") || "[]");
          setProducts(p);
        }
        setIsOffline(true);
      });

    // Restore draft if saved
    const savedDraft = sessionStorage.getItem(SESSION_DRAFT) ?? localStorage.getItem("shopmanager_billing_draft");
    if (savedDraft) {
      try {
        const draft = JSON.parse(savedDraft);
        if (draft.outputMode) setOutputMode(draft.outputMode);
        if (draft.customerMode) setCustomerMode(draft.customerMode);
        if (draft.selectedCustomer) setSelectedCustomer(draft.selectedCustomer);
        if (draft.walkinName) setWalkinName(draft.walkinName);
        if (draft.walkinPhone) setWalkinPhone(draft.walkinPhone);
        if (draft.items && draft.items.length > 0) setItems(draft.items);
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
  }, []);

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

  // ── Panel drag ─────────────────────────────────────────────────────────
  const startPanelDrag = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    const container = splitContainerRef.current;
    if (!container) return;
    panelDragging.current = true;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (mv: MouseEvent) => {
      if (!panelDragging.current) return;
      const rect = container.getBoundingClientRect();
      const innerWidth = rect.width - 24; // subtract p-3 padding (12px each side)
      const mouseLeft = mv.clientX - rect.left - 12; // offset by left padding
      const min = innerWidth * 0.28;
      const max = innerWidth * 0.70;
      setLeftPanelPx(Math.max(min, Math.min(max, mouseLeft)));
    };
    const onUp = () => {
      panelDragging.current = false;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }, []);

  // ── Zoom handlers ──────────────────────────────────────────────────────
  const stepZoom = (delta: number) => {
    setZoom(prev => {
      const next = prev + delta;
      return Math.max(50, Math.min(200, next));
    });
  };

  const handleFitWidth = () => {
    if (!previewScrollRef.current) return;
    const cw = previewScrollRef.current.clientWidth - 48;
    const contentW = outputMode === "a4" ? 794 : 308;
    setZoom(Math.round((cw / contentW) * 100));
  };

  const handleFitPage = () => {
    if (!previewScrollRef.current) return;
    const cw = previewScrollRef.current.clientWidth - 48;
    const ch = previewScrollRef.current.clientHeight - 48;
    const contentW = outputMode === "a4" ? 794 : 308;
    const contentH = outputMode === "a4" ? 1123 : 520;
    setZoom(Math.round(Math.min(cw / contentW, ch / contentH) * 100));
  };

  // ── Computed ───────────────────────────────────────────────────────────
  const readyToQuote = active && restored && !recovery && (customerMode === "walkin" ? walkinName.trim() : selectedCustomer)
    && items.length > 0 && items.every(item => item.description.trim() && Number.isInteger(item.qty) && item.qty > 0
      && (item.productId || (checkout?.can_enter_manual_rate ?? checkout?.can_override))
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
  const totals = active ? quotedTotals : computeInvoiceTotals(items, customerMode === "existing" && !!selectedCustomer?.stateCode && selectedCustomer.stateCode !== JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").gst?.stateCode);
  const displayedItems = active ? quoteItems(items, quote?.breakdown) : items;
  const canSave = !!checkout && !checkout.checkout_blocked && !isSaving && !recovery && (!active || !!quote);
  const shownDetails = quote ? { ...details, placeOfSupply: quote.breakdown.calculation.tax_context.place_of_supply } : details;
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

  const handleAddItem = () => setItems(prev => [...prev, newItem()]);
  const handleRemoveItem = (id: string) => setItems(prev => prev.filter(i => i.id !== id));
  const handleUpdateItem = (id: string, field: keyof InvoiceItem, value: string | number) => {
    setItems(prev => prev.map(i => i.id === id ? { ...i, [field]: value,
      ...(active && field === "description" ? { productId: undefined, override: undefined } : {}) } : i));
  };
  const handleOverride = (id: string, override?: PriceOverride) => {
    setItems(prev => prev.map(item => item.id === id ? { ...item, override } : item));
  };
  const handleSelectProduct = (itemId: string, product: Product) => {
    setItems(prev => prev.map(i =>
      i.id === itemId
        ? { ...i, productId: product.id, description: product.name, hsn: product.hsn, rate: active ? 0 : (() => { const s = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}"); return s.productDefaults?.priceIncludesGST ? Number((product.price / (1 + (product.gstRate ?? 18) / 100)).toFixed(4)) : product.price; })(), unit: product.unit || "pcs", gstRate: product.gstRate ?? 18, override: undefined }
        : i
    ));
  };

  const clearInvoice = () => {
    setSelectedCustomer(null);
    setWalkinName("");
    setWalkinPhone("");
    setItems([newItem()]);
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
    if (items.some(i => !i.description.trim())) { toast.error("All product rows must have a description"); return false; }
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

  const handleSaveInvoice = async (printAfter = false) => {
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
      const isUuid = (id?: string) => !!id && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id);

      const payload = {
        ...transport,
        invoice_date: details.invoiceDate || todayDate(),
        status: paymentMethod === "credit" ? "Credit" : "Paid",
        customer_id: customerMode === "existing" && isUuid(selectedCustomer?.id) ? selectedCustomer!.id : null,
        customer_name: customerMode === "walkin" ? walkinName : (selectedCustomer?.name || "Walk-In"),
        customer_phone: customerMode === "walkin" ? (walkinPhone || null) : (selectedCustomer?.phone || null),
        customer_address: customerMode === "existing" ? (selectedCustomer?.address || null) : null,
        customer_gstin: customerMode === "existing" ? (selectedCustomer?.gstin || null) : null,
        customer_state: customerMode === "existing" ? (selectedCustomer?.state || null) : null,
        customer_state_code: customerMode === "existing" ? (selectedCustomer?.stateCode || null) : null,
        subtotal: totals.totalTaxable,
        cgst: totals.totalCGST,
        sgst: totals.totalSGST,
        igst: totals.totalIGST,
        total: totals.grandTotal,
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
    if (!printAfter) {
      try {
        behavior = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").print?.printBehavior;
      } catch {
        reportEvent("frontend.print_failed", {stage: "invoice", reason: "settings", operation});
      }
    }
    if (printAfter || behavior === "auto" || (behavior === "ask" && confirm("Invoice saved. Print it now?"))) {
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

  const handlePrint = () => {
    if (!validate()) return;
    return handleSaveInvoice(true);

  };

  // ── Render ─────────────────────────────────────────────────────────────
  return (
    <div className="flex flex-col h-full overflow-hidden bg-slate-100">

      {/* ── Output Mode Selector ────────────────────────────────────────── */}
      <div className="flex items-center gap-3 px-4 py-2.5 bg-white border-b border-slate-200 flex-shrink-0">
        <span className="text-xs font-bold text-slate-500 uppercase tracking-wider">Invoice Output:</span>
        <div className="flex rounded-lg border border-slate-200 overflow-hidden">
          <button
            onClick={() => setOutputMode("a4")}
            className={`flex items-center gap-1.5 px-4 py-1.5 text-xs font-semibold transition-colors ${outputMode === "a4" ? "bg-blue-600 text-white" : "bg-white text-slate-600 hover:bg-slate-50"}`}
          >
            <FileText className="w-3.5 h-3.5" />
            A4 GST Invoice
          </button>
          <button
            onClick={() => setOutputMode("thermal")}
            className={`flex items-center gap-1.5 px-4 py-1.5 text-xs font-semibold transition-colors border-l border-slate-200 ${outputMode === "thermal" ? "bg-blue-600 text-white" : "bg-white text-slate-600 hover:bg-slate-50"}`}
          >
            <Printer className="w-3.5 h-3.5" />
            Thermal Receipt
          </button>
        </div>
        <span className="ml-auto text-xs text-slate-400">
          {outputMode === "a4" ? "Full GST invoice for business customers" : "80mm thermal receipt for walk-in customers"}
        </span>
        {isOffline && (
          <span className="text-xs font-semibold text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1">Offline Mode – Showing Cached Data</span>
        )}
      </div>

      {/* ── Main Split Area ─────────────────────────────────────────────── */}
      <div
        ref={splitContainerRef}
        className="flex flex-1 min-h-0 p-3"
        style={{ gap: 0 }}
      >

        {/* ════════════════════════════════════════════════════════════════
            LEFT PANEL — Invoice Form
        ════════════════════════════════════════════════════════════════ */}
        <div
          className="flex flex-col bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden flex-shrink-0"
          style={{ width: leftPanelPx !== null ? `${leftPanelPx}px` : "52%" }}
        >
          {/* Panel header */}
          <div className="flex items-center justify-between px-5 py-3 border-b border-slate-200 bg-slate-50 flex-shrink-0">
            <div className="flex items-center gap-2">
              <Calculator className="w-4 h-4 text-blue-600" />
              <span className="text-sm font-bold text-slate-800">New Invoice</span>
            </div>
            <div className="flex items-center gap-3">
              <span className="text-sm font-bold text-slate-600 font-mono">{details.invoiceNo}</span>
              <span className="text-xs text-slate-400">
                {details.invoiceDate ? new Date(details.invoiceDate + "T00:00:00").toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : ""}
              </span>
            </div>
          </div>

          {/* Scrollable form body */}
          {(checkoutError || checkout?.checkout_blocked || recovery || unresolved.length > 0) &&
            <section className="border-b border-amber-200 bg-amber-50 px-5 py-3 text-xs text-slate-800" aria-label="Checkout recovery">
              {checkoutError && <p role="alert">{checkoutError} <button className="font-semibold underline" onClick={retryCheckout}>Retry</button></p>}
              {checkout?.checkout_blocked && <p role="alert">Checkout is temporarily unavailable. Your cart is preserved. Check Settings → Billing &amp; Pricing or <button className="font-semibold underline" onClick={retryCheckout}>retry the availability check</button>.</p>}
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
          <fieldset disabled={!!recovery || isSaving} className="flex-1 min-w-0 overflow-y-auto">

            {/* ── Section 1: Invoice Details (collapsible) ── */}
            <div className="border-b border-slate-100">
              <button
                onClick={() => setShowDetailsSection(v => !v)}
                className="w-full flex items-center justify-between px-5 py-2.5 hover:bg-slate-50 transition-colors"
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
                    <div className="px-5 pb-4 grid grid-cols-3 gap-3">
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
            <div className="px-5 py-4 border-b border-slate-100 space-y-3">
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
                          <div className="bg-blue-50 border border-blue-200 rounded-lg p-3 relative">
                            <button
                              onClick={() => { setSelectedCustomer(null); setCustomerSearch(""); }}
                              className="absolute top-2 right-2 p-0.5 text-slate-400 hover:text-slate-600 transition-colors"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                            <div className="pr-5 space-y-1">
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

            {/* ── Section 3: Products ── */}
            <div className="px-5 py-4 border-b border-slate-100">
              <div className="flex items-center justify-between mb-3">
                <span className="text-[11px] font-bold text-slate-500 uppercase tracking-wider">Products / Services</span>
                <span className="text-[10px] text-slate-400">{items.length} item{items.length !== 1 ? "s" : ""}</span>
              </div>
              {active && <div className="mb-3 grid grid-cols-2 gap-3 text-xs text-slate-700">
                <label>Pricing profile<select className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5"
                  value={profileId} onChange={event => setProfileId(event.target.value)}>
                  <option value="">Catalog</option>
                  {profileId && !checkout?.profiles.some(profile => profile.id === profileId) && <option value={profileId} disabled>Profile unavailable</option>}
                  {checkout?.profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.name}</option>)}
                </select></label>
                <label>Place of supply<select className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5"
                  value={supply} onChange={event => setSupply(event.target.value === "customer_delivery" ? "customer_delivery" : "store")}>
                  <option value="store">Collected at this shop</option><option value="customer_delivery">Deliver to customer address</option>
                </select></label>
              </div>}
              <ProductTable
                items={displayedItems}
                products={products}
                onAdd={handleAddItem}
                onRemove={handleRemoveItem}
                onUpdate={handleUpdateItem}
                onSelectProduct={handleSelectProduct}
                authoritative={active}
                canOverride={checkout?.can_override}
                canEnterManualRate={checkout?.can_enter_manual_rate ?? checkout?.can_override}
                onOverride={handleOverride}
              />
            </div>

            {/* ── Section 4: GST Summary + Payment ── */}
            <div className="px-5 py-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="bg-slate-50 rounded-lg border border-slate-200 overflow-hidden">
                  <div className="px-3 py-2 border-b border-slate-200 bg-white">
                    <span className="text-[10px] font-bold text-slate-500 uppercase tracking-wider">Invoice Summary</span>
                  </div>
                  {active && !totals && <div className="px-3 py-2 text-xs text-slate-600" role="status">
                    {quoteError ? <>{quoteError} <button className="font-semibold underline" onClick={refreshQuote}>Refresh quote</button></>
                      : readyToQuote ? "Updating quote…" : "Select a customer, place of supply and valid items to get a quote."}
                    {stalePayable && <p className="mt-1">Previous quote {fmt(Number(stalePayable))} · out of date</p>}
                  </div>}
                  {totals && <>
                  <div className="px-3 py-2 space-y-1.5">
                    {[
                      { label: "Taxable Amount", value: fmt(totals.totalTaxable) },
                      ...(quotedTotals?.discount ? [{ label: "Pre-tax discount included", value: fmt(quotedTotals.discount) }] : []),
                      { label: "CGST", value: fmt(totals.totalCGST) },
                      { label: "SGST", value: fmt(totals.totalSGST) },
                      ...(totals.totalIGST ? [{ label: "IGST", value: fmt(totals.totalIGST) }] : []),
                    ].map(({ label, value }) => (
                      <div key={label} className="flex justify-between text-xs text-slate-600">
                        <span>{label}</span>
                        <span className="font-medium tabular-nums">{value}</span>
                      </div>
                    ))}
                    <div className="flex justify-between pt-1.5 border-t border-slate-300 text-sm font-bold text-slate-900">
                      <span>Grand Total</span>
                      <span className="text-blue-700 tabular-nums">{fmt(totals.grandTotal)}</span>
                    </div>
                  </div>
                  {(quotedTotals?.amountInWords || totals.grandTotal > 0) && (
                    <div className="px-3 py-2 border-t border-slate-200 bg-white">
                      <p className="text-[9px] text-slate-400 italic leading-tight">
                        {quotedTotals?.amountInWords ?? numberToWords(totals.grandTotal)}
                      </p>
                    </div>
                  )}
                  </>}
                </div>

                <div className="bg-slate-50 rounded-lg border border-slate-200 overflow-hidden">
                  <div className="px-3 py-2 border-b border-slate-200 bg-white">
                    <span className="text-[10px] font-bold text-slate-500 uppercase tracking-wider">Payment Method</span>
                  </div>
                  <div className="p-2 grid grid-cols-2 gap-1.5">
                    {PAYMENT_OPTIONS.map(({ id, label, icon: Icon }) => (
                      <button
                        key={id}
                        type="button"
                        onClick={() => setPaymentMethod(id)}
                        className={`flex items-center gap-1.5 px-2.5 py-2 rounded-lg border text-xs font-semibold transition-all ${
                          paymentMethod === id
                            ? "bg-blue-600 text-white border-blue-600"
                            : "bg-white text-slate-600 border-slate-200 hover:border-blue-300 hover:bg-blue-50"
                        }`}
                      >
                        <Icon className="w-3.5 h-3.5 flex-shrink-0" />
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          </fieldset>

          {/* ── Action Bar ── */}
          <div className="flex items-center gap-2 px-5 py-3 border-t border-slate-200 bg-slate-50 flex-shrink-0">
            <button onClick={handleClear} disabled={isSaving || !!recovery} className="flex items-center gap-1.5 px-3 py-2 text-xs font-semibold text-slate-600 bg-white hover:bg-slate-100 border border-slate-200 rounded-lg transition-colors disabled:opacity-50">
              <X className="w-3.5 h-3.5" />
              Clear
            </button>
            <button onClick={handleSaveDraft} disabled={isSaving || !!recovery} className="flex items-center gap-1.5 px-3 py-2 text-xs font-semibold text-slate-600 bg-white hover:bg-slate-100 border border-slate-200 rounded-lg transition-colors disabled:opacity-50">
              <Save className="w-3.5 h-3.5" />
              Save Draft
            </button>
            <div className="flex-1" />
            <button onClick={() => handleSaveInvoice()} disabled={!canSave} className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-white bg-emerald-600 hover:bg-emerald-700 rounded-lg transition-colors shadow-sm disabled:opacity-50">
              <FileCheck className="w-3.5 h-3.5" />
              Save Invoice
            </button>
            <button onClick={handlePrint} disabled={!canSave} className="flex items-center gap-1.5 px-4 py-2 text-xs font-semibold text-white bg-blue-600 hover:bg-blue-700 rounded-lg transition-colors shadow-sm disabled:opacity-50">
              <Printer className="w-3.5 h-3.5" />
              {outputMode === "thermal" ? "Print Receipt" : "Print A4"}
            </button>
          </div>
        </div>

        {/* ════════════════════════════════════════════════════════════════
            DRAG DIVIDER
        ════════════════════════════════════════════════════════════════ */}
        <div
          onMouseDown={startPanelDrag}
          className="w-3 flex-shrink-0 cursor-col-resize flex items-center justify-center group/divider select-none mx-1"
        >
          <div className="w-0.5 h-16 bg-slate-300 rounded-full group-hover/divider:bg-blue-400 group-hover/divider:h-24 transition-all duration-150" />
        </div>

        {/* ════════════════════════════════════════════════════════════════
            RIGHT PANEL — Live Preview
        ════════════════════════════════════════════════════════════════ */}
        <div className="flex flex-col rounded-xl border border-slate-300 overflow-hidden bg-slate-200 shadow-sm flex-1 min-w-0">

          {/* Preview header */}
          <div className="flex items-center justify-between px-4 py-2.5 bg-slate-100 border-b border-slate-300 flex-shrink-0">
            <div className="flex items-center gap-2">
              {outputMode === "a4" ? (
                <FileText className="w-4 h-4 text-blue-600" />
              ) : (
                <Printer className="w-4 h-4 text-blue-600" />
              )}
              <span className="text-xs font-bold text-slate-700">
                {outputMode === "a4" ? "A4 GST Invoice Preview" : "Thermal Receipt Preview"}
              </span>
              <span className="px-2 py-0.5 bg-blue-100 text-blue-700 text-[10px] font-semibold rounded-full">Live</span>
            </div>
            <div className="flex items-center gap-1.5">
              <button title="Download PDF" className="p-1.5 rounded-md bg-white border border-slate-200 text-slate-500 hover:text-slate-700 hover:bg-slate-50 transition-colors shadow-sm">
                <Download className="w-3.5 h-3.5" />
              </button>
              <button onClick={handlePrint} disabled={!canSave} title="Print" className="p-1.5 rounded-md bg-white border border-slate-200 text-slate-500 hover:text-slate-700 hover:bg-slate-50 transition-colors shadow-sm disabled:opacity-50">
                <Printer className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          {/* ── Zoom Controls ── */}
          <div className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-50 border-b border-slate-200 flex-shrink-0">
            <button
              onClick={() => stepZoom(-25)}
              disabled={zoom <= 50}
              title="Zoom Out"
              className="p-1 rounded hover:bg-slate-200 text-slate-500 hover:text-slate-700 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            >
              <ZoomOut className="w-3.5 h-3.5" />
            </button>

            <select
              value={ZOOM_PRESETS.includes(zoom) ? zoom : "custom"}
              onChange={e => setZoom(Number(e.target.value))}
              className="px-2 py-0.5 text-xs font-mono font-semibold text-slate-700 bg-white border border-slate-200 rounded focus:outline-none focus:ring-1 focus:ring-blue-400 cursor-pointer"
            >
              {ZOOM_PRESETS.map(z => (
                <option key={z} value={z}>{z}%</option>
              ))}
              {!ZOOM_PRESETS.includes(zoom) && (
                <option value="custom" disabled>{zoom}%</option>
              )}
            </select>

            <button
              onClick={() => stepZoom(25)}
              disabled={zoom >= 200}
              title="Zoom In"
              className="p-1 rounded hover:bg-slate-200 text-slate-500 hover:text-slate-700 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
            >
              <ZoomIn className="w-3.5 h-3.5" />
            </button>

            <div className="w-px h-4 bg-slate-300 mx-0.5" />

            <button
              onClick={handleFitWidth}
              title="Fit to Width"
              className="flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold text-slate-600 hover:text-slate-800 hover:bg-slate-200 rounded transition-colors"
            >
              <Maximize2 className="w-3 h-3" />
              Fit Width
            </button>

            <button
              onClick={handleFitPage}
              title="Fit to Page"
              className="flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold text-slate-600 hover:text-slate-800 hover:bg-slate-200 rounded transition-colors"
            >
              Fit Page
            </button>

            <button
              onClick={() => setZoom(100)}
              title="Reset zoom to 100%"
              className="px-2 py-0.5 text-[10px] font-semibold text-slate-400 hover:text-slate-600 hover:bg-slate-200 rounded transition-colors ml-auto"
            >
              Reset
            </button>
          </div>

          {/* Preview area with zoom applied */}
          <div
            ref={previewScrollRef}
            className="flex-1 overflow-auto py-6 px-6"
          >
            {active && !quote ? <p role="status" className="rounded-lg bg-white p-4 text-sm text-slate-600">The invoice preview appears after the quote is verified.</p> : <AnimatePresence mode="wait">
              {outputMode === "a4" ? (
                <motion.div
                  key="a4"
                  initial={{ opacity: 0, scale: 0.98 }}
                  animate={{ opacity: 1, scale: 1 }}
                  exit={{ opacity: 0, scale: 0.98 }}
                  transition={{ duration: 0.2 }}
                  style={{ zoom: `${zoom}%`, width: "fit-content", margin: "0 auto" }}
                >
                  <InvoicePreviewA4
                    details={shownDetails}
                    customer={selectedCustomer}
                    walkinName={walkinName}
                    walkinPhone={walkinPhone}
                    isWalkin={customerMode === "walkin"}
                    items={displayedItems}
                    quotedTotals={quotedTotals}
                  />
                </motion.div>
              ) : (
                <motion.div
                  key="thermal"
                  initial={{ opacity: 0, scale: 0.98 }}
                  animate={{ opacity: 1, scale: 1 }}
                  exit={{ opacity: 0, scale: 0.98 }}
                  transition={{ duration: 0.2 }}
                  style={{ zoom: `${zoom}%`, width: "fit-content", margin: "0 auto" }}
                >
                  <InvoicePreviewThermal
                    details={shownDetails}
                    customer={selectedCustomer}
                    walkinName={walkinName}
                    walkinPhone={walkinPhone}
                    isWalkin={customerMode === "walkin"}
                    items={displayedItems}
                    quotedTotals={quotedTotals}
                    paymentMethod={paymentMethod}
                  />
                </motion.div>
              )}
            </AnimatePresence>}
          </div>
        </div>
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
