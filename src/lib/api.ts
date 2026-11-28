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

export async function fetchApi(endpoint: string, options: Omit<RequestInit, "body"> & { body?: any } = {}) {
  const token = localStorage.getItem("shopmanager_token");

  const headers = new Headers(options.headers || {});

  // Attach JWT if it exists
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  // If body is JSON object, stringify and set content-type
  let body = options.body;
  if (body && typeof body === "object" && !(body instanceof FormData)) {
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
    throw new ApiError(
      0,
      "Unable to reach the backend server. Please ensure the backend service is running.",
      networkErr,
      true
    );
  }

  if (!response.ok) {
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
    if (response.status === 401) {
      localStorage.removeItem("shopmanager_token");
      window.dispatchEvent(new Event("shopmanager-auth-expired"));
    }

    throw new ApiError(response.status, errorMessage, errorData, isProxyDown);
  }

  // Handle empty responses (like 204 No Content)
  if (response.status === 204) {
    return null;
  }

  const result = await response.json();
  if (endpoint === "/settings" && result?.settings) {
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

export async function printInvoice(id: string, output = "a4") {
  const response = await fetch(`/api/invoices/${id}/html?template_type=${output}`, {
    headers: { Authorization: `Bearer ${localStorage.getItem("shopmanager_token") || ""}` },
  });
  if (!response.ok) throw new Error("Unable to load saved invoice for printing");
  const frame = document.createElement("iframe");
  frame.style.cssText = "position:fixed;width:0;height:0;border:0";
  frame.srcdoc = await response.text();
  frame.onload = () => { frame.contentWindow?.focus(); frame.contentWindow?.print(); };
  document.body.appendChild(frame);
  setTimeout(() => frame.remove(), 120000);
}
