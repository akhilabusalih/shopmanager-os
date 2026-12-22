const byId = id => document.getElementById(id);
const api = "/monitor/api/v1";
const sections = {overview:"Overview", logs:"Application logs", archive:"Retained log files", reliability:"Reliability history",
  performance:"Performance", billing:"Billing Health", database:"Database inspector", startup:"Startup sequence",
  backup:"Backup and restore health", settings:"Monitoring settings", trace:"Operation trace"};
const help = {overview:"Shop readiness, recent problems, and the health of the monitor itself.",
  logs:"Filter recent indexed events, inspect evidence, or export a snapshot.", trace:"Follow related events in chronological order by operation or request ID.",
  archive:"Read the closed log files still on disk.", reliability:"Review observed availability, gaps in coverage, and recovery.",
  performance:"Review measured operation latency and samples from the backend and monitor.",
  billing:"Review quote and save timings, unresolved checkout attempts, and billing events.",
  database:"Check the application’s database observations and verify the separate read-only inspector.",
  startup:"Review recorded startup attempts, their stages, and any failures.",
  backup:"Review backup generation and restore results recorded by Shop Manager.",
  settings:"Adjust logging and planned downtime. Saved changes apply without a restart."};
let csrf, timer, view, loading = false, logBefore = null, logAfter = null, databaseCursor = null;
let filters = new URLSearchParams();
let visibleEvents = [];
let archiveSegment, archiveBefore, archiveOffset, loadVersion = 0;
let logPages = [], archivePages = [], databasePages = [];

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
function duration(ms) { return ms == null ? "—" : ms < 1000 ? units(Math.round(ms), "ms") : units(Math.round(ms / 10) / 100, "s"); }
function timestamp(at) { return node("time", date(at)); }
function badge(value) { return node("span", label(value), `status ${String(value).toLowerCase()}`); }
function empty(message) { return node("p", message, "empty"); }
function link(text, href) { const a = node("a", text); a.href = href; return a; }
function announce(message, state = "") {
  const notice = byId("notice");
  notice.textContent = message;
  notice.dataset.state = state;
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers);
  if (options.body) headers.set("Content-Type", "application/json");
  if (csrf && options.method === "POST") headers.set("X-Monitor-CSRF", csrf);
  let response;
  try {
    response = await fetch(api + path, {...options, headers, signal: AbortSignal.timeout(4500)});
  } catch (error) {
    throw new Error(error.name === "TimeoutError" ? "The monitor took too long to respond. Try again." :
      "Could not reach the monitor. Check that it is running, then try again.");
  }
  if (response.status === 401 && path !== "/login" && path !== "/session") {
    signIn();
    byId("login-error").textContent = "Your monitoring session ended. Sign in again to continue.";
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
  result.append(node("strong", title), state ? badge(state) : node("div", value, "value"));
  if (supporting) result.append(node("p", supporting));
  return result;
}
function table(columns, rows, message = "No observations have been recorded for this view yet.") {
  if (!rows.length) return empty(message);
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
const stageNames = {mongodb:"Check MongoDB connection", indexes:"Initialize database indexes",
  templates:"Prepare invoice templates", modules:"Load application modules", html:"Load the application entry page",
  bootstrap:"Restore the operator session", dashboard:"Load dashboard data", ready:"Finish application startup"};
const eventNames = {"backend.launch":"Launch the API process", "backend.start":"Begin backend initialization",
  "backend.ready":"Backend ready", "backend.failure":"Backend startup failed", "backend.start_failed":"Backend launcher failed",
  "frontend.entry_failed":"Application entry failed", "frontend.launch_failed":"Frontend failed to launch",
  "monitor.start":"Monitor process started", "monitor.start_failed":"Monitor failed to start", "monitor.launch_failed":"Monitor failed to launch",
  "api.request":"API request", "api.request_detail":"API request detail", "database.command":"Database command",
  "database.command_detail":"Database command detail", "database.probe":"Database connectivity check",
  "invoice.create":"Create invoice", "invoice.stock_check":"Check invoice stock", "invoice.transaction":"Record invoice transaction",
  "frontend.invoice_save":"Save invoice", "frontend.print":"Request browser printing", "frontend.print_failed":"Browser printing failed",
  "backup.generate":"Generate backup", "backup.restore":"Restore backup", "migration.import":"Import legacy data",
  "component.failed":"Component became unavailable", "component.recovered":"Component recovered"};
function describeEvent(item) {
  const stage = item.details?.stage;
  if ((item.event === "frontend.startup" || item.event === "backend.stage") && stage) return stageNames[stage] || label(stage);
  return eventNames[item.event] || item.event;
}
function eventOutcome(item) {
  const data = item.details || {};
  if (data.outcome) return label(data.outcome);
  if (data.status) return `HTTP ${data.status}`;
  if (item.event === "backend.stage" && data.duration_ms != null) return "Completed";
  if (item.event === "backend.ready") return "Ready";
  if (item.error || item.level === "CRITICAL" || item.level === "ERROR") return "Error recorded";
  return "—";
}
function eventTable(items, segment, message = "No events match this view.") {
  return table(["Time", "Level", "Event", "Source", "Outcome", "Duration", "Evidence"], items.map(item => {
    const details = node("details");
    details.append(node("summary", "Details"), node("pre", JSON.stringify(item, null, 2)));
    if (item.operation || item.request) {
      const id = item.operation || item.request;
      const trace = node("a", segment ? "Find operation in this file" : "Open trace");
      trace.href = segment ? `#archive/${segment}/${id}` : `#trace/${id}`;
      details.append(trace);
    }
    const description = node("div", describeEvent(item));
    const context = item.details?.route ? [item.details.method, item.details.route].filter(Boolean).join(" ") :
      item.details?.command || (item.details?.reason ? label(item.details.reason) : "");
    if (context) description.append(node("div", context, "hint"));
    if (item.error?.type) description.append(node("div", item.error.type, "hint"));
    return [timestamp(item.at), badge(item.level), description, item.module === "unknown" ? label(item.producer) : item.module,
      eventOutcome(item), duration(item.details?.duration_ms), details];
  }), message);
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
  byId("checking-session").hidden = true;
  byId("skip").hidden = true;
  byId("workspace").hidden = true;
  byId("login").hidden = false;
  byId("sign-out").hidden = true;
  if (byId("offline-sign-in").hidden) {
    data("/login/options").then(options => {
      byId("offline-sign-in").hidden = !options.offline_password;
    }).catch(() => {});
  }
}
function enter(key) {
  csrf = key;
  byId("checking-session").hidden = true;
  byId("skip").hidden = false;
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
  byId("view-help").textContent = help[view];
  byId("content").replaceChildren();
  byId("controls").replaceChildren();
  announce("");
  logBefore = logAfter = databaseCursor = null;
  visibleEvents = [];
  filters = new URLSearchParams();
  archiveSegment = view === "archive" ? selection : null;
  archiveBefore = null;
  archiveOffset = 0;
  logPages = []; archivePages = []; databasePages = [];
  if (view === "trace") {
    if (selection) filters.set("trace", selection);
    const [wrapper, input] = field("Operation or request ID");
    input.value = selection || "";
    input.maxLength = 32;
    input.required = true;
    input.pattern = "[a-fA-F0-9]{32}";
    input.title = "Enter the 32-character ID shown in the event details.";
    byId("controls").append(actionForm("Open trace", [wrapper], () => {
      const hash = `#trace/${input.value.toLowerCase()}`;
      if (location.hash === hash) load();
      else location.hash = hash;
    }));
  }
  if (view === "logs") logControls();
  if (view === "billing" && ["1", "6", "24"].includes(selection)) filters.set("hours", selection);
  if (view === "archive" && archiveTrace) filters.set("trace", archiveTrace);
  if (archiveSegment) logControls(true);
  load();
}
function field(title, type = "text", options) {
  const wrapper = node("label", title);
  const input = node(options ? "select" : "input");
  input.setAttribute("aria-label", title);
  if (options) options.forEach(option => {
    const value = Array.isArray(option) ? option[0] : option;
    const item = node("option", Array.isArray(option) ? option[1] : option || "All");
    item.value = value;
    input.append(item);
  });
  else input.type = type;
  wrapper.append(input);
  return [wrapper, input];
}
function actionForm(text, fields, action) {
  const form = node("form", undefined, "form-row");
  const submit = node("button", text, "primary");
  submit.type = "submit";
  form.append(...fields, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    submit.disabled = true;
    try { await action(); }
    catch (error) { announce(error.message, "error"); }
    finally { submit.disabled = false; }
  });
  return form;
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
    if (key === "q") { input.maxLength = 80; wrapper.classList.add("wide"); }
    if (["module", "kind"].includes(key)) input.maxLength = 100;
    if (key === "trace") { input.maxLength = 32; input.pattern = "[a-fA-F0-9]{32}"; }
    return [key, input, wrapper];
  });
  const layout = node("div", undefined, "panel");
  const apply = actionForm("Apply filters", fields.map(([, , wrapper]) => wrapper), () => {
    const next = new URLSearchParams();
    fields.forEach(([key, input]) => {
      if (input.value.trim()) next.set(key, input.type === "datetime-local" ? new Date(input.value).getTime() / 1000 :
        key === "trace" ? input.value.toLowerCase() : input.value.trim());
    });
    if (next.has("start") && next.has("end") && Number(next.get("start")) > Number(next.get("end"))) {
      throw new Error("The start time must be before the end time.");
    }
    filters = next;
    logBefore = logAfter = null;
    logPages = []; archivePages = [];
    archiveOffset = 0;
    return load();
  });
  const actions = node("div", undefined, "actions");
  actions.append(button("Clear filters", () => { fields.forEach(([, input]) => { input.value = ""; }); apply.requestSubmit(); }));
  if (!archive) actions.append(button("Live logs", () => { logPages = []; logBefore = logAfter = null; load(); }),
    button("Export JSONL", () => download("jsonl")), button("Export CSV", () => download("csv")));
  layout.append(apply, actions);
  controls.append(layout);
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
    announce("Export downloaded.", "success");
  } catch (error) { announce(error.message, "error"); }
}
function databaseControls(readable) {
  const controls = node("div", undefined, "panel");
  const [wrapper, input] = field("Collection", "text", [["", "Select a collection"], ...readable.map(name => [name, label(name)])]);
  input.value = filters.get("collection") || "";
  input.addEventListener("change", () => {
    filters.set("collection", input.value);
    databaseCursor = null; databasePages = [];
    load();
  });
  const [passField, password] = field("Confirm your password", "password");
  password.autocomplete = "current-password";
  password.required = true;
  password.maxLength = 256;
  controls.append(node("h2", "Masked record preview"),
    node("p", "Confirm your password to unlock previews for five minutes. Each page contains up to 25 masked records.", "hint"),
    actionForm("Unlock preview", [passField, wrapper], async () => {
      try {
      await data("/inspector/unlock", {method:"POST", body:JSON.stringify({password:password.value})});
        if (await load(false, true)) announce("Preview unlocked for five minutes.", "success");
      } finally { password.value = ""; }
    }));
  return controls;
}
function startupAttempts(items) {
  if (!items.length) return empty("No startup events have been recorded. Start Shop Manager and refresh this page.");
  const groups = new Map();
  for (const item of items) {
    const browser = item.producer === "monitor" && item.module === "browser";
    const id = browser ? item.operation : item.boot;
    const name = browser ? "Browser" : item.producer === "monitor" ? "Monitor" : "Backend";
    const key = `${name}/${id || "historical"}`;
    if (!groups.has(key)) groups.set(key, {name, id, items: []});
    groups.get(key).items.push(item);
  }
  const timeline = document.createDocumentFragment();
  Array.from(groups.values()).forEach(({name, id, items: rows}, index) => {
    const ready = rows.find(row => row.event === "backend.ready");
    const failed = rows.find(row => row.details?.outcome === "failed" || ["ERROR", "CRITICAL"].includes(row.level));
    const final = ready && (!failed || ready.at > failed.at) ? "ready" : failed ? "failed" : "observed";
    const item = node("details", undefined, "panel attempt");
    const heading = node("summary", undefined, "attempt-heading");
    heading.append(node("strong", `${name} ${id ? "startup" : "history"}`), badge(final),
      node("span", date(rows.at(-1).at), "muted"));
    item.append(heading);
    const note = id ? `${name === "Browser" ? "Operation" : "Boot"} ${id} · ${rows.length} ${rows.length === 1 ? "event" : "events"}` :
      "These events have no recorded startup identifier.";
    item.append(node("p", `${note}${ready?.details?.duration_ms != null ? ` · Total ${duration(ready.details.duration_ms)}` : ""}`, "hint"));
    item.append(eventTable([...rows].reverse()));
    item.open = index === 0;
    timeline.append(item);
  });
  return timeline;
}

