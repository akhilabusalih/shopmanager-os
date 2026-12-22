import { operationId, reportEvent } from "./telemetry.ts";

export const API_BASE_URL = "/api";

export class ApiError extends Error {
  public isConnectionError: boolean;

  constructor(
    public status: number,
    message: string,
    public data?: any,
    isConnectionError = false
  ) {
    super(message);
    this.name = "ApiError";
    this.isConnectionError = isConnectionError;
  }
}

export function isApiConnectionError(err: unknown): boolean {
  return err instanceof ApiError && err.isConnectionError;
}

export async function fetchApi(endpoint: string, options: Omit<RequestInit, "body"> & { body?: any; timeoutMs?: number; operation?: string } = {}) {
  const {timeoutMs, operation = operationId(), ...requestOptions} = options;
  const controller = timeoutMs ? new AbortController() : null;
  const abort = () => controller?.abort();
  if (options.signal?.aborted) abort();
  options.signal?.addEventListener("abort", abort, {once: true});
  const timer = timeoutMs ? setTimeout(abort, timeoutMs) : null;
  const started = performance.now();
  try {
    return await performRequest(endpoint, {...requestOptions, signal: controller?.signal || options.signal}, operation);
  } catch (error) {
    const timedOut = controller?.signal.aborted && !options.signal?.aborted;
    if (timedOut || !(error instanceof ApiError)) reportEvent("frontend.request_failed", {
      reason: timedOut ? "timeout" : "response", duration_ms: performance.now() - started,
      operation,
    });
    if (controller?.signal.aborted && !options.signal?.aborted) {
      throw new ApiError(0, "The server is taking too long to respond. Please retry.", undefined, true);
    }
    throw error;
  } finally {
    if (timer) clearTimeout(timer);
    options.signal?.removeEventListener("abort", abort);
    if (["/auth/bootstrap", "/analytics/dashboard"].includes(endpoint)) {
      performance.measure(`shopmanager:${endpoint}`, {start: started, end: performance.now()});
    }
  }
}

async function performRequest(endpoint: string, options: Omit<RequestInit, "body"> & { body?: any }, operation?: string) {
  const token = localStorage.getItem("shopmanager_token");

  const headers = new Headers(options.headers || {});
  if (operation) headers.set("X-Shop-Operation-ID", operation);

  // Attach JWT if it exists
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  // If body is JSON object, stringify and set content-type
  let body = options.body;
  if (body && typeof body === "object" && !(body instanceof FormData) && !(body instanceof Blob)) {
    body = JSON.stringify(body);
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
  }

  const url = `${API_BASE_URL}${endpoint}`;

  let response: Response;
  try {
    response = await fetch(url, {
      ...options,
      headers,
      body: body as RequestInit["body"],
    });
  } catch (networkErr) {
    if (!options.signal?.aborted) reportEvent("frontend.request_failed", {reason:"network", operation});
    throw new ApiError(
      0,
      "Unable to reach the backend server. Please ensure the backend service is running.",
      networkErr,
      true
    );
  }

  if (!response.ok) {
    reportEvent("frontend.request_failed", {reason:"response", status:response.status, operation,
      request:response.headers.get("X-Request-ID") || undefined});
    // Vite dev proxy returns 502/503/504 when the backend target (127.0.0.1:8000) is unreachable
    const isProxyDown = response.status === 502 || response.status === 503 || response.status === 504;

    let errorData;
    let errorMessage = isProxyDown
      ? "Backend server is currently unavailable. Please verify the backend and database services are running."
      : "An error occurred";

    const raw = await response.text();
    try {
      errorData = JSON.parse(raw);
      const detail = errorData.error || errorData.detail || errorData.message;
      if (!isProxyDown && detail) errorMessage = typeof detail === "string" ? detail : Array.isArray(detail)
        ? detail.map((e: any) => `${(e.loc || []).join(".")}: ${e.msg}`).join("; ") : JSON.stringify(detail);
    } catch {
      if (!isProxyDown && raw) errorMessage = raw;
    }

    // If we get a 401 Unauthorized, clear the stale token
    if (response.status === 401 && token === localStorage.getItem("shopmanager_token") && !["/auth/login", "/auth/recovery/request", "/auth/recovery/reset"].includes(endpoint)) {
      localStorage.removeItem("shopmanager_token");
      window.dispatchEvent(new Event("shopmanager-auth-expired"));
    }

    if (response.status === 423 && token === localStorage.getItem("shopmanager_token")) {
      window.dispatchEvent(new Event("shopmanager-session-locked"));
    }
    throw new ApiError(response.status, errorMessage, errorData, isProxyDown);
  }

  // Handle empty responses (like 204 No Content)
  if (response.status === 204) {
    return null;
  }

  const result = await response.json();
  if (["/settings", "/auth/bootstrap"].includes(endpoint) && result?.settings && token === localStorage.getItem("shopmanager_token")) {
    localStorage.setItem("shopmanager_settings", JSON.stringify(result.settings));
    window.dispatchEvent(new Event("shopmanager-settings"));
  }
  return result;
}

