# Monitoring Implementation and Verification

This report follows the final application diagnostics scope clarification. The runbook covers the default application launcher, dashboard access, storage, recovery, and optional Windows installation. [Monitoring runbook](MONITORING.md)

## Release priorities

| Priority | Scope and status |
| --- | --- |
| P0 Essential | Structured events, frontend and backend errors, operation traces, sanitized evidence, standalone dashboard, live and retained log access, filters and search, application-owned startup and shutdown, portable process design, bounded resource use, data protection, and billing isolation. The Windows lab exercises the portable launcher. See performance results below for measured overhead. |
| P1 Supporting | Backend and database observations, separately authorized read-only inspection, startup diagnostics, observable printing failures and retry, performance samples, incident history, rotation and compression, and reports and exports. The MongoDB adapter provides provider-specific diagnostics. |
| P2 Optional | Windows boot, Task Scheduler, watchdog, configured Windows spooler observations, and advanced reliability scoring are existing opt-ins. Linux or other OS services, physical device integrations, desktop notifications, expanded configuration history, advanced system metrics, and additional database providers are deferred. |

## Implemented architecture

- The POS uses one event schema, with request and operation IDs, fixed metadata fields, and sanitized exception frames. Bounded background writers separate DEBUG, routine, ERROR, and CRITICAL evidence. MongoDB is outside the active logging write path. Older MongoDB diagnostics remain accessible through a restricted, sanitized legacy interface.
- The monitor is a separate loopback application serving local HTML, CSS, and JavaScript. It accepts the Shop Manager account for normal sign-in and supports an optional offline password. It uses scoped sessions and CSRF-protected changes and provides bounded browser intake, search and exports, evidence-driven health, incident history, performance aggregates, and read-only database inspection.
- SQLite indexes recent logs. The authenticated archive browser reads bounded pages directly from sealed JSONL or gzip files, including evidence outside the index. Compressed, checksummed history checkpoints retain two summary generations independently of SQLite. Recovery restores summaries, rebuilds search, and deduplicates replay using source offsets and event IDs.
- The normal backend launcher starts the detached monitor before loading FastAPI. A shared OS lock prevents multiple dashboard listeners in one installation. The owner requests graceful shutdown on normal exit. A startup failure preserves separate dashboard access. Task Scheduler, Windows Job Objects, and the Event Log watchdog are optional deployment features.
- The MongoDB adapter handles the connectivity observations, driver events, read-only inspection, and provider errors. The monitor reads provider-neutral database events and accepts older stored metric records. ERROR overload reserves prioritize distinct signatures, with a separate allowance for correlated and security events.
- Diagnostic views include operation tracing, startup stages, backup generation and restore outcomes, recurring incidents, and automatically expiring per-module debug overrides. Advanced inspection ships disabled and requires a read-scoped MongoDB identity and administrator reauthentication.

## Dashboard polish verification

The dashboard stays on standalone HTML, CSS and JavaScript. The visual review covered the rendered pages in Microsoft Edge at 1440 and 390 pixels wide. The headed browser walkthrough used an isolated POS backend, a disposable replica-set database, an authenticated inspector fixture, and real invoice, stock, print-view and backup requests. It also exercised controlled response delays and errors. The live shop’s records and settings were outside those checks.

| Section | What changed and what was checked |
| --- | --- |
| Header and sign-in | Visible Sign out label, responsive navigation, focus indicators and a loading state. Verified Shop Manager sign-in, wrong password, logout and expired-session recovery. |
| Overview | Readable health cards and expandable local index diagnostics. Verified report download, refresh after a failed response, and access from an existing session after the isolated POS process stopped. |
| Application logs | Aligned filters with validation and a live view. Verified text search, no matches, older/newer navigation, event details, CSV and JSONL downloads. |
| Operation trace | Chronological descriptions and raw evidence. Followed a real transaction through invoice creation, stock checks, commit and the saved HTML request. |
| Retained files | File catalog, filtered reads and forward/backward paging. Verified browsing a real retained log from a prior isolated workload. |
| Reliability | Coverage, unknown time and observed availability use recorded evidence. Reviewed the daily table, incident state and insufficient-data indicators. |
| Performance | Labeled duration bounds and process memory/CPU observations. Reviewed real event aggregates and process samples. |
| Database | POS observations are visible independently of the inspector. Verified a collection-scoped read-only MongoDB account, masked preview unlock, paging, disconnection, rejection of overprivileged access, and input validation for incomplete or invalid configuration. |
| Startup | Backend events are grouped by boot ID and browser events use a startup operation ID where recorded. Reviewed real database, index and template stage timings and the measured total. Verified that replayed archived events cannot supersede newer observations. |
| Backup health | Clear last-success and empty states. Observed real backup generation events through the POS. The walkthrough did not perform a live restore. |
| Settings | Aligned forms, documented defaults and limits, save feedback, and confirmation for reductions in retention. Verified debug start/clear, retention cancel/save, maintenance start/clear and validation feedback in the isolated installation. |

