const byId = id => document.getElementById(id);
const api = "/monitor/api/v1";
const sections = {overview:"Overview", logs:"Application logs", archive:"Retained log files", reliability:"Reliability history",
  performance:"Performance", database:"Database inspector", startup:"Startup sequence",
  backup:"Backup and restore health", settings:"Monitoring settings", trace:"Operation trace"};
let csrf, timer, view, loading = false, logBefore = null, logAfter = null, databaseCursor = null;
let filters = new URLSearchParams();
let visibleEvents = [];
let archiveSegment, archiveBefore, archiveOffset, loadVersion = 0;

function node(tag, text, classes) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = text;
  if (classes) result.className = classes;
  return result;
}
function date(seconds) { return seconds == null ? "—" : new Date(seconds * 1000).toLocaleString(); }
function label(value) { return value == null ? "Unknown" : value.replaceAll("_", " "); }
function percentage(value) { return value == null ? "Insufficient evidence" : `${(value * 100).toFixed(1)}%`; }
function units(value, unit) { return value == null ? "—" : `${Number(value).toLocaleString()} ${unit}`; }

async function request(path, options = {}) {
  const headers = new Headers(options.headers);
  if (options.body) headers.set("Content-Type", "application/json");
  if (csrf && options.method === "POST") headers.set("X-Monitor-CSRF", csrf);
  const response = await fetch(api + path, {...options, headers, signal: AbortSignal.timeout(4500)});
  if (response.status === 401 && path !== "/login") {
    signIn();
    throw new Error("Monitoring session expired.");
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(typeof payload.detail === "string" ? payload.detail : `Request failed (${response.status}).`);
  }
  return response;
}
async function data(path, options) { return (await request(path, options)).json(); }
function button(text, action) {
  const result = node("button", text);
  result.type = "button";
  result.addEventListener("click", action);
  return result;
}
function card(title, value, supporting, state) {
  const result = node("section", undefined, "card");
  result.append(node("strong", title), node("div", value, state ? `status ${state}` : ""));
  if (supporting) result.append(node("p", supporting));
  return result;
}
function table(columns, rows) {
  if (!rows.length) return node("p", "No matching observations are available.", "muted");
  const result = node("div", undefined, "table");
  const grid = node("table"), header = node("thead"), row = node("tr");
  columns.forEach(column => { const th = node("th", column); th.scope = "col"; row.append(th); });
  header.append(row);
  const body = node("tbody");
  rows.forEach(values => {
    const line = node("tr");
    values.forEach(value => { const cell = node("td"); cell.append(value instanceof Node ? value : String(value ?? "—")); line.append(cell); });
    body.append(line);
  });
  grid.append(header, body);
  result.append(grid);
  return result;
}
function eventTable(items, segment) {
  return table(["Time", "Level", "Event", "Source", "Outcome", "Evidence"], items.map(item => {
    const details = node("details");
    details.append(node("summary", "Details"), node("pre", JSON.stringify(item, null, 2)));
    if (item.operation || item.request) {
      const id = item.operation || item.request;
      const trace = node("a", segment ? "Find operation in this file" : "Open trace");
      trace.href = segment ? `#archive/${segment}/${id}` : `#trace/${id}`;
      details.append(trace);
    }
    const outcome = item.details?.outcome || (item.details?.status ? `HTTP ${item.details.status}` : null);
    return [date(item.at), item.level, item.event, item.module, outcome, details];
  }));
}
function meter(value, maximum, title) {
  if (!maximum) return node("span", "—");
  const wrapper = node("span");
  const chart = node("meter");
  chart.min = 0;
  chart.max = maximum;
  chart.value = value;
  chart.setAttribute("aria-label", title);
  wrapper.append(chart, node("span", percentage(value / maximum)));
  return wrapper;
}
function signIn() {
  csrf = null;
  clearInterval(timer);
  byId("workspace").hidden = true;
  byId("login").hidden = false;
  byId("sign-out").hidden = true;
}
function enter(key) {
  csrf = key;
  byId("login").hidden = true;
  byId("workspace").hidden = false;
  byId("sign-out").hidden = false;
  navigate();
  clearInterval(timer);
  timer = setInterval(() => {
    if (!document.hidden && ["overview", "logs"].includes(view) && (view !== "logs" || logBefore === null)) load(true);
  }, 5000);
}
function navigate() {
  if (!csrf) return;
  const [name, selection, archiveTrace] = location.hash.slice(1).split("/");
  view = Object.hasOwn(sections, name) ? name : "overview";
  document.querySelectorAll("nav a").forEach(link => {
    if (link.hash === `#${view}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  byId("heading").textContent = sections[view];
  byId("content").replaceChildren();
  byId("controls").replaceChildren();
  byId("notice").textContent = "";
  logBefore = logAfter = databaseCursor = null;
  visibleEvents = [];
  filters = new URLSearchParams();
  archiveSegment = view === "archive" ? selection : null;
  archiveBefore = null;
  archiveOffset = 0;
  if (view === "trace") {
    if (selection) filters.set("trace", selection);
    const [wrapper, input] = field("Operation or request ID");
    input.value = selection || "";
    input.maxLength = 32;
    const openTrace = () => { location.hash = `#trace/${encodeURIComponent(input.value.trim())}`; };
    input.addEventListener("keydown", event => { if (event.key === "Enter") openTrace(); });
    byId("controls").append(wrapper, button("Open trace", openTrace));
  }
  if (view === "logs") logControls();
  if (view === "archive" && archiveTrace) filters.set("trace", archiveTrace);
  if (archiveSegment) logControls(true);
  load();
}
function field(title, type = "text", options) {
  const wrapper = node("label", title);
  const input = node(options ? "select" : "input");
  if (options) options.forEach(option => { const item = node("option", option || "All"); item.value = option; input.append(item); });
  else input.type = type;
  wrapper.append(input);
  return [wrapper, input];
}
function logControls(archive = false) {
  const controls = byId("controls");
  const specs = [
    ["q", "Search"], ["level", "Severity", "text", ["", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]],
    ["category", "Category", "text", ["", "application", "backend", "database", "frontend", "hardware",
      "security", "network", "performance", "business", "crash", "diagnostics"]],
    ["module", "Source module"], ["kind", "Event"],
  ];
  if (!archive) specs.push(["start", "From", "datetime-local"], ["end", "To", "datetime-local"]);
  else specs.push(["trace", "Operation or request ID"]);
  const fields = specs.map(([key, title, type, options]) => {
    const [wrapper, input] = field(title, type, options);
    input.value = filters.get(key) || "";
    controls.append(wrapper);
    return [key, input];
  });
  controls.append(button("Apply", () => {
    filters = new URLSearchParams();
    fields.forEach(([key, input]) => {
      if (input.value) filters.set(key, input.type === "datetime-local" ? new Date(input.value).getTime() / 1000 : input.value);
    });
    logBefore = logAfter = null;
    archiveOffset = 0;
    load();
  }));
  if (!archive) controls.append(button("Live", () => { logBefore = logAfter = null; load(); }),
  button("Export JSONL", () => download("jsonl")),
  button("Export CSV", () => download("csv")));
}
async function download(format) {
  try {
    const response = await request("/export", {method:"POST", body:JSON.stringify({
      format, ...Object.fromEntries(filters),
    })});
    const blob = await response.blob();
    const link = node("a");
    link.href = URL.createObjectURL(blob);
    link.download = `shop-monitor.${format === "report" ? "json" : format}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) { byId("notice").textContent = error.message; }
}
function databaseControls() {
  const controls = node("div", undefined, "panel");
  const [wrapper, input] = field("Advanced preview", "text", ["", "products", "inventory_logs", "invoices", "customers"]);
  input.value = filters.get("collection") || "";
  input.addEventListener("change", () => {
    filters.set("collection", input.value);
    databaseCursor = null;
    load();
  });
  const [passField, password] = field("Monitoring password", "password");
  password.autocomplete = "current-password";
  controls.append(wrapper, passField, button("Unlock advanced preview", async () => {
    try {
      await data("/inspector/unlock", {method:"POST", body:JSON.stringify({password:password.value})});
      password.value = "";
      load();
    } catch (error) {
      password.value = "";
      byId("notice").textContent = error.message;
    }
  }));
  return controls;
}
async function contentFor(current, auto) {
  const fragment = document.createDocumentFragment();
  if (current === "overview") {
    const result = await data("/overview");
    const cards = node("div", undefined, "cards");
    const titles = {shop:"Shop readiness", backend:"Backend API", database:"MongoDB", frontend:"Frontend",
      network:"Browser connectivity hint", printer:"Printer queue", scanner:"Scanner", cash_drawer:"Cash drawer"};
    Object.entries(titles).forEach(([key, title]) => {
      const item = result.components[key] || {};
      cards.append(card(title, label(item.status), `${label(item.source)} · ${date(item.observed_at)}`, item.status));
    });
    cards.append(card("Monitoring service", label(result.monitor.status), `Uptime ${units(result.monitor.uptime_seconds, "s")}`, result.monitor.status));
    fragment.append(cards);
    const ready = result.backend_ready;
    if (ready) fragment.append(node("p", `Backend ${ready.details.version || "version unknown"} · ${ready.details.mode || "environment unknown"} · Ready at ${date(ready.at)}`));
    fragment.append(button("Download diagnostic report", () => download("report")));
    fragment.append(node("h2", "Recent warnings and errors"), eventTable(result.recent || []));
    fragment.append(node("h2", "Monitoring self-health"), node("pre", JSON.stringify(result.monitor, null, 2), "panel"));
  } else if (current === "logs") {
    const params = new URLSearchParams(filters);
    if (logBefore !== null) params.set("before", logBefore);
    const incremental = auto && logBefore === null && logAfter !== null;
    if (incremental) params.set("after", logAfter);
    const {items} = await data(`/logs?${params}`);
    visibleEvents = incremental ? [...items.reverse(), ...visibleEvents].slice(0, 100) : items;
    logAfter = visibleEvents[0]?.seq ?? null;
    fragment.append(eventTable(visibleEvents));
    if (visibleEvents.length) fragment.append(button("Older events", () => { logBefore = visibleEvents.at(-1).seq; load(); }));
    const archive = node("a", "Browse retained log files");
    archive.href = "#archive";
    const archiveLink = node("p");
    archiveLink.append(archive);
    fragment.append(archiveLink);
  } else if (current === "archive") {
    const segment = archiveSegment;
    if (segment) {
      const back = node("a", "All retained log files");
      const trace = filters.get("trace");
      back.href = trace ? `#archive//${encodeURIComponent(trace)}` : "#archive";
      const params = new URLSearchParams(filters);
      params.set("offset", archiveOffset);
      const result = await data(`/archives/${encodeURIComponent(segment)}?${params}`);
      fragment.append(back, eventTable(result.items, segment));
      if (result.next !== null) fragment.append(button("Continue in this file", () => { archiveOffset = result.next; load(); }));
    } else {
      const params = new URLSearchParams();
      if (archiveBefore) params.set("before", archiveBefore);
      const result = await data(`/archives?${params}`);
      const trace = filters.get("trace");
      fragment.append(node("p", trace ? `Select a file to look for ${trace}.` :
        "Browse sealed files, including events outside the recent search index.", "muted"));
      fragment.append(table(["Date (UTC)", "Producer", "Priority", "File"], result.items.map(item => {
        const link = node("a", item.id);
        link.href = `#archive/${item.id}${trace ? `/${encodeURIComponent(trace)}` : ""}`;
        return [item.day, item.producer, item.lane, link];
      })));
      if (result.next) fragment.append(button("Older files", () => { archiveBefore = result.next; load(); }));
      if (archiveBefore) fragment.append(button("Newest files", () => { archiveBefore = null; load(); }));
    }
  } else if (current === "trace" || current === "startup") {
    const trace = filters.get("trace");
    if (current === "startup" || trace) {
      const suffix = current === "trace" ? `/trace/${encodeURIComponent(trace)}` : "/startup";
      const result = await data(suffix);
      fragment.append(eventTable(result.items));
      if (current === "trace" && !result.items.length) {
        const archive = node("a", "Search retained files for this operation");
        archive.href = `#archive//${encodeURIComponent(trace)}`;
        fragment.append(archive);
      }
    } else {
      fragment.append(node("p", "Enter an operation or request ID, or open a trace from a log entry.", "muted"));
    }
  } else if (current === "backup") {
    const result = await data("/backup");
    const cards = node("div", undefined, "cards");
    cards.append(card("Last backup generated", date(result.latest_success["backup.generate"])),
      card("Last successful restore", date(result.latest_success["backup.restore"])));
    fragment.append(cards, eventTable(result.items));
  } else if (current === "reliability") {
    const result = await data("/reliability");
    const cards = node("div", undefined, "cards");
    cards.append(card("Availability", percentage(result.availability)), card("Observation coverage", percentage(result.coverage)),
      card("Confirmed downtime", units(result.downtime_seconds, "s")), card("Unknown duration", units(Math.round(result.unknown_seconds), "s")),
      card("Reliability score", result.score ?? "Insufficient evidence"), card("Confirmed crashes", result.crashes),
      card("Mean time to recovery", units(result.mttr_seconds, "s"), `${result.mttr_samples} verified outages`),
      card("Mean time between failures", units(result.mtbf_seconds, "s"), `${result.mtbf_samples} intervals`));
    fragment.append(cards, node("h2", "Daily availability evidence"),
      table(["Shop date", "Availability", "Unavailable (s)", "Unknown (s)", "Incidents", "Crashes"],
      Object.entries(result.daily).map(([day, row]) => [day,
        meter(row.available, row.available + row.unavailable, `Availability on ${day}`),
        row.unavailable, row.unknown, row.incidents, row.crashes])),
      node("h2", "Incidents"), table(["Detected", "Component", "Event", "Occurrences", "Recovery", "Evidence"],
        result.incidents.map(row => {
          const evidence = node("details");
          evidence.append(node("summary", "Inspect"), node("pre", JSON.stringify(JSON.parse(row.evidence), null, 2)));
          return [date(row.started), row.component, row.kind, row.count, date(row.recovered), evidence];
        })));
  } else if (current === "performance") {
    const result = await data("/performance");
    const threshold = [1,5,10,25,50,100,250,500,2000];
    function quantile(row, proportion) {
      let seen = 0;
      for (const [index, count] of JSON.parse(row.bins).entries()) {
        seen += count;
        if (seen >= row.count * proportion) return index < threshold.length ? `≤ ${threshold[index]}` : "> 2000";
      }
      return "—";
    }
    fragment.append(table(["Minute", "Operation", "Count", "Errors", "p50 ms", "p95 ms"],
      result.metrics.map(row => [date(row.at), row.label, row.count, row.errors, quantile(row,.5), quantile(row,.95)])),
    node("h2", "Process samples"), eventTable([...result.backend, ...result.monitor].sort((a,b) => b.at - a.at)));
  } else if (current === "database") {
    const collection = filters.get("collection");
    const reports = await data("/database");
    fragment.append(card(`${reports.provider || "Database"} inspector`, label(reports.state), reports.name, reports.state));
    if (!reports.advanced) {
      const message = reports.state === "unconfigured" ? "Configure a dedicated read-only account to enable inspection." :
        reports.state === "incomplete" ? "Set both the inspector URI and database name to enable inspection." :
        "Advanced inspection is disabled for this installation.";
      fragment.append(node("p", message, "muted"));
    } else {
      fragment.append(databaseControls());
    }
    if (collection && reports.advanced) {
      const params = new URLSearchParams();
      if (databaseCursor) params.set("cursor", databaseCursor);
      try {
        const result = await data(`/database/${collection}?${params}`);
        const columns = Array.from(new Set(result.items.flatMap(row => Object.keys(row))));
        fragment.append(table(columns, result.items.map(row => columns.map(key => Array.isArray(row[key]) ? row[key].join(", ") : row[key]))));
        if (result.next) fragment.append(button("Next page", () => { databaseCursor = result.next; load(); }));
      } catch (error) {
        fragment.append(node("p", error.message));
      }
    } else {
      fragment.append(table(["Collection","Estimated documents","Storage bytes"],
        (reports.collections || []).map(row => [row.name,row.estimated_count,row.storage_bytes])));
    }
  } else if (current === "settings") {
    const result = await data("/settings");
    const [moduleField, module] = field("Debug module", "text", result.modules);
    const [timeField, duration] = field("Minutes", "number");
    duration.min = "0"; duration.max = "30"; duration.value = "10";
    const actions = node("div", undefined, "panel");
    actions.append(moduleField, timeField, button("Apply debug override", async () => {
      try {
        await data("/debug", {method:"POST", body:JSON.stringify({module:module.value, minutes:Number(duration.value)})});
        load();
      } catch (error) { byId("notice").textContent = error.message; }
    }));
    fragment.append(node("h2", "Temporary debug"), actions);
    fragment.append(table(["Module","Expires"], Object.entries(result.debug).map(([name,time]) => [name,date(time)])));
    const [laneField, lane] = field("Log priority", "text", Object.keys(result.retention));
    const [budgetField, budget] = field("Disk limit in MiB", "number");
    const [daysField, days] = field("Retention days", "number");
    function currentRetention() {
      budget.value = result.retention[lane.value].mib;
      days.value = result.retention[lane.value].days;
    }
    currentRetention();
    lane.addEventListener("change", currentRetention);
    const limits = node("div", undefined, "panel");
    limits.append(laneField, budgetField, daysField, button("Apply retention", async () => {
      try {
        await data("/retention", {method:"POST", body:JSON.stringify({
          lane:lane.value, mib:Number(budget.value), days:Number(days.value),
        })});
        load();
      } catch (error) { byId("notice").textContent = error.message; }
    }));
    fragment.append(node("h2", "Log retention"), limits);
    const [maintenanceField, maintenance] = field("Maintenance minutes", "number");
    maintenance.value = "0";
    const schedule = node("div", undefined, "panel");
    schedule.append(node("p", result.pos_maintenance_until > Date.now()/1000
      ? `Planned until ${date(result.pos_maintenance_until)}` : "No planned POS maintenance."),
    maintenanceField, button("Set POS maintenance", async () => {
      try {
        await data("/pos-maintenance", {method:"POST", body:JSON.stringify({minutes:Number(maintenance.value)})});
        load();
      } catch (error) { byId("notice").textContent = error.message; }
    }));
    fragment.append(node("h2", "Planned POS downtime"), schedule);
  }
  return fragment;
}
async function load(auto = false) {
  if (!csrf || (loading && auto)) return;
  const current = view;
  const version = ++loadVersion;
  loading = true;
  try {
    const result = await contentFor(current, auto);
    if (version === loadVersion && view === current && csrf) {
      if (!auto || !byId("content").querySelector("details[open]")) byId("content").replaceChildren(result);
      byId("notice").textContent = "";
    }
  } catch (error) {
    if (version === loadVersion && view === current && csrf) byId("notice").textContent = error.message;
  } finally { if (version === loadVersion) loading = false; }
}
byId("login-form").addEventListener("submit", async event => {
  event.preventDefault();
  byId("login-error").textContent = "";
  try {
    const result = await data("/login", {method:"POST", body:JSON.stringify({password:byId("password").value})});
    byId("login-form").reset();
    enter(result.csrf);
  } catch (error) { byId("login-error").textContent = error.message; }
});
byId("sign-out").addEventListener("click", async () => {
  try { await request("/logout", {method:"POST"}); signIn(); }
  catch (error) { byId("notice").textContent = error.message; }
});
byId("refresh").addEventListener("click", () => load());
window.addEventListener("hashchange", navigate);
data("/session").then(result => enter(result.csrf)).catch(signIn);