function databaseSetup(result) {
  const setup = node("details", undefined, "panel");
  setup.open = result.state !== "connected";
  setup.append(node("summary", "Set up read-only inspection"));
  const steps = node("ol");
  steps.append(node("li", "Ask your MongoDB administrator to create a dedicated authenticated account. Grant find only on the approved collections you want to preview: products, inventory_logs, invoices, or customers. Add collStats on a collection if you want its counts and storage size."),
    node("li", `Set SHOP_MONITOR_MONGO_URI and SHOP_MONITOR_MONGO_DATABASE in the protected monitor configuration file (${result.configuration_file}). Use this account’s connection string.`),
    node("li", "Set SHOP_MONITOR_ADVANCED=1 to enable masked record previews. Restart the monitor after editing the file, then select Verify connection."));
  setup.append(steps);
  return setup;
}

function settingsPanels(result) {
  const fragment = document.createDocumentFragment();
  const numeric = (name, value, min, max) => {
    const [wrapper, input] = field(name, "number");
    Object.assign(input, {min, max, required:true, step:"1", value});
    return [wrapper, input];
  };
  const panel = (title, text) => {
    const section = node("section", undefined, "panel");
    section.append(node("h2", title), node("p", text, "muted"));
    fragment.append(section);
    return section;
  };
  const debug = panel("Temporary debug", "Collect more detail from one module for 1–30 minutes. Enter 0 to clear its override. Additional detail consumes more log space.");
  const [moduleField, module] = field("Debug module", "text", result.modules);
  moduleField.classList.add("wide");
  const [debugMinutesField, debugMinutes] = numeric("Minutes", 10, 0, 30);
  debug.append(actionForm("Apply debug override", [moduleField, debugMinutesField], async () => {
    const minutes = Number(debugMinutes.value);
    await data("/debug", {method:"POST", body:JSON.stringify({module:module.value, minutes})});
    if (await load(false, true)) announce(minutes ? `Debugging enabled for ${minutes} min.` : "Debug override cleared.", "success");
  }), table(["Active module", "Expires"], Object.entries(result.debug).map(([name, at]) => [name, timestamp(at)]),
    "No temporary debug overrides are active."));

  const retention = panel("Log retention", "Set the disk budget and maximum age for each priority. Existing evidence can expire sooner when a budget fills.");
  const [laneField, lane] = field("Log priority", "text", [["debug", "Debug"], ["routine", "Info and warnings"], ["error", "Errors"], ["critical", "Critical"]]);
  const [budgetField, budget] = numeric("Disk limit (MiB)", 1, 1, 24);
  const [daysField, days] = numeric("Retention days", 1, 1, 365);
  const limits = node("p", undefined, "hint");
  function currentRetention() {
    const value = result.retention[lane.value];
    Object.assign(budget, {value: value.mib, max: value.default_mib});
    days.value = value.days;
    limits.textContent = `Saved: ${value.mib} MiB for ${value.days} days. Default: ${value.default_mib} MiB for ${value.default_days} days. Allowed: 1–${value.default_mib} MiB and 1–365 days.`;
  }
  currentRetention();
  lane.addEventListener("change", currentRetention);
  retention.append(actionForm("Apply retention", [laneField, budgetField, daysField], async () => {
    const value = result.retention[lane.value];
    const mib = Number(budget.value), keepDays = Number(days.value);
    if ((mib < value.mib || keepDays < value.days) && !window.confirm("Reducing retention can permanently expire older logs. Apply these limits?")) return;
    await data("/retention", {method:"POST", body:JSON.stringify({lane:lane.value, mib, days:keepDays})});
    value.mib = mib; value.days = keepDays;
    currentRetention();
    announce("Retention saved. Log housekeeping will apply the new limits.", "success");
  }), limits);

  const maintenance = panel("Planned POS downtime", "Mark up to 1,440 minutes as planned maintenance. Observations continue while the interval is excluded from availability calculations. Enter 0 to end maintenance.");
  const [maintenanceField, minutes] = numeric("Minutes", 0, 0, 1440);
  const status = node("p", result.pos_maintenance_until > Date.now()/1000 ?
    `Maintenance planned until ${date(result.pos_maintenance_until)}.` : "No POS maintenance is scheduled.");
  maintenance.append(status, actionForm("Set maintenance", [maintenanceField], async () => {
    const result = await data("/pos-maintenance", {method:"POST", body:JSON.stringify({minutes:Number(minutes.value)})});
    status.textContent = result.until ? `Maintenance planned until ${date(result.until)}.` : "No POS maintenance is scheduled.";
    announce(result.until ? "Maintenance window saved." : "Maintenance window cleared.", "success");
  }));
  return fragment;
}

