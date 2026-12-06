import { reportEvent } from "./telemetry";
declare global {
  interface Window {
    ShopManagerBoot?: {show(message: string): void; hide(): void; fail(): void};
  }
}

export function recordStartupPhase(name: string, start: number) {
  const end = performance.now();
  performance.measure(`shopmanager:${name}`, {start, end});
  const stage = name === "session-initialization" ? "bootstrap" : name === "dashboard-data" ? "dashboard" : "modules";
  reportEvent("frontend.startup", {stage, duration_ms: end - start});
}

export function showStartup(message: string) {
  window.ShopManagerBoot?.show(message);
}

export function hideStartup() {
  window.ShopManagerBoot?.hide();
}