The screenshot gallery and archive are under the ignored `test-results/monitoring-polish/` directory. They include every dashboard section, the sign-in page, mobile views, a failed request, and a disconnected inspector. Windows desktop automation was unavailable in the session. The visual review used captured Edge screens and the walkthrough used Playwright to exercise the running application in headed Edge.

The build and TypeScript checks passed. All 100 Python tests passed, including a real authenticated MongoDB fixture. All 19 Node tests passed. All 22 Playwright tests passed against the production build in Edge. The cold Vite development run timed out in two dashboard tests during startup, and both of those tests passed against the production build.

In the 65-second isolated stress run at 250 generated events per second, billing committed 124 invoices and left the expected 99,876 inventory units. Five monitoring clients recorded 130 successful requests and three successful exports. The end-to-end operation trace passed. The monitor finished at 425 ms of ingestion lag with zero index errors and zero invalid events. The output used 1.28 MiB. The 5 monitor process samples reached 75.4 MiB resident memory, and measured CPU use averaged 1.46% of one core between the first and last sample. Billing p95 was 20.445 ms in this workload.

The comparison used five trials of 60 invoices per condition on the same isolated Windows replica set. The p95 values are medians of the five trial p95s. Startup measures the two ASGI startup API calls.

| Workload | Billing p95 before polish | Billing p95 after polish | Startup API pair p95 before → after |
| --- | ---: | ---: | ---: |
| Normal capture | 14.476 ms | 13.971 ms | 10.273 → 9.228 ms |
| DEBUG and ERROR burst | 16.132 ms | 16.751 ms | 10.732 → 12.054 ms |

Capture-disabled billing p95 was 13.743 ms. After polish, the normal retest was 1.7% above that baseline and the burst retest was 21.9% above it. A separate current run measured 14.806 ms normal and 19.062 ms burst. The earlier 5% normal target was met in the retest only. The 15% burst target was exceeded in both current runs. The retest writer drained its queues with zero counted ERROR or CRITICAL drops. The data supports the observed storage bounds and evidence preservation in this test, while the burst latency target remains open. Raw measurements are in the ignored `test-results/monitoring-polish/performance/` directory.

## Instrumentation checklist

Each checked row identifies an implemented capture path. Grouped route coverage records the HTTP outcome and duration. It does not imply a dedicated fault test for every route.