async function contentFor(current, auto, version, verifyDatabase) {
  const fragment = document.createDocumentFragment();
  if (current === "overview") {
    const result = await data("/overview");
    const cards = node("div", undefined, "cards");
    const titles = {shop:"Shop readiness", backend:"Backend API", database:"MongoDB", frontend:"Frontend",
      network:"Browser connectivity hint", printer:"Printer queue", scanner:"Scanner", cash_drawer:"Cash drawer"};
    Object.entries(titles).forEach(([key, title]) => {
      const item = result.components[key] || {};
      const source = item.source ? label(item.source) : "Waiting for an observation";
      cards.append(card(title, label(item.status), `${source}${item.observed_at ? ` · ${date(item.observed_at)}` : ""}`, item.status || "unknown"));
    });
    cards.append(card("Monitoring service", label(result.monitor.status), result.monitor.uptime_seconds == null ?
      "Waiting for local index" : `Uptime ${units(result.monitor.uptime_seconds, "s")}`, result.monitor.status));
    fragment.append(cards);
    const ready = result.backend_ready;
    if (ready) fragment.append(node("p", `Backend ${ready.details.version || "version unknown"} · ${ready.details.mode || "environment unknown"} · Ready at ${date(ready.at)}`));
    const actions = node("div", undefined, "actions");
    actions.append(button("Download diagnostic report", () => download("report")));
    fragment.append(actions, node("h2", "Recent warnings and errors"), eventTable(result.recent || [], null,
      "No warnings or errors have been indexed recently."));
    const health = node("details", undefined, "panel");
    health.append(node("summary", "Monitoring self-health"), table(["Observation", "Value"], [
      ["Indexed events", result.monitor.indexed_events], ["Index errors", result.monitor.index_errors],
      ["Ingestion lag", duration(result.monitor.ingestion_ms)], ["Last checkpoint", date(result.monitor.checkpoint_at)],
      ["Free disk space", result.monitor.disk_free == null ? null : units(Math.floor(result.monitor.disk_free / 1048576), "MiB")],
    ]));
    const raw = node("details");
    raw.append(node("summary", "Technical self-health details"), node("pre", JSON.stringify(result.monitor, null, 2)));
    health.append(raw);
    fragment.append(health);
  } else if (current === "logs") {
    const params = new URLSearchParams(filters);
    if (logBefore !== null) params.set("before", logBefore);
    const incremental = auto && logBefore === null && logAfter !== null;
    if (incremental) params.set("after", logAfter);
    const {items} = await data(`/logs?${params}`);
    if (version !== loadVersion || (incremental && !items.length)) return null;
    visibleEvents = incremental ? [...items.reverse(), ...visibleEvents].slice(0, 100) : items;
    logAfter = visibleEvents[0]?.seq ?? null;
    fragment.append(eventTable(visibleEvents, null, filters.size ? "No indexed events match these filters." : "No application events have been indexed yet."));
    const pages = node("div", undefined, "actions");
    if (logPages.length) pages.append(button("Newer events", () => { logBefore = logPages.pop(); logAfter = null; load(); }));
    if (visibleEvents.length === 100) pages.append(button("Older events", () => {
      logPages.push(logBefore); logBefore = visibleEvents.at(-1).seq; load();
    }));
    pages.append(link("Browse retained log files", "#archive"));
    fragment.append(pages);
  } else if (current === "archive") {
    const segment = archiveSegment;
    if (segment) {
      const back = node("a", "All retained log files");
      const trace = filters.get("trace");
      back.href = trace ? `#archive//${encodeURIComponent(trace)}` : "#archive";
      const params = new URLSearchParams(filters);
      params.set("offset", archiveOffset);
      const result = await data(`/archives/${encodeURIComponent(segment)}?${params}`);
      fragment.append(back, eventTable(result.items, segment, result.next !== null ?
        "No matches in this part of the file. Continue to check the next part." : "There are no more matching events in this file."));
      const controls = node("div", undefined, "actions");
      if (archivePages.length) controls.append(button("Previous part", () => { archiveOffset = archivePages.pop(); load(); }));
      if (result.next !== null) controls.append(button("Continue in this file", () => {
        archivePages.push(archiveOffset); archiveOffset = result.next; load();
      }));
      if (controls.childElementCount) fragment.append(controls);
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
      }), "No sealed files have been retained yet. Current events appear in Application logs."));
      if (result.next) fragment.append(button("Older files", () => { archiveBefore = result.next; load(); }));
      if (archiveBefore) fragment.append(button("Newest files", () => { archiveBefore = null; load(); }));
    }
  } else if (current === "trace" || current === "startup") {
    const trace = filters.get("trace");
    if (current === "startup" || trace) {
      const suffix = current === "trace" ? `/trace/${encodeURIComponent(trace)}` : "/startup";
      const result = await data(suffix);
      fragment.append(current === "startup" ? startupAttempts(result.items) : eventTable(result.items, null,
        "No indexed events match this operation or request ID."));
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
    const generated = result.latest_success["backup.generate"], restored = result.latest_success["backup.restore"];
    cards.append(card("Last backup generated", generated ? date(generated) : "No backup recorded"),
      card("Last successful restore", restored ? date(restored) : "No restore recorded"));
    fragment.append(cards, eventTable(result.items, null, "No backup, restore, or import activity has been recorded yet."));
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
        row.unavailable, row.unknown, row.incidents, row.crashes]), "Availability history will appear after readiness has been observed."),
      node("h2", "Incidents"), table(["Detected", "Component", "Event", "Occurrences", "Recovery", "Evidence"],
        result.incidents.map(row => {
          const evidence = node("details");
          evidence.append(node("summary", "Inspect"), node("pre", JSON.stringify(JSON.parse(row.evidence), null, 2)));
          return [date(row.started), row.component, row.kind, row.count, date(row.recovered), evidence];
        }), "No incidents have been recorded in the reporting period."));
  } else if (current === "performance" || current === "billing") {
    const hours = filters.get("hours") || "1";
    const result = await data(current === "billing" ? `/billing-health?hours=${hours}` : "/performance");
    const threshold = [1,5,10,25,50,100,250,500,2000];
    function quantile(row, proportion) {
      let seen = 0;
      for (const [index, count] of JSON.parse(row.bins).entries()) {
        seen += count;
        if (seen >= row.count * proportion) return index < threshold.length ? `≤ ${threshold[index]}` : "> 2000";
      }
      return "—";
    }
    if (current === "billing") {
      const snapshot = result.snapshot;
      const cards = node("div", undefined, "cards");
      cards.append(card("Unresolved attempts", snapshot?.details.count ?? "—", label(result.freshness)),
        card("Older than two minutes", snapshot?.details.rows ?? "—", snapshot ? `Observed ${timestamp(snapshot.at)}` : "Waiting for an observation"),
        card("Oldest unresolved", snapshot?.details.oldest_seconds == null ? "—" : units(snapshot.details.oldest_seconds, "s"), "At last observation"));
      const ranges = node("div", undefined, "actions");
      for (const duration of [1, 6, 24]) ranges.append(link(`Last ${duration} h`, `#billing/${duration}`));
      fragment.append(cards, ranges, node("h2", "Quote and save latency"));
    }
    fragment.append(table(["Minute", "Operation", "Count", "Errors", "p50 ms", "p95 ms"],
      result.metrics.map(row => [date(row.at), row.label, row.count, row.errors, quantile(row,.5), quantile(row,.95)]),
      "No operation timing aggregates have been recorded yet."));
    if (current === "billing") {
      fragment.append(node("h2", "Transaction and lifecycle counts"),
        table(["Event", "Stage", "Count"], result.counts.map(row => [row.kind, row.stage || "—", row.count]), "No billing events in this interval."),
        node("h2", "Recent billing events"), eventTable(result.items, null, "No billing evidence in this interval."));
    } else fragment.append(node("h2", "Process samples"),
      table(["Time", "Process", "Resident memory", "CPU time since start"], [...result.backend, ...result.monitor]
        .sort((a,b) => b.at - a.at).map(row => [timestamp(row.at), label(row.producer), row.details.rss_bytes == null ? null :
          units(Math.round(row.details.rss_bytes / 104857.6) / 10, "MiB"), duration(row.details.cpu_ms)]),
      "No process samples are available yet."));
  } else if (current === "database") {
    const collection = filters.get("collection");
    const reports = await data(verifyDatabase ? "/database?refresh=true" : "/database");
    const observed = reports.application_observation;
    const titles = {connected:"Verified read-only", busy:"Check in progress", unavailable:"Disconnected",
      unauthorized:"Access denied", invalid_configuration:"Invalid configuration"};
    const messages = {unconfigured:"Inspector credentials are optional. Shop Manager’s database observations are still available here when recorded.",
      incomplete:"Set both the connection URI and the database name, then restart the monitor.",
      unavailable:"The connection could not be completed within its time budget. Check that MongoDB is running and that the host, network, and TLS settings are correct.",
      unauthorized:"Authentication failed or the account has permissions outside the inspector’s read-only scope. Check credentials, authSource, and the collection grants.",
      unsupported:"This server does not support the commands used to verify read-only access.",
      invalid_configuration:"Check the connection URI syntax and MongoDB options in the local configuration.",
      busy:"A database check is already running. Try again shortly.",
      connected: reports.advanced ? "Masked record previews are enabled." : "Read-only access is verified. Masked previews are disabled in configuration."};
    const cards = node("div", undefined, "cards");
    cards.append(card(`${reports.provider || "Database"} application connection`, label(observed?.status),
      observed?.source === "backend_database_probe" && observed.observed_at ?
        `Observed by the POS backend at ${date(observed.observed_at)}` : "No fresh POS database observation.", observed?.status || "unknown"),
    card("Inspector connection", titles[reports.state] || label(reports.state),
      reports.checked_at ? `Checked ${date(reports.checked_at)}` : "Waiting for inspector configuration."));
    fragment.append(cards);
    const config = node("section", undefined, "panel");
    config.append(node("h2", "Inspector configuration"), node("p", messages[reports.state] || "Inspection status is unavailable."));
    if (reports.configuration === "configured") {
      const controls = node("div", undefined, "actions");
      controls.append(button("Verify connection", () => load(false, false, true)));
      config.append(table(["Database", "Connectivity check", "Readable collections"], [[reports.name, duration(reports.ping_ms),
        reports.readable?.map(label).join(", ") || null]]), controls);
    }
    fragment.append(config, databaseSetup(reports));
    if (reports.advanced) fragment.append(databaseControls(reports.readable || []));
    if (collection && reports.advanced) {
      const params = new URLSearchParams();
      if (databaseCursor) params.set("cursor", databaseCursor);
      try {
        const result = await data(`/database/${collection}?${params}`);
        const columns = Array.from(new Set(result.items.flatMap(row => Object.keys(row))));
        fragment.append(table(columns.map(label), result.items.map(row => columns.map(key => Array.isArray(row[key]) ? row[key].join(", ") : row[key])),
          "No records were returned for this collection page."));
        const pages = node("div", undefined, "actions");
        if (databasePages.length) pages.append(button("Previous page", () => { databaseCursor = databasePages.pop(); load(); }));
        if (result.next) pages.append(button("Next page", () => { databasePages.push(databaseCursor); databaseCursor = result.next; load(); }));
        if (pages.childElementCount) fragment.append(pages);
      } catch (error) {
        fragment.append(empty(error.message));
      }
    }
    if (reports.state === "connected") fragment.append(node("h2", "Collection statistics"),
      table(["Collection", "Estimated documents", "Storage bytes", "Status"], (reports.collections || []).map(row =>
        [label(row.name), row.estimated_count, row.storage_bytes, label(row.statistics)]),
      "Collection statistics require the optional collStats grant on a collection."));
  } else if (current === "settings") {
    fragment.append(settingsPanels(await data("/settings")));
  }
  return fragment;
}
async function load(auto = false, preserveNotice = false, verifyDatabase = false) {
  const content = byId("content");
  if (!csrf || (auto && (loading || content.querySelector("details[open]") || content.contains(document.activeElement)))) return false;
  const current = view;
  const version = ++loadVersion;
  loading = true;
  content.setAttribute("aria-busy", "true");
  byId("refresh").disabled = true;
  if (!auto && !preserveNotice) announce(verifyDatabase ? "Checking database connection and permissions…" : "Loading…");
  try {
    const result = await contentFor(current, auto, version, verifyDatabase);
    if (version === loadVersion && view === current && csrf) {
      if (result) content.replaceChildren(result);
      if (!auto && !preserveNotice) announce("");
      return true;
    }
  } catch (error) {
    if (version === loadVersion && view === current && csrf) announce(error.message, "error");
  } finally {
    if (version === loadVersion) {
      loading = false;
      content.setAttribute("aria-busy", "false");
      byId("refresh").disabled = false;
    }
  }
  return false;
}
byId("login-form").addEventListener("submit", async event => {
  event.preventDefault();
  const submit = byId("submit-login");
  submit.disabled = true;
  submit.textContent = "Signing in…";
  byId("login-error").textContent = "";
  try {
    const payload = {password:byId("password").value};
    if (!byId("username").disabled) payload.username = byId("username").value;
    const result = await data("/login", {method:"POST", body:JSON.stringify(payload)});
    byId("login-form").reset();
    enter(result.csrf);
  } catch (error) { byId("login-error").textContent = error.message; }
  finally { submit.disabled = false; submit.textContent = "Sign in"; }
});
byId("offline-sign-in").addEventListener("click", () => {
  const offline = !byId("username").disabled;
  byId("username").disabled = byId("username-field").hidden = offline;
  byId("password-label").textContent = offline ? "Offline monitoring password" : "Shop Manager password";
  byId("password").maxLength = offline ? 256 : 100;
  byId("password").value = "";
  byId("login-help").textContent = offline ? "Use the recovery password configured for this monitor." :
    "Use your Shop Manager username and password.";
  byId("offline-sign-in").textContent = offline ? "Use Shop Manager account" : "Use offline monitoring password";
  byId("login-error").textContent = "";
  (offline ? byId("password") : byId("username")).focus();
});
byId("sign-out").addEventListener("click", async () => {
  try { await request("/logout", {method:"POST"}); signIn(); }
  catch (error) { announce(error.message, "error"); }
});
byId("refresh").addEventListener("click", () => load());
byId("skip").addEventListener("click", event => { event.preventDefault(); byId("heading").focus(); });
window.addEventListener("hashchange", navigate);
data("/session").then(result => enter(result.csrf)).catch(signIn);
