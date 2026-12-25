# ShopManager OS database verification

Paths under `test-results/` identify local verification artifacts. Those files are generated outside the tracked source tree.

## Local installation traced on 17 December 2026

| Evidence | Observation |
| --- | --- |
| Normal browser address | Chrome history shows visits to Billing, Products, Invoice History, and Settings at `http://localhost:5173`. The latest ShopManager visits found there were on 14 December. |
| Backend launch | PowerShell history shows launches from `D:/POS Softwrae` using `uvicorn backend.main:app` and `npm run dev`. It also contains launches using `backend.monitoring.backend_start --frontend`. The normal frontend sends `/api` to `127.0.0.1:8000` by default. Both backend entry points use the absolute `backend/.env` for their checkout. Process environment settings can override that file. |
| Database and service | The resolved configuration was `localhost:27017/shopmanager`. The Windows MongoDB service answered on `127.0.0.1:27017` and reported the data directory `C:/Program Files/MongoDB/Server/8.3/data`, MongoDB 8.3.4, and standalone topology. The only application database enumerated there was `shopmanager`. The Compass saved endpoint found was also `localhost:27017`. |
| Running application follow-up | While ShopManager was open, Vite on port 5173 and Uvicorn on port 8000 resolved to the original checkout. The live API returned the ShopManager health response. The Uvicorn worker had three established connections to MongoDB on `127.0.0.1:27017`, the instance with the local `shopmanager` database. No alternative application endpoint was identified in the inspected history, saved connections, Windows registrations, or backup downloads. |

| Business records in local `shopmanager` | Count |
| --- | ---: |
| Products | 0 |
| Customers | 0 |
| Invoices | 2 |
| Inventory log entries | 1 |
| User accounts | 1 active operator |

The two invoices were created on 28 November 2026 UTC and are Paid and Cancelled. The inventory entry references a product absent from the current catalog. This confirms an incomplete catalog reference. It does not establish who removed a record, whether the referenced product was ever present on this instance, or where the expected catalog was stored. The retained MongoDB lifecycle log showed creation of the domain collections on 11 November and no matching collection drop or rename. Ordinary document deletions are not established by that log check. The legacy browser storage scan found a ShopManager authentication key at the known origin and found no raw matching business-array keys. That scan cannot rule out compressed, obsolete, deleted, or other profile data.

The historical startup and current configuration both point to the local database with the sparse records. There is no verified connection to a different database containing the expected records. Record recovery or migration requires an identifying reference from the operational workflow, such as the address and device used for a known recent invoice, the startup shortcut on that device, or the location of a known ShopManager backup.

## Billing follow-up on 24 December 2026

The configured `localhost:27017/shopmanager` database contains both product codes from the reported Billing screen. A read-only check found 13 products, 13 customers, two invoices, one user, one inventory log and one invoice counter. MongoDB returned a writable standalone topology. Stock tracking is disabled in the workspace configuration. Saving an invoice still requires a replica-set transaction to commit the invoice and its numbering counter together.

## Backup and isolated restore verification

The Windows cold-copy procedure was rehearsed with the installed MongoDB 8.3.4 binary, standalone topology, and six synthetic collections covering products, customers, invoices, inventory logs, application users, and counters. The cold copy and restored copy matched by file SHA-256 before restore startup. All six collection counts, BSON fingerprints, and index fingerprints matched after restore, including Decimal128 invoice values. The archived copy was unchanged by the rehearsal. Synthetic verification result (local artifact `test-results/shopmanager-backup-restore-proof.json`)

For the confirmed operational installation, use the following acceptance procedure during the approved maintenance window:

1. Match the application URL, launch command, effective database name, database host, and service data directory against the operational machine and a known shop record. Confirm the topology, MongoDB version, database authentication setup, and recovery-storage permissions. The cold-copy procedure here applies to the self-managed standalone service. A different topology requires its own compatible backup procedure. [MongoDB backup methods](https://www.mongodb.com/docs/manual/core/backups/)
2. Pause every application or external writer. With writes quiesced, record collection counts, deterministic BSON fingerprints ordered by document ID, and index definitions. Reconcile invoice counts and totals by status, the last issued invoice and numbering counters, current stock and inventory log references, and active users by role. Preserve the effective application and service configuration separately in restricted storage. The full data directory can include database users and shop credentials, so restrict access to both the backup and its recovery copy.
3. Stop the **confirmed** Windows MongoDB service gracefully and verify that it has stopped. Copy the complete data directory, including the journal, to a separate restricted backup location. Verify the copy against a relative-path SHA-256 manifest generated from the stopped source. Preserve the verified backup as the rollback point and copy it again for the restore test. [MongoDB filesystem backup and restore](https://www.mongodb.com/docs/manual/tutorial/backup-with-filesystem-snapshots/)
4. Start the recovery copy with the same compatible MongoDB binary on a different loopback port and data path. Verify its process identity and path before connecting any client. Repeat the collection, BSON, index, financial, stock and account reconciliation. Test historical invoice reads and rendering using only the isolated recovery environment. Stop the recovery copy after the checks and retain the original archive untouched.
5. Before live changes, require a verified restore and record the reconciliation cutoff. If rollback becomes necessary before any post-cutover sale, use the verified recovery point and recheck the cutoff. Once invoices have been issued after cutover, preserve and reconcile those sales before any recovery that could discard them.

The initial rehearsal used synthetic data. During the approved maintenance window on 24 December 2026, a cold backup of the confirmed operational database was taken and verified by matching file hashes. An isolated restore passed collection, BSON, and index checks before the existing Windows MongoDB service was converted to a writable loopback `rs0` replica set. The live collection data, indexes, and invoice counters matched the verified backup. ShopManager's normal MongoDB URI supported a read-only transaction and the existing backend health endpoint returned HTTP 200. No test invoice was issued in production.
