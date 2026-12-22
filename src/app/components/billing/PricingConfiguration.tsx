import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchApi, listItems } from "../../../lib/api";
import type { PriceBasis } from "./authoritativeQuote";

type CatalogProduct = { id: string; name: string; hsn: string; unit: string | null; price: number };
type Rate = { product_id: string; unit: string; rate: { amount: string; basis: PriceBasis } };
type Profile = { id: string; name: string; rates: Rate[]; enabled?: boolean; available_to?: "cashiers" | "administrators" };
type PricingControls = { missing_profile_rate?: "catalog" | "block"; allow_overrides?: boolean; default_profile_id?: string | null };
type DiscountStage = { method: "pre_tax_percentage"; percent: string };
type ManualExample = { description: string; rate: Rate["rate"]; gst_percent: string };
type SandboxExample = { product_id: string | null; qty: number; profile_id: string | null; manual?: ManualExample | null;
  place_of_supply?: string | null };
type Draft = PricingControls & { id: string; base_pricing_id: string; base_calculation_id: string; revision?: number; profiles: Profile[]; approved_by?: string; approved_at?: string;
  review_digest?: string; review_report?: Review; activated_revision_id?: string; activated_at?: string; activated_by?: string;
  line_discount: DiscountStage | null; example: SandboxExample | null };
type ConfigValues = Pick<Draft, "profiles" | "line_discount" | "missing_profile_rate" | "allow_overrides" | "default_profile_id"> & { example?: SandboxExample | null };
type Workspace = { active: PricingControls & { id: string; profiles: Profile[]; calculation: { id: string; line_discount: DiscountStage | null } };
  drafts: Draft[]; actors?: Record<string, string>; baseline?: ConfigValues & { approval_reference: string };
  actor_id?: string; products?: CatalogProduct[] };
type Example = { blocked: string } | { rate: Rate["rate"]; taxable: string; total: string; cgst: string; sgst: string;
  igst?: string; discount: string; source: string };
type Comparison = { product_id: string | null; profile_id: string | null; product?: string; removed_missing_product?: boolean;
  current?: Example; proposed?: Example; payable_difference?: string | null; quantity?: number; place_of_supply?: string; seller_state?: string };
type Review = { revision: number; digest: string; scope: string; comparisons: Comparison[]; sandbox?: Comparison;
  controls?: { current_fallback: string; proposed_fallback: string; current_overrides: boolean; proposed_overrides: boolean;
    current_default?: string | null; proposed_default?: string | null };
  profile_changes?: { current?: Omit<Profile, "rates"> | null; proposed?: Omit<Profile, "rates"> | null }[];
  calculation_changes: boolean; pricing_changes: boolean; current_discount: string | null; proposed_discount: string | null };

const input = "block w-full mt-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm";
const button = "rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50";
const primary = "rounded-lg bg-blue-700 px-3 py-2 text-sm font-semibold text-white hover:bg-blue-800 disabled:opacity-50";
const endpoint = "/v2/billing/pricing";
const sourceLabels: Record<string, string> = { catalog: "Catalog", profile: "Named profile", catalog_fallback: "Catalog fallback", manual: "Manual test rate" };
const fallbackLabels = { catalog: "Use verified catalog rate", block: "Require a profile rate" };
const productResultLimit = 60;
const emptyManual: ManualExample = { description: "", rate: { amount: "", basis: "exclusive" }, gst_percent: "" };

function productMatches(product: CatalogProduct, search: string) {
  return `${product.name} ${product.hsn}`.toLowerCase().includes(search.trim().toLowerCase());
}

function BulkRates({ products, update }: { products: CatalogProduct[]; update: (rates: Rate[]) => void }) {
  const [amount, setAmount] = useState("");
  const [basis, setBasis] = useState<PriceBasis>("exclusive");
  return <details className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
    <summary className="cursor-pointer font-medium text-slate-800">Set one rate for filtered products</summary>
    <p className="mt-2 text-slate-600">Use the product filter above to choose the group. Existing draft rates for these products will be replaced.</p>
    {products.length > 0 && <ul className="mt-2 max-h-24 overflow-auto pl-5 list-disc text-slate-600">
      {products.map(product => <li key={product.id}>{product.name} · {product.hsn}</li>)}
    </ul>}
    <div className="mt-2 flex flex-wrap items-end gap-3">
      <label>Bulk amount (₹)
        <input className={input} value={amount} inputMode="decimal" onChange={event => setAmount(event.target.value)} />
      </label>
      <label>Bulk GST basis
        <select className={input} value={basis} onChange={event => setBasis(event.target.value === "inclusive" ? "inclusive" : "exclusive")}>
          <option value="exclusive">Exclusive</option><option value="inclusive">Inclusive</option>
        </select>
      </label>
      <button className={button} type="button" disabled={!products.length || !/^\d{1,9}(\.\d{1,8})?$/.test(amount)}
        onClick={() => update(products.map(product => ({ product_id: product.id, unit: product.unit || "pcs", rate: { amount, basis } })))}>
        Apply to {products.length} products
      </button>
    </div>
  </details>;
}

