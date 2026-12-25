import { useState } from "react";
import type { FormEvent, RefObject } from "react";
import { Pencil, Plus, Search, Trash2 } from "lucide-react";
import type { InvoiceItem, Product } from "./billingTypes";
import { computeItemTotals } from "./billingTypes";
import { fmt } from "./billingUtils";
import type { PriceOverride } from "./authoritativeQuote";

const GST_RATES = [0, 5, 12, 18, 28];
const INPUT = "h-8 w-full rounded-md border border-slate-200 bg-white px-2 text-sm text-slate-800 outline-none focus:border-blue-400 focus:ring-1 focus:ring-blue-400 disabled:bg-slate-50 read-only:bg-slate-50";
const SECONDARY = "rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50";
const TEXT_BUTTON = "rounded-md px-1.5 py-1 text-xs font-semibold text-blue-700 hover:bg-blue-50 disabled:opacity-50";
const HEAD = "bg-slate-50 text-xs font-semibold text-slate-600";
const CELL = "px-2.5 py-2";

function priceDetails(item: InvoiceItem) {
  const price = item.quoted;
  if (!price) return null;
  const source = price.source === "profile" ? price.profile_name : {
    catalog: "Catalog", catalog_fallback: "Catalog fallback", manual: "Manual rate", override: "Authorized override",
  }[price.source];
  return `${source} · ₹${price.rate.amount} per ${item.unit} · GST ${price.rate.basis}${price.prior_rate ? ` · Previous ₹${price.prior_rate.amount}` : ""}`;
}

