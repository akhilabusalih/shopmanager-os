import { useCallback, useEffect, useState } from "react";
import { Outlet, useLocation, Navigate, useNavigate } from "react-router";
import { Toaster } from "sonner";
import { AlertTriangle, RefreshCw, ServerOff } from "lucide-react";
import { Sidebar } from "./components/Sidebar";
import { Navbar } from "./components/Navbar";
import { CommandPalette } from "./components/CommandPalette";
import { fetchApi, isApiConnectionError } from "../lib/api";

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
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [backendStatus, setBackendStatus] = useState<BackendStatus>("checking");
  const [retrying, setRetrying] = useState(false);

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

  useEffect(() => {
    const expired = () => { setIsAuthenticated(false); };
    window.addEventListener("shopmanager-auth-expired", expired);
    return () => window.removeEventListener("shopmanager-auth-expired", expired);
  }, []);

  // Auth & Setup Initialization
  const initialize = useCallback(async (isRetry = false) => {
    if (isRetry) {
      setRetrying(true);
    }
    try {
      // 1. Check if setup is needed
      const setupRes = await fetchApi("/auth/setup-status");
      setBackendStatus("connected");
      if (setupRes.needs_setup) {
        setIsInitializing(false);
        if (!isOnboarding) {
          navigate("/onboarding", { replace: true });
        }
        return;
      }

      // 2. Setup is complete. Do we have a token?
      const token = localStorage.getItem("shopmanager_token");
      if (!token) {
        setIsAuthenticated(false);
        setIsInitializing(false);
        return;
      }

      // 3. Token exists, validate session
      const sessionRes = await fetchApi("/auth/validate-session");
      if (sessionRes && sessionRes.valid) {
        sessionStorage.setItem("shopmanager_username", sessionRes.user.username);
        const configured = await fetchApi("/settings");
        if (configured.settings.security?.requirePasswordOnStartup && !sessionStorage.getItem("startup_authenticated")) {
          localStorage.removeItem("shopmanager_token");
          setIsAuthenticated(false);
          return;
        }
        setIsAuthenticated(true);
      } else {
        setIsAuthenticated(false);
        localStorage.removeItem("shopmanager_token");
      }
    } catch (err) {
      console.error("Initialization error:", err);
      if (isApiConnectionError(err)) {
        setBackendStatus("unavailable");
      } else {
        setBackendStatus("connected");
      }
      setIsAuthenticated(false);
    } finally {
      setIsInitializing(false);
      setRetrying(false);
    }
  }, [isOnboarding, navigate]);

  useEffect(() => {
    initialize(false);
  }, [location.pathname, initialize]);

  useEffect(() => {
    if (!isAuthenticated || isLock || isLogin || isOnboarding) return;
    let timer: ReturnType<typeof setTimeout>;
    const reset = () => {
      clearTimeout(timer);
      const settings = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}");
      const minutes = Number(settings.security?.autoLock);
      if (minutes > 0) timer = setTimeout(() => {
        localStorage.removeItem("shopmanager_token");
        sessionStorage.setItem("shopmanager_locked", "true");
        setIsAuthenticated(false); navigate("/lock");
      }, minutes * 60000);
    };
    const events = ["pointerdown", "keydown", "pointermove", "shopmanager-settings"];
    events.forEach(e => window.addEventListener(e, reset)); reset();
    return () => { clearTimeout(timer); events.forEach(e => window.removeEventListener(e, reset)); };
  }, [isAuthenticated, isLock, isLogin, isOnboarding, navigate]);

  if (isInitializing || backendStatus === "checking") {
    return (
      <div className="h-screen flex items-center justify-center bg-slate-50">
        <div className="w-8 h-8 border-4 border-blue-200 border-t-blue-600 rounded-full animate-spin"></div>
      </div>
    );
  }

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
          <p className="text-sm text-slate-600 mb-6">
            ShopManager OS cannot reach the backend API server. This usually means the
            backend process is stopped or failed to connect to MongoDB.
          </p>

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

  // Redirect to login if not authenticated and trying to access protected routes
  if (!isAuthenticated && !isLogin && !isOnboarding && !isLock) {
    return <Navigate to={sessionStorage.getItem("shopmanager_locked") ? "/lock" : "/login"} replace />;
  }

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
