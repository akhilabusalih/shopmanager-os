import { useCallback, useRef, useState, type CSSProperties } from "react";
import { useNavigate, useLocation } from "react-router";
import {
  LayoutDashboard,
  Receipt,
  Users,
  Package,
  History,
  BarChart3,
  FileText,
  Settings,
  Store,
  Power,
} from "lucide-react";
import { motion } from "motion/react";
import { PowerDialog } from "./PowerDialog";

const navigationItems = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard, path: "/" },
  { id: "billing", label: "Billing", icon: Receipt, path: "/billing" },
  { id: "customers", label: "Customers", icon: Users, path: "/customers" },
  { id: "inventory", label: "Inventory", icon: Package, path: "/products" },
  { id: "history", label: "Invoice History", icon: History, path: "/history" },
  { id: "analytics", label: "Analytics", icon: BarChart3, path: "/analytics" },
  { id: "reports", label: "Reports", icon: FileText, path: "/reports" },
];

const MIN_WIDTH = 160;
const MAX_WIDTH = 360;
const DEFAULT_WIDTH = 220;

export function Sidebar() {
  const navigate = useNavigate();
  const location = useLocation();
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  const [showPower, setShowPower] = useState(false);
  const dragging = useRef(false);
  const powerButton = useRef<HTMLButtonElement>(null);

  const isActive = (path: string) => {
    if (path === "/") return location.pathname === "/";
    return location.pathname.startsWith(path);
  };

  const startDrag = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    dragging.current = true;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (mv: MouseEvent) => {
      if (!dragging.current) return;
      setWidth(Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, mv.clientX)));
    };
    const onUp = () => {
      dragging.current = false;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }, []);

  return (
    <aside
      className="relative flex h-screen w-14 shrink-0 flex-col border-r border-slate-200 bg-white md:w-[var(--sidebar-width)]"
      style={{ "--sidebar-width": `${width}px` } as CSSProperties}
    >
      {/* Logo & Brand */}
      <div className="flex h-14 items-center justify-center gap-2.5 overflow-hidden md:justify-start md:px-4">
        <div className="w-8 h-8 bg-gradient-to-br from-blue-600 to-indigo-600 rounded-lg flex items-center justify-center shrink-0 shadow-sm shadow-blue-500/30">
          <Store className="w-4 h-4 text-white" />
        </div>
          <div className="hidden min-w-0 md:block">
            <h1 className="text-sm font-bold text-slate-900 truncate">ShopManager</h1>
            <p className="text-xs text-slate-500 truncate">OS</p>
          </div>
      </div>

      {/* Navigation */}
      <nav className="flex-1 overflow-y-auto py-3 px-2">
        <div className="space-y-0.5">
          {navigationItems.map((item, index) => {
            const active = isActive(item.path);
            return (
              <motion.button
                key={item.id}
                initial={{ opacity: 0, x: -10 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ delay: index * 0.04 }}
                onClick={() => navigate(item.path)}
                aria-current={active ? "page" : undefined}
                aria-label={item.label}
                title={item.label}
                className={`group relative flex w-full items-center justify-center gap-3 overflow-hidden rounded-lg px-2.5 py-2.5 md:justify-start ${
                  active
                    ? "bg-gradient-to-r from-blue-600 to-indigo-600 text-white shadow-sm shadow-blue-500/30"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                }`}
              >
                <item.icon
                  className={`w-5 h-5 shrink-0 relative z-10 ${
                    active ? "text-white" : "text-slate-400 group-hover:text-slate-600"
                  }`}
                />
                  <span className={`relative z-10 hidden truncate text-sm font-medium md:inline ${active ? "text-white" : ""}`}>
                    {item.label}
                  </span>
                {!active && (
                  <div className="absolute inset-0 bg-gradient-to-r from-blue-50 to-indigo-50 rounded-lg opacity-0 group-hover:opacity-100 transition-opacity" />
                )}
              </motion.button>
            );
          })}
        </div>
      </nav>

      <div className="shrink-0 space-y-1 p-2">
        <button
          ref={powerButton}
          type="button"
          onClick={() => setShowPower(true)}
          aria-label="Power"
          aria-haspopup="dialog"
          aria-expanded={showPower}
          title="Power options"
          className="group flex w-full items-center justify-center gap-3 rounded-lg px-2 py-1.5 text-slate-700 hover:bg-red-50 hover:text-red-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-500 md:justify-start"
        >
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-red-50 text-red-700 ring-1 ring-red-200 group-hover:bg-red-100">
            <Power aria-hidden="true" className="h-4 w-4" strokeWidth={2.5} />
          </span>
          <span className="hidden text-sm font-medium md:inline">Power</span>
        </button>
        <button
          onClick={() => navigate("/settings")}
          aria-current={location.pathname === "/settings" ? "page" : undefined}
          aria-label="Settings"
          title="Settings"
          className={`flex w-full items-center justify-center gap-3 rounded-lg px-2.5 py-2.5 md:justify-start ${
            location.pathname === "/settings"
              ? "bg-slate-900 text-white"
              : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
          }`}
        >
          <Settings
            className={`w-5 h-5 shrink-0 ${location.pathname === "/settings" ? "text-white" : "text-slate-400"}`}
          />
          <span className="hidden text-sm font-medium md:inline">Settings</span>
        </button>
      </div>

      {showPower && <PowerDialog onClose={() => {
        setShowPower(false);
        powerButton.current?.focus();
      }} />}

      {/* Resize handle — drag this edge to resize */}
      <div
        onMouseDown={startDrag}
        className="group/handle absolute inset-y-0 right-0 z-30 hidden w-1.5 cursor-col-resize items-center justify-center md:flex"
      >
        <div className="w-0.5 h-full bg-transparent group-hover/handle:bg-blue-400 transition-colors duration-150" />
      </div>
    </aside>
  );
}
