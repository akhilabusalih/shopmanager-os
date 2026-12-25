import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Download, Eye, FileText, Printer, RotateCcw, Upload } from "lucide-react";
import { fetchApi, isolatedPrintHtml } from "../../../lib/api";

type Kind = "a4" | "thermal";
type Version = { id: string; name: string; uploaded_at: string; uploaded_by: string; previewed: boolean; activated_at?: string | null };
type Activation = { version_id: string | null; actor: string; at: string };
type Workspace = {
  can_manage: boolean; active_name: string; active_id: string | null; revision: string | null;
  width: string; versions: Version[]; activations: Activation[]; actors: Record<string, string>;
  craftmypdf_sample_ready?: boolean;
  craftmypdf_active?: boolean;
};
type Preview = { html: string; width: string; version: Version | null; interstate: boolean };
type Change = { operation: "activate" | "restore" | "delete"; version?: Version };

const button = "inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-blue-700 disabled:opacity-50";
const primary = "rounded-lg bg-blue-700 px-3 py-2 text-sm font-semibold text-white hover:bg-blue-800 focus-visible:outline-2 focus-visible:outline-blue-700 disabled:opacity-50";
const dateLabel = (value: string) => new Date(value).toLocaleString();

function Modal({ title, children, close }: { title: string; children: React.ReactNode; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const label = useId();
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => { node?.close(); };
  }, []);
  return <dialog ref={dialog} aria-labelledby={label} onCancel={event => { event.preventDefault(); close(); }}
    className="m-auto max-h-[90dvh] w-[min(95vw,58rem)] overflow-auto rounded-xl bg-white p-0 text-slate-900 shadow-xl backdrop:bg-slate-950/45">
    <header className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3">
      <h3 id={label} className="break-all text-base font-semibold">{title}</h3>
      <button type="button" className={button} onClick={close}>Close</button>
    </header>
    {children}
  </dialog>;
}

