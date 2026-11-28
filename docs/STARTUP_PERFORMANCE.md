# Startup performance and loading experience

Investigation and implementation report — 28 November 2026.

## 1. Verified existing system and lifecycle

ShopManager OS is a browser application: React 18, TypeScript, React Router 7, Vite 6, Tailwind 4, Motion and Sonner. FastAPI/Uvicorn serve the Python API; PyMongo's async client connects to MongoDB. There is no Electron/Tauri/native launcher in this repository. Vite proxies `/api` to port 8000 in development; production requires the documented SPA/API hosting arrangement.

Before this work, startup followed this path:

1. Browser received an HTML document containing an empty `#root`.
2. The main module loaded React, router, root/layout dependencies and CSS. The CSS imported a Google Fonts stylesheet.
3. Router resolved its initial lazy page. Only then could `Root` render its CSS spinner, which had no explanatory text.
4. `Root` fetched setup status. The session controller then fetched session validation and settings, sequentially. Each protected request independently checked JWT expiry, user/token-version revocation and lock state.
5. The authorized dashboard rendered, then fetched today's summary, all-time summary, eight recent invoices, products and settings using `Promise.all`. The dashboard waited for all five before setting its data. Product pagination was not supported by that list API, so this could download the whole catalog. Settings were fetched twice during startup.

Backend process startup separately imports/registers routes, checks MongoDB connectivity/topology, initializes indexes, seeds missing templates and records diagnostics. Those required operations were retained. They are not executed on every browser page refresh.

The onboarding-only splash and preparation screens had additional fixed waits: 2.6 seconds for the splash and approximately 4.15 seconds for cycling preparation messages/progress before actually invoking setup. They were separate from returning-user session restoration.

## 2. Root cause analysis and evidence

### Confirmed

- **No pre-JavaScript feedback.** HTML was empty until the JS/router initialization chain completed. Even the existing spinner depended on the work whose delay it was meant to explain. Delaying scripts/styles in browser tests now directly verifies that the replacement HTML feedback is independent of them.
- **Production CSS/font blocking.** In the original production build, holding the Google Fonts stylesheet response for three seconds delayed main execution/feedback and dashboard data by roughly three seconds. The same dependency did not cause that delay in Vite development mode, where styles are injected differently. Development and production must be measured separately.
- **Network waterfall.** Browser traces recorded eight startup API requests: three serial setup/session/settings requests, followed by five dashboard requests. A controlled 250 ms delay per API response exposed this cost independently of database speed.
- **Redundant and unbounded work.** Settings were requested twice; dashboard rendering downloaded products only to count low-stock records; recent invoice responses included line items the dashboard did not use. The sales summary also accumulated an unused set of customer IDs and counted customers independently for both summary requests.
- **No startup request deadline.** A connected but nonresponding backend could leave initialization pending indefinitely. Controlled pending requests reproduced this; failed data requests also had inadequate dashboard loading/recovery feedback.
- **Simulated onboarding preparation.** The preparation callback waited for timer-driven messages/progress rather than starting the actual API calls immediately.
- **Production error-handler rewriting.** During verification, Vite removed the module script's inline `onerror` from built HTML. An early capture listener was required for reliable production entry-download failure feedback.

### Not established

The provided request describes a 17-second white screen and data appearing around 32 seconds. That exact attempt was not reproduced locally, and the recording/network trace/environment were not available here. The measured font blocking and initialization gates explain ways a delay can occur; they do not establish which one accounted for every second in that recording.

Healthy isolated local MongoDB/process measurements did not show a tens-of-seconds backend bottleneck. A large store, remote database, antivirus, cold Vite transforms, slow storage/CPU or deployment/network conditions could contribute elsewhere, but those remain hypotheses rather than confirmed causes of the recording.

## 3. Before-change baseline and method

Measurements were collected before changing application startup code. Individual before samples are archived in [startup-baseline.json](startup-baseline.json); normalized comparisons and after samples are in [startup-comparison.json](startup-comparison.json).

- Headless installed Microsoft Edge (after-run version 158.0.4370.45), same local machine and browser engine.
- Development: Vite at `127.0.0.1:5175`. Production: the built frontend served by Vite preview at `127.0.0.1:4175`.
- Synthetic, deterministic authenticated shop data; **250 ms added to each API response**. No store credentials or production business records were used.
- Three fresh browser contexts per condition, each followed by a reload in the same context. Request routing disables browser HTTP caching. These are fresh-context and reload measurements, not proof of a cold operating-system/filesystem/dependency-cache launch.
- Optional font stylesheet either aborted immediately or held for 3,000 ms and then aborted. Other frontend resources were served locally.
- First contentful paint (FCP) comes from browser Performance entries. Dashboard data time is the time the populated sales label exists in the DOM, not completion of every decorative animation.
- Dev Vite transformation caches differ from browser caches; the first pre-change dev sample had approximately 1,010 ms before the spinner DOM existed and 2,362 ms to dashboard data. Headline comparisons use medians to reduce first-transform/outlier effects.

