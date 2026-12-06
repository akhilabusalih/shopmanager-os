
import { recordStartupPhase, showStartup } from "./lib/startup";
import { reportEvent, startTelemetry } from "./lib/telemetry";

// The HTML shell is already visible; heavy modules and app styles can load together.
const started = performance.now();
startTelemetry();
reportEvent("frontend.startup", {stage: "html", duration_ms: started});
showStartup("Loading application…");
Promise.all([import("react-dom/client"), import("./app/App.tsx"), import("./styles/index.css")])
  .then(([{createRoot}, {default: App}]) => {
    recordStartupPhase("modules", started);
    document.documentElement.classList.toggle("dark", localStorage.getItem("shopmanager_dark") === "true");
    createRoot(document.getElementById("root")!).render(<App />);
  })
  .catch(() => {
    reportEvent("frontend.entry_failed", {stage: "modules"});
    window.ShopManagerBoot?.fail();
  });