function TemplateCard({ kind }: { kind: Kind }) {
  const title = kind === "a4" ? "A4 GST Invoice Template" : "Thermal Receipt Template";
  const Icon = kind === "a4" ? FileText : Printer;
  const endpoint = `/templates/manage/${kind}`;
  const chooser = useRef<HTMLInputElement>(null);
  const frame = useRef<HTMLIFrameElement>(null);
  const [workspace, setWorkspace] = useState<Workspace>();
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [samplePdf, setSamplePdf] = useState<Blob>();
  const [sampleUrl, setSampleUrl] = useState("");
  const [frameReady, setFrameReady] = useState(false);
  const [confirm, setConfirm] = useState<Change>();

  const load = useCallback(async () => {
    setWorkspace(await fetchApi(endpoint, { timeoutMs: 6000 }));
  }, [endpoint]);
  const run = useCallback(async (label: string, action: () => Promise<void>) => {
    setBusy(label); setError(""); setNotice("");
    try { await action(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "The request could not be completed."); }
    finally { setBusy(""); }
  }, []);
  useEffect(() => { void run("Loading templates…", load); }, [load, run]);
  useEffect(() => {
    if (!samplePdf) { setSampleUrl(""); return; }
    const url = URL.createObjectURL(samplePdf);
    setSampleUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [samplePdf]);

  const showPreview = (version: Version | null, interstate = false) => void run("Rendering sample…", async () => {
    if (!version && workspace?.craftmypdf_active) {
      setSamplePdf(await fetchApi(`${endpoint}/preview`, {responseType: "blob", timeoutMs: 25000}));
      return;
    }
    const query = new URLSearchParams({ interstate: String(interstate) });
    if (version) query.set("version_id", version.id);
    const result = await fetchApi(`${endpoint}/preview?${query}`, { timeoutMs: 10000 });
    setFrameReady(false);
    setPreview({ ...result, version, interstate });
  });
  const change = async (operation: Change["operation"] | "previewed", version?: Version) => {
    await fetchApi(`${endpoint}/${operation}`, { method: "POST", timeoutMs: 10000,
      body: { revision: workspace?.revision ?? null, version_id: version?.id ?? null } });
    setConfirm(undefined);
    setPreview(undefined);
    await load();
    setNotice(operation === "restore" ? "Built-in template restored." : operation === "activate" ? "Template activated."
      : operation === "delete" ? "Draft removed." : "Test confirmed. This version is ready for activation.");
  };
  const uploaded = async (file: File) => {
    if (file.size > 65536) throw new Error("The template exceeds the 64 KB limit.");
    const query = new URLSearchParams({ filename: file.name });
    const row: Version = await fetchApi(`${endpoint}/upload?${query}`, { method: "POST", body: file,
      headers: { "Content-Type": "application/octet-stream" }, timeoutMs: 15000 });
    await load();
    setNotice(`${row.name} was validated and saved as a draft. Preview it to continue.`);
  };
  const downloadStarter = () => void run("Preparing download…", async () => {
    const { source, filename } = await fetchApi(`${endpoint}/starter`, { timeoutMs: 5000 });
    const address = URL.createObjectURL(new Blob([source], { type: "text/plain" }));
    const link = document.createElement("a");
    link.href = address;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(address), 1000);
  });
  const active = workspace?.activations[0];
  const wasActivated = (id: string) => workspace?.activations.some(event => event.version_id === id);

  return <section aria-label={title} className="space-y-4 rounded-xl border border-slate-200 bg-slate-50 p-4 sm:p-5">
    <header className="flex items-start justify-between gap-3">
      <div className="flex min-w-0 items-start gap-3">
        <Icon className="mt-1 h-5 w-5 shrink-0 text-slate-500" />
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
          {workspace && <p className="mt-1 break-words text-xs text-slate-600">{workspace.active_name}
            <span className="inline-block whitespace-nowrap"> · {kind === "a4" ? "A4 paper" : workspace.width}</span>
            {active && !workspace.craftmypdf_active && <> · {dateLabel(active.at)}</>}</p>}
        </div>
      </div>
      {workspace && <span className="shrink-0 rounded-full bg-emerald-100 px-2 py-1 text-xs font-semibold text-emerald-800">
        {workspace.craftmypdf_active ? "CraftMyPDF active" : workspace.active_id ? "Custom active" : "Default layout"}
      </span>}
    </header>
    {busy && <p role="status" className="text-sm text-slate-600">{busy}</p>}
    {notice && <p role="status" className="rounded-lg bg-emerald-50 p-2 text-sm text-emerald-900">{notice}</p>}
    {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-900">{error} <button className="underline" onClick={() => void run("Reloading templates…", load)}>Refresh list</button></p>}
    {workspace && <>
      <div className="flex flex-wrap gap-2">
        <button className={button} disabled={!!busy} onClick={() => showPreview(null)}><Eye size={16} /> Preview</button>
        {workspace.can_manage && <>
          <input ref={chooser} hidden type="file" accept=".html,.htm,.j2,.jinja,.jinja2" onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void run("Uploading and validating…", () => uploaded(file));
          }} />
          <button className={button} disabled={!!busy} onClick={() => chooser.current?.click()}><Upload size={16} /> Upload Custom</button>
          {!workspace.craftmypdf_active && <button className={button} disabled={!!busy} onClick={() => setConfirm({ operation: "restore" })}><RotateCcw size={16} /> Restore Default</button>}
          <button className={button} disabled={!!busy} onClick={downloadStarter}><Download size={16} /> Get starter file</button>
        </>}
      </div>
      {kind === "a4" && workspace.can_manage && !workspace.craftmypdf_active && <div className="space-y-1 border-t border-slate-200 pt-3">
        <button type="button" className={button} disabled={!!busy || !workspace.craftmypdf_sample_ready}
          onClick={() => void run("Rendering CraftMyPDF sample…", async () => {
            setSamplePdf(await fetchApi(`${endpoint}/craftmypdf-sample`, {
              method: "POST", responseType: "blob", timeoutMs: 20000,
            }));
          })}><Eye size={16} /> Preview CraftMyPDF Sample</button>
        <p className="text-xs text-slate-600">{workspace.craftmypdf_sample_ready
          ? "Renders the configured template with sample invoice data."
          : "Set CRAFTMYPDF_API_KEY on the backend to enable sample preview."}</p>
      </div>}
      {!workspace.can_manage && <p className="text-sm text-slate-600">An administrator can upload or change the active template.</p>}
      {workspace.can_manage && workspace.versions.length === 0 && <p className="text-sm text-slate-600">No custom templates uploaded.</p>}
      {workspace.versions.length > 0 && <details open className="rounded-lg border border-slate-200 bg-white p-3">
        <summary className="cursor-pointer text-sm font-semibold">Template versions</summary>
        <ul className="mt-2 divide-y divide-slate-100">
          {workspace.versions.map(version => {
            const current = workspace.active_id === version.id;
            const historical = !!version.activated_at || wasActivated(version.id);
            return <li key={version.id} className="space-y-2 py-3">
              <p className="break-all text-sm font-medium">{version.name} <span className="font-normal text-slate-600">· {current ? "Active" : historical ? "Previous" : version.previewed ? "Tested draft" : "Validated draft"}</span></p>
              <p className="text-xs text-slate-600">Version {version.id.slice(0, 8)} · {dateLabel(version.uploaded_at)} · {workspace.actors[version.uploaded_by] ?? version.uploaded_by}</p>
              <div className="flex flex-wrap gap-2">
                <button className={button} disabled={!!busy} onClick={() => showPreview(version)}>Preview version</button>
                {version.previewed && !current && !workspace.craftmypdf_active && <button className={button} disabled={!!busy} onClick={() => setConfirm({ operation: "activate", version })}>
                  {historical ? "Restore version" : "Activate version"}
                </button>}
                {!historical && <button className={button} disabled={!!busy} onClick={() => setConfirm({ operation: "delete", version })}>Delete draft</button>}
              </div>
            </li>;
          })}
        </ul>
      </details>}
      {!!workspace.activations.length && <details className="text-sm">
        <summary className="cursor-pointer font-medium">Activation history</summary>
        <ul className="mt-2 max-h-48 space-y-2 overflow-auto">
          {workspace.activations.map((event, index) => <li key={index} className="break-words text-slate-600">
            {event.version_id ? workspace.versions.find(row => row.id === event.version_id)?.name : "Built-in default"} · {dateLabel(event.at)} · {workspace.actors[event.actor] ?? event.actor}
          </li>)}
        </ul>
      </details>}
    </>}
    {samplePdf && <Modal title="A4 Invoice Preview · Sample" close={() => setSamplePdf(undefined)}>
      <div className="bg-slate-100 p-3">
        {sampleUrl && <iframe title="CraftMyPDF sample invoice PDF" src={`${sampleUrl}#view=Fit`}
          className="block h-[64dvh] w-full rounded-md bg-white" />}
      </div>
      <footer className="flex justify-end gap-2 border-t border-slate-200 px-4 py-3">
        {sampleUrl && <a className={button} href={sampleUrl} target="_blank" rel="noopener" aria-label="Open sample PDF for printing">
          <Printer size={16} /> Open printable PDF
        </a>}
      </footer>
    </Modal>}
    {preview && <Modal title={preview.version?.name ?? `${title} preview`} close={() => setPreview(undefined)}>
      <div className="space-y-3 bg-slate-100 p-3 sm:p-4">
        {error && <p role="alert" className="text-sm text-red-900">{error}</p>}
        <div className="flex flex-wrap items-center gap-2">
          <label className="text-sm">GST sample <select className={button} value={String(preview.interstate)} disabled={!!busy}
            onChange={event => showPreview(preview.version, event.target.value === "true")}>
            <option value="false">In-state</option><option value="true">Interstate</option>
          </select></label>
          <button className={button} disabled={!frameReady || !!busy} onClick={() => {
            try { frame.current?.contentWindow?.print(); }
            catch { setError("Could not open the print dialog."); }
          }}>Print sample</button>
          {preview.version && !preview.version.previewed && <button className={primary} disabled={!frameReady || !!busy}
            onClick={() => void run("Confirming the template test…", () => change("previewed", preview.version ?? undefined))}>Confirm test</button>}
        </div>
        <div className="overflow-auto rounded-lg border border-slate-300 bg-slate-200 p-2">
          <iframe ref={frame} title={`${kind === "a4" ? "A4" : "Thermal"} invoice preview`}
            sandbox="allow-same-origin allow-modals" srcDoc={isolatedPrintHtml(preview.html)} onLoad={() => setFrameReady(true)}
            className="mx-auto block bg-white" style={{ width: preview.width, height: kind === "a4" ? "297mm" : "620px" }} />
        </div>
      </div>
    </Modal>}
    {confirm && <Modal title={confirm.operation === "restore" ? "Restore built-in template" : confirm.operation === "delete" ? "Delete custom draft" : "Activate template version"}
      close={() => setConfirm(undefined)}>
      <div className="space-y-3 p-4">
        {error && <p role="alert" className="text-sm text-red-900">{error}</p>}
        <p className="text-sm text-slate-700">{confirm.operation === "delete" ? `Remove ${confirm.version?.name} from drafts?`
          : `Use ${confirm.version?.name ?? "the built-in layout"} for ${kind === "a4" ? "A4 invoices" : "thermal receipts"}, including reprints?`}</p>
        <button className={primary} disabled={!!busy} onClick={() => void run("Saving the template change…", () => change(confirm.operation, confirm.version))}>Confirm</button>
      </div>
    </Modal>}
  </section>;
}

export function InvoiceTemplateSettings() {
  return <div className="space-y-4">
    <TemplateCard kind="a4" />
    <TemplateCard kind="thermal" />
  </div>;
}
