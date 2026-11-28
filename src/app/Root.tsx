import { useCallback, useEffect, useState, useSyncExternalStore, useLayoutEffect } from "react";
import { Outlet, useLocation, Navigate, useNavigate } from "react-router";
import { Toaster } from "sonner";
import { AlertTriangle, RefreshCw, ServerOff } from "lucide-react";
import { Sidebar } from "./components/Sidebar";
import { Navbar } from "./components/Navbar";
import { CommandPalette } from "./components/CommandPalette";
import { hideStartup, recordStartupPhase } from "../lib/startup";
import { StartupScreen } from "./components/StartupScreen";

import { session } from "../lib/sessionStore";
import { sessionDestination } from "../lib/session";

type BackendStatus = "checking" | "connected" | "unavailable";

export function Root() {
  const location = useLocation();
  const navigate = useNavigate();
  const isLogin = location.pathname === "/login";
  const isOnboarding = location.pathname === "/onboarding";
  const isDashboard = location.pathname === "/";
  const isLock = location.pathname === "/lock";
  
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false);
  const [isInitializing, setIsInitializing] = useState(true);
  const auth = useSyncExternalStore(session.subscribe, session.getSnapshot);
  const isAuthenticated = auth.status === "authenticated";
  const [backendStatus, setBackendStatus] = useState<BackendStatus>("checking");
  const [retrying, setRetrying] = useState(false);
  const [startupError, setStartupError] = useState("");

  // Ctrl+K / Cmd+K to open command palette
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "k") {
        e.preventDefault();
        setCommandPaletteOpen(true);
      }
      if (e.key === "Escape") {
        setCommandPaletteOpen(false);
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  // Auth & Setup Initialization
  const initialize = useCallback(async (isRetry = false) => {
    setRetrying(isRetry);
    setIsInitializing(true);
    setBackendStatus("checking");
    setStartupError("");
    const started = performance.now();
    try {
      await session.initialize();
      setBackendStatus("connected");
    } catch (err) {
      console.error("Initialization error:", err);
      setStartupError(err instanceof Error ? err.message : "Unable to initialize the application.");
      setBackendStatus("unavailable");
    } finally {
      recordStartupPhase("session-initialization", started);
      setIsInitializing(false);
      setRetrying(false);
    }
  }, []);

  useEffect(() => {
    initialize(false);
  }, [initialize]);

  useEffect(() => {
    if (!isAuthenticated || isLock || isLogin || isOnboarding) return;
    let timer: ReturnType<typeof setTimeout>;
    const reset = () => {
      clearTimeout(timer);
      const settings = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}");
      const minutes = Number(settings.security?.autoLock);
      if (minutes > 0) timer = setTimeout(() => {
        session.lock(location.pathname + location.search).catch(console.error);
      }, minutes * 60000);
    };
    const events = ["pointerdown", "keydown", "pointermove", "shopmanager-settings"];
    events.forEach(e => window.addEventListener(e, reset)); reset();
    return () => { clearTimeout(timer); events.forEach(e => window.removeEventListener(e, reset)); };
  }, [isAuthenticated, isLock, isLogin, isOnboarding, location.pathname, location.search]);

  const pending = isInitializing || (auth.status === "checking" && backendStatus !== "unavailable") || backendStatus === "checking";
  const destination = sessionDestination(auth.status, location.pathname, auth.returnTo, auth.needsSetup);
  useLayoutEffect(() => {
    if (!pending && (!destination || backendStatus === "unavailable")) hideStartup();
  }, [pending, destination, backendStatus]);

  useEffect(() => {
    const failed = (event: Event) => {
      setBackendStatus("unavailable");
      setStartupError((event as CustomEvent<string>).detail || "Unable to reconnect. Please retry.");
    };
    window.addEventListener("shopmanager-startup-error", failed);
    return () => window.removeEventListener("shopmanager-startup-error", failed);
  }, []);

  if (pending) return <StartupScreen message={auth.phase} />;

  if (backendStatus === "unavailable") {
    return (
      <div className="h-screen flex items-center justify-center bg-slate-50 p-6">
        <div className="max-w-md w-full bg-white rounded-2xl shadow-xl border border-slate-200 p-8 text-center">
          <div className="w-14 h-14 mx-auto mb-5 rounded-2xl bg-amber-50 border border-amber-200 flex items-center justify-center">
            <ServerOff className="w-7 h-7 text-amber-600" />
          </div>
          <h1 className="text-xl font-bold text-slate-900 mb-2">
            Backend Server Unavailable
          </h1>
          <p role="alert" className="text-sm text-slate-600 mb-6">{startupError || "Unable to connect to shop services. Check that the backend and MongoDB are running."}</p>

          <div className="text-left bg-slate-50 rounded-xl border border-slate-200 p-4 mb-6 space-y-2 text-xs text-slate-700">
            <div className="flex items-center gap-2 font-semibold text-slate-800 mb-1">
              <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0" />
              <span>Quick Troubleshooting</span>
            </div>
            <p>1. Ensure the MongoDB service is running.</p>
            <p>2. Verify database settings in <code className="bg-slate-200 px-1 rounded">backend/.env</code>.</p>
            <p>3. Start the backend server on port <code className="bg-slate-200 px-1 rounded">8000</code>.</p>
          </div>

          <button
            type="button"
            disabled={retrying}
            onClick={() => initialize(true)}
            className="w-full flex items-center justify-center gap-2 py-2.5 px-4 bg-blue-600 hover:bg-blue-700 disabled:bg-blue-400 text-white rounded-lg text-sm font-semibold transition-colors"
          >
            <RefreshCw className={`w-4 h-4 ${retrying ? "animate-spin" : ""}`} />
            {retrying ? "Checking connection..." : "Retry Connection"}
          </button>
        </div>
        <Toaster position="top-right" richColors closeButton />
      </div>
    );
  }

  if (destination) return <Navigate to={destination} replace />;

  if (isLogin || isOnboarding || isLock) {
    return (
      <>
        <Outlet />
        <Toaster position="top-right" richColors closeButton />
      </>
    );
  }

  // Dashboard is a full-screen app launcher — no sidebar
  if (isDashboard) {
    return (
      <div className="h-screen bg-slate-100 flex flex-col overflow-hidden">
        <Outlet />
        <CommandPalette
          isOpen={commandPaletteOpen}
          onClose={() => setCommandPaletteOpen(false)}
        />
        <Toaster position="top-right" richColors closeButton />
      </div>
    );
  }

  return (
    <div className="h-screen bg-slate-50 flex overflow-hidden">
      {/* Persistent Sidebar */}
      <Sidebar />

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col overflow-hidden">
        {/* Top Navbar */}
        <Navbar onSearchClick={() => setCommandPaletteOpen(true)} />

        {/* Page Content */}
        <main className="flex-1 overflow-y-auto">
          <Outlet />
        </main>
      </div>

      {/* Command Palette */}
      <CommandPalette
        isOpen={commandPaletteOpen}
        onClose={() => setCommandPaletteOpen(false)}
      />

      <Toaster position="top-right" richColors closeButton />
    </div>
  );
}
