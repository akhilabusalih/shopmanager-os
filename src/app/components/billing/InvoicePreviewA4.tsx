import { useEffect, useState } from "react";
import { fetchApi, isolatedPrintHtml } from "../../../lib/api";

export function InvoicePreviewA4({ input, awaitingQuote }: { input: string | null; awaitingQuote: boolean }) {
  const [retry, setRetry] = useState(0);
  const [response, setResponse] = useState<{ input: string; retry: number; html?: string; pdfUrl?: string; error?: string }>();

  useEffect(() => {
    if (!input) return;
    const controller = new AbortController();
    let pdfUrl: string | undefined;
    const timeout = setTimeout(() => {
      fetchApi("/templates/billing/preview", {
        method: "POST", body: JSON.parse(input), timeoutMs: 25000, signal: controller.signal, responseType: "blob",
      }).then(async (document: Blob) => {
        if (controller.signal.aborted) return;
        if (document.type === "application/pdf") {
          pdfUrl = URL.createObjectURL(document);
          setResponse({ input, retry, pdfUrl });
          return;
        }
        const {html} = JSON.parse(await document.text());
        if (!controller.signal.aborted) setResponse({ input, retry, html: isolatedPrintHtml(html) });
      }).catch((failure: unknown) => {
        if (!controller.signal.aborted) {
          setResponse({ input, retry, error: failure instanceof Error ? failure.message : "Preview unavailable." });
        }
      });
    }, 150);
    return () => {
      clearTimeout(timeout);
      controller.abort();
      if (pdfUrl) URL.revokeObjectURL(pdfUrl);
    };
  }, [input, retry]);

  const current = response?.input === input && response?.retry === retry ? response : undefined;
  return (
    <section aria-label="A4 print preview" className="w-[794px]">
      {awaitingQuote && <p role="status" className="mb-2 rounded bg-white p-3 text-sm text-slate-600">
        Invoice amounts appear after the quote is verified.
      </p>}
      {current?.pdfUrl ? (
        <iframe title="A4 draft PDF" src={current.pdfUrl} className="block h-[1123px] w-full border-0 bg-white" />
      ) : current?.html ? (
        <iframe title="A4 invoice print layout" sandbox="allow-same-origin" srcDoc={current.html}
          onLoad={event => {
            const frame = event.currentTarget;
            frame.style.height = `${Math.max(1123, frame.contentDocument?.body?.scrollHeight ?? 0)}px`;
          }}
          className="block h-[1123px] w-full border-0 bg-white shadow-sm" />
      ) : (
        <div className="rounded bg-white p-4 text-sm text-slate-600">
          {current?.error ? (
            <p role="alert">{current.error} <button type="button" className="underline" onClick={() => setRetry(value => value + 1)}>Retry preview</button></p>
          ) : <p role="status">Loading A4 print layout…</p>}
        </div>
      )}
    </section>
  );
}
