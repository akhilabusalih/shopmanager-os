type TelemetryDetails = {
  stage?: string;
  reason?: string;
  outcome?: string;
  status?: number;
  duration_ms?: number;
  request?: string;
  operation?: string;
  online?: boolean;
};

const queue: Array<TelemetryDetails & {name: string}> = [];
let pending: ReturnType<typeof setTimeout> | undefined;
let deliveryFailures = 0;
let active = false;

export function operationId(): string | undefined {
  if (typeof document === "undefined") return undefined;
  try {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), value =>
      value.toString(16).padStart(2, "0")).join("");
  } catch {
    return undefined;
  }
}

function schedule(delay: number) {
  if (!pending) pending = setTimeout(flush, delay);
}

async function flush() {
  pending = undefined;
  if (active || !queue.length) return;
  active = true;
  const batch = queue.splice(0, 10);
  try {
    const response = await fetch("/__shop_telemetry", {
      method: "POST",
      credentials: "omit",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({events: batch}),
      signal: AbortSignal.timeout(1000),
    });
    if (!response.ok) throw new Error("Telemetry rejected");
    deliveryFailures = 0;
  } catch {
    deliveryFailures += 1;
    if (deliveryFailures === 1) queue.unshift(...batch.slice(0, Math.max(0, 32 - queue.length)));
    if (deliveryFailures >= 3) queue.length = 0;
  } finally {
    active = false;
    if (queue.length) schedule(deliveryFailures ? 5000 : 750);
  }
}

export function reportEvent(name: string, details: TelemetryDetails = {}) {
  if (typeof document === "undefined" || queue.length >= 32) return;
  queue.push({name, ...details});
  schedule(750);
}

export function startTelemetry() {
  window.addEventListener("error", event => {
    if (event instanceof ErrorEvent) reportEvent("frontend.runtime_error");
  });
  window.addEventListener("unhandledrejection", () => reportEvent("frontend.rejection"));
  const reportNetwork = () => reportEvent("frontend.network", {online: navigator.onLine});
  window.addEventListener("online", reportNetwork);
  window.addEventListener("offline", reportNetwork);
  reportNetwork();
  const heartbeat = () => { if (!document.hidden) reportEvent("frontend.heartbeat"); };
  heartbeat();
  setInterval(heartbeat, 30000);
}

export function printReport() {
  try {
    window.print();
  } catch {
    reportEvent("frontend.print_failed", {stage: "report", reason: "invocation"});
    return false;
  }
  reportEvent("frontend.print", {stage: "report", outcome: "requested"});
  return true;
}