type BasisReview = {
  price: string; gst_percent: string; basis: PriceBasis | null; comparison: string;
  cases: Record<PriceBasis, { payable: string; taxable: string; gst: string }>;
};
const basisLabels = { exclusive: "GST added to the catalog price", inclusive: "GST included in the catalog price" };

function CatalogPriceBasis({ catalog, onVerified }: { catalog: CatalogProduct[]; onVerified: () => void }) {
  const [productId, setProductId] = useState("");
  const [review, setReview] = useState<BasisReview>();
  const [selectedBasis, setSelectedBasis] = useState<PriceBasis>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [search, setSearch] = useState("");
  const path = `/v2/billing/catalog/${productId}/price-basis`;
  const options = catalog.filter(product => productMatches(product, search)).slice(0, productResultLimit);
  const selected = catalog.find(product => product.id === productId);

  const run = async (confirm = false) => {
    setBusy(true);
    setError("");
    try {
      if (confirm && review && selectedBasis) {
        await fetchApi(path, { method: "POST", body: { basis: selectedBasis, comparison: review.comparison }, timeoutMs: 7000 });
        setConfirmed(true);
        onVerified();
      }
      setReview(await fetchApi(path, { timeoutMs: 5000 }));
      setSelectedBasis(undefined);
    } catch (failure) {
      setReview(undefined);
      setSelectedBasis(undefined);
      setError(failure instanceof Error ? failure.message : "Could not review the catalog price.");
    } finally { setBusy(false); }
  };

  return <details className="rounded-xl border border-slate-200 bg-white p-4">
    <summary className="cursor-pointer font-semibold text-slate-900">Verify a catalog price basis</summary>
    <p className="mt-2 text-sm text-slate-600">Confirm how GST was intended to apply to an existing catalog amount. The stored amount stays the same.</p>
    {catalog.length > productResultLimit && <label className="mt-3 block text-sm text-slate-700">Find catalog product
      <input className={input} type="search" value={search} onChange={event => setSearch(event.target.value)} />
    </label>}
    <div className="mt-3 flex flex-wrap items-end gap-3">
      <label className="min-w-56 flex-1 text-sm font-medium text-slate-800">Catalog product to verify
        <select className={input} value={productId} disabled={busy} onChange={event => {
          setProductId(event.target.value); setReview(undefined); setSelectedBasis(undefined); setError(""); setConfirmed(false);
        }}>
          <option value="">Select a product</option>
          {selected && !options.includes(selected) && <option value={selected.id}>{selected.name}</option>}
          {options.map(product => <option key={product.id} value={product.id}>{product.name}</option>)}
        </select>
      </label>
      <button type="button" className={button} disabled={!productId || busy} onClick={() => void run()}>Compare price bases</button>
    </div>
    {busy && <p role="status" className="mt-2 text-sm text-slate-600">Checking the catalog price…</p>}
    {error && <p role="alert" className="mt-2 text-sm text-red-800">{error}</p>}
    {review && <div className="mt-4 space-y-3 text-sm text-slate-700">
      <p>Stored price ₹{review.price} · GST {review.gst_percent}% · one unit with the active calculation</p>
      {review.basis ? <p role="status">{confirmed ? "Price basis confirmed. " : "Verified price basis. "}{basisLabels[review.basis]}.</p> : <>
        <fieldset disabled={busy} className="grid gap-2 sm:grid-cols-2">
          <legend className="mb-2 font-medium">Choose the intended price basis</legend>
          {(Object.keys(basisLabels) as PriceBasis[]).map(basis => <label key={basis} className="flex gap-2 rounded-lg border border-slate-300 p-3">
            <input type="radio" name="catalog-price-basis" checked={selectedBasis === basis} onChange={() => setSelectedBasis(basis)} />
            <span>{basisLabels[basis]}<strong className="block">₹{review.cases[basis].payable} payable</strong>
              <span className="text-xs">₹{review.cases[basis].taxable} taxable · ₹{review.cases[basis].gst} GST</span></span>
          </label>)}
        </fieldset>
        <button type="button" className={primary} disabled={!selectedBasis || busy} onClick={() => void run(true)}>Confirm price basis</button>
      </>}
    </div>}
  </details>;
}