Backend baseline was measured independently using a temporary `shopmanager_startup_profile_<random>` database and HTTPX ASGI requests: imports about 757 ms; lifespan ready about 155 ms for a new database and 10 ms for an existing one. New-database index creation accounted for about 137 ms. Test-only databases were removed afterward. Those readings do not include browser loading or a real network hop.

## 4. Solutions considered

| Approach | Assessment |
|---|---|
| Add a spinner only | Rejected: would leave blocking fonts, serial network trips and redundant work intact. |
| Parallelize all old browser requests | Would reduce some waiting but retain eight requests, repeated guards/settings and unnecessary catalog data. Startup error/auth sequencing would also become harder to coordinate. |
| One authenticated startup response, then one bounded dashboard response | Selected. Preserves the security boundary, reduces network round trips, and fits existing routes/controllers/services/repositories. |
| Remove database checks/index initialization | Rejected: no evidence that these caused the reported delay locally, and removing them risks correctness. |
| New frontend framework or production state library | Unnecessary. The existing session controller and router can support the changes. |
| Self-host fonts | A possible future improvement for deterministic offline typography. The selected lower-impact change makes existing web fonts optional/nonblocking and retains system-font fallback. |

Playwright was added only as a development dependency because real browser painting, lazy-route loading and production HTML behavior cannot be established by unit tests alone. No new runtime framework was introduced.

## 5. Implementation

| Area | Files and behavior |
|---|---|
| Earliest feedback | `index.html`: an inline-styled ShopManager OS shell, accessible status text, reduced-motion support, an elapsed-time notice/reload action after eight seconds, module-download failure handling, and a JavaScript-disabled explanation. It does not wait for React, CSS bundles, API availability or web fonts. |
| Module/style loading | `src/main.tsx`, `src/styles/fonts.css`: load app modules, renderer and app styles together after HTML feedback exists. Optional Google Fonts uses a nonblocking stylesheet link with system fallbacks. No fabricated progress or minimum display duration. |
| Single loading mechanism | `StartupScreen.tsx`, `routes.tsx`, `Root.tsx`, `src/lib/startup.ts`: reuse the HTML shell during router hydration/session restoration, then hide it in the layout handoff. Route-chunk errors get a readable reload screen. There are not two competing startup overlays. |
| Startup handshake | Auth routes/controller/DTOs expose `GET /api/auth/bootstrap`: setup requirement, validated session/lock state and settings in one response. The session controller calls it once. Anonymous/locked sessions receive no settings. Expired/revoked tokens still fail authorization. |
| Dashboard | Analytics routes/controller/service/repository/DTOs expose `GET /api/analytics/dashboard`. Independent read queries run concurrently; customer count is reused; the unused customer-ID aggregation is removed. Low stock is counted in MongoDB, and only eight projected invoice summaries are returned. The browser no longer downloads the product catalog or duplicate settings for startup. |
| Loading and recovery | `Dashboard.tsx` shows loading placeholders rather than empty/zero business data while waiting, reports errors honestly and offers retry. Navigation remains available after authentication while dashboard data loads. Requests are aborted on unmount/retry. |
| Deadlines and diagnostics | `api.ts` applies explicit ten-second deadlines to bootstrap/dashboard reads, including response-body loading. Timing out does not discard a valid session. Browser Performance measures record module loading, session initialization, the two startup API durations and dashboard data readiness, without logging credentials or sending telemetry elsewhere. |
| Onboarding | `Onboarding.tsx` enters the welcome screen directly; `PreparingScreen.tsx` starts real setup immediately and displays actual account/settings stages instead of a timed progress simulation. Recovery-key handling and setup retry logic remain in place. |
| Verification tools | `playwright.config.ts`, `tests/browser/startup.spec.ts`, `tests/startup-fixture.mjs`, `tests/test_startup_api.py`, additional API/session unit regressions, and the profiling scripts under `scripts/`. Package scripts and README explain their use. |

Business writes, invoice calculations, replica-set transaction requirements and financial data rules were not relaxed. The new dashboard is read-only and remains protected by `get_current_user`; bootstrap uses the same session guard as the established auth lifecycle. Startup settings are never rendered as protected content before validation completes.

## 6. Before/after performance comparison

Medians of three runs; milliseconds rounded to nearest whole number. Every case uses the same 250 ms API response delay and matching font condition.

