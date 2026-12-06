import { session } from "../../lib/sessionStore";
import { recordStartupPhase } from "../../lib/startup";
import { useNavigate } from "react-router";
import {
  Users,
  Receipt,
  Package,
  History,
  Settings,
  Store,
  ChevronRight,
  Clock,
  TrendingUp,
  FileText,
  BarChart3,
  AlertTriangle,
  Plus,
} from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { fetchApi } from "../../lib/api";

type RecentInvoice = {
  id: string;
  invoiceNo: string;
  customer: string;
  date: string;
  amount: number;
  status: string;
};

type QuickStat = {
  label: string;
  value: string;
  sub: string;
  icon: any;
  color: string;
};

const MODULES = [
  {
    id: "customers",
    label: "Customers",
    description: "Manage customer records and contacts",
    icon: Users,
    path: "/customers",
    color: "bg-blue-50 text-blue-600 border-blue-100",
    iconBg: "bg-blue-100",
  },
  {
    id: "billing",
    label: "Billing",
    description: "Create invoices, receipts and manage billing",
    icon: Receipt,
    path: "/billing",
    color: "bg-indigo-50 text-indigo-600 border-indigo-100",
    iconBg: "bg-indigo-100",
    primary: true,
  },
  {
    id: "products",
    label: "Products",
    description: "Manage inventory, stock and pricing",
    icon: Package,
    path: "/products",
    color: "bg-amber-50 text-amber-600 border-amber-100",
    iconBg: "bg-amber-100",
  },
  {
    id: "history",
    label: "Invoice History",
    description: "View, reprint and download past invoices",
    icon: History,
    path: "/history",
    color: "bg-emerald-50 text-emerald-600 border-emerald-100",
    iconBg: "bg-emerald-100",
  },
  {
    id: "analytics",
    label: "Reports",
    description: "Sales analysis, GST reports and exports",
    icon: BarChart3,
    path: "/reports",
    color: "bg-purple-50 text-purple-600 border-purple-100",
    iconBg: "bg-purple-100",
  },
  {
    id: "settings",
    label: "Settings",
    description: "Configure shop preferences and system",
    icon: Settings,
    path: "/settings",
    color: "bg-slate-50 text-slate-600 border-slate-200",
    iconBg: "bg-slate-100",
  },
];

function getHour() {
  const h = new Date().getHours();
  if (h < 12) return "Good morning";
  if (h < 17) return "Good afternoon";
  return "Good evening";
}