function AmountComparison({ row, title, preparation = false }: { row: Comparison; title: string; preparation?: boolean }) {
  return <div className="rounded-lg border border-slate-200 p-3">
    <h4 className="text-sm font-semibold text-slate-800">{title}</h4>
    {row.place_of_supply && <p className="mt-1 text-xs text-slate-600">Seller state {row.seller_state} · Example place of supply {row.place_of_supply}</p>}
    {row.removed_missing_product ? <p className="text-sm text-slate-600">A rate for a missing product is being removed.</p> :
      <dl className="mt-2 grid gap-4 text-sm text-slate-700 sm:grid-cols-2">{([ [preparation ? "Sample reference" : "Current", row.current], ["Proposed", row.proposed] ] as const).map(([label, example]) => example && <div key={label}>
        <dt className="font-semibold">{label}</dt>{"blocked" in example ? <dd>{example.blocked}</dd> : <>
        <dd>₹{example.total} payable</dd><dd>{sourceLabels[example.source] ?? example.source}</dd>
        <dd>₹{example.rate.amount} GST {example.rate.basis}</dd><dd>₹{example.taxable} taxable</dd>
        {Number(example.igst) > 0 ? <dd>₹{example.igst} IGST</dd> : <dd>₹{example.cgst} CGST · ₹{example.sgst} SGST</dd>}
        <dd>₹{example.discount} pre-tax discount</dd></>}
      </div>)}</dl>}
    {row.payable_difference != null && <p className="mt-2 text-sm font-medium text-slate-800">
      Change in payable {Number(row.payable_difference) < 0 ? "−" : Number(row.payable_difference) > 0 ? "+" : ""}₹{row.payable_difference.replace(/^-/, "")}
    </p>}
  </div>;
}

