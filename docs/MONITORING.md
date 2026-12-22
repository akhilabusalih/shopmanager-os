# Shop Manager OS Monitoring

The local monitor serves its own dashboard and API. It reads sanitized JSONL events from the POS backend, browser intake, monitoring worker, and Windows supervisor. One local SQLite index provides search and aggregates. Two independently validated compressed history checkpoints preserve derived incident and metric records past raw log expiry.

## Application-managed startup

Use the repository's Python environment and existing dependencies. Run the launcher from the repository root. Sign in to the dashboard with your existing Shop Manager username and password.

```powershell
python -m backend.monitoring.backend_start --frontend
```

Open **http://127.0.0.1:5173/** for the POS and **http://127.0.0.1:8765/monitor/** for diagnostics. The launcher starts a separate loopback dashboard process before importing the POS backend. Browser tabs send telemetry before sign-in, and launchers that share a monitoring directory reuse its dashboard. Press `Ctrl+C` in the application launcher for a graceful stop. A backend startup or process failure leaves the diagnostic listener available. After such a failure, `python -m backend.monitoring stop-local` requests shutdown of the application-managed dashboard for that monitoring directory. `--port` and `--frontend-port` can change the application ports. `SHOP_MONITOR_PORT` changes the monitor port and `SHOP_MONITOR_HOME` changes the shared data directory.

For a hosted deployment, run `python -m backend.monitoring.backend_start` under the existing deployment lifecycle and serve the built frontend through the web server. Vite or the web server forwards the exact `/__shop_telemetry` path to the loopback monitor, sets Host to the monitor's local address and port, and preserves the inbound Origin for validation. In hosted deployments, configure `SHOP_MONITOR_ORIGINS` with the application origin. Keep the monitoring directory outside the frontend build. If the deployment manages its own independent `python -m backend.monitoring serve` process, set `SHOP_MONITOR_EXTERNAL=1` for the backend. The direct Uvicorn entry point still instruments requests and lifespan after the app imports. Use the application launcher to capture import failures and manage the dashboard automatically.

## Optional Windows boot installation (P2)