export function ProductCatalog({ products, disabled, editing, canAddManual, searchRef, onAdd, onManual }: {
  products: Product[];
  disabled: boolean;
  editing: boolean;
  canAddManual: boolean;
  searchRef: RefObject<HTMLInputElement>;
  onAdd: (product: Product) => void;
  onManual: () => void;
}) {
  const [query, setQuery] = useState("");
  const search = query.trim().toLowerCase();
  const matches = products.filter(product => product.name.toLowerCase().includes(search)
    || product.hsn.toLowerCase().includes(search) || product.code?.toLowerCase().includes(search));
  const exactCode = matches.find(product => product.code?.toLowerCase() === search);
  const exactNames = matches.filter(product => product.name.toLowerCase() === search);
  const keyboardMatch = exactCode ?? (exactNames.length === 1 ? exactNames[0] : matches.length === 1 ? matches[0] : undefined);

  return (
    <section aria-label="Products" className="flex min-h-0 min-w-0 flex-col bg-white">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-3 py-2">
        <h2 className="text-sm font-bold text-slate-800">Products</h2>
        {canAddManual && <button type="button" onClick={onManual} disabled={disabled || editing} className={TEXT_BUTTON}>Add manual item</button>}
        <div className="relative w-full">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-slate-400" />
          <input ref={searchRef} type="search" value={query} aria-label="Search products by code, name, or HSN"
            placeholder="Search by code, name, or HSN" className={INPUT + " pl-8"}
            onChange={event => setQuery(event.target.value)}
            onKeyDown={event => {
              if (event.key !== "Enter" || !search || editing || disabled) return;
              if (keyboardMatch) {
                event.preventDefault();
                onAdd(keyboardMatch);
              }
            }} />
        </div>
      </div>
      <div className="max-h-[42vh] min-h-0 flex-1 overflow-auto min-[1080px]:max-h-none">
        <table className="w-full text-left text-xs text-slate-700">
          <thead className={HEAD + " sticky top-0"}>
            <tr>
              <th scope="col" className={CELL}>Code</th>
              <th scope="col" className={CELL}>Product</th>
              <th scope="col" className={CELL}>Unit</th>
              <th scope="col" className={CELL + " text-right"}>Rate</th>
              <th scope="col" className={CELL}><span className="sr-only">Action</span></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {matches.map(product => (
              <tr key={product.id} className="hover:bg-slate-50">
                <td className={CELL + " whitespace-nowrap font-mono"}>{product.code || "—"}</td>
                <td className={CELL + " break-words"}>{product.name}<span className="ml-1.5 whitespace-nowrap text-[10px] text-slate-500">{product.hsn}</span></td>
                <td className={CELL + " whitespace-nowrap"}>{product.unit || "pcs"}</td>
                <td className={CELL + " whitespace-nowrap text-right tabular-nums"}>{fmt(product.price)}</td>
                <td className={CELL + " text-right"}><button type="button" aria-label={`Add ${product.name}`} onClick={() => onAdd(product)}
                  disabled={disabled || editing} className={SECONDARY + " text-blue-700"}>Add</button></td>
              </tr>
            ))}
            {matches.length === 0 && <tr><td colSpan={5} className="p-4 text-center text-slate-500">No products found</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  );
}

type ItemEditorState = { item: InvoiceItem; isNew: boolean };

export function CartItemEditor({ editor, authoritative, canOverride, canEnterManualRate, disabled, onCancel, onConfirm }: {
  editor: ItemEditorState;
  authoritative: boolean;
  canOverride?: boolean;
  canEnterManualRate?: boolean;
  disabled: boolean;
  onCancel: () => void;
  onConfirm: (item: InvoiceItem) => void;
}) {
  const [item, setItem] = useState(editor.item);
  const [quantity, setQuantity] = useState(String(item.qty));
  const [rate, setRate] = useState(String(item.rate));
  const [override, setOverride] = useState<PriceOverride | undefined>(item.override);
  const catalog = authoritative && !!item.productId;
  const editableRate = !authoritative || (!catalog && canEnterManualRate);
  const price = item.quoted;

  const confirm = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const description = item.description.trim();
    if (!description || (override && (!canOverride || !override.reason.trim())) || disabled) return;
    onConfirm({ ...item, description, hsn: item.hsn.trim(), qty: Number(quantity), rate: Number(rate), override });
  };

  return (
    <form aria-label={editor.isNew ? "Add item" : "Edit item"} onSubmit={confirm} onKeyDown={event => {
      if (event.key === "Escape") { event.preventDefault(); onCancel(); }
    }} className="m-2.5 shrink-0 rounded-md border border-blue-200 bg-blue-50/60 p-2.5">
      <fieldset disabled={disabled} className="min-w-0 space-y-2">
        {item.productId ? (
          <div className="flex flex-wrap items-baseline gap-x-2">
            <h3 className="text-sm font-bold text-slate-800">{item.description}</h3>
            <span className="text-xs text-slate-600">HSN {item.hsn || "—"}</span>
          </div>
        ) : (
          <div className="grid grid-cols-[minmax(0,1fr)_5.5rem_4.5rem] gap-2">
            <label className="text-xs font-medium text-slate-700">Description
              <input autoFocus={editor.isNew} required maxLength={200} className={INPUT} value={item.description}
                onChange={event => setItem({ ...item, description: event.target.value })} />
            </label>
            <label className="text-xs font-medium text-slate-700">HSN
              <input className={INPUT} maxLength={20} value={item.hsn} onChange={event => setItem({ ...item, hsn: event.target.value })} />
            </label>
            <label className="text-xs font-medium text-slate-700">Unit
              <input required className={INPUT} maxLength={20} value={item.unit} onChange={event => setItem({ ...item, unit: event.target.value })} />
            </label>
          </div>
        )}
        <div className="grid grid-cols-3 gap-2">
          <label className="text-xs font-medium text-slate-700">Quantity {item.unit && <span className="text-slate-500">({item.unit})</span>}
            <input aria-label="Quantity" type="number" autoFocus={!!item.productId || !editor.isNew} onFocus={event => event.target.select()}
              className={INPUT} min={1} max={Number.MAX_SAFE_INTEGER} step={1} required value={quantity} onChange={event => setQuantity(event.target.value)} />
          </label>
          <label className="text-xs font-medium text-slate-700">Rate
            <input type="number" className={INPUT} min={0} step="any" required={editableRate} readOnly={!editableRate}
              placeholder={catalog ? "From quote" : ""} value={catalog ? price?.rate.amount ?? "" : rate}
              onChange={event => setRate(event.target.value)} />
          </label>
          <label className="text-xs font-medium text-slate-700">GST
            <select className={INPUT} value={item.gstRate} disabled={!editableRate}
              onChange={event => setItem({ ...item, gstRate: Number(event.target.value) })}>
              {[...new Set([...GST_RATES, item.gstRate])].map(value => <option key={value} value={value}>{value}%</option>)}
            </select>
          </label>
        </div>
        {catalog && price && <p className="text-xs text-slate-600">{priceDetails(item)}</p>}
        {catalog && canOverride && !override &&
          <button type="button" className={TEXT_BUTTON} onClick={() => setOverride({
            amount: price?.rate.amount ?? "", basis: price?.rate.basis ?? "exclusive", reason: "",
          })}>Override rate</button>}
        {catalog && override && <>
          {canOverride && <div className="grid grid-cols-3 gap-2">
            <label className="text-xs">Override rate<input type="number" className={INPUT} min={0} step="any" required
              value={override.amount} onChange={event => setOverride({ ...override, amount: event.target.value })} /></label>
            <label className="text-xs">GST basis<select className={INPUT} value={override.basis}
              onChange={event => setOverride({ ...override, basis: event.target.value === "inclusive" ? "inclusive" : "exclusive" })}>
              <option value="exclusive">Exclusive</option><option value="inclusive">Inclusive</option></select></label>
            <label className="text-xs">Reason<input required maxLength={200} className={INPUT} value={override.reason}
              onChange={event => setOverride({ ...override, reason: event.target.value })} /></label>
          </div>}
          <button type="button" className={TEXT_BUTTON} onClick={() => setOverride(undefined)}>Remove override</button>
        </>}
        <div className="flex justify-end gap-2">
          <button type="button" className={SECONDARY} onClick={onCancel}>Cancel</button>
          <button type="submit" disabled={!item.description.trim() || (!!override && (!canOverride || !override.reason.trim()))}
            className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50">
            {editor.isNew && <Plus className="h-3.5 w-3.5" />}{editor.isNew ? "Add to Cart" : "Update Item"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}

export function CartLines({ items, authoritative, disabled, onEdit, onRemove }: {
  items: InvoiceItem[];
  authoritative: boolean;
  disabled: boolean;
  onEdit: (item: InvoiceItem) => void;
  onRemove: (id: string) => void;
}) {
  return (
    <div className="max-h-[42vh] min-h-0 flex-1 overflow-auto px-2.5 min-[1080px]:max-h-none">
      <table className="w-full text-left text-xs text-slate-700">
        <thead className={HEAD + " sticky top-0"}>
          <tr>
            {["Product", "Qty", "Rate", "GST", "Taxable", "Amount"].map((label, index) => (
              <th key={label} scope="col" className={CELL + (index ? " text-right" : "")}>{label}</th>
            ))}
            <th scope="col" className={CELL}><span className="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {items.map(item => {
            const totals = authoritative ? item.amounts : computeItemTotals(item);
            return (
              <tr key={item.id}>
                <td className={CELL + " min-w-24 break-words font-medium"}>
                  {item.description}
                  {item.quoted && <span className="mt-0.5 block text-[10px] font-normal text-slate-600">{priceDetails(item)}</span>}
                </td>
                <td className={CELL + " whitespace-nowrap text-right tabular-nums"}>{item.qty} {item.unit}</td>
                <td className={CELL + " whitespace-nowrap text-right tabular-nums"}>{authoritative && !item.amounts ? "—" : fmt(item.rate)}</td>
                <td className={CELL + " whitespace-nowrap text-right tabular-nums"}>{authoritative && !item.amounts ? "—" : `${item.gstRate}%`}</td>
                <td className={CELL + " whitespace-nowrap text-right tabular-nums"}>{totals ? fmt(totals.taxable) : "—"}</td>
                <td className={CELL + " whitespace-nowrap text-right tabular-nums"}>{totals ? fmt(totals.amount) : "—"}</td>
                <td className="whitespace-nowrap px-1">
                  <button type="button" aria-label={`Edit ${item.description}`} disabled={disabled} className={TEXT_BUTTON} onClick={() => onEdit(item)}><Pencil className="h-3.5 w-3.5" /></button>
                  <button type="button" aria-label={`Remove ${item.description}`} disabled={disabled} className="rounded-md p-1.5 text-slate-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-50"
                    onClick={() => onRemove(item.id)}><Trash2 className="h-3.5 w-3.5" /></button>
                </td>
              </tr>
            );
          })}
          {!items.length && <tr><td colSpan={7} className="p-4 text-center text-slate-500">Your cart is empty.</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
