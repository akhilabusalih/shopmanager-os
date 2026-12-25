# Billing & Pricing rollout and verification

Paths under `test-results/` identify local verification artifacts. Those files are generated outside the tracked source tree.

[Billing Calculation Foundation](BILLING_CALCULATION_FOUNDATION.md) defines the approved staging policy and release criteria. The workspace installation and synthetic staging use separate MongoDB processes, data directories, database names, UI ports, JWT keys and monitoring storage.

See the [implementation and verification record](BILLING_IMPLEMENTATION_RECORD.md) for the detailed action history, features, API endpoints, test results and corrections made during verification.

The local production installation uses the normal ShopManager launcher and browser address. Run `npm run build` before `python -m backend.monitoring.backend_start --frontend`. In production mode the existing FastAPI process serves the assembled UI and API. Use **Settings → Billing & Pricing** for readiness, policy review and activation.

On 17 December the production-mode launcher passed five browser checks against a disposable replica set. These covered the owner and cashier workflow, stock in Inventory & Products, Invoice History, GST Reports, both receipt formats, backup and restore, monitoring, and persistence and policy restoration after restart.

## Open the staging app

Open `http://127.0.0.1:5180/`. Sign in as `staging-owner` or `staging-cashier` with the synthetic passcode `Billing-Staging-2026!`. The owner can open **Settings → Billing & Pricing** and use **Duplicate active configuration** to create a working draft. The cashier can use eligible profiles in **Billing**. The preview starts with the catalog-compatible baseline and includes a ₹100 tea product and a ₹50 coffee product at 18% GST. A separate unverified catalog item can be used to rehearse price-basis verification.

The preview launcher opens loopback-only ports. It retains the demo data across restarts. The acceptance launcher uses a new synthetic database each run. Restart an existing acceptance run with `--acceptance --resume` followed by the database name printed by the launcher.

```powershell
npm run build
.venv/Scripts/python.exe -m scripts.billing_staging
```

Run P07–P09 on the separate acceptance launcher. The monitor browser test uses the same frontend redirect and starts its own offline monitor fixture.

```powershell
.venv/Scripts/python.exe -m scripts.billing_staging --acceptance
```

```powershell
$env:STARTUP_BASE_URL = 'http://127.0.0.1:5181'
$env:SHOP_MONITOR_DEV_TARGET = 'http://127.0.0.1:8775'
$env:MONITOR_TEST_PYTHON = (Resolve-Path '.venv/Scripts/python.exe').Path
npx playwright test billing-owner.spec.ts monitor.spec.ts
```

## Findings from the configured installation

The 17 December read-only inspection reached the installed Windows MongoDB service on loopback port 27017. The configured `shopmanager` database was standalone and had two invoices, one inventory log, two invoice templates, one active account, zero products and zero Billing Owners. The rollout flag was off and the baseline was absent. No application listener was present on the standard browser or API ports during inspection, so the operator must still confirm that this database is the shop's operational target.

| Check | Observed on 15 December 2026 |
| --- | --- |
| Runtime | No ShopManager frontend or API process was listening on the usual workspace ports at inspection. `backend/.env` selected `development`, with versioned billing disabled. The earlier status handler returned an inactive state for this mode and the editing routes were absent. |
| Transaction topology | A read-only `hello` and version check reached MongoDB 8.3.4. The server was standalone and the configured URI did not declare a replica set. |
| Data and policy | The configured `shopmanager` database contained no active billing pair, zero catalog products, two invoices and one inventory log. Seller GST state was present and recognized. The database had one active operator and zero billing owners. These counts apply to this configured database. Verify the exact installation used by the shop before using the runbook. Read-only installation evidence (local artifact `test-results/billing-installation-readiness.json`) |
| Integration | The new readiness panel reports the deployment setting, topology, active revision pair, owner access, seller state and count of products requiring review. Staging and production use explicit separate flags. Once an active pair exists, the legacy invoice write route requires versioned checkout. |

The following is a read-only inspection. It prints counts and readiness only.

```powershell
.venv/Scripts/python.exe -m backend.modules.billing.setup
```

## Production change window