1. Put the deployed application files and Python environment in a directory where standard POS accounts cannot change executables, Python modules, or PowerShell scripts. The LocalService account needs read and execute access to those files and their dependencies. Keep the POS backend's existing MongoDB credentials in its own configuration.
2. From **elevated Windows PowerShell**, run the installer with the full Python executable path and the Windows identity that runs the POS backend. Reserve a local port and keep the monitoring directory on a fixed drive.

   ```powershell
   .\scripts\install-monitor.ps1 -Python 'C:\Protected\ShopManager\venv\Scripts\python.exe' `
     -PosIdentity 'SHOPPC\ShopManagerApp'
   ```

3. The installer applies monitoring directory ACLs, registers the event source and boot supervisor/watchdog tasks, and requests initial startup. Use `-ProvisionOfflinePassword` if you want an emergency password for signing in during a POS outage. The supervisor uses the limited LocalService account. The watchdog uses a protected script in Program Files and is scoped to the registered supervisor task.
4. Set `SHOP_MONITOR_HOME` for the separately launched POS backend to the same installation root and set `SHOP_MONITOR_EXTERNAL=1` so the scheduler owns monitoring startup. If using a port other than 8000 for the POS API, pass the installer `-BackendPort` option. Set the app origin in the monitor configuration and configure the exact production telemetry forwarding rule. Open the direct monitor URL locally and verify health and log arrival before enabling a production pilot.
5. Verify the task state and last result in Task Scheduler, sign-in with the Shop Manager account, a backend restart, and a monitor restart. Verify boot behavior without signing in on the pilot workstation before marking the installation accepted.

The default listener binds to `127.0.0.1`. The monitor verifies Shop Manager sign-in through the local POS API. The browser receives a separate HttpOnly, SameSite Strict cookie scoped to `/monitor/`. The server retains the POS session token in memory and periodically checks account validity while POS authentication is reachable. State-changing monitor API requests require the dashboard origin and CSRF token. The dashboard is designed for local access. A remote deployment needs its own TLS and access configuration.

## Optional Windows supervisor commands

For an installation managed by the Windows tasks, set the installation path in an elevated console. The installer defaults to `%ProgramData%\ShopManagerOS\Monitoring`.

```powershell
$env:SHOP_MONITOR_HOME = Join-Path $env:ProgramData 'ShopManagerOS\Monitoring'
python -m backend.monitoring status
python -m backend.monitoring stop --minutes 60
python -m backend.monitoring restart
```

Stop enters timed maintenance, during which automatic intervention pauses. Restart clears maintenance and requests a graceful child restart. Start the registered supervisor task through Task Scheduler if the task was disabled or explicitly stopped. The supervisor checks process identity and uses bounded retry delays. A port conflict is reported for operator action. The watchdog verifies the supervisor belongs to the registered task before requesting task recovery.

Use **Settings → Planned POS downtime** for maintenance on the POS backend or database while leaving the monitor running. The dashboard continues to record observations during the recorded interval and excludes that interval from the availability denominator.

For emergency access, `python -m backend.monitoring provision` can create or reset an optional offline password in the protected monitoring directory. This command prompts without echo and invalidates sessions issued with the previous offline password. Use **Use offline monitoring password** on the dashboard after provisioning. An existing monitoring session stays usable until it expires during a POS outage. A new Shop Manager sign-in requires the POS backend and database to be available.

For an upgrade, enter maintenance, wait for the child to exit, stop the supervisor task, and deploy the replacement binaries and scripts in their protected directories. Preserve the monitoring root and credential files. Re-register tasks through the installer only if the task definitions or protected runner changed. Retain the previous application binaries for rollback. If a search index from a newer version cannot be used after rollback, preserve the raw event and history directories for an operator-led rebuild.

## Configuration and storage

The standard application launcher uses `logs/monitoring/` in the repository or deployed application directory unless `SHOP_MONITOR_HOME` is set. The deployment account needs write access to the selected directory.

| Location relative to monitoring home | Purpose |
| --- | --- |
| `logs/backend/`, `logs/monitor/`, `logs/supervisor/` | Rotating JSONL streams by severity. Closed files may be compressed. |
| `state/search.sqlite3` | Rebuildable, local SQLite index and summaries. The rollback journal is included in the SQLite allocation. |
| `history/` | Two verified compressed history generations and bounded working space. |
| `state/` and `backend-state/` | Private credential, control, supervisor evidence, and writer counters. POS write access is limited to its log stream and writer state. |
| `config/settings.json` | Validated retention and time-limited debug settings with no database credentials. |
| `state/monitor.env` | Optional administrator-protected monitor configuration and inspector identity. |

Raw retention defaults are 3 days for DEBUG, 14 for INFO and WARNING, 30 for ERROR, and 90 for CRITICAL. The allocations are 24, 136, 80, and 64 MiB respectively, divided among producers. SQLite and its journal share a 112 MiB budget. History generations and local work space are separately bounded. Total planned storage is 512 MiB with a 1 GiB volume headroom floor. Pressure or an unavailable disk can shorten actual retention. The minimum supported Python version remains the project's baseline.

Retention changes allow a smaller per-lane budget or a different age. A severity lane can lose its oldest raw evidence before its age target under pressure. **Logs** searches the latest 40,000 indexed events. **Retained files** lists the sealed files still on disk and supports paging and filtering inside each file, including compressed files during search index recovery. A filtered page can have no matches and still offer **Continue in this file**. Select an operation ID in an archived event to search for matching evidence in that file. History checkpoints preserve derived incidents and metrics independently of raw log retention and POS backups.

The protected environment file accepts `SHOP_MONITOR_MONGO_URI`, `SHOP_MONITOR_MONGO_DATABASE`, `SHOP_MONITOR_ADVANCED`, `SHOP_MONITOR_ORIGINS`, `SHOP_MONITOR_PRINTER`, `SHOP_MONITOR_TIMEZONE`, and `SHOP_LOG_LEVEL`. Time zone falls back to the workstation when the configured IANA database is unavailable. Runtime ports and storage root are configured separately at launch. Temporary debug scopes expire after at most 30 minutes and continue to redact sensitive fields.

## Database inspector

The Database page shows the latest POS database observation separately from the inspector connection. The optional inspector reads `SHOP_MONITOR_MONGO_URI` and `SHOP_MONITOR_MONGO_DATABASE` from the protected `state/monitor.env` file. It uses fixed diagnostic commands through a dedicated identity with collection-scoped grants. Restart the monitor after changing that file, then select **Verify connection** to check connectivity and permissions. The result distinguishes missing settings, invalid configuration, a disconnected server, an unauthorized identity, an unsupported server, and verified read-only access. The dashboard never displays the connection URI.

Set `SHOP_MONITOR_ADVANCED=1` to enable masked record previews. Confirm your monitoring sign-in password in the Database page to unlock previews for five minutes. The monitor rejects identities with broad or write grants and checks that MongoDB rejects a privileged command.

Grant only the required read actions on `products`, `inventory_logs`, `invoices`, and `customers`. Use `find` for previews and `collStats` only if counts and sizes are required. Put the inspector credential in the protected monitor configuration and keep the existing POS write identity separate. Invoice previews contain a date, status, financial summary, masked reference, and bounded item quantities. Customer views contain a masked name and reference, coarse state, and indicators for contact fields. Inspector preview rows are excluded from diagnostic exports and stored events.

## Outage and recovery

- If the frontend fails, use the direct monitor URL. Check Startup, Logs, and the operation trace using its request or operation ID.
- If the backend or MongoDB is unavailable, the monitor still serves retained logs, incidents, and reports. Inspect the observation timestamp and source before drawing conclusions. Database previews require a reachable database.
- If the monitor is unavailable, check the selected port, monitoring directory permissions, and `logs/monitor/`. For optional Windows boot installations, **Task Scheduler** and **Application Event Log** source `ShopManagerMonitor` (IDs 1001–1004) also report supervisor faults, watchdog restarts, and unresolved process ownership.
- If SQLite is damaged, the monitor validates history checkpoints independently, recreates search, and replays retained events past the checkpoint fence for derived history. Raw evidence that has expired is unavailable even when its incident survives. If both checkpoints fail or the disk is lost, report the historical gap.
- If printing fails after billing saves an invoice, choose **Retry printing** in the notification or reprint the invoice from **Invoice History**. A retry fetches only the saved invoice's print view. The browser records whether it could request its print dialog. A configured optional Windows queue provides separate spooler evidence. Scanner and cash drawer observations require supported adapters.

See the [instrumentation and verification report](MONITORING_VERIFICATION.md) for coverage, measured results, and release qualifications.

## Platform references

- [Windows Task Scheduler settings](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-settings-tasktype-element)
- [Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
- [MongoDB privilege actions](https://www.mongodb.com/docs/manual/reference/privilege-actions/)