export function listItems<T = any>(response: any): T[] {
  return Array.isArray(response) ? response : response?.items || [];
}

export async function allInvoices() {
  const rows: any[] = [];
  for (let page = 1; ; page++) {
    const result = await fetchApi(`/invoices?page=${page}&per_page=100`);
    rows.push(...listItems(result));
    if (page >= result.total_pages || !result.items?.length) return rows;
  }
}

export async function printInvoice(id: string, output = "a4", operation = operationId()) {
  let request: string | undefined;
  let reason = "response";
  let frame: HTMLIFrameElement | undefined;
  const signal = AbortSignal.timeout(15000);
  try {
    const headers = new Headers({Authorization: `Bearer ${localStorage.getItem("shopmanager_token") || ""}`});
    if (operation) headers.set("X-Shop-Operation-ID", operation);
    const response = await fetch(`/api/invoices/${encodeURIComponent(id)}/html?${new URLSearchParams({template_type: output})}`, {headers, signal});
    request = response.headers.get("X-Request-ID") || undefined;
    if (!response.ok) throw new Error("Print response failed");
    const html = await response.text();
    reason = "render";
    const invoiceFrame = document.createElement("iframe");
    frame = invoiceFrame;
    invoiceFrame.style.cssText = "position:fixed;width:0;height:0;border:0";
    invoiceFrame.sandbox.add("allow-same-origin", "allow-modals");
    invoiceFrame.srcdoc = isolatedPrintHtml(html);
    const abort = () => invoiceFrame.dispatchEvent(new Event("error"));
    try {
      signal.throwIfAborted();
      signal.addEventListener("abort", abort, {once: true});
      await new Promise<void>((resolve, reject) => {
        invoiceFrame.onerror = () => reject(new Error("Print frame failed"));
        invoiceFrame.onload = () => resolve();
        document.body.appendChild(invoiceFrame);
      });
      signal.throwIfAborted();
    } finally {
      signal.removeEventListener("abort", abort);
      invoiceFrame.onload = invoiceFrame.onerror = null;
    }
    reason = "invocation";
    const printWindow = invoiceFrame.contentWindow;
    if (!printWindow) throw new Error("Print window is unavailable");
    printWindow.focus();
    const remove = () => {
      clearTimeout(cleanup);
      invoiceFrame.remove();
    };
    const cleanup = setTimeout(remove, 120000);
    printWindow.addEventListener("afterprint", remove, {once: true});
    try {
      printWindow.print();
    } catch (error) {
      remove();
      throw error;
    }
  } catch {
    frame?.remove();
    if (signal.aborted && reason !== "invocation") reason = "timeout";
    reportEvent("frontend.print_failed", {stage:"invoice", reason, operation, request});
    throw new Error(reason === "response" ? "Could not load the saved invoice" :
      reason === "timeout" ? "The print request timed out" : "Could not open the browser print dialog");
  }
  reportEvent("frontend.print", {stage:"invoice", outcome:"requested", operation, request});
}

export function isolatedPrintHtml(html: string) {
  return `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">${html}`;
}
