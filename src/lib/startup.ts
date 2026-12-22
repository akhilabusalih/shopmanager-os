import { operationId, reportEvent } from "./telemetry";

const startupOperation = operationId();
declare global {
  interface Window {
    ShopManagerBoot?: {show(message: string): void; hide(): void; fail(): void};
  }
}

export function recordStartupPhase(name: string, start: number, outcome: "completed" | "failed" = "completed") {
  const end = performance.now();
  performance.measure(`shopmanager:${name}`, {start, end});
  const stage = name === "session-initialization" ? "bootstrap" : name === "dashboard-data" ? "dashboard" : "modules";
  reportEvent("frontend.startup", {stage, outcome, duration_ms: end - start, operation: startupOperation});
}

export function showStartup(message: string) {
  window.ShopManagerBoot?.show(message);
}

export function hideStartup() {
  window.ShopManagerBoot?.hide();
}