| Mode | Font delay | Navigation | FCP before → after | Dashboard data before → after |
|---|---:|---|---:|---:|
| Development | 0 ms | Fresh context | 1,116 → 48 | 1,628 → 918 |
| Development | 0 ms | Reload | 912 → 32 | 1,430 → 875 |
| Development | 3,000 ms | Fresh context | 1,016 → 40 | 1,519 → 917 |
| Development | 3,000 ms | Reload | 904 → 24 | 1,447 → 864 |
| Production | 0 ms | Fresh context | 984 → 36 | 1,488 → 889 |
| Production | 0 ms | Reload | 860 → 24 | 1,393 → 864 |
| Production | 3,000 ms | Fresh context | 3,932 → 32 | 4,428 → 862 |
| Production | 3,000 ms | Reload | 3,856 → 24 | 4,398 → 869 |

Authenticated startup API requests fell from **eight to two**. The controlled production fresh-context data result improved about **40%** without the font delay, and about **81%** in the delayed-font case. These percentages describe this benchmark, not a guarantee for every deployment.

The final healthy backend profile remained small: imports about 727 ms, lifespan ready about 152 ms for a new database and 10 ms for an existing database. New bootstrap and dashboard endpoints had local median ASGI times of approximately 1.9 ms and 4.7 ms. Small differences in process/database timings are noise-scale; no major backend process-start acceleration is claimed. The confirmed gains are removal of font blocking, fewer network trips, less dashboard data/work and earlier feedback.

## 7. Verification results and reproduction

- **83 backend tests passed**, including eight new bootstrap/dashboard tests against isolated MongoDB plus the existing auth, lock/unlock, transaction and controlled DB-connectivity-failure regressions.
- **19 Node frontend/unit tests passed**, including timeout/token preservation and startup-state regressions.
- **17 Playwright scenarios passed in development and all 17 passed against the production build**. Coverage: delayed scripts/styles, healthy restore/reload, slow auth, backend failure and retry, pending-request timeout, dashboard loading/retry/timeout, locked protected routes, expired sessions, first-run onboarding, slow fonts, failed entry/style/route downloads, network refusal and disabled JavaScript.
- TypeScript checking and production build passed. `git diff --check` passed.
- Loading and populated dashboard screenshots were captured and visually inspected using synthetic fixture data.
- The required `graphify update .` was attempted, but its Windows multiprocessing workers failed and the graph rebuild ended with `list index out of range`. The architecture graph could not be refreshed; this tooling failure does not affect the application build or test results.

Browser tests intercept APIs with deterministic fixture responses; backend tests separately exercise real endpoints/guards and isolated MongoDB. This separates UI timing behavior from database correctness rather than claiming that mocked browser tests establish database performance.

Run:

```powershell
npm ci
npm run build
npm test
python -m pytest -q -p no:cacheprovider
npm run test:browser
```

The default browser test configuration uses installed Microsoft Edge and starts its own Vite server at port 5176. `PLAYWRIGHT_CHANNEL=chrome` selects an installed Chrome instead. For production tests, start `node node_modules/vite/bin/vite.js preview --host 127.0.0.1 --port 4175 --strictPort`, set `$env:STARTUP_BASE_URL='http://127.0.0.1:4175'`, then run `npm run test:browser`.

For profiling, run a dev server at port 5175 and preview at 4175, then:

```powershell
node scripts/profile-startup.mjs after-dev http://127.0.0.1:5175
node scripts/profile-startup.mjs after-prod http://127.0.0.1:4175
node scripts/summarize-startup.mjs
python scripts/profile-backend-startup.py after
```

Raw after measurements and screenshots live in ignored `test-results/startup/`. Playwright writes to `test-results/browser/` so it does not delete profiling results. Baseline/comparison summaries are retained in this documentation folder. Labels identify runs; profiling does not automatically restore an older source version.

## 8. Limitations and future work

- The exact 17/32-second recording remains unverified. A recording accompanied by a browser HAR/performance trace and backend startup logs would be needed to attribute that attempt precisely.
- No browser can show this HTML before the server delivers it. Slow DNS, TLS, first-byte delivery, a stopped frontend server or an external desktop launcher are outside this client-side fix.
- Fresh browser context/reload testing does not reproduce a cold OS, antivirus scan, newly installed dependencies or a large remote store. The backend benchmark used a small isolated database; all-time revenue still requires aggregation over matching invoices.
- Optional web fonts may swap after first paint; offline operation uses system fonts. Self-hosted font files could make typography more deterministic later.
- JavaScript module downloads cannot be cancelled like fetch requests. The shell provides an elapsed-time notice/reload option during a very slow download; real download failures have explicit recovery.
- The ten-second read deadline is a deliberate recovery threshold, not a performance target. It may need tuning for measured slow deployments. Long-running backup/import operations do not inherit this startup-only deadline.
- Profiling never used production credentials/data and did not alter a store database. The isolated MongoDB test/profiling databases are removed after use.