| Area | Capture path and level | Verification scope |
| --- | --- | --- |
| HTML and React boot | ✓ HTML failure, module, session and dashboard stage timing (INFO, ERROR) | Playwright startup scenarios. |
| React Router and startup fallback | ✓ Route boundary and timing (INFO, ERROR) | Route chunk and stylesheet failure checks. |
| Browser session and power action | ✓ Setup, login, lock, unlock, logout and denied routes (INFO, WARNING) | Browser and session tests. The power action remains a session action. |
| Browser API client | ✓ Request and operation IDs, timeout and failure events (WARNING) | Startup timeout and correlated API tests. |
| Browser runtime and network | ✓ Unhandled errors, rejection, heartbeat and online hints (INFO, ERROR) | Real intake test and offline dashboard. |
| Backend lifecycle | ✓ Launch, readiness, startup phases, stop and failure (INFO, CRITICAL) | Startup profiling, lifecycle and process tests. |
| FastAPI routing and errors | ✓ Route, status, timing, validation and exceptions (INFO through CRITICAL) | Request ID, redaction, and fail-open endpoint checks. |
| Backend config and MongoDB | ✓ Pool startup, topology and readiness (INFO, WARNING) | Standalone detection and replica-set fixtures. |
| MongoDB operations and repositories | ✓ Aggregated driver timing, explicit failures and slow observations (DEBUG, WARNING, ERROR) | Live replica-set workload. |
| MongoDB transactions and BSON | ✓ Invoice stock check and transaction result, correlated driver commit and abort, plus backup and migration outcomes (INFO, WARNING, ERROR) | ACID, Decimal128, rollback, and live replica-set workload. |
| POS authentication | ✓ Setup, login, access denial and lockout (INFO, WARNING, ERROR) | Hardened authentication and diagnostic tests. |
| Session and recovery | ✓ Lock, unlock, logout, recovery and reset (INFO, WARNING) | Existing auth regressions and redacted events. |
| Settings | ✓ Settings change and grouped read timing (INFO, WARNING) | Settings regressions and startup API fixture. |
| Customers | ✓ Mutations, export outcomes and grouped read coverage (INFO, WARNING) | Customers service tests. |
| Products | ✓ Catalog mutation, export and grouped reads (INFO, WARNING) | Products tests and synthetic catalog workload. |
| Inventory | ✓ Post-transaction adjustments and linked invoice events (INFO, WARNING) | Stock movement and rollback tests, workload counts. |
| Billing and history | ✓ Correlated browser save, API, invoice service and database stages, plus reads, export and draft failure (INFO, WARNING, ERROR) | Billing regressions, real transactions and browser fixtures. |
| Cancellation, deletion and GST | ✓ Service outcomes, request and driver retry evidence (INFO, WARNING) | Finance, cancellation and numbering regressions. |
| Templates, rendering and reprint | ✓ Seed, selection, rendering route and browser print outcomes (INFO, WARNING, ERROR) | Rendering regression. Physical print completion is outside browser evidence. |
| Analytics and dashboard | ✓ Dashboard and aggregate outcomes plus timings (INFO, WARNING) | Startup suite and workload. |
| Reports | ✓ GST report, export and print invocation (INFO, WARNING) | Regression and concurrent workload paths. |
| Backup and restore | ✓ Generation, restore result, duration and browser receipt (INFO, WARNING) | Restore guards and concurrent backup workload. Off-device copy is not inferred. |
| Legacy migration | ✓ Service outcome, duration and request metrics (INFO, WARNING) | Service capture and grouped route coverage. No live imports. |
| Legacy diagnostics and self-test | ✓ Restricted access, test result and masked history (INFO, WARNING, ERROR) | Diagnostic unit tests. |
| Printer | ✓ Browser fetch, rendering or print request failures, observable dialog invocation and optional Windows spooler observations (INFO, WARNING, ERROR) | Browser capture exercised. Shop printer and driver pending. |
| Scanner and cash drawer | No active adapter in the repository. The UI exposes unconfigured status. | Physical devices and integration pending. |
| Monitor API, indexing and export | ✓ Intake, administrator access, index failures, inspection and export (INFO, WARNING, ERROR) | Browser, security and recovery tests. |
| Supervisor, watchdog and history | ✓ Start, exit, backoff, maintenance and checkpoint events (INFO, ERROR, CRITICAL) | Windows process-level tests. Boot registration and reboot pending. |

## Files

- **Monitoring runtime.** `backend/monitoring/` contains `__init__.py`, `__main__.py`, `access.py`, `app.py`, `app_lifecycle.py`, `archives.py`, `backend_start.py`, `config.py`, `events.py`, `instrumentation.py`, `providers/`, `runtime.py`, `store.py`, `supervisor.py` and three `web/` assets. The earlier standalone `inspector.py` moved into `providers/mongo.py`.
- **Backend integration.** `backend/main.py`, `backend/config/database.py`, the shared auth and error middleware, the legacy diagnostics routes and service, and services for analytics, auth, backup, customers, invoices, migration, products, reports, settings, and templates.
- **Browser integration.** `index.html`, `src/main.tsx`, `src/lib/api.ts`, `src/lib/startup.ts`, new `src/lib/telemetry.ts`, the startup boundary, billing, reports and settings pages, and the Vite configuration.
- **Installer and verification.** `scripts/install-monitor.ps1`, `scripts/run-monitor-task.ps1`, `scripts/profile-monitor.py`, `scripts/exercise-monitor.py`, `tests/test_monitoring.py`, `tests/test_phase5_diagnostics.py`, `tests/browser/monitor.spec.ts`, and `tests/browser/invoice-print.spec.ts`.
- **Documentation.** `README.md`, the monitoring runbook, and this verification report.

