# ShopManager OS

Local POS and shop management for an Indian retail store. The current application uses React 18, TypeScript, React Router 7, Tailwind 4 and Vite, backed by FastAPI and asynchronous MongoDB/PyMongo. PostgreSQL/SQLAlchemy/Alembic are no longer the active database stack.

## Run locally

Use Node.js 22+ and Python 3.11+. Node's frontend test runner needs TypeScript transformation support (the tested runtime is Node 24).

1. Install frontend dependencies with `npm ci`.
2. Create/activate a Python virtual environment and run `python -m pip install -r requirements.txt`.
3. Copy `backend/.env.example` to `backend/.env`; configure MongoDB and replace the JWT secret.
4. Start MongoDB as a replica set. Billing, stock edits, cancellation, migration and restore require transactions and deliberately refuse standalone mode.
5. Run `python -m backend.monitoring.backend_start --frontend` from the repository root. This starts the local app and its diagnostics dashboard.
6. Open `http://127.0.0.1:5173/` and complete onboarding. Save the one-time recovery key. To sign in to the diagnostics dashboard at `http://127.0.0.1:8765/monitor/`, first create a separate monitoring password with `python -m backend.monitoring provision`.

A development MongoDB replica set can be started with Docker:

```sh
docker run -d --name shopmanager-mongo -p 27017:27017 mongo:7 --replSet rs0 --bind_ip_all
docker exec shopmanager-mongo mongosh --eval "rs.initiate({_id:'rs0',members:[{_id:0,host:'localhost:27017'}]})"
```

Wait for the server to be ready before initialization. With both backend and database on the host use `MONGODB_URL=mongodb://localhost:27017/?replicaSet=rs0`.
Do not replace an existing store database/service to use this example; configure its replica set separately and take a backup first.

## Structure

- `src/app/pages`: onboarding, authentication, dashboard, billing, customers, inventory, history, analytics, reports and settings.
- `src/app/components`: navigation, UI primitives, invoice previews and onboarding screens.
- `src/lib/api.ts`: authenticated requests, error normalization, list adapters, invoice pagination and isolated printing.
- `backend/modules`: routes/controllers/services/repositories for each business domain.
- `backend/shared`: transaction facade, authentication, BSON models, tax calculations and numbering.
- `tests`: backend tests plus Node frontend contract regressions.
- `docs/AUDIT_FIXES.md`: audit-by-audit changes, verification and remaining limitations.

Frontend business records use the API. Browser storage contains the token, preferences, confirmed settings cache, drafts, and optional legacy data pending explicit import. It is not an offline synchronization system. The backend and MongoDB must be available, though internet access is not required for normal local operation. Fonts currently reference Google Fonts and fall back to system fonts offline.

## Checks

See the application-managed startup, standalone dashboard, event storage, and optional Windows service instructions. [Monitoring](docs/MONITORING.md)

```sh
npm run build
npm test
python -m pytest -q -p no:cacheprovider
npm audit
```

Some repository tests connect to local MongoDB using the isolated `shopmanager_phase2_test` database, which they remove afterward. Transaction unit tests also use in-memory doubles; run the live replica-set and printer acceptance checks in the remediation log before shop deployment.

Startup browser checks use `npm run test:browser` (installed Microsoft Edge by default). They mock API responses and never connect to store data. Backend startup tests/profiling use randomly named `shopmanager_startup_test_...` and `shopmanager_startup_profile_...` databases and remove them afterward. See [the startup performance report](docs/STARTUP_PERFORMANCE.md) for measured before/after results, production-mode checks and profiling commands.

The frontend and backend must be updated together: startup now uses `/api/auth/bootstrap`, followed by the protected `/api/analytics/dashboard` summary. Restart both development servers after updating. Startup feedback is included directly in HTML; slow/failed service requests have retry actions. Web fonts are optional and no longer block startup.

The production frontend is in `dist/`. Deploy it behind a server that proxies `/api` to FastAPI and returns `index.html` for client-side routes. FastAPI currently serves the API, not the frontend build. Swagger documentation is at `/docs`.

## Current behavior

Invoices retain customer and product snapshots. The backend recomputes tax and stores money as Decimal128; interstate customer state codes select IGST. Credit bills have a separate status. Cancellation restores stock in a transaction. Backups export business collections; user credentials and recovery material are intentionally excluded. Restore preserves users and diagnostics. Reprint uses stored server invoices, not editable previews.

This is still under development. See the remediation log for verification boundaries and remaining preference/UX work. No tax-filing certification or unattended backup guarantee is implied.