export function Dashboard() {
  const navigate = useNavigate();
  const [now, setNow] = useState(new Date());
  const [recentInvoices, setRecentInvoices] = useState<RecentInvoice[]>([]);
  const [stats, setStats] = useState<QuickStat[]>([]);
  const [lowStockCount, setLowStockCount] = useState(0);
  const [shopData, setShopData] = useState<any>(() => session.getSnapshot().settings || {});
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const requestRef = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const started = useRef(performance.now());
  const shopName = shopData.shop?.businessName || shopData.shopName || "ShopManager OS";
  const ownerName = shopData.shop?.ownerName || shopData.ownerName || "Administrator";

  // Tick clock every minute
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 60_000);
    return () => clearInterval(t);
  }, []);

  const load = useCallback(async () => {
    started.current = performance.now();
    requestRef.current?.abort();
    const controller = new AbortController();
    requestRef.current = controller;
    setIsLoading(true); setLoadError("");
    try {
      const result = await fetchApi("/analytics/dashboard", {signal: controller.signal, timeoutMs: 10000});
      if (!mounted.current || controller.signal.aborted) return;
      const {today, all_time: all, low_stock_count: low, recent_invoices: invoices} = result;
      setShopData({shop: result.shop});
      setRecentInvoices(invoices.map((inv: any) => ({id: inv.id, invoiceNo: inv.invoice_no,
        customer: inv.customer_name || "Walk-In", date: inv.invoice_date, amount: inv.total, status: inv.status})));
      setLowStockCount(low);
      setStats([
        {label: "Today's Sales", value: `₹${today.total_revenue.toLocaleString("en-IN")}`, sub: `${today.total_invoices} invoices`, icon: TrendingUp, color: "text-emerald-600"},
        {label: "Total Revenue", value: `₹${all.total_revenue.toLocaleString("en-IN")}`, sub: `${all.total_invoices} invoices total`, icon: Receipt, color: "text-blue-600"},
        {label: "Customers", value: String(all.customer_count), sub: "in database", icon: Users, color: "text-indigo-600"},
        {label: "Low Stock", value: String(low), sub: low > 0 ? "items need attention" : "All stocked up", icon: AlertTriangle, color: low > 0 ? "text-amber-600" : "text-slate-400"},
      ]);
    } catch (error: any) {
      if (mounted.current && !controller.signal.aborted) setLoadError(error.message || "Unable to load dashboard data.");
    } finally {
      if (mounted.current && !controller.signal.aborted) setIsLoading(false);
    }
  }, []);
  useEffect(() => {
    mounted.current = true;
    load();
    return () => { mounted.current = false; requestRef.current?.abort(); };
  }, [load]);
  useLayoutEffect(() => {
    if (!isLoading && !loadError) recordStartupPhase("dashboard-data", started.current);
  }, [isLoading, loadError]);

  const dateStr = now.toLocaleDateString("en-IN", {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
  });
  const timeStr = now.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });

  return (
    <div className="@container space-y-5 px-3 py-5 sm:px-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-700">
            <Store className="h-4 w-4 shrink-0 text-blue-600" />
            <span className="break-words">{shopName}</span>
          </div>
          <h1 className="break-words text-xl font-bold text-slate-900">
            {getHour()}, {ownerName.split(" ")[0]}
          </h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Here's an overview of your business today.</p>
        </div>

        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <div className="flex min-w-0 items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-500 dark:text-slate-400">
            <Clock className="h-4 w-4 shrink-0" />
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span>{dateStr}</span>
              <span className="font-semibold whitespace-nowrap text-slate-700">{timeStr}</span>
            </div>
          </div>
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-100 text-xs font-bold text-slate-700">
              {ownerName.charAt(0).toUpperCase()}
            </div>
            <button
              onClick={() => navigate("/billing")}
              className="flex min-w-0 items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-sm font-semibold text-white transition-colors hover:bg-blue-700"
            >
              <Plus className="h-4 w-4 shrink-0" />
              New Invoice
            </button>
          </div>
        </div>
      </div>

      {loadError && (
        <div role="alert" className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
          {loadError}
          <button onClick={load} className="ml-3 font-semibold underline">Retry dashboard</button>
        </div>
      )}

      {isLoading && <div role="status" className="text-sm text-slate-500 dark:text-slate-400">Loading sales summary and recent invoices…</div>}
      <div className="grid grid-cols-1 gap-3 empty:hidden @sm:grid-cols-2 @2xl:grid-cols-4" aria-busy={isLoading}>
        {isLoading && [0, 1, 2, 3].map(i => (
          <div key={i} aria-hidden="true" className="h-24 rounded-xl border border-slate-200 bg-white shadow-sm motion-safe:animate-pulse" />
        ))}
        {!isLoading && !loadError && stats.map(stat => (
          <div key={stat.label} className="rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
            <div className="mb-1 flex items-start justify-between gap-2">
              <span className="text-xs text-slate-500 dark:text-slate-400">{stat.label}</span>
              <stat.icon className={`h-4 w-4 shrink-0 ${stat.color}`} />
            </div>
            <p className="mb-0.5 break-words text-lg font-bold text-slate-900">{stat.value}</p>
            <p className="text-xs text-slate-500 dark:text-slate-400">{stat.sub}</p>
          </div>
        ))}
      </div>

      <div className="grid items-start gap-5 @4xl:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="@container space-y-5">
          <section>
            <h2 className="mb-3 text-sm font-semibold text-slate-900">Modules</h2>
            <div className="grid grid-cols-1 gap-3 @sm:grid-cols-2 @xl:grid-cols-3">
              {MODULES.map(mod => (
                <button
                  key={mod.id}
                  onClick={() => navigate(mod.path)}
                  className={`group flex min-w-0 flex-col gap-3 rounded-xl border bg-white p-4 text-left shadow-sm transition-colors hover:border-blue-300 ${mod.primary ? "border-blue-200 ring-1 ring-blue-100" : "border-slate-200"}`}
                >
                  <div className="flex w-full flex-wrap items-start justify-between gap-2">
                    <div className={`flex h-9 w-9 items-center justify-center rounded-lg ${mod.iconBg}`}>
                      <mod.icon className={`h-5 w-5 ${mod.color.split(" ")[1]}`} />
                    </div>
                    {mod.primary && (
                      <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-blue-600 uppercase">
                        Primary
                      </span>
                    )}
                  </div>
                  <div className="flex w-full min-w-0 items-start gap-1.5">
                    <div className="min-w-0 flex-1">
                      <p className="mb-1 text-sm font-semibold text-slate-900">{mod.label}</p>
                      <p className="text-xs leading-relaxed text-slate-500 dark:text-slate-400">{mod.description}</p>
                    </div>
                    <ChevronRight className="h-4 w-4 shrink-0 text-slate-400 group-hover:text-blue-600" />
                  </div>
                </button>
              ))}
            </div>
          </section>

          <section>
            <h2 className="mb-3 text-sm font-semibold text-slate-900">Quick Actions</h2>
            <div className="flex flex-wrap gap-2">
              {[
                { label: "New Invoice", icon: Receipt, path: "/billing", color: "bg-blue-600 text-white hover:bg-blue-700" },
                { label: "Add Customer", icon: Users, path: "/customers", color: "bg-white text-slate-700 border border-slate-200 hover:border-blue-300" },
                { label: "Add Product", icon: Package, path: "/products", color: "bg-white text-slate-700 border border-slate-200 hover:border-blue-300" },
              ].map(action => (
                <button
                  key={action.label}
                  onClick={() => navigate(action.path)}
                  className={`flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${action.color}`}
                >
                  <action.icon className="h-4 w-4 shrink-0" />
                  {action.label}
                </button>
              ))}
            </div>
          </section>
        </div>

        <section className="min-w-0 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
            <div>
              <h2 className="text-sm font-semibold text-slate-900">Recent Invoices</h2>
              <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">Latest billing activity</p>
            </div>
            <button
              onClick={() => navigate("/history")}
              className="text-xs font-semibold text-blue-600 transition-colors hover:text-blue-700 dark:text-blue-400 dark:hover:text-blue-300"
            >
              View All
            </button>
          </div>

          {isLoading ? <p className="p-4 text-sm text-slate-500 dark:text-slate-400">Loading recent invoices…</p> : loadError ? <p className="p-4 text-sm text-slate-500 dark:text-slate-400">Recent invoices are unavailable. Retry dashboard to load them.</p> : recentInvoices.length > 0 ? (
            <div>
              <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-2 border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-[10px] font-semibold tracking-wide text-slate-500 uppercase dark:text-slate-400">
                <span>Invoice / Customer</span>
                <span className="text-right">Amount</span>
              </div>
              {recentInvoices.map(inv => (
                <div
                  key={inv.id}
                  className="grid cursor-pointer grid-cols-[minmax(0,1fr)_auto] items-start gap-2 border-b border-slate-200 px-4 py-3 text-xs transition-colors last:border-b-0 hover:bg-slate-50 dark:hover:bg-slate-800"
                  onClick={() => navigate("/history")}
                >
                  <div className="min-w-0">
                    <p className="break-words font-semibold text-slate-900">{inv.invoiceNo}</p>
                    <p className="mt-0.5 truncate text-slate-500 dark:text-slate-400">{inv.customer}</p>
                    {inv.date && (
                      <p className="mt-0.5 text-[10px] text-slate-500 dark:text-slate-400">
                        {new Date(inv.date).toLocaleDateString("en-IN", {
                          day: "numeric",
                          month: "short",
                        })}
                      </p>
                    )}
                  </div>
                  <div className="text-right">
                    <p className="mb-1 font-semibold text-slate-900">₹{inv.amount.toLocaleString("en-IN")}</p>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                        inv.status === "Paid"
                          ? "bg-emerald-50 text-emerald-600"
                          : inv.status === "Draft"
                            ? "bg-slate-100 text-slate-500 dark:text-slate-300"
                          : "bg-amber-50 text-amber-600"
                      }`}
                    >
                      {inv.status}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="flex flex-col items-center justify-center px-4 py-8 text-center">
              <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-slate-100">
                <FileText className="h-5 w-5 text-slate-400" />
              </div>
              <p className="mb-1 text-sm font-medium text-slate-700">No invoices yet</p>
              <p className="mb-4 text-xs text-slate-500 dark:text-slate-400">Start billing to see recent invoices here</p>
              <button
                onClick={() => navigate("/billing")}
                className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-blue-700"
              >
                <Plus className="h-3.5 w-3.5 shrink-0" />
                Create First Invoice
              </button>
            </div>
          )}

          {lowStockCount > 0 && (
            <div
              className="flex cursor-pointer items-center gap-2 border-t border-amber-100 bg-amber-50 px-4 py-3 transition-colors hover:bg-amber-100 dark:border-amber-900 dark:bg-amber-950/40 dark:hover:bg-amber-950/70"
              onClick={() => navigate("/products")}
            >
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-500" />
              <div className="min-w-0 flex-1">
                <p className="text-xs font-semibold text-amber-800 dark:text-amber-300">Low Stock Alert</p>
                <p className="text-xs text-amber-700 dark:text-amber-400">{lowStockCount} product{lowStockCount !== 1 ? "s" : ""} need restocking</p>
              </div>
              <ChevronRight className="h-3.5 w-3.5 shrink-0 text-amber-500" />
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
