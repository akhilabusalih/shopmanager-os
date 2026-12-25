# ShopManager OS

ShopManager OS is a local point-of-sale and inventory application for Indian retail. It handles products, customers, GST billing, invoice history, inventory, reporting, printing, and store backups. The interface uses React, TypeScript and Vite. FastAPI and asynchronous PyMongo provide the API and business storage.

- [Install and run](#install-and-run)
- [Users and system architecture](#users-and-system-architecture)
- [Data flow and application states](#data-flow-and-application-states)
- [Invoice templates and backups](#invoice-templates-and-backups)
- [Log Manager and monitoring](#log-manager-and-monitoring)
- [Testing and staging commands](#testing-and-staging-commands)
- [Production readiness and recovery](#production-readiness-and-recovery)
- [Repository map](#repository-map)

## Install and run

Use Node.js 22 or later and Python 3.11 or later. Use Node.js 24 for the documented frontend test command. Run the following from the repository root in PowerShell.

```powershell
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
npm ci
if (-not (Test-Path 'backend/.env')) {
    Copy-Item 'backend/.env.example' 'backend/.env'
}
```

Edit `backend/.env` for the intended installation. On a fresh installation, generate a random `SECRET_KEY` and keep it in the local configuration.

```powershell
& $python -c "import secrets; print(secrets.token_hex(32))"
```

| Setting | Purpose |
| --- | --- |
| `MONGODB_URL`, `MONGODB_DATABASE` | Select the database host, replica set and store database. The backend loads the checkout's `backend/.env`, with process environment values taking precedence. |
| `ENVIRONMENT`, `DEBUG` | Select development, staging or production behavior. Set `DEBUG=false` for production. |
| `SECRET_KEY` | Protect application sessions and signed quotes. Preserve the configured value across normal restarts. |
| `BILLING_STAGING_ENABLED`, `BILLING_PRODUCTION_ENABLED` | Enable the versioned checkout routes in the matching environment. Leave the production flag off until the rollout is approved. |
| `SHOP_MONITOR_HOME`, `SHOP_MONITOR_PORT`, `SHOP_MONITOR_EXTERNAL` | Select the monitoring storage, local port and whether an external process owns monitor startup. |

### Disposable development MongoDB

Use a separate replica set for development and tests. This example publishes only to loopback on port 27018, separate from a normal MongoDB service on 27017. Start it only if Docker is installed and the name and port are available.

```powershell
docker run -d --name shopmanager-dev-mongo -p 127.0.0.1:27018:27018 mongo:7 --port 27018 --replSet rs0 --bind_ip_all
docker exec shopmanager-dev-mongo mongosh --port 27018 --eval "rs.initiate({_id:'rs0',members:[{_id:0,host:'localhost:27018'}]})"
docker exec shopmanager-dev-mongo mongosh --port 27018 --quiet --eval 'db.hello().isWritablePrimary'
$env:MONGODB_URL = 'mongodb://localhost:27018/?replicaSet=rs0'
$env:MONGODB_DATABASE = 'shopmanager_dev'
```

Wait for the last MongoDB query to return `true` before starting the application. Use these shell overrides for the disposable run only. For an existing installation, identify the database the actual till uses before changing its service configuration. [Database verification and backup procedure](docs/SHOPMANAGER_DATABASE_VERIFICATION.md)

### Application entry points

```powershell
# Development with the configured database, or the disposable overrides above
& $python -m backend.monitoring.backend_start --frontend

# Build the checked-in frontend for local production
npm run build

# With ENVIRONMENT=production in the approved installation configuration
& $python -m backend.monitoring.backend_start --frontend
```

The same command starts Vite for development and serves the compiled `dist/` frontend from FastAPI in local production. The launcher can override `--port` and `--frontend-port`. Press **Ctrl+C** for a graceful stop. Update the frontend and backend together.

| Address | Use |
| --- | --- |
| [http://127.0.0.1:5173/](http://127.0.0.1:5173/) | POS, inventory, reports and settings |
| [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health) | Backend health |
| [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) | API documentation |
| [http://127.0.0.1:8765/monitor/](http://127.0.0.1:8765/monitor/) | Local diagnostics and Log Manager |

On a new store, complete onboarding and retain the one-time recovery key. Sign in to the monitor with an existing ShopManager account. The monitor issues its own local session.

### Billing and inventory

Use the sidebar to switch modules or open **Power** for session lock and shutdown. Search within Billing or Inventory by product name, HSN, or the five-character product code. Inventory is a product catalog. Billing records quantities sold and issues invoices independently of stock balances. Ordinary product edits work with standalone MongoDB. Invoice issuance and cancellation still require a replica set.

In Billing, **Add** opens the item editor. Confirm quantity, rate, and GST to include the line in the cart and totals. **Save Draft** keeps the bill in browser storage. **Print Draft** uses the selected A4 or thermal template and marks the document as a draft. **Save Invoice** issues the invoice through the configured checkout and makes it available in Invoice History.

## Users and system architecture

### User and permissions diagram

The API enforces policy access. Billing administration is limited to recognized owner or administrator roles. A signed-in user can use the sample-only preparation workspace while the live policy editor is unavailable.

```mermaid
flowchart LR
    cashier["Operator or cashier"] --> sale["Quote and save sales"]
    cashier --> history["View and reprint issued invoices"]
    cashier --> prep["Prepare sample pricing and calculations"]
    owner["Billing owner or administrator"] --> sale
    owner --> policy["Review and activate billing revisions"]
    owner --> templates["Manage A4 and thermal revisions"]
    owner --> recovery["Export or restore versioned business backups"]
    installer["Windows installation administrator"] --> tasks["Optional boot supervisor and watchdog"]
    employee["Authenticated monitoring user"] --> monitor["Logs, traces, health and incidents"]
```

### Service diagram

```mermaid
flowchart LR
    browser["ShopManager browser"] --> frontend["Vite in development or compiled UI in production"]
    frontend --> api["FastAPI business API"]
    api --> mongo[("MongoDB store replica set")]
    api --> renderer["Server-side print renderer"]
    renderer --> browser
    browser --> printer["Browser print dialog and printer driver"]
    browser --> intake["Local telemetry intake"]
    api --> logs[("Sanitized monitoring event files")]
    intake --> logs
    logs --> dashboard["Independent local monitoring dashboard"]
    dashboard --> index[("SQLite search and compressed history")]
    dashboard -. "Optional read-only inspector connection" .-> mongo
    supervisor["Optional Windows supervisor and watchdog"] -. "Boot, health and recovery" .-> dashboard
```

Normal operation uses the local backend and MongoDB. Browser storage keeps the session, preferences, cached settings, and drafts. Business records live in MongoDB. The monitor can serve retained diagnostics during a POS outage, while new POS-account sign-in needs a reachable POS unless an offline monitor password has been provisioned. [Monitoring deployment and access](docs/MONITORING.md)

## Data flow and application states

### Store data flow diagram

```mermaid
flowchart LR
    till["Cashier"] --> billing["Billing and GST calculation"]
    catalog[("Products and customers")] --> billing
    policy[("Active pricing and calculation revisions")] --> billing
    billing --> issued[("Saved invoices and calculation snapshots")]
    issued --> outputs["Invoice History, reports, analytics and exports"]
    issued --> print["A4 invoice or thermal receipt"]
    layouts[("Active layout by print format")] --> print
    issued --> backup["Business backup"]
    inventory[("Historical stock and inventory movements")] --> backup
    catalog --> backup
    layouts --> backup
    policy --> backup
```

### Logical data relationships

Invoice lines are embedded snapshots in MongoDB. These relationships describe the application data model.

```mermaid
erDiagram
    CUSTOMER o|--o{ INVOICE : "may be linked to"
    INVOICE ||--|{ INVOICE_LINE : embeds
    PRODUCT o|--o{ INVOICE_LINE : "may supply"
    PRODUCT ||--o{ INVENTORY_MOVEMENT : records
    INVOICE o|--o{ INVENTORY_MOVEMENT : "may cause"
    CHECKOUT_ATTEMPT o|--o| INVOICE : "may commit"
    PRICING_REVISION o|--o{ INVOICE : "pins rates for"
    CALCULATION_REVISION o|--o{ INVOICE : "pins rules for"
    PRINT_FORMAT ||--o{ TEMPLATE_VERSION : "has revisions"
```

### Versioned checkout sequence

```mermaid
sequenceDiagram
    actor Cashier
    participant UI as Billing UI
    participant API as Billing API
    participant DB as MongoDB
    Cashier->>UI: Edit sale and select pricing profile
    UI->>API: POST /api/v2/invoice-quotes
    API->>DB: Read catalog, customer and active revisions
    API-->>UI: Signed quote and authoritative breakdown
    Cashier->>UI: Save reviewed quote
    UI->>API: POST /api/v2/invoices with idempotency key
    API->>DB: Claim attempt and validate current sale inputs
    API->>DB: Commit invoice and counter atomically
    alt Commit confirmed
        API-->>UI: Saved invoice
    else Commit status unresolved
        API-->>UI: Processing status and checkout attempt ID
        UI->>API: Read or resume the same attempt
    end
```

The versioned path keeps a saved financial snapshot and rejects stale quotes. Issued invoices retain their values after policy, catalog, or template changes. Paid, credit and cancelled invoices have distinct statuses. Historical stock and inventory records remain available in backups. The backend setting `STOCK_TRACKING_ENABLED` defaults to `false`. [Billing calculation foundation](docs/BILLING_CALCULATION_FOUNDATION.md) · [Requirement traceability](docs/BILLING_REQUIREMENT_TRACEABILITY.md)

### Checkout attempt state diagram

```mermaid
stateDiagram-v2
    [*] --> Processing: Claim after Save
    Processing --> Processing: Pending commit or eligible resume
    Processing --> Committed: Transaction confirmed
    Processing --> Rejected: Invalid or stale sale
    Processing --> Abandoned: Safe close before a sale started
    Processing --> Review: Unresolved attempt restored from backup
    Rejected --> Processing: Corrected cart revision and new key
    Committed --> Committed: Repeat request returns existing result
    Committed --> [*]
    Abandoned --> [*]
```

### Pricing policy state diagram

```mermaid
stateDiagram-v2
    [*] --> Draft: Edit a proposed policy
    Draft --> Reviewed: Compare against active policy
    Reviewed --> Draft: Edit proposed settings
    Reviewed --> Approved: Authorized approval
    Approved --> Active: Transactional activation
    Active --> Superseded: A newer revision activates
    Superseded --> Draft: Restore as a new draft
```

The active policy governs new quotes. The first release exposes named profiles, default profile selection, bulk edits, visible catalog fallback or strict coverage, reasoned authorized overrides, and an optional pre-tax line percentage. The advanced view explains the compatibility calculation order. Alternative calculation sequences, invoice-wide adjustments and cash rounding remain outside the implemented policy. [Billing rollout and verification](docs/BILLING_RELEASE_ACCEPTANCE.md)

## Invoice templates and backups

Manage both layouts under **Settings → Invoice Templates**. Each format has a separate active revision and history. An administrator can upload a compatible UTF-8 HTML/Jinja file, preview sample GST cases, confirm a test, and activate or restore a revision. Cashiers can print using the active layout. The bundled A4 design binds the issuing username, saved amount in words and optional transport fields. Thermal rendering supports the configured 80 mm or 58 mm paper width.

```mermaid
stateDiagram-v2
    [*] --> ValidatedDraft: Upload passes validation
    ValidatedDraft --> TestedDraft: Preview and confirm test
    TestedDraft --> Active: Activate for this format
    Active --> Previous: Another version or default activates
    Previous --> Active: Restore tested revision
    ValidatedDraft --> [*]: Delete unpublished draft
    TestedDraft --> [*]: Delete unpublished draft
```

Preview and saved-invoice printing share the backend renderer. Invoice History reprints stored amounts through the selected active A4 or thermal layout. The template controls presentation, while the browser and printer driver control physical media. [Template contract, supported styling and workflow](docs/INVOICE_TEMPLATES.md)

Use **Settings → Data Management** for the application business backup and restore workflow. The export includes business records and applicable template and billing state. User credentials, recovery material, and monitoring archives have separate recovery requirements. Restore validates content and replaces business collections in a transaction on a replica set. Test restores against a separate recovery database before considering a live replacement. [Database and restore verification](docs/SHOPMANAGER_DATABASE_VERIFICATION.md)

## Log Manager and monitoring

Open [the local monitor](http://127.0.0.1:8765/monitor/) directly if the POS frontend is unavailable. Use request and operation IDs to correlate startup, API, billing, printing and database evidence. Billing Health surfaces checkout activity and unresolved attempts. The monitor also retains incidents, availability observations and browsable archived event files.

```mermaid
flowchart LR
    sources["Browser telemetry, backend and supervisor"] --> sanitize["Bounded capture and redaction"]
    sanitize --> streams[("Rotating JSONL streams")]
    streams --> retained["Retained-file browser"]
    streams --> ingest["Monitoring ingestion"]
    ingest --> search[("Rebuildable SQLite search index")]
    ingest --> history[("Verified compressed history checkpoints")]
    search --> logs["Logs, trace search and health views"]
    history --> logs
    retained --> logs
```

| Command | Purpose |
| --- | --- |
| `python -m backend.monitoring serve` | Start an explicitly managed standalone monitor. Set `SHOP_MONITOR_EXTERNAL=1` for a POS launcher that shares this monitor. |
| `python -m backend.monitoring stop-local` | Request shutdown of an application-managed monitor left running after a POS crash. Use the same monitoring home. |
| `python -m backend.monitoring status` | Inspect a Windows-supervised installation. |
| `python -m backend.monitoring stop --minutes 60` | Enter timed maintenance for the Windows-supervised installation. |
| `python -m backend.monitoring restart` | Request a supervised restart and clear maintenance. |
| `python -m backend.monitoring provision` | Interactively provision the optional offline monitoring password. |

The default application-managed root is `logs/monitoring/`. The optional Windows boot installer uses a protected monitoring root, a supervisor and a watchdog. Its installation command requires an elevated PowerShell session and the deployed Python path and POS identity. Follow the runbook before registering tasks. [Installer, retention, inspector permissions and outage handling](docs/MONITORING.md) · [Monitoring verification](docs/MONITORING_VERIFICATION.md)

## Testing and staging commands

Use an isolated MongoDB instance for integration tests. Set the shell's `MONGODB_URL` to the disposable replica set before running Python tests. Some fixtures create and remove databases on the configured server. The billing integration tests require their own explicit loopback test URI.

```powershell
npm run typecheck
npm run build
npm test

$env:BILLING_TEST_MONGO_URI = 'mongodb://127.0.0.1:27018/?replicaSet=rs0'
& $python -m pytest tests -q

# Runs browser tests with the fixture gates configured in Playwright
npm run test:browser
```

Playwright uses installed Microsoft Edge by default and starts Vite on 5176 when `STARTUP_BASE_URL` is unset. Set `PLAYWRIGHT_CHANNEL` for a different supported browser. The live billing and template browser scenarios require synthetic fixtures. [Startup profiling and checks](docs/STARTUP_PERFORMANCE.md)

To open the synthetic billing preview, build the frontend and run the staging launcher. It starts its own loopback database and POS ports. Pass `--mongod` if MongoDB is installed at a different path.

```powershell
npm run build
& $python -m scripts.billing_staging
```

Open [the preview on port 5180](http://127.0.0.1:5180/). For browser acceptance, stop that launcher and use `--acceptance` in one terminal, then run the tests in another.

```powershell
& $python -m scripts.billing_staging --acceptance
```

```powershell
$env:STARTUP_BASE_URL = 'http://127.0.0.1:5181'
$env:SHOP_MONITOR_DEV_TARGET = 'http://127.0.0.1:8775'
$env:MONITOR_TEST_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
npx playwright test billing-owner.spec.ts monitor.spec.ts
```

The rollout runbook documents the synthetic sign-ins, resume command, restart checks and performance probe. The template browser suite requires a separate seeded invoice fixture as described by its test gates. [Billing browser acceptance](docs/BILLING_RELEASE_ACCEPTANCE.md) · [Template browser scenario](tests/browser/invoice-templates.spec.ts)

For browser startup profiling, run `npm run dev -- --host 127.0.0.1 --port 5175 --strictPort` in one terminal. Then run `npm run profile:startup -- candidate http://127.0.0.1:5175` in another. The profiler mocks startup API responses and saves its measurements under `test-results/startup/`.

Use `npx playwright test --list` to see the available browser scenarios. These help commands list supported options without starting staging or modifying a store.

```powershell
& $python -m backend.monitoring.backend_start --help
& $python -m backend.monitoring --help
& $python -m backend.modules.billing.setup --help
& $python -m scripts.billing_staging --help
& $python -m scripts.billing_release_probe --help
```

## Production readiness and recovery

```powershell
# Read-only inspection of the currently configured store
& $python -m backend.modules.billing.setup
```

Confirm the actual till, database and expected business records before rollout. Take and restore-test a consistent backup in an isolated location. Use the approved maintenance window for replica-set conversion, baseline installation, owner assignment and enabling the production billing flag. Baseline setup uses `--apply --database … --owner … --approval-reference …`. The runbook covers the conditions for `--grant-billing-owner`, activation and rollback. [Production change window and rollback](docs/BILLING_RELEASE_ACCEPTANCE.md) · [Operational database verification](docs/SHOPMANAGER_DATABASE_VERIFICATION.md)

Keep the transaction and printer acceptance checks separate from basic startup. Versioned billing requires an active policy pair and a writable replica-set primary. Reconcile unresolved sales before recovery. If a print dialog fails after checkout, reprint the saved invoice from Invoice History. Verify 80 mm or 58 mm output on the shop's physical printer as part of cutover. [Billing implementation and verification evidence](docs/BILLING_IMPLEMENTATION_RECORD.md)

## Repository map

| Path | Responsibility |
| --- | --- |
| [`src/app/pages`](src/app/pages) and [`src/app/components`](src/app/components) | POS screens, Settings editors, previews and shared UI |
| [`src/lib/api.ts`](src/lib/api.ts) | Authenticated API requests, error handling, pagination and print frames |
| [`backend/config`](backend/config) | Settings, MongoDB connections and indexes |
| [`backend/modules`](backend/modules) | Auth, products, customers, billing, invoices, templates, reports, analytics, migration and backup |
| [`backend/shared`](backend/shared) | Transaction support, authentication middleware, BSON models and domain utilities |
| [`backend/monitoring`](backend/monitoring) | Launcher, event capture, dashboard, storage, inspector and supervisor |
| [`scripts`](scripts) and [`tests`](tests) | Installation helpers, disposable staging, profiling and regression suites |
| [`docs`](docs) and [`graphify-out`](graphify-out) | Operational notes, verification records and code relationships |

For code navigation, run `graphify query "your question"`, `graphify path "A" "B"` or `graphify explain "concept"`. After code changes, refresh the AST graph with `graphify update .`.
