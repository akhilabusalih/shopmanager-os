/** A single synchronous session state source, shared by route guards and auth screens. */
export type SessionStatus = "checking" | "authenticated" | "locked" | "anonymous";
type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;
type Request = (path: string, options?: {method?: string; body?: any; timeoutMs?: number}) => Promise<any>;
type SessionSnapshot = {status: SessionStatus; username: string; returnTo: string; needsSetup: boolean; settings: Record<string, any> | null; phase: string};

export function sessionDestination(status: SessionStatus, path: string, returnTo = "/", needsSetup = false) {
  if (needsSetup && path !== "/onboarding") return "/onboarding";
  if (status === "anonymous" && !["/login", "/onboarding"].includes(path)) return "/login";
  if (status === "locked" && path !== "/lock") return "/lock";
  if (status === "authenticated" && path === "/lock") return returnTo;
  return null;
}

export function createSessionController(request: Request, local: StorageLike, tab: StorageLike) {
  let snapshot: SessionSnapshot = {status: "checking", username: "", returnTo: "/", needsSetup: false, settings: null, phase: "Connecting to shop services…"};
  let generation = 0;
  const listeners = new Set<() => void>();
  const update = (values: Partial<typeof snapshot>) => {
    snapshot = {...snapshot, ...values};
    listeners.forEach(listener => listener());
  };
  const expire = () => {
    generation++;
    local.removeItem("shopmanager_token");
    local.removeItem("shopmanager_locked");
    tab.removeItem("shopmanager_locked"); // migrate the old tab-only flag
    tab.removeItem("startup_authenticated");
    tab.removeItem("shopmanager_username");
    tab.removeItem("shopmanager_return_to");
    update({status: "anonymous", username: "", returnTo: "/", needsSetup: false, settings: null});
  };
  const markLocked = (path = snapshot.returnTo) => {
    const returnTo = path.startsWith("/") && !path.startsWith("//") && !["/login", "/lock", "/onboarding"].includes(path) ? path : "/";
    local.setItem("shopmanager_locked", "true");
    tab.setItem("shopmanager_return_to", returnTo);
    update({status: "locked", returnTo});
  };
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    expire,
    markLocked,
    completeLogin(result: {access_token: string; user: {username: string}}) {
      generation++;
      local.setItem("shopmanager_token", result.access_token);
      local.removeItem("shopmanager_locked");
      tab.removeItem("shopmanager_locked");
      tab.setItem("shopmanager_username", result.user.username);
      tab.setItem("startup_authenticated", "true");
      update({status: "authenticated", username: result.user.username, returnTo: "/", needsSetup: false, settings: null});
    },
    async initialize() {
      const version = ++generation;
      const token = local.getItem("shopmanager_token");
      update({status: "checking", phase: token ? "Restoring operator session…" : "Checking shop setup…"});
      try {
        const result = await request("/auth/bootstrap", {timeoutMs: 10000});
        if (version !== generation) return;
        if (result.needs_setup) { expire(); update({needsSetup: true}); return; }
        if (!result.valid) { expire(); return; }
        const username = result.user.username;
        tab.setItem("shopmanager_username", username);
        update({username});
        if (result.locked || local.getItem("shopmanager_locked") === "true") {
          markLocked(tab.getItem("shopmanager_return_to") || "/");
          if (!result.locked) await request("/auth/lock", {method: "POST"});
          return;
        }
        if (!result.settings) throw new Error("Startup response is missing shop settings. Please retry.");
        if (result.settings.security?.requirePasswordOnStartup && !tab.getItem("startup_authenticated")) {
          expire(); return;
        }
        local.removeItem("shopmanager_locked");
        tab.removeItem("shopmanager_locked");
        update({status: "authenticated", needsSetup: false, settings: result.settings});
      } catch (error: any) {
        if (version !== generation) return;
        if (error.status === 401) expire();
        else if (error.status === 423) markLocked();
        else throw error; // network/server failures do not terminate a valid session
      }
    },
    async lock(path = "/") {
      if (!local.getItem("shopmanager_token")) { expire(); return; }
      const version = ++generation;
      markLocked(path); // close the UI immediately, including while the API is in flight
      try { await request("/auth/lock", {method: "POST"}); }
      catch (error: any) {
        if (version === generation && error.status === 401) expire();
        throw error;
      }
    },
    async unlock(password: string) {
      if (!local.getItem("shopmanager_token")) { expire(); throw new Error("Session ended. Please sign in again."); }
      const version = ++generation;
      try {
        const result = await request("/auth/unlock", {method: "POST", body: {password}});
        if (version !== generation) throw new Error("Session changed. Please try again.");
        if (!result.valid || result.locked) throw new Error("Unable to unlock this session.");
        // No login, token replacement or expiry extension. Update the guard before navigation.
        local.removeItem("shopmanager_locked");
        tab.removeItem("shopmanager_locked");
        tab.setItem("startup_authenticated", "true");
        update({status: "authenticated", username: result.user.username});
        return snapshot.returnTo;
      } catch (error: any) {
        if (version === generation && error.status === 401) expire();
        throw error;
      }
    },
    async logout() {
      const version = ++generation;
      update({status: "checking"});
      try {
        if (local.getItem("shopmanager_token")) await request("/auth/logout", {method: "POST"});
      } finally { if (version === generation) expire(); }
    },
  };
}
