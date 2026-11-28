# Audit remediation log

Audit numbers refer to the 49 findings in the conversation. Changes are implementations, not a claim that physical devices or production deployment have been certified.

The subsequent lock/unlock correction supersedes the original token-deletion approach in issue 30. See [SESSION_LOCK_FIX.md](SESSION_LOCK_FIX.md) for the root cause, server-enforced lock state and current regression coverage.

## Verification

- `python -m pytest -q -p no:cacheprovider`: 55 backend tests passed.
- `npm test`: five frontend regression tests passed (Node supports experimental TypeScript transformation).
- `npm run build`: TypeScript checking and production build passed. Initial JS is approximately 443 KB; analytics loads separately.
- `npm audit fix`: compatible patches installed; npm reported zero advisories afterward.
- Local MongoDB is standalone. Tests verify refusal to perform transaction-dependent writes there. Successful replica-set commits, rollback on real server failures, competing operations against a real replica set, browser interaction, and physical A4/thermal output still require the manual acceptance checks below. In-memory transaction doubles do not establish live ACID behavior.

## Changes by issue

Paths below are relative to the repository root.

| Issue | Change and modified files | How to verify |
|---|---|---|
| 1 | Removed SQLAlchemy transaction call; settings are atomically upserted. `backend/modules/settings/service.py` | Save settings, reload; regression test exercises repository call. |
| 2 | Onboarding retains account-created state during retry rather than creating a second account. Errors offer retry. `src/app/pages/Onboarding.tsx` | Interrupt settings request after account setup, retry in the same browser session. Recovery key remains in component memory; save it before leaving the screen. |
| 3 | Onboarding submits nested shop/GST settings. `Onboarding.tsx` | Complete setup; inspect Settings and receipt identity. |
| 4 | Rendering imports `SettingsService` and unwraps settings. `backend/modules/invoices/routes.py` | Request authenticated A4 and thermal HTML endpoints. |
| 5 | Templates use canonical nested settings; legacy flat aliases remain available. `backend/modules/templates/default_templates.py`, `rendering_service.py` | Render both new and stored legacy templates with actual shop data. |
| 6 | Customers/products use API CRUD; demo seeding removed. Product category/description persist. `src/app/pages/Customers.tsx`, `Products.tsx`, backend product DTO/model/service | Create, edit, delete; reload and check another browser. |
| 7 | History loads server invoices. `src/app/pages/InvoiceHistory.tsx` | Save a bill; open history, reload. |
| 8 | Shared list adapter accepts arrays and paginated envelopes. `src/lib/api.ts`, `Billing.tsx`, `Dashboard.tsx`, `Reports.tsx` | Populate products/customers; selectors and reports show them. Frontend test checks both shapes. |
| 9 | Palette queries server records; ignores stale asynchronous results. `src/app/components/CommandPalette.tsx` | Create records through API and search with Ctrl+K. |
| 10 | Restore validates rows/IDs/numbers before deletion and performs replacement in one transaction; rebuilds counters. `backend/modules/backup/service.py`, `backend/shared/database/transactions.py` | Invalid-file test; on a replica set inject an insertion failure and confirm original records remain. |
| 11 | Migration builds records before writes and commits inside a transaction; force-clear is included. `backend/modules/migration/service.py`, transaction helper | Inject import failure on replica set; retry without partial records. |
| 12 | Migration emptiness includes products and rechecks business collections inside transaction. `migration/repository.py`, `migration/service.py` | Attempt non-forced import with an existing product. |
| 13 | Legacy `desc` maps to description. `src/app/pages/Settings.tsx` | Migrate a legacy invoice containing `desc`. |
| 14 | Migration writes canonical nested settings. `migration/service.py` | Import shop/GST details; inspect settings. |
| 15 | Migration and restore rebuild numbering counters from existing numbers. `migration/service.py`, `backup/service.py` | Import matching invoice prefix/period, issue next bill. |
| 16 | Deduction condition checks stock at write time inside transaction. `backend/modules/invoices/service.py` | Race two sales for last unit on replica set; one must fail without partial writes. Unit test covers stale preflight. |
| 17 | Cancellation conditionally claims invoice before restoring stock. `invoices/service.py` | Race cancellation requests; stock restored once. |
| 18 | Billing/cancellation/admin multi-document writes refuse standalone MongoDB. Fixed PyMongo session creation. `invoices/service.py`, transaction helper | Standalone rejection tests; replica-set success test needed. |
| 19 | Logs use atomic update's actual previous stock. `invoices/service.py` | Duplicate-product regression asserts 10→8→6 logs. |
| 20 | Stock adjustment/edit uses transactions, logs reasons, and prevents stale editor stock overwrite with `expected_stock`. `backend/modules/products/service.py`, DTO, `Products.tsx` | Race a sale and stock edit; stale editor rejected, logs match stock. |
| 21 | Unknown linked products rejected; cancellation skips inventory restoration for removed products. `invoices/service.py` | Bill a nonexistent UUID; no invoice persisted. |
| 22 | Backend/preview use IGST when buyer state code differs from seller; receipts show IGST. Invoice GST calculated from server settings. `invoices/service.py`, billing types/previews, default templates | Interstate regression; compare same-state and different-state printed invoices. |
| 23 | Decimal calculation and rounded component sums; saved receipt uses server totals. `backend/shared/utils/gst_service.py`, invoice DTO/service, billing types | ₹0.50 at 18% and rounding tests; preview vs saved receipt. |
| 24 | Credit payment creates `Credit` status. `Billing.tsx` | Credit bill appears in history but not paid revenue. |
| 25 | Creation status restricted to Paid/Credit. `backend/modules/invoices/dto.py` | Cancelled/unknown status returns validation error. |
| 26 | Required update fields reject explicit null; money updates preserve Decimal128. Product metadata no longer silently discarded. Customer/product DTO/services | Null-update regressions and reload updated records. |
| 27 | Recovery key displayed after setup; login has recovery flow. `Onboarding.tsx`, `Login.tsx` | Save key, sign out, reset forgotten password. |
| 28 | Every guarded request checks persisted token version and user existence. `backend/shared/middleware/auth_guard.py` | Revoked-token regression; old token cannot access products after password change. |
| 29 | Atomic fixed-window attempt count includes incorrect keys. `auth/recovery_repository.py`, `auth/service.py` | Sixth failed attempt returns 429; regression included. |
| 30 | Lock removes bearer token; locked marker routes navigation back to lock. `PowerDialog.tsx`, `Root.tsx`, `LockScreen.tsx` | Lock then use browser Back/direct URL; password required. |
| 31 | Startup and inactivity preferences enforced; misleading username editor replaced by actual read-only operator identity. `Root.tsx`, `Settings.tsx`, login/lock screens | Configure 5-minute inactivity and startup authentication; reload/new session. |
| 32 | Confirmed server settings cached for preview; fabricated business identity removed. `api.ts`, `billingUtils.ts`, `Billing.tsx` | Change name/GSTIN and reopen billing. |
| 33 | Print first persists invoice then prints isolated authenticated HTML. Reprint/cancel available in history; reports have print styles. `api.ts`, `Billing.tsx`, `InvoiceHistory.tsx`, templates, `theme.css` | Preview A4/thermal; save/print, reprint same invoice number, verify long invoice page breaks on hardware. |
| 34 | Report loader traverses all invoice pages. `api.ts`, `Reports.tsx` | More than 100 invoices; frontend test checks pagination traversal. |
| 35 | Overview paid revenue excludes cancelled/credit; tax sums include IGST; line-tax reports use saved components. `Reports.tsx` | Compare overview with paid analytics and GST register. Detailed reports retain issued noncancelled credit invoices. |
| 36 | Selected period passed to leaderboard/GST endpoints. `Analytics.tsx`, analytics controller/service | Compare Month/Year/All widgets with known dates. |
| 37 | Dashboard threshold uses settings; customer count queries customer collection. `Dashboard.tsx`, analytics repository | Customer without invoices counted; change stock threshold. |
| 38 | Allocation uses invoice date, starting number and transaction session; preview honors starting number. Shop timezone used for default period. `invoice_numbering.py`, invoice service, Settings | New sequence starts at configured number, old sequence never rewinds; April boundary/backdated invoice. |
| 39 | Product selection converts inclusive prices; product/customer/line defaults applied and default print output loaded. `Billing.tsx`, `Products.tsx`, `Customers.tsx` | Inclusive ₹118 at 18% produces ₹100 base; change default GST/unit/output. Customer required-field switches are enforced by the backend; print behavior and thermal paper width are connected. |
| 40 | Default billing date uses Asia/Kolkata. `billingUtils.ts` | Simulate 00:30 IST; date stays on shop's current day. |
| 41 | Error body read once; validation arrays become field messages; 401 notifies root. `api.ts`, `Root.tsx` | Frontend error tests; expire token during page activity. |
| 42 | Customer/settings failures no longer claim offline success; stale report/dashboard fallback disabled. `NewCustomerModal.tsx`, pages, `api.ts` | Invalid phone or stopped API produces error without local write. |
| 43 | System counts fetched from API; browser size/actions explicitly labeled browser-only. Exports use API. `Settings.tsx` | Compare counts with DB; browser cleanup must preserve database. |
| 44 | CSV quote escaping corrected for settings/history. `Settings.tsx`, `InvoiceHistory.tsx` | Export names containing comma, quote, newline; reopen in spreadsheet. |
| 45 | Removed fabricated notifications/inert quick action; theme persists and changes surfaces. `Navbar.tsx`, `main.tsx`, `theme.css` | Toggle theme, reload; no fake sales notifications. Dark theme still needs full visual QA. |
| 46 | Audit correction: language screen already marks unsupported languages as coming soon and only completes with English. No translation support is claimed or added. | Confirm other languages cannot be selected. |
| 47 | CORS permits PATCH. `backend/main.py` | OPTIONS preflight from allowed separate origin. |
| 48 | Added TypeScript gate and lazy route imports; frontend regression script. `tsconfig.json`, `vite-env.d.ts`, `routes.tsx`, package files | `npm run build`, `npm test`; initial chunk below 500 KB. |
| 49 | MongoDB setup docs and focused root requirements; removed conflicting Vite override; dependency patches. README, requirements files, package files | Fresh installation per README; npm audit. |

## Remaining limitations / follow-up

- Live replica-set acceptance and hardware printing are unverified here. Do not treat mocked transaction tests as rollback certification.
- Settings/onboarding are separate operations. Same-session retries work; a browser close after account creation can still require logging in and finishing shop details in Settings. The recovery key is intentionally not persisted in browser storage.
- Detailed frontend reports currently fetch every invoice into memory. This corrects truncation but should move to bounded server aggregation for large datasets.
- Username changes are not implemented; the UI now explicitly displays a fixed account identifier. Unsupported languages remain unavailable. Notifications are empty until a real event source is implemented.
- Physical output, focus/keyboard accessibility and dark theme need a browser/device acceptance pass. Printer margins/driver paper size remain device-specific.