## Scope adjustment verification

| Check | Result |
| --- | --- |
| Automated regression suites | 98 Python tests passed on isolated database fixtures, 19 Node tests passed, and 22 Edge tests passed. The production build, TypeScript checks, and monitoring script syntax check passed. |
| Concurrent log writer pressure | With the writer paused, 1,000 repeated errors filled the queue. A distinct correlated error and a CRITICAL event were preserved. The writer counted over 800 aggregated repetitions and zero dropped ERROR events in this test. |
| Retained files | The authenticated API listed and paged a compressed file with no SQLite search index, filtered on exact operation and text, and rejected an invalid cursor and an unlisted segment. Edge exercised archive navigation and correlation filtering. |
| Windows application launcher | The documented `--frontend` launch served the React entry page, FastAPI through Vite, and the standalone dashboard on three isolated ports. Edge sent telemetry through the Vite proxy. Ctrl+Break triggered a successful exit, sealed the backend log segment, and closed all three listeners. Initial cold Vite navigation exceeded the shorter smoke-check timeouts before the successful run. |
| Failure isolation | On Windows, the normal backend launcher started the dashboard before a deliberately unavailable test database blocked startup. The dashboard stayed reachable after the backend exited, and a second launch in the same monitoring directory reused it. The recovery command then stopped it. |
| Invoice printing | Edge encountered a failed invoice HTML response and a failed browser print invocation before a successful invocation. The browser sent one invoice POST and three print-view GETs under the same operation ID. The fixture exercised browser invocation only. |
| Concurrent replica-set workload | In 65 seconds at 250 synthetic events per second, the POS committed 124 invoices and left the expected 99,876 units in stock. Five dashboard clients recorded 130 successful requests, and three CSV exports succeeded. The trace captured the invoice POST, stock check, MongoDB commit, service completion, and saved invoice HTML GET. Billing p95 was 23.140 ms. The run used 1.28 MiB of files and ended with zero index errors and 194 ms of observed ingestion lag. |

### Scope adjustment performance

Each condition used five trials of 60 committed invoices with concurrent catalog, dashboard, report and backup reads against the same isolated Windows replica set. Each p95 shown is the median of the five trial p95s. Startup measures the two startup API calls via an in-process ASGI client.

| Condition | Billing p95 | Startup API pair p95 |
| --- | ---: | ---: |
| Previous monitoring revision (`e9e0943`), capture enabled | 15.183 ms | 10.237 ms |
| Current revision, capture disabled | 13.145 ms | 9.462 ms |
| Current revision, normal capture | 14.381 ms | 9.874 ms |
| Current revision, DEBUG and ERROR storm | 14.988 ms | 10.606 ms |

Current normal billing was 5.3% faster than the previous monitored revision in this run. Relative to disabled capture, normal billing was 9.4% slower and exceeded the earlier 5% target. Storm billing was 14.0% slower and met the 15% target in this run. During an earlier five-trial run, normal capture was 2.7% above the disabled baseline and storm capture was 37.5% above it. The earlier run preceded route normalization and debug aggregation changes. The sets document run-to-run sensitivity and do not establish consistent compliance with the normal budget. The final storm writer drained both queues and counted 429 overflow repetitions aggregated and zero dropped ERROR or CRITICAL events. Raw JSON is in the ignored `test-results/monitoring-clarification-profile/verified/` directory. The previous revision comparison used an isolated Git archive under `test-results/monitoring-clarification-previous/`.

## Original implementation results

