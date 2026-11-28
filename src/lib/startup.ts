declare global {
  interface Window {
    ShopManagerBoot?: {show(message: string): void; hide(): void; fail(): void};
  }
}

export function recordStartupPhase(name: string, start: number) {
  performance.measure(`shopmanager:${name}`, {start, end: performance.now()});
}

export function showStartup(message: string) {
  window.ShopManagerBoot?.show(message);
}

export function hideStartup() {
  window.ShopManagerBoot?.hide();
}
