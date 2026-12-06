# Monitoring Implementation and Verification

This report follows the approved revised Shop Manager OS monitoring plan. The [runbook](MONITORING.md) covers dashboard access, Windows installation, startup and restart commands, configuration, storage, and outages.

## Implemented architecture

- The POS uses one event schema, with request and operation IDs, fixed metadata fields, and sanitized exception frames. Bounded background writers separate DEBUG, routine, ERROR, and CRITICAL evidence. MongoDB is outside the active logging write path. Older MongoDB diagnostics remain accessible through a restricted, sanitized legacy interface.
- The monitor is a separate loopback application serving local HTML, CSS, and JavaScript. It has a separate administrator credential, scoped sessions, CSRF-protected changes, bounded browser intake, search and exports, evidence-driven health, incident history, performance aggregates, and read-only database inspection.
- SQLite indexes retained logs. Compressed, checksummed history checkpoints retain two summary generations independently of SQLite. Recovery validates the generation, restores summaries, rebuilds raw search, and deduplicates replay using source offsets and event IDs.
- The Windows supervisor uses an installation lock, authenticated local health, a Job Object, backoff, port-conflict protection, and timed maintenance. A Task Scheduler installer and separate Event Log watchdog provide the production launch and recovery path.
- Diagnostic views include operation tracing, startup stages, backup generation and restore outcomes, recurring incidents, and automatically expiring per-module debug overrides. Advanced inspection ships disabled and requires a read-scoped MongoDB identity and administrator reauthentication.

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
| MongoDB operations and repositories | ✓ Driver duration, count, failure and slow threshold (DEBUG, WARNING) | Live replica-set workload. |
| MongoDB transactions and BSON | ✓ Invoice, stock, backup and migration outcomes plus driver metrics (INFO, WARNING) | ACID, Decimal128 and rollback regression suites. |
| POS authentication | ✓ Setup, login, access denial and lockout (INFO, WARNING, ERROR) | Hardened authentication and diagnostic tests. |
| Session and recovery | ✓ Lock, unlock, logout, recovery and reset (INFO, WARNING) | Existing auth regressions and redacted events. |
| Settings | ✓ Settings change and grouped read timing (INFO, WARNING) | Settings regressions and startup API fixture. |
| Customers | ✓ Mutations, export outcomes and grouped read coverage (INFO, WARNING) | Customers service tests. |
| Products | ✓ Catalog mutation, export and grouped reads (INFO, WARNING) | Products tests and synthetic catalog workload. |
| Inventory | ✓ Post-transaction adjustments and linked invoice events (INFO, WARNING) | Stock movement and rollback tests, workload counts. |
| Billing and history | ✓ Invoice creation, reads, export and draft failure (INFO, WARNING) | Billing regressions and browser fixtures. |
| Cancellation, deletion and GST | ✓ Service outcomes, request and driver retry evidence (INFO, WARNING) | Finance, cancellation and numbering regressions. |
| Templates, rendering and reprint | ✓ Seed, selection, rendering route and browser print outcomes (INFO, WARNING, ERROR) | Rendering regression. Physical print completion is outside browser evidence. |
| Analytics and dashboard | ✓ Dashboard and aggregate outcomes plus timings (INFO, WARNING) | Startup suite and workload. |
| Reports | ✓ GST report, export and print invocation (INFO, WARNING) | Regression and concurrent workload paths. |
| Backup and restore | ✓ Generation, restore result, duration and browser receipt (INFO, WARNING) | Restore guards and concurrent backup workload. Off-device copy is not inferred. |
| Legacy migration | ✓ Service outcome, duration and request metrics (INFO, WARNING) | Service capture and grouped route coverage. No live imports. |
| Legacy diagnostics and self-test | ✓ Restricted access, test result and masked history (INFO, WARNING, ERROR) | Diagnostic unit tests. |
| Printer | ✓ Browser observations and an optional Windows spooler query (INFO, WARNING) | Browser capture exercised. Shop printer and driver pending. |
| Scanner and cash drawer | No active adapter in the repository. The UI exposes unconfigured status. | Physical devices and integration pending. |
| Monitor API, indexing and export | ✓ Intake, administrator access, index failures, inspection and export (INFO, WARNING, ERROR) | Browser, security and recovery tests. |
| Supervisor, watchdog and history | ✓ Start, exit, backoff, maintenance and checkpoint events (INFO, ERROR, CRITICAL) | Windows process-level tests. Boot registration and reboot pending. |

## Files

- **New runtime.** `backend/monitoring/` contains `__init__.py`, `__main__.py`, `access.py`, `app.py`, `backend_start.py`, `config.py`, `events.py`, `inspector.py`, `instrumentation.py`, `runtime.py`, `store.py`, `supervisor.py` and three `web/` assets.
- **Backend integration.** `backend/main.py`, `backend/config/database.py`, the shared auth and error middleware, the legacy diagnostics routes and service, and services for analytics, auth, backup, customers, invoices, migration, products, reports, settings, and templates.
- **Browser integration.** `index.html`, `src/main.tsx`, `src/lib/api.ts`, `src/lib/startup.ts`, new `src/lib/telemetry.ts`, the startup boundary, billing, reports and settings pages, and the Vite configuration.
- **Installer and verification.** `scripts/install-monitor.ps1`, `scripts/run-monitor-task.ps1`, `scripts/profile-monitor.py`, `scripts/exercise-monitor.py`, `tests/test_monitoring.py`, `tests/test_phase5_diagnostics.py`, and `tests/browser/monitor.spec.ts`.
- **Documentation.** `README.md`, the monitoring runbook, and this verification report.

## Test results

| Check | Actual result |
| --- | --- |
| `python -m pytest tests -q -p no:cacheprovider` | **96 passed** against a disposable replica set, including a separately started authenticated MongoDB instance for the inspector. Two existing dependency deprecation warnings were reported. |
| `npm run build` | Type check and production build passed. |
| `npm test` | **19 passed**, including GST rounding and existing session behavior. |
| `npm run test:browser` with `MONITOR_TEST_PYTHON` | **21 passed** on Edge, including direct sign-in and real indexed browser telemetry while the POS backend and MongoDB were offline. |
| Windows process integration | Passed real Job Object launch, worker identification, forced exit, delayed restart, single-instance protection, maintenance stop, and port conflict tests. Both PowerShell scripts parsed. |
| Recovery and isolation | Passed MongoDB startup failure capture, sink failure, queue pressure, redaction, concurrent segment rotation, compression, SQLite corruption, expired raw history, invalid checkpoint fallback, and replay deduplication tests. |
| Inspector authorization | Passed real collection-scoped MongoDB reads, masked previews, capped invoice quantities, opaque pagination, and a MongoDB-denied write attempt against the isolated test fixture. |

## Lab measurements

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
- Interactive search is capped at the newest 40,000 indexed raw events to protect local resources. Rotated raw files can remain on disk outside that interactive window. Checkpoint recovery was tested with expired raw files and a corrupt newest generation. The recovery duration at the full approved storage cap still needs a pilot measurement.
- Optional desktop notifications and broader configuration-change history are still pending. Credential, retention and debug actions are audited.