| Check | Actual result |
| --- | --- |
| `python -m pytest tests -q -p no:cacheprovider` | **96 passed** against a disposable replica set, including a separately started authenticated MongoDB instance for the inspector. Two existing dependency deprecation warnings were reported. |
| `npm run build` | Type check and production build passed. |
| `npm test` | **19 passed**, including GST rounding and existing session behavior. |
| `npm run test:browser` with `MONITOR_TEST_PYTHON` | **21 passed** on Edge, including direct sign-in and real indexed browser telemetry while the POS backend and MongoDB were offline. |
| Windows process integration | Passed real Job Object launch, worker identification, forced exit, delayed restart, single-instance protection, maintenance stop, and port conflict tests. Both PowerShell scripts parsed. |
| Recovery and isolation | Passed MongoDB startup failure capture, sink failure, queue pressure, redaction, concurrent segment rotation, compression, SQLite corruption, expired raw history, invalid checkpoint fallback, and replay deduplication tests. |
| Inspector authorization | Passed real collection-scoped MongoDB reads, masked previews, capped invoice quantities, opaque pagination, and a MongoDB-denied write attempt against the isolated test fixture. |

## Original implementation measurements

The billing comparison used the same instrumented build with capture disabled for the baseline. Each mode ran five trials of 60 invoices against a disposable Windows MongoDB replica set, with concurrent catalog, dashboard, report, and backup requests. Values are medians of the five trial p95s. The startup column measures the two startup API calls via ASGI, independent of browser rendering.

| Condition | Billing p95 | Startup API pair p95 | Committed invoices |
| --- | ---: | ---: | ---: |
| Capture disabled | 17.024 ms | 11.753 ms | 300 |
| Normal capture | 14.867 ms | 10.485 ms | 300 |
| Short DEBUG and ERROR storm | 18.062 ms | 13.991 ms | 300 |

Normal capture was within the 5% billing target in the final matched run. The short storm was 6.1% above baseline billing, within its 15% target. The burst also exceeded the ERROR queue's instantaneous capacity. The writer counted 2,568 dropped ERROR records and coalesced 9,230 repeated records. No CRITICAL drops were reported in that run. Earlier unbatched measurements varied materially and exceeded the storm target. These are local lab measurements and remain separate from shop acceptance.

Five paired fresh-browser runs in Edge used production frontend builds and the same mocked POS API responses with 250 ms delay per request. Dashboard-data readiness p95 was **812.680 ms before** and **822.340 ms after**, a **1.2%** increase against the 5% target. Every run made the same two startup API requests.

During the 600-second exercise, the POS committed **1,146 invoices** and ended with the expected **98,854 stock units**. Five dashboard clients received **696 successful responses** and all **20 filtered export requests** succeeded. The captured p95 billing time was **19.704 ms** for that separate workload. Local output occupied **52.68 MiB**, with no recorded index errors. Eleven sampled ingestion readings stayed below **0.779 seconds** and the last reading was **0.234 seconds**. This used a real standalone loopback monitor and an in-process ASGI billing workload with synthetic events at 250 per second. The two workload shapes are reported separately.

The isolated idle monitor measurement recorded **0.55% of one core** and **65.2 MiB** peak sampled resident memory. In separate 31-second idle windows, the backend alone with capture disabled averaged **0.25% of one core**. The backend and monitor together averaged **0.45%**, an increase of **0.20 percentage points**. Raw benchmark JSON and stress output are under the ignored `test-results/monitoring-profile/` directory.

## Release qualifications

- Application and database verification used generated, isolated MongoDB fixtures. Shop records were outside the tests.
- The Windows process supervisor was exercised from a standard development account. Windows rejected registration of a uniquely named temporary boot-trigger task with **Access is denied**. Production task installation, boot without logon, and physical devices remain pilot checks.
- Driver support determines the printer evidence available. A browser print request and a spooler observation are distinct from physical printing.
- The search store uses SQLite rollback journaling to bound the database and journal allocation. The independent checkpoint format is compressed JSON Lines with a digest. Both choices keep the existing Python and MongoDB runtime dependencies.
- Interactive search is capped at the newest 40,000 indexed raw events. The archive browser searches one retained file at a time. Expired files can leave gaps in operation traces. Checkpoint recovery was tested with expired raw files and a corrupt newest generation. Recovery at the full storage cap, production LAN deployment, and Linux and macOS lifecycle execution remain unverified.
- If the bounded ERROR reserves fill with distinct signatures, additional evidence can be dropped and is counted. Under a repeated-signature storm, the reserves retain the first and latest observation for each reserved signature plus a repeat count. Individual intermediate request IDs can be absent during saturation.
- Optional desktop notifications and broader configuration-change history are still pending. Credential, retention and debug actions are audited.
