import { useLayoutEffect } from "react";
import { showStartup, hideStartup } from "../../lib/startup";
import { reportEvent } from "../../lib/telemetry";

/** Reuse the HTML shell while the router or session is initializing. */
export function StartupScreen({message = "Loading application…"}: {message?: string}) {
  useLayoutEffect(() => { showStartup(message); }, [message]);
  return null;
}

export function StartupRouteError() {
  useLayoutEffect(() => {
    hideStartup();
    reportEvent("frontend.route_failed");
  }, []);
  return <main className="min-h-screen flex items-center justify-center bg-slate-50 p-6">
    <div role="alert" className="bg-white border rounded-xl max-w-md p-8">
      <h1 className="text-xl font-bold mb-3">Unable to load this screen</h1>
      <p className="text-sm text-slate-600 mb-5">Check your connection and reload the application.</p>
      <button className="bg-blue-600 text-white rounded px-4 py-2" onClick={() => window.location.reload()}>Reload application</button>
    </div>
  </main>;
}
