import { fetchApi } from "./api";
import { createSessionController } from "./session";

export const session = createSessionController(fetchApi, localStorage, sessionStorage);
window.addEventListener("shopmanager-auth-expired", () => session.expire());
window.addEventListener("shopmanager-session-locked", () => session.markLocked(window.location.pathname));
window.addEventListener("storage", event => {
  if (event.key === "shopmanager_token" || event.key === "shopmanager_locked" || event.key === null) {
    session.initialize().catch(error => window.dispatchEvent(new CustomEvent("shopmanager-startup-error", {detail: error.message})));
  }
});