1. Obtain the owner's approval of the target database, intended billing account, applicable calculation baseline, templates, cutover window and allowable interruption. Review the final acceptance results and reconcile or defer any shop workflows outside the approved scope. Keep the release flags off during preparation.
2. Inventory the deployed versions, installed A4 and thermal templates, legacy invoice writers, database settings and open tills. Reconcile pending checkouts and stop application and third-party writers for the maintenance window. Record the cutoff, latest issued invoice, counters, stock, inventory logs and invoice totals by status. Back up the database and service configuration to an access-restricted location. Use a consistent backup procedure for the actual topology and confirm it restores on another path and port. [MongoDB backup methods](https://www.mongodb.com/docs/manual/core/backups/)
3. Rehearse on a copy. Start the isolated copy as a replica set and verify the elected primary, client URI, authentication, backup tooling and transaction behavior. Reconcile record counts, exact stored invoice totals, stock, numbering and printed historical invoices before and after the change. For live conversion use the actual service configuration, bind addresses, member names and authentication. [MongoDB standalone conversion](https://www.mongodb.com/docs/manual/tutorial/convert-standalone-to-replica-set/)
4. Deploy compatible frontend and backend readers together, during the maintenance window. Before using `--apply`, check the configured database and confirm the approval reference and designated existing username. The initialization operation writes the catalog-only pricing revision, compatibility calculation revision and their active pointer in one transaction. `--grant-billing-owner` also grants the named account the scoped Billing Owner role in that transaction, when explicitly approved. The initializer preserves catalog prices, GST fields, historical invoices, stock and counters. An initialized installation rejects legacy invoice writes, so keep all tills closed during setup.
5. With cashiers held out during the change window, enable `BILLING_PRODUCTION_ENABLED` in `production` on the approved primary, then verify legacy paths are closed and owner access is correct. Use the owner workspace to review any legacy price basis and GST rate. Confirm the recorded basis for each ambiguous catalog amount using actual shelf-price and tax evidence. Compare the installed templates and the sanitized store examples. Complete the approved smoke transactions and reconcile the resulting inventory and invoices before reopening checkout.

```powershell
# Run only with the exact approved production environment and stopped tills.
.venv/Scripts/python.exe -m backend.modules.billing.setup --apply --database <confirmed-db> --owner <approved-existing-user> --approval-reference <signed-reference>
```

## Rollback decisions

| Cutoff | Procedure |
| --- | --- |
| Before any sale on the changed deployment | Stop clients and writers. Preserve the changed database for diagnosis. Switch the service to the verified pre-cutover recovery copy and configuration, verify the recorded cutoff and exact reconciliation values, and reopen only after the designated owner accepts the result. |
| After any sale or with unresolved checkout outcomes | Freeze new checkout, preserve both the current and cutoff copies, inspect durable attempts and reconcile with till records. Keep the current database as the source for issued invoice and inventory records. Restore earlier financial behavior through **Restore as draft**, review the new comparison and approve and activate it for future sales. A binary rollback requires readers that support every invoice snapshot and backup written since cutover. |
| State of an interrupted migration or restore is uncertain | Keep writes blocked while reconciling the actual cutoff, stored invoice numbers, inventory effects and checkout attempt outcomes. Use the verified recovery copy and transaction evidence to decide the applicable rollback path. |

The cold-copy rehearsal used synthetic historical invoice and catalog records. Their BSON fingerprint matched on the isolated replica copy before and after baseline initialization, and on a separate standalone recovery copy. A separate release-gate rehearsal used `production` against an isolated synthetic database. The staging flag left configuration routes unavailable. The production flag made them available, a cashier was denied access to the versioned backup, and importing a legacy backup over the initialized database returned a conflict. Cold-copy result (local artifact `test-results/billing-migration-rehearsal.json`) · Release-gate result (local artifact `test-results/billing-production-gate-rehearsal.json`)

## Scope and acceptance evidence

| State | Evidence and remaining work |
| --- | --- |
| Integrated and verified in staging | The owner created Local Offer at ₹88 and duplicated it as Outside Market at ₹94. Cashier quotes for ten units showed ₹1,038.40 and ₹1,109.20. With the ₹50 add-on, visible catalog fallback produced ₹1,097.40. Strict coverage blocked Save. The 5% and 10% comparisons produced ₹986.48 and ₹934.56. The 10% sale saved at ₹934.56 with taxable ₹792.00, an ₹88.00 discount and ₹71.28 each CGST and SGST. Inventory, A4 and thermal output, and GST reports reconciled. The preceding catalog invoice retained ₹1,180.00. [Browser scenario](../tests/browser/billing-owner.spec.ts) |
| Compatibility and recovery | Replica-set tests exercise immutable snapshots, older backup formats, a v3 round trip, stale quotes, concurrent sale recovery, stock races and an injected uncertain commit. A real election moved the primary between two of three isolated members while Save was in progress. The original request and both retry keys resolved to one ₹118.00 invoice, one inventory log and stock of 19 from 20. The restarted application showed the earlier invoices and the active policy, with committed-sale evidence in Billing Health. An approved restoration changed the next profile quote back to ₹1,038.40 while the issued ₹934.56 and ₹1,180.00 amounts stayed fixed. [Replica-set tests](../tests/test_billing_phase1.py) · Election result (local artifact `test-results/billing-real-election.json`) · [Monitor scenario](../tests/browser/monitor.spec.ts) |
| Tax and receipt regression | The C03/C14 browser fixture used an exact ₹100.055 rate and a stale state cache. Billing, both live previews, saved fields and A4 and thermal HTML consistently used ₹118.06 with CGST and SGST of ₹9.00 each. The P09 workflow compared a manual delivery sample, checked the exact saved v2 invoice and restored the versioned backup. The currently configured A4 and thermal templates rendered a synthetic P09 invoice in memory at A4, 58 mm and 80 mm with the correct rate, amounts and amount in words. C03/C14 browser run (local artifact `test-results/billing-c03-c14-result.txt`) · Installed template rehearsal (local artifact `test-results/billing-installed-template-rehearsal.json`) |
| Lost Save response and quote reads | With a real committed Save response dropped in the browser, recovery found the original saved invoice after reopening, and the subsequent backup round trip preserved it. The catalog price-basis workflow confirmed a synthetic inclusive catalog amount and kept that exact rate. A driver-level check on 5-, 20-, 100- and 500-line carts counted four billing-data reads per quote, zero billing writes and zero invoice, counter or inventory effects. Lost response and basis browser run (local artifact `test-results/billing-lost-reply-result.txt`) · Quote read-budget samples (local artifact `test-results/billing-read-budget.json`) |
| Performance | The 30-second monitored smoke used eight cashier identities, 10,000 products, 5,000 customers, 100,000 historical invoices and four logical CPUs assigned to the API and MongoDB on the workspace host. All 483 quotes succeeded, all 27 saves committed, and 2,500 inventory records matched stock. The 20-line quote and save p95 were 10.41 ms and 177.05 ms. The 500-line boundary p95 was 94.25 ms for quotes and 186.56 ms for saves from three samples each. This run used loopback and server process sampling. Smoke samples (local artifact `test-results/billing-release-smoke/samples.jsonl`) · Summary (local artifact `test-results/billing-release-smoke/summary.json`) |
| Named-profile load | The 15-minute run used a profile with 5,000 rates and a separate isolated replica set. All 14,403 quotes and 723 saves succeeded, and 31,500 inventory entries matched stock. The 20-line quote and save p95 were 14.73 ms and 42.73 ms. The 500-line p95 was 134.49 ms for quotes and 217.98 ms for saves from three samples each. Named-profile samples (local artifact `test-results/billing-named-profile-release/samples.jsonl`) · Summary (local artifact `test-results/billing-named-profile-release/summary.json`) |
| One-hour memory and checkout soak | Eight cashier sessions completed 57,603 successful catalog quotes and 2,883 sales across four consecutive 15-minute windows and three final 500-line boundary sales. The 20-line quote and Save p95 were 11.06 ms and 37.00 ms, and the monitored transaction p95 was 53.94 ms. One Save returned HTTP 202 when the checkout queue timed out. The normal resume endpoint committed it once, and no attempts remained pending. An independent read of the saved invoices reconciled all 121,500 inventory entries and product balances. The raw runner's stock comparison omitted the separately resumed sale and its 20 entries. Backend RSS peaked 6.47 MiB above the idle reading and the final five-minute average was 4.82 MiB below the first. The API, MongoDB and monitor averaged 5.38% of four logical CPUs. This measured a loopback staging host with CPU affinity and server-only sampling. Raw samples (local artifact `test-results/billing-release-soak/samples.jsonl`) · Independent reconciliation (local artifact `test-results/billing-release-soak/reconciliation.json`) |
| Browser and network | The five-line Edge probe measured 22.7 ms p95 input-to-paint using a two-animation-frame proxy. Ten edits 40 ms apart produced one quote. With 80 ms of browser-emulated latency, the p95 edit-to-quote time was 332.4 ms. A disconnected quote preserved the cart, blocked Save and recovered through the keyboard-operated retry. The physical LAN, scanner and printer must be measured at the installation. Browser samples (local artifact `test-results/billing-ui-timings/summary.json`) |
| Approved pilot scope | Named fixed rates for existing products, catalog fallback and strict coverage, profile access by billing role, reasoned authorized overrides, and a pre-tax line percentage. Rate resolution, compatibility conversion, GST component order and payable rounding remain fixed under the approved policy. |
| Deferred decisions and functionality | Cost, margin, supplier or batch-derived pricing, automatic eligibility, quantity-based rates, cash and invoice-wide adjustments, intentional conversion of an existing verified amount and basis, and binding-inclusive reconciliation remain outside the staged approval. Production review also includes actual installed templates, physical printer operation, catalog and network conditions, and monitoring on the intended hardware. |
