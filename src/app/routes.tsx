import { createBrowserRouter } from "react-router";
import { Root } from "./Root";
import { StartupScreen, StartupRouteError } from "./components/StartupScreen";












export const router = createBrowserRouter([
  {
    path: "/",
    Component: Root,
    HydrateFallback: StartupScreen,
    ErrorBoundary: StartupRouteError,
    children: [
      { index: true, lazy: async () => ({ Component: (await import("./pages/Dashboard")).Dashboard }) },
      { path: "login", lazy: async () => ({ Component: (await import("./pages/Login")).Login }) },
      { path: "lock", lazy: async () => ({ Component: (await import("./pages/LockScreen")).LockScreen }) },
      { path: "onboarding", lazy: async () => ({ Component: (await import("./pages/Onboarding")).Onboarding }) },
      { path: "billing", lazy: async () => ({ Component: (await import("./pages/Billing")).Billing }) },
      { path: "customers", lazy: async () => ({ Component: (await import("./pages/Customers")).Customers }) },
      { path: "products", lazy: async () => ({ Component: (await import("./pages/Products")).Products }) },
      { path: "history", lazy: async () => ({ Component: (await import("./pages/InvoiceHistory")).InvoiceHistory }) },
      { path: "analytics", lazy: async () => ({ Component: (await import("./pages/Analytics")).Analytics }) },
      { path: "reports", lazy: async () => ({ Component: (await import("./pages/Reports")).Reports }) },
      { path: "settings", lazy: async () => ({ Component: (await import("./pages/Settings")).Settings }) },
    ],
  },
]);
