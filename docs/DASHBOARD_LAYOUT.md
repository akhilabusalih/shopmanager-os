# Dashboard layout and navigation

## Original dashboard inventory

| Surface | Behavior and dependencies |
| --- | --- |
| Shop branding and owner badge | The store icon and business name use settings from the session snapshot until the dashboard response supplies shop data. The owner initial and greeting use the same owner name and fallbacks. |
| Greeting and clock | Time-of-day greeting, business overview copy, and local date and time with a one-minute tick. |
| Header New Invoice and Power | New Invoice opens `/billing`. Power opens the existing lock and shutdown dialog. |
| Summary cards | Today's sales and invoice count, total revenue and invoice count, customer count, and low-stock count and status. All use `/analytics/dashboard`. |
| Module cards | Customers `/customers`, Billing `/billing`, Products `/products`, Invoice History `/history`, Reports `/reports`, and Settings `/settings`. The Billing card carries the Primary label. |
| Quick actions | New Invoice, Add Customer, and Add Product use the existing navigation handlers for Billing, Customers, and Products. |
| Recent Invoices | Shows invoice number, customer or Walk-In, date, amount, and status. View All and the individual rows open `/history`. Create First Invoice opens `/billing` when the list is empty. |
| Low Stock Alert | Displays the count and opens `/products` when the count is positive. |
| Loading and recovery | Summary status and four skeletons, recent-invoice loading and error messages, and Retry dashboard. The same request drives statistics and recent invoices. It aborts on unmount or retry and records the existing dashboard startup measure after a successful load. |
| Global search and notifications | The root renders the existing Ctrl+K command palette and toast notifications. |

## Root cause

`change.mp4` shows the full-width launcher giving way to the module sidebar and search header when navigating into Customers, Billing, and Invoice History. The React 18 app was already using a single React Router root, lazy child routes, and a root-owned session subscription. The difference came from the root's special case for `/`. That branch put the dashboard outlet, command palette, and toast host in different child positions from the module branch. Crossing the boundary took down the shared sidebar and navbar, switched the visible header, and recreated the command palette and toast host. The sidebar's local width reset and its entrance animation replayed when returning to a module.

The dashboard also staggered entrance animations across its statistics, module tiles, and invoice rows. These animations ran again each time the dashboard mounted. The baseline showed the shell nodes changing across the boundary while route navigation stayed in the same browser document and session bootstrap ran once.

## Layout and rendering

The dashboard now renders in the same `Outlet` as the other authenticated modules, with the existing sidebar, header, search, power dialog, and toast host around it. The root retains the shell's component positions during internal navigation. The navbar receives a stable search callback, so its memoization can skip rendering it for location-only updates. The sidebar tracks the active route, exposes it through `aria-current`, and applies the selected styles immediately. Its inactive hover overlay still fades in.

The dashboard puts the shop name, greeting, date, owner initial, and New Invoice action at the top of its content area. Summary cards sit above module cards and quick actions. Recent Invoices and the stock warning sit alongside those sections at wide content widths and stack below them as the shared workspace narrows. Cards, labels, and controls use the slate surfaces, blue actions, spacing, and type of the other modules. Dashboard tiles render directly with CSS hover feedback. Dashboard text and alerts have light and dark palette variants. Loading retains the existing inline messages and skeletons, and Retry continues to use the existing dashboard request.

## Files

| Change | File | Purpose |
| --- | --- | --- |
| Modified | `src/app/Root.tsx` | Uses the existing protected shell for the dashboard as well as the other modules. |
| Modified | `src/app/components/Navbar.tsx` | Memoizes the persistent header and adapts the search field to the available width. |
| Modified | `src/app/components/Sidebar.tsx` | Applies active styles immediately and exposes the active route to assistive technology. |
| Modified | `src/app/pages/Dashboard.tsx` | Places the original dashboard content and actions within the shared workspace. |
| Added | `tests/browser/dashboard-layout.spec.ts` | Checks shell identity, sidebar width, active navigation, search, power, invoice and stock details, and dashboard actions. |
| Added | `docs/DASHBOARD_LAYOUT.md` | Records the original inventory, architecture, and verification. |
| Removed | — | — |

## Navigation measurements

The first baseline ran before the edits against the production build at `e38f4ae`. For the comparison below, both builds used headless Edge 158 at 1440 × 900, with external fonts blocked and fixture responses delayed by 40 ms. Each build ran in three fresh browser contexts. Each run warmed all six module routes, then measured twelve transitions from Dashboard into Customers, Billing, Inventory, Invoice History, Reports, and Settings and back. Transitions had the same 550 ms settling interval.

Timings to the outlet DOM change and the second animation frame are medians across 36 transitions per build. Browser operation counts and cumulative times are medians for a twelve-transition cycle. The frame metric indicates an opportunity to paint the next view. It excludes the time for route data to finish loading if that extends beyond the second frame.

| Metric | Before | After |
| --- | ---: | ---: |
| Click to outlet DOM change | 4.05 ms | 2.60 ms |
| Click to second animation frame | 13.80 ms | 12.20 ms |
| Sidebar mounts / unmounts | 6 / 6 | 0 / 0 |
| Header node mounts / unmounts | 12 / 12 | 0 / 0 |
| Toast host mounts / unmounts | 12 / 12 | 0 / 0 |
| Layout operations | 234 | 161 |
| Style recalculations | 832 | 231 |
| Paint events | 608 | 218 |
| Layout time | 34.7 ms | 26.1 ms |
| Style recalculation time | 418.5 ms | 29.8 ms |
| Renderer script time | 163.0 ms | 62.6 ms |
| Renderer task time | 1,148.6 ms | 254.0 ms |
| JavaScript heap change after forced GC | +181.5 KiB | +130.3 KiB |
| Fixture API requests, including Dashboard | 17 | 17 |
| Dashboard requests | 6 | 6 |

The baseline header count includes its dashboard launcher header and its separate module header. The first unified-shell build produced 888 paint events per cycle while the sidebar still ran a broad CSS transition as the active route changed. The final sidebar applies selected styles immediately and the measured cycle produced 218 paint events.

The fixture runs had zero uncaught page errors and no additional session bootstrap requests after startup. The dashboard makes its original request on each visit and the other modules still load their own data. The auto-lock effect removes and reattaches its listeners to track the current return path. Before forced GC, the median increase in counted JavaScript listeners was 70 in the baseline and 169 in the final build. After GC, the final count returned to its starting value. The short-cycle heap and listener checks cannot establish long-session memory behavior.

Raw samples are saved locally under `test-results/dashboard-baseline.json`, `test-results/dashboard-trace-baseline.json`, and `test-results/dashboard-trace-final.json`.

## Verification and limitations

| Check | Result |
| --- | --- |
| `npm run build` | TypeScript and production build passed |
| `npm test` | 19 passed |
| Playwright against the production preview | 20 passed, including 3 new dashboard tests |
| Dashboard Playwright tests against the development server | 3 passed |
| `pytest -q` | 83 passed |

The browser regression suite exercised dashboard and module navigation, active selection and width persistence, the search and power controls, populated and empty invoice states, stock alerts, and the existing startup, auth, and dashboard loading and retry flows. The dashboard was visually checked in light and dark mode at desktop width and at 760 px and 390 px. The sidebar occupies 220 px by default, so the dashboard uses a single-column layout and more vertical scrolling at phone widths.

The dashboard owner badge remains visible, and the toast host persists. The shared navbar's profile and notifications panels already lacked opening controls in the starting source. Live API latency, database load, system-wide CPU, individual React component render durations, and long-session memory remain unverified by these browser measurements.
