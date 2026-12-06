# Shop Manager OS Monitoring

The local monitor serves its own dashboard and API. It reads sanitized JSONL events from the POS backend, browser intake, monitoring worker, and Windows supervisor. One local SQLite index provides search and aggregates. Two independently validated compressed history checkpoints preserve derived incident and metric records past raw log expiry.

## Development

Use the repository's Python environment and existing dependencies. Run these from the repository root in PowerShell.

```powershell
$env:SHOP_MONITOR_HOME = Join-Path (Get-Location) 'logs\development-monitor'
python -m backend.monitoring provision
python -m backend.monitoring serve
```

Open **http://127.0.0.1:8765/monitor/** and sign in with the monitoring password. In a separate shell, set the same `SHOP_MONITOR_HOME`, start the POS backend with `python -m backend.monitoring.backend_start`, and start Vite normally. Using the existing Uvicorn command also instruments requests and lifespan once the app imports. The dedicated backend entry point additionally records import and server startup failures.

Vite proxies only `POST /__shop_telemetry` to the monitor. For a different monitor port, set `SHOP_MONITOR_PORT` in the monitor shell and `SHOP_MONITOR_DEV_TARGET` in the Vite shell. Set `SHOP_MONITOR_ORIGINS` on the monitor if the exact Vite origin differs from the defaults. Monitoring data belongs outside the distributed frontend build. The production web server should forward only the exact telemetry path to the loopback monitor listener, set its Host to the monitor's local address and port, and preserve the inbound Origin for validation.

## Windows production installation