export function PricingConfiguration({ unverifiedProducts, refreshReadiness, preparation = false }: {
  unverifiedProducts?: number | null; refreshReadiness: () => void; preparation?: boolean;
}) {
  const [workspace, setWorkspace] = useState<Workspace>();
  const [catalog, setCatalog] = useState<CatalogProduct[]>([]);
  const [draft, setDraft] = useState<Draft>();
  const [review, setReview] = useState<Review>();
  const [preview, setPreview] = useState<Comparison>();
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [productFilter, setProductFilter] = useState("");
  const [testProductFilter, setTestProductFilter] = useState("");
  const [advanced, setAdvanced] = useState(false);

  const execute = useCallback(async (action: () => Promise<void>) => {
    setBusy(true); setError(""); setMessage("");
    try { await action(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "The pricing request failed."); }
    finally { setBusy(false); }
  }, []);

  const loadWorkspace = useCallback(async () => {
    if (preparation) {
      const next: Workspace = await fetchApi(`${endpoint}/preparation`, { timeoutMs: 5000 });
      const stored = sessionStorage.getItem(`shopmanager_pricing_preparation:${next.actor_id}`);
      setCatalog(next.products ?? []);
      setWorkspace(next);
      if (stored) {
        const saved: Draft = JSON.parse(stored);
        if (saved.base_pricing_id === next.active.id && saved.base_calculation_id === next.active.calculation.id) {
          setDraft(saved);
          setDirty(false);
        }
      }
      return;
    }
    const [next, products] = await Promise.all([fetchApi(endpoint, { timeoutMs: 5000 }), fetchApi("/products", { timeoutMs: 5000 })]);
    setWorkspace(next);
    setCatalog(listItems(products));
  }, [preparation]);
  useEffect(() => { void execute(loadWorkspace); }, [execute, loadWorkspace]);

  const loadDraft = (next: Draft) => {
    setDraft(next); setReview(next.review_report); setPreview(undefined); setDirty(false); setError(""); setMessage("");
  };
  const newDraft = (source?: ConfigValues) => {
    if (!workspace) return;
    loadDraft({ id: crypto.randomUUID(), base_pricing_id: workspace.active.id, profiles: source?.profiles ?? workspace.active.profiles,
      base_calculation_id: workspace.active.calculation.id, line_discount: source ? source.line_discount : workspace.active.calculation.line_discount,
      missing_profile_rate: source ? source.missing_profile_rate : workspace.active.missing_profile_rate,
      default_profile_id: source ? source.default_profile_id : workspace.active.default_profile_id,
      allow_overrides: source ? source.allow_overrides : workspace.active.allow_overrides, example: source?.example ?? null });
    if (source) {
      setDirty(true);
      setMessage("Earlier settings copied to a new draft. Review and approve them against the current configuration.");
    }
  };
  const editDraft = (change: Partial<Draft>) => {
    if (!draft) return;
    setDirty(true); setReview(undefined); setPreview(undefined);
    setDraft({ ...draft, ...change, approved_by: undefined, review_digest: undefined, review_report: undefined });
  };
  const edit = (profiles: Profile[]) => editDraft({ profiles, default_profile_id: profiles.some(profile =>
    profile.id === draft?.default_profile_id && profile.enabled !== false && profile.available_to !== "administrators")
    ? draft?.default_profile_id : null });
  const updateProfile = (next: Profile) => edit(draft!.profiles.map(profile => profile.id === next.id ? next : profile));
  const updateRate = (profile: Profile, index: number, next: Rate) => updateProfile({ ...profile,
    rates: profile.rates.map((rate, i) => i === index ? next : rate) });
  const editExample = (change: Partial<SandboxExample>) => editDraft({ example: {
    product_id: null, qty: 1, profile_id: null, ...draft?.example, ...change,
  } });
  const draftPath = `${endpoint}/drafts/${draft?.id}`;
  const sandboxPath = preparation ? `${endpoint}/preparation/sandbox` : `${endpoint}/sandbox`;
  const reviewBody = review ? { revision: review.revision, digest: review.digest } : undefined;
  const current = draft?.base_pricing_id === workspace?.active.id && draft?.base_calculation_id === workspace?.active.calculation.id;
  const editable = !!draft && current && !draft.activated_revision_id;
  const approved = !!review && draft?.review_digest === review.digest && !!draft.approved_by;
  const filteredProducts = useMemo(() => catalog.filter(product => productMatches(product, productFilter)).slice(0, productResultLimit), [catalog, productFilter]);
  const testProducts = useMemo(() => catalog.filter(product => productMatches(product, testProductFilter)).slice(0, productResultLimit), [catalog, testProductFilter]);
  const testProduct = catalog.find(product => product.id === draft?.example?.product_id);
  const sample = draft?.example;
  const hasExample = !!(sample?.product_id || sample?.manual);
  const exampleReady = hasExample && Number.isInteger(sample?.qty) && (sample?.qty ?? 0) > 0 && (sample?.qty ?? 0) <= 10000000
    && (!sample?.place_of_supply || /^\d{2}$/.test(sample.place_of_supply))
    && (!sample?.manual || (!!sample.manual.description.trim() && sample.manual.rate.amount !== "" && sample.manual.gst_percent !== ""));
  const payload = draft ? { active_revision_id: draft.base_pricing_id, active_calculation_id: draft.base_calculation_id,
    profiles: draft.profiles, revision: draft.revision ?? null,
    missing_profile_rate: draft.missing_profile_rate ?? "catalog", allow_overrides: draft.allow_overrides ?? true,
    default_profile_id: draft.default_profile_id ?? null,
    line_discount: draft.line_discount ?? null, example: hasExample ? draft.example : null } : undefined;

  return <section aria-label="Pricing configuration" aria-busy={busy} className="max-w-4xl space-y-5 lg:p-2">
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <h2 className="text-lg font-semibold text-slate-900">{preparation ? "Prepare and test pricing" : "Billing & Pricing"}</h2>
      <p className="mt-1 text-sm text-slate-600">{preparation
        ? "Try named rates and calculation rules with sample products. Drafts are saved in this browser tab. The comparison uses sample reference rules."
        : "Set alternative product rates, choose invoice calculation settings and review their effect before activation."}</p>
      {workspace && <div className="mt-4 flex flex-wrap items-center gap-3">
        <button type="button" className={primary} disabled={busy || dirty} onClick={() => newDraft()}>{preparation ? "Start preparation draft" : "Duplicate active configuration"}</button>
        {!preparation && <>
          <span className="text-sm text-slate-600">{workspace.active.profiles.filter(profile => profile.enabled !== false).length} active profiles</span>
          <span className="text-sm text-slate-600">Active line discount {workspace.active.calculation.line_discount ? `${workspace.active.calculation.line_discount.percent}%` : "Off"}</span>
        </>}
      </div>}
      {workspace && !preparation && <p className="mt-2 text-sm text-slate-600">Missing profile rate: {fallbackLabels[workspace.active.missing_profile_rate ?? "catalog"]}. Overrides: {workspace.active.allow_overrides === false ? "off" : "administrators only"}.</p>}
    </div>
    {error && <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800" role="alert">{error}
      <button className="ml-2 underline" type="button" disabled={busy} onClick={() => void execute(loadWorkspace)}>Reload pricing</button></div>}
    {message && <p className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900" role="status">{message}</p>}
    {busy && <p role="status" className="text-sm text-slate-600">Working on pricing configuration…</p>}
    {!!unverifiedProducts && <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950">{unverifiedProducts} catalog products need a verified GST rate or price basis before use in Billing.</p>}
    {workspace && !preparation && <CatalogPriceBasis catalog={catalog} onVerified={refreshReadiness} />}

    {workspace && workspace.drafts.length > 0 && <section className="rounded-xl border border-slate-200 bg-white p-4">
      <h3 className="font-semibold text-slate-900">Drafts and activation history</h3>
      {workspace.baseline && <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
        <p className="text-sm text-slate-700">Baseline approval {workspace.baseline.approval_reference}</p>
        <button type="button" className={button} disabled={busy || dirty} onClick={() => newDraft(workspace.baseline)}>Restore baseline as draft</button>
      </div>}
      <ul className="mt-2 max-h-72 divide-y divide-slate-100 overflow-auto">
        {workspace.drafts.map(row => <li className="flex flex-wrap items-center justify-between gap-3 py-2" key={row.id}>
          <div className="text-sm text-slate-700"><span className="font-medium">{row.profiles.map(profile => profile.name).join(", ") || "Catalog only"}</span>
            <p className="text-xs text-slate-600">{row.activated_at ? `Activated ${new Date(row.activated_at).toLocaleString()}` : row.approved_by ? "Approved, awaiting activation" : "Draft"}</p>
            {row.activated_by && <p className="text-xs text-slate-600">Activated by {workspace.actors?.[row.activated_by] ?? row.activated_by}</p>}
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={button} disabled={busy || dirty} onClick={() => loadDraft(row)}>Open {row.activated_at ? "revision" : "draft"}</button>
            {row.activated_at && <button type="button" className={button} disabled={busy || dirty} onClick={() => newDraft(row)}>Restore as draft</button>}
          </div>
        </li>)}
      </ul>
    </section>}

    {draft && <form className="space-y-4" onSubmit={event => {
      event.preventDefault();
      void execute(async () => {
        if (preparation) {
          await fetchApi(`${endpoint}/preparation/validate`, { method: "POST", timeoutMs: 5000, body: payload });
          sessionStorage.setItem(`shopmanager_pricing_preparation:${workspace?.actor_id}`, JSON.stringify(draft));
          setDirty(false);
          setMessage("Preparation draft saved in this tab.");
          return;
        }
        const saved = await fetchApi(draftPath, { method: "PUT", timeoutMs: 5000, body: payload });
        loadDraft(saved);
        await loadWorkspace();
        setMessage("Billing and pricing draft saved.");
      });
    }}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-slate-900">{draft.activated_revision_id ? "Activated configuration" : "Edit billing and pricing draft"}</h3>
        {dirty && <button type="button" className={button} disabled={busy} onClick={() => {
          const saved = workspace?.drafts.find(row => row.id === draft.id);
          if (preparation) { setDraft(undefined); setDirty(false); void execute(loadWorkspace); }
          else if (saved) loadDraft(saved);
          else { setDraft(undefined); setDirty(false); }
        }}>Discard unsaved edits</button>}
      </header>
      {!current && !draft.activated_revision_id && <p className="text-sm text-slate-600">This draft belongs to a previous active revision. Start a new draft from the current profiles to make changes.</p>}
      <nav aria-label="Draft sections" className="flex flex-wrap gap-4 text-sm font-medium text-blue-800">
        <a className="underline underline-offset-4" href="#pricing-profiles">Pricing profiles</a>
        <a className="underline underline-offset-4" href="#calculation-rules">Calculation rules</a>
        <a className="underline underline-offset-4" href="#pricing-sandbox">Test a bill</a>
      </nav>
      <fieldset disabled={!editable || busy} className="min-w-0 space-y-3">
        <section id="calculation-rules" className="scroll-mt-8 space-y-3 rounded-xl border border-slate-200 bg-white p-4" aria-label="Invoice calculation stages">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="font-semibold text-slate-900">Invoice calculation</h4>
            <button className={button} type="button" aria-expanded={advanced} aria-controls="billing-stages" onClick={() => setAdvanced(!advanced)}>
              {advanced ? "Simple view" : "Advanced view"}
            </button>
          </div>
          <div className="space-y-2 text-sm text-slate-700">
              <label className="block">Pre-tax line discount method<select className={input} value={draft.line_discount?.method ?? "none"}
                onChange={event => editDraft({ line_discount: event.target.value === "none" ? null : { method: "pre_tax_percentage", percent: "" } })}>
                <option value="none">No discount</option><option value="pre_tax_percentage">Percentage of each line before GST</option>
              </select></label>
              {draft.line_discount && <label className="block">Line discount (%)<input className={input} type="number" required min="0" max="100" step="0.0001"
                value={draft.line_discount.percent} onChange={event => editDraft({ line_discount: { method: "pre_tax_percentage", percent: event.target.value } })} /></label>}
          </div>
          {advanced && <ol id="billing-stages" className="ml-5 list-decimal space-y-2 text-sm text-slate-700">
            <li>Resolve the selling rate and GST basis. The inclusive-rate compatibility conversion uses four decimal places.</li>
            <li>Multiply the pre-tax unit rate by quantity.</li>
            <li>Apply the configured line discount. Round the discount half up to paise before reducing the taxable amount.</li>
            <li>Calculate GST on the discounted base using the place of supply. Round the taxable line and each compatibility tax component to paise.</li>
            <li>Sum the taxable lines and tax components to compute the payable amount.</li>
          </ol>}
        </section>
        <section id="pricing-profiles" className="scroll-mt-8 grid gap-3 rounded-xl border border-slate-200 bg-white p-4 sm:grid-cols-2" aria-label="Pricing controls">
          <div className="flex flex-wrap items-center justify-between gap-3 sm:col-span-2">
            <h4 className="font-semibold text-slate-900">Pricing profiles</h4>
            {editable && <button className={button} type="button" onClick={() => edit([...draft.profiles, { id: crypto.randomUUID(), name: "", rates: [] }])}>Add profile</button>}
          </div>
          <label className="text-sm text-slate-700">Default pricing profile
            <select className={input} value={draft.default_profile_id ?? ""} onChange={event => editDraft({ default_profile_id: event.target.value || null })}>
              <option value="">Standard catalog</option>
              {draft.profiles.filter(profile => profile.enabled !== false && profile.available_to !== "administrators").map(profile =>
                <option key={profile.id} value={profile.id}>{profile.name.trim() || "Unnamed profile"}</option>)}
            </select>
            <span className="mt-1 block text-xs text-slate-600">Preselects the rate list for a new sale. Cashiers can choose an eligible alternative.</span>
          </label>
          <label className="text-sm text-slate-700">When a profile has no product rate
            <select className={input} value={draft.missing_profile_rate ?? "catalog"} onChange={event =>
              editDraft({ missing_profile_rate: event.target.value === "block" ? "block" : "catalog" })}>
              <option value="catalog">{fallbackLabels.catalog}</option><option value="block">{fallbackLabels.block}</option>
            </select>
          </label>
          <label className="text-sm text-slate-700">Manual price overrides
            <select className={input} value={draft.allow_overrides === false ? "off" : "on"}
              onChange={event => editDraft({ allow_overrides: event.target.value === "on" })}>
              <option value="on">Administrators only, with a reason</option><option value="off">Off</option>
            </select>
          </label>
        </section>
        {editable && <label className="block text-sm text-slate-700">Filter products for rate assignment<input className={input} type="search" value={productFilter} onChange={event => setProductFilter(event.target.value)} /></label>}
        {editable && catalog.length > productResultLimit && <p className="text-xs text-slate-600">Search by product name or HSN to narrow the first {productResultLimit} results.</p>}
        {editable && filteredProducts.length === 0 && <p role="status" className="text-sm text-slate-600">No catalog products match the current search.</p>}
        {draft.profiles.map((profile, profileIndex) => <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" key={profile.id}>
          <div className="flex flex-wrap items-end gap-2"><label className="min-w-40 flex-1 text-sm text-slate-700">Profile name {profileIndex + 1}
            <input className={input} required maxLength={100} value={profile.name} onChange={event => updateProfile({ ...profile, name: event.target.value })} /></label>
            {editable && <div className="flex flex-wrap gap-2">
              <button className={button} type="button" onClick={() => {
                let name = `${profile.name.slice(0, 88)} copy`;
                let number = 2;
                while (draft.profiles.some(row => row.name.trim().toLowerCase() === name.toLowerCase())) {
                  name = `${profile.name.slice(0, 88)} copy ${number++}`;
                }
                edit([...draft.profiles, { ...profile, id: crypto.randomUUID(), name }]);
              }}>Duplicate profile</button>
              <button className={button} type="button" onClick={() => edit(draft.profiles.filter(row => row.id !== profile.id))}>Remove profile</button>
            </div>}
          </div>
          <div className="flex flex-wrap items-end gap-3 text-sm text-slate-700">
            <label className="flex items-center gap-2"><input type="checkbox" checked={profile.enabled !== false}
              onChange={event => updateProfile({ ...profile, enabled: event.target.checked })} />Available in Billing</label>
            <label>Who can select this profile<select className={input} value={profile.available_to ?? "cashiers"}
              onChange={event => updateProfile({ ...profile, available_to: event.target.value === "administrators" ? "administrators" : "cashiers" })}>
              <option value="cashiers">All cashiers</option><option value="administrators">Administrators only</option>
            </select></label>
          </div>
          {profile.rates.length === 0 && <p className="text-sm text-slate-600">This profile has no product rates yet.</p>}
          {profile.rates.map((rate, index) => <div className="grid items-end gap-2 sm:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_minmax(0,1fr)_auto]" key={index}>
            <label className="text-sm text-slate-700">Product<select className={input} aria-label="Product for profile rate" required value={rate.product_id} onChange={event => {
              const product = catalog.find(row => row.id === event.target.value);
              if (product) updateRate(profile, index, { ...rate, product_id: product.id, unit: product.unit || "pcs" });
            }}>
              <option value="" disabled>Select product</option>
              {rate.product_id && !filteredProducts.some(product => product.id === rate.product_id) && <option value={rate.product_id}>{catalog.find(product => product.id === rate.product_id)?.name ?? "Unavailable product"}</option>}
              {filteredProducts.filter(product => product.id === rate.product_id || !profile.rates.some(row => row.product_id === product.id)).map(product => <option key={product.id} value={product.id}>{product.name} (₹{product.price})</option>)}
            </select></label>
            <label className="text-sm text-slate-700">Rate (₹)<input className={input} type="number" required min="0" step="any" value={rate.rate.amount}
              onChange={event => updateRate(profile, index, { ...rate, rate: { ...rate.rate, amount: event.target.value } })} /></label>
            <label className="text-sm text-slate-700">GST basis<select className={input} value={rate.rate.basis}
              onChange={event => updateRate(profile, index, { ...rate, rate: { ...rate.rate, basis: event.target.value === "inclusive" ? "inclusive" : "exclusive" } })}>
              <option value="exclusive">Exclusive</option><option value="inclusive">Inclusive</option>
            </select></label>
            {editable && <button className={button} type="button" aria-label={`Remove rate ${index + 1} from ${profile.name}`} onClick={() => updateProfile({ ...profile, rates: profile.rates.filter((_, i) => i !== index) })}>Remove</button>}
          </div>)}
          {editable && <button className={button} type="button" onClick={() => updateProfile({ ...profile,
            rates: [...profile.rates, { product_id: "", unit: "pcs", rate: { amount: "", basis: "exclusive" } }] })}>Add product rate</button>}
          {editable && <BulkRates products={productFilter.trim() ? filteredProducts : []} update={rates => {
            const affected = new Set(rates.map(rate => rate.product_id));
            updateProfile({ ...profile, rates: [...profile.rates.filter(rate => !affected.has(rate.product_id)), ...rates] });
          }} />}
        </div>)}
        <section id="pricing-sandbox" className="scroll-mt-8 space-y-3 rounded-xl border border-slate-200 bg-white p-4" aria-label="Test a bill">
          <h4 className="font-semibold text-slate-900">Test a bill</h4>
          <p className="text-sm text-slate-600">{preparation
            ? "Compare your draft against the sample rates and sample seller state 32. The preview uses the billing calculator."
            : "Compare the current and draft policies with a catalog product or a manual test rate. The example is saved with the draft for approval."}</p>
          <label className="block text-sm text-slate-700">Test rate source<select className={input} value={sample?.manual ? "manual" : "catalog"}
            onChange={event => editExample({ manual: event.target.value === "manual" ? emptyManual : null, product_id: null, profile_id: null })}>
            <option value="catalog">Catalog product</option><option value="manual">Manual test rate</option>
          </select></label>
          {!sample?.manual && catalog.length > productResultLimit && <label className="block text-sm text-slate-700">Find a test product
            <input className={input} type="search" value={testProductFilter} onChange={event => setTestProductFilter(event.target.value)} />
          </label>}
          <div className="grid gap-3 sm:grid-cols-2">
            {sample?.manual ? <>
              <label className="text-sm text-slate-700">Test item description<input className={input} maxLength={200} required value={sample.manual.description}
                onChange={event => editExample({ manual: { ...sample.manual!, description: event.target.value } })} /></label>
              <label className="text-sm text-slate-700">Test unit rate (₹)<input className={input} type="number" min={0} step="any" required value={sample.manual.rate.amount}
                onChange={event => editExample({ manual: { ...sample.manual!, rate: { ...sample.manual!.rate, amount: event.target.value } } })} /></label>
              <label className="text-sm text-slate-700">Test rate GST basis<select className={input} value={sample.manual.rate.basis}
                onChange={event => editExample({ manual: { ...sample.manual!, rate: { ...sample.manual!.rate, basis: event.target.value === "inclusive" ? "inclusive" : "exclusive" } } })}>
                <option value="exclusive">Exclusive</option><option value="inclusive">Inclusive</option>
              </select></label>
              <label className="text-sm text-slate-700">Test GST (%)<input className={input} type="number" min={0} max={100} step="0.0001" required value={sample.manual.gst_percent}
                onChange={event => editExample({ manual: { ...sample.manual!, gst_percent: event.target.value } })} /></label>
            </> : <>
            <label className="text-sm text-slate-700">Test product<select className={input} value={sample?.product_id ?? ""}
              onChange={event => editExample({ product_id: event.target.value || null })}>
              <option value="">Choose product</option>
              {testProduct && !testProducts.includes(testProduct) && <option value={testProduct.id}>{testProduct.name}</option>}
              {testProducts.map(product => <option key={product.id} value={product.id}>{product.name}</option>)}
            </select></label>
            <label className="text-sm text-slate-700">Test pricing profile<select className={input} value={sample?.profile_id ?? ""}
              onChange={event => editExample({ profile_id: event.target.value || null })}>
              <option value="">Catalog</option>{draft.profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.name || "Unnamed profile"}</option>)}
            </select></label>
            </>}
            <label className="text-sm text-slate-700">Test quantity<input className={input} type="number" min={1} max={10000000} step={1}
              value={sample?.qty ?? 1} onChange={event => editExample({ qty: Number(event.target.value) })} /></label>
            <label className="text-sm text-slate-700">Test place of supply<input className={input} inputMode="numeric" maxLength={2} pattern="[0-9]{2}"
              placeholder="Use the seller state" value={sample?.place_of_supply ?? ""} onChange={event => editExample({ place_of_supply: event.target.value || null })} />
              <span className="mt-1 block text-xs text-slate-600">Enter a two-digit GST state code for a delivery example.</span>
            </label>
          </div>
          {editable && <button className={button} type="button" disabled={!exampleReady}
            onClick={() => void execute(async () => {
              setPreview(await fetchApi(sandboxPath, { method: "POST", body: payload, timeoutMs: 5000 }));
            })}>Preview test invoice</button>}
          {preview && <AmountComparison preparation={preparation} row={preview} title={`${preview.product} · ${preview.quantity} units`} />}
        </section>
        {editable && <div className="flex flex-wrap gap-2">
          <button className={primary} type="submit" disabled={!dirty}>Save draft</button>
          {!preparation && <button className={button} type="button" disabled={!draft.revision || dirty} onClick={() => void execute(async () => {
            setPreview(undefined);
            setReview(await fetchApi(`${draftPath}/review`, { timeoutMs: 5000 }));
          })}>Preview and review changes</button>}
        </div>}
      </fieldset>
    </form>}

    {review && <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4" aria-label="Pricing impact review">
      <h3 className="font-semibold text-slate-900">Review billing and pricing changes</h3>
      {draft?.approved_by && <p className="text-sm text-slate-600">Approved by {workspace?.actors?.[draft.approved_by] ?? draft.approved_by}
        {draft.approved_at ? ` on ${new Date(draft.approved_at).toLocaleString()}` : ""}. Approval reference {draft.id}.</p>}
      {review.controls && review.controls.current_fallback !== review.controls.proposed_fallback && <p className="text-sm text-slate-700">
        For products without a profile rate, the new policy will {review.controls.proposed_fallback === "block" ? "require a covered profile or Catalog selection" : "use the verified catalog rate"}.</p>}
      {review.controls && review.controls.current_overrides !== review.controls.proposed_overrides && <p className="text-sm text-slate-700">
        Manual price overrides will be {review.controls.proposed_overrides ? "available to administrators with a reason" : "off"}.</p>}
      {review.controls && review.controls.current_default !== review.controls.proposed_default && <p className="text-sm text-slate-700">
        Default for new sales: {draft?.profiles.find(profile => profile.id === review.controls?.proposed_default)?.name ?? "Standard catalog"}.</p>}
      {!!review.profile_changes?.length && <ul className="list-disc space-y-1 pl-5 text-sm text-slate-700">
        {review.profile_changes.map(({ current, proposed }) => <li key={proposed?.id ?? current?.id}>
          {current && proposed && current.name !== proposed.name ? `${current.name} renamed to ${proposed.name}. ` : ""}
          {proposed ? `${proposed.name} will be ${proposed.enabled === false ? "inactive" : proposed.available_to === "administrators" ? "available to administrators only" : "available to all cashiers"}.`
            : `${current?.name} will be removed from the active configuration.`}
        </li>)}
      </ul>}
      {review.calculation_changes && <p className="text-sm text-slate-700">The line discount changes from {review.current_discount ? `${review.current_discount}%` : "Off"} to {review.proposed_discount ? `${review.proposed_discount}%` : "Off"} on invoices quoted after activation.</p>}
      {review.comparisons.length === 0 && <p className="text-sm text-slate-600">No product rate comparisons are needed for this revision.</p>}
      {[...review.comparisons, ...(review.sandbox ? [review.sandbox] : [])].map((row, index) => <AmountComparison
        key={`${row.profile_id}:${row.product_id}:${index}`} row={row}
        title={`${row === review.sandbox ? "Test invoice · " : ""}${row.product ?? "Removed catalog product"} · ${row.quantity ?? 1} units · ${row.profile_id ? draft?.profiles.find(profile => profile.id === row.profile_id)?.name ?? "Removed profile" : "Catalog"}`} />)}
      {editable && <div className="flex flex-wrap gap-2">
        <p className="w-full text-sm text-slate-600">New quotes use the activated configuration. Open quotes are checked again before saving. Issued invoices keep their saved amounts.</p>
        <button type="button" className={primary} disabled={busy || approved || !(review.calculation_changes || review.pricing_changes)} onClick={() => void execute(async () => {
          const saved = await fetchApi(`${draftPath}/approval`, { method: "POST", body: reviewBody, timeoutMs: 5000 });
          setDraft(saved); await loadWorkspace(); setMessage("This comparison is approved. Activate it to apply it to new quotes.");
        })}>Approve reviewed configuration</button>
        <button type="button" className={button} disabled={busy || !approved || !editable} onClick={() => void execute(async () => {
          await fetchApi(`${draftPath}/activation`, { method: "POST", body: reviewBody, timeoutMs: 8000 });
          await loadWorkspace(); setDraft(undefined); setReview(undefined); setMessage("Billing and pricing configuration activated for new quotes.");
        })}>Activate approved configuration</button>
      </div>}
    </section>}
  </section>;
}