1. Put the deployed application files and Python environment in a directory where standard POS accounts cannot change executables, Python modules, or PowerShell scripts. The LocalService account needs read and execute access to those files and their dependencies. Keep the POS backend's existing MongoDB credentials in its own configuration.
2. From **elevated Windows PowerShell**, run the installer with the full Python executable path and the Windows identity that runs the POS backend. Reserve a local port and keep the monitoring directory on a fixed drive.

   ```powershell
   .\scripts\install-monitor.ps1 -Python 'C:\Protected\ShopManager\venv\Scripts\python.exe' `
     -PosIdentity 'SHOPPC\ShopManagerApp'
   ```

3. Supply the monitoring administrator password at the prompt. The installer applies monitoring directory ACLs, registers the event source and boot supervisor/watchdog tasks, and requests initial startup. The supervisor uses the limited LocalService account. The watchdog uses a protected script in Program Files and is scoped to the registered supervisor task.
4. Set `SHOP_MONITOR_HOME` for the separately launched POS backend to the same installation root. If using a port other than 8000 for the POS API, pass the installer `-BackendPort` option. Set the app origin in the monitor configuration and configure the exact production telemetry forwarding rule. Open the direct monitor URL locally and verify health and log arrival before enabling a production pilot.
5. Verify the task state and last result in Task Scheduler, the separate monitor login, a backend restart, and a monitor restart. Verify boot behavior without signing in on the pilot workstation before marking the installation accepted.

The default listener binds to `127.0.0.1`. The separate session uses an HttpOnly, SameSite Strict cookie scoped to `/monitor/`. The POS JWT does not authenticate monitoring routes. State-changing monitor API requests require the dashboard origin and CSRF token. The dashboard is designed for local access. A remote deployment needs its own TLS and access configuration.

## Operator commands

In production, set the installation path in an elevated console. The default path is `%ProgramData%\ShopManagerOS\Monitoring`.

```powershell
$env:SHOP_MONITOR_HOME = Join-Path $env:ProgramData 'ShopManagerOS\Monitoring'
python -m backend.monitoring status
python -m backend.monitoring stop --minutes 60
python -m backend.monitoring restart
```

Stop enters timed maintenance, during which automatic intervention pauses. Restart clears maintenance and requests a graceful child restart. Start the registered supervisor task through Task Scheduler if the task was disabled or explicitly stopped. The supervisor checks process identity and uses bounded retry delays. A port conflict is reported for operator action. The watchdog verifies the supervisor belongs to the registered task before requesting task recovery.

Use **Settings → Planned POS downtime** for maintenance on the POS backend or database while leaving the monitor running. The dashboard continues to record observations during the recorded interval and excludes that interval from the availability denominator.

To reset a forgotten monitoring password, run `python -m backend.monitoring provision` with access to the protected monitoring directory. The command prompts without echo, replaces the credential generation, and invalidates existing monitoring sessions. It uses neither the POS password nor its recovery key.

For an upgrade, enter maintenance, wait for the child to exit, stop the supervisor task, and deploy the replacement binaries and scripts in their protected directories. Preserve the monitoring root and credential files. Re-register tasks through the installer only if the task definitions or protected runner changed. Retain the previous application binaries for rollback. If a search index from a newer version cannot be used after rollback, preserve the raw event and history directories for an operator-led rebuild.

## Configuration and storage

| Location relative to monitoring home | Purpose |
| --- | --- |
| `logs/backend/`, `logs/monitor/`, `logs/supervisor/` | Rotating JSONL streams by severity. Closed files may be compressed. |
| `state/search.sqlite3` | Rebuildable, local SQLite index and summaries. The rollback journal is included in the SQLite allocation. |
| `history/` | Two verified compressed history generations and bounded working space. |
| `state/` and `backend-state/` | Private credential, control, supervisor evidence, and writer counters. POS write access is limited to its log stream and writer state. |
| `config/settings.json` | Validated retention and time-limited debug settings with no database credentials. |
| `state/monitor.env` | Optional administrator-protected monitor configuration and inspector identity. |

Raw retention defaults are 3 days for DEBUG, 14 for INFO and WARNING, 30 for ERROR, and 90 for CRITICAL. The allocations are 24, 136, 80, and 64 MiB respectively, divided among producers. SQLite and its journal share a 112 MiB budget. History generations and local work space are separately bounded. Total planned storage is 512 MiB with a 1 GiB volume headroom floor. Pressure or an unavailable disk can shorten actual retention. The minimum supported Python version remains the project's baseline.

Retention changes allow a smaller per-lane budget or a different age. A severity lane can lose its oldest raw evidence before its age target under pressure. Do not move writer files or index files while the responsible processes are running. The monitor rotates active streams and validates closed segments before compression. Its history checkpoints are independent of POS backup files. Keep backups off the monitor disk if recovery from drive loss is required.

The protected environment file accepts `SHOP_MONITOR_MONGO_URI`, `SHOP_MONITOR_MONGO_DATABASE`, `SHOP_MONITOR_ADVANCED`, `SHOP_MONITOR_ORIGINS`, `SHOP_MONITOR_PRINTER`, `SHOP_MONITOR_TIMEZONE`, and `SHOP_LOG_LEVEL`. Time zone falls back to the workstation when the configured IANA database is unavailable. Runtime ports and storage root are configured separately at launch. Temporary debug scopes expire after at most 30 minutes and continue to redact sensitive fields.

## Database inspector

Basic database inspection uses a separately configured URI and fixed diagnostic commands. Advanced inspection ships off. To enable it, use a MongoDB deployment with authorization enforced, provision an identity with collection-scoped read grants, set `SHOP_MONITOR_ADVANCED=1`, and restart the monitor. The dashboard requires password reauthentication for the five-minute preview permission. The monitor refuses an identity with broad or write grants and checks that MongoDB rejects a privileged command.

Grant only the required read actions on `products`, `inventory_logs`, `invoices`, and `customers`. Use `find` for previews and `collStats` only if counts and sizes are required. Put the inspector credential in the protected monitor configuration and keep the existing POS write identity separate. Invoice previews contain a date, status, financial summary, masked reference, and bounded item quantities. Customer views contain a masked name and reference, coarse state, and indicators for contact fields. Inspector preview rows are excluded from diagnostic exports and stored events.

## Outage and recovery

- If the frontend fails, use the direct monitor URL. Check Startup, Logs, and the operation trace using its request or operation ID.
- If the backend or MongoDB is unavailable, the monitor still serves retained logs, incidents, and reports. Inspect the observation timestamp and source before drawing conclusions. Database previews require a reachable database.
- If the monitor is unavailable, inspect **Windows Task Scheduler** and **Application Event Log** source `ShopManagerMonitor`. Event IDs 1001–1004 cover supervisor failures, watchdog restarts, and unresolved process ownership. Check port, storage, task identity, and runtime file permissions before restarting.
- If SQLite is damaged, the monitor validates history checkpoints independently, recreates search, and replays retained events past the checkpoint fence for derived history. Raw evidence that has expired is unavailable even when its incident survives. If both checkpoints fail or the disk is lost, report the historical gap.
- For printers, an optional configured Windows queue provides spooler evidence. Browser print requests are recorded separately. Scanner and cash drawer status remain unconfigured where no supported adapter is connected.

See the [instrumentation and verification report](MONITORING_VERIFICATION.md) for coverage, measured results, and release qualifications.

## Platform references

- [Windows Task Scheduler settings](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-settings-tasktype-element)
- [Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
- [MongoDB privilege actions](https://www.mongodb.com/docs/manual/reference/privilege-actions/)
