# Session lock/unlock correction

## Root cause

The former lock action deleted `shopmanager_token`. Unlock then called `/auth/login` and installed a replacement token, but `Root` still held `isAuthenticated=false` from the lock. Navigating to the dashboard rendered its guard before asynchronous validation could update that state, causing a redirect to Operator Sign In. Unlock also failed to set the startup authentication marker, so `requirePasswordOnStartup` could delete the replacement token again.

Browser flags were not a safe solution: retaining a valid bearer while only changing the route would let callers bypass the screen and call business APIs.

## Corrected lifecycle

1. Login/setup installs the token and updates a shared synchronous session controller before navigation.
2. Manual/inactivity lock immediately changes the UI state to locked, remembers the current route, and calls `POST /api/auth/lock`. The token remains unchanged.
3. MongoDB `auth_sessions` records a SHA-256 token identifier and state; raw tokens and passcodes are not stored there. All business guards reject a locked token with HTTP 423. Validation, unlock and logout can inspect a locked session.
4. `POST /api/auth/unlock` accepts only the passcode for the token's operator. It uses the existing account failed-attempt/lockout policy and never issues a new JWT or extends expiry. Success clears the server/client lock and updates the route guard before returning to the remembered page.
5. Wrong passcodes return HTTP 403 and leave the token/lock intact. Account lockout returns 429. Missing, expired, revoked or password-invalidated sessions return 401 and require full sign-in.
6. Explicit sign-out, switching users and the power dialog's sign-out action call `/auth/logout`, revoke the current token server-side, and clear browser session state. A stale lock/unlock request cannot revive a revoked token.
7. Reload/direct navigation checks server session state. Deleting a browser lock flag cannot unlock a server-locked session. Other tabs sharing the token revalidate on storage changes. Startup-password policy still applies on fresh unlocked browser sessions.

The subsequent [startup performance changes](STARTUP_PERFORMANCE.md) combine initial setup/session/settings checks into `/api/auth/bootstrap`. That endpoint reuses the same guard; locked sessions still receive no shop settings and cannot access business APIs. `/validate-session` remains available for existing callers.

If locking cannot contact the server, the current UI remains restricted. On revalidation it retries the pending lock rather than treating a browser refresh as an unlock. Server protection takes effect once the lock request reaches the backend; already-authorized requests cannot be retroactively cancelled.

The `auth_sessions` TTL index removes state after token expiry; JWT expiry itself remains enforced independently of TTL cleanup. New logins include a unique JWT identifier so logging in twice in the same second creates separate tokens. Existing signed tokens with an expiry remain compatible. Sessions whose tokens were already deleted by the old lock implementation need one full sign-in after updating.

## Modified areas

- Frontend controller/store: `src/lib/session.ts`, `sessionStore.ts`.
- Route guard and inactivity lock: `src/app/Root.tsx`.
- `LockScreen.tsx`, `Login.tsx`, and `Onboarding.tsx` handle lock, login, and setup. The sidebar opens `PowerDialog.tsx` for locking the session or signing out.
- HTTP handling: `src/lib/api.ts` distinguishes locked state (423), wrong passcode (403), and ended authentication (401), and ignores stale unauthorized responses for replaced tokens.
- Backend auth routes/controller/service/DTOs, new `session_repository.py`, auth guard and TTL index in `backend/config/database.py`.

## Regression checks

```powershell
python -m pytest tests/test_session_lock.py -q
npm test
npm run build
```

HTTP lifecycle tests run against in-memory storage and isolated local MongoDB databases named `shopmanager_lock_test_<random>`. They remove only their own test database. The MongoDB cases explicitly skip if that server is unavailable.

Coverage includes successful unlock with original expiry/token, wrong passcode and retry, expired session, repeated lock/unlock, explicit logout from locked/unlocked states, password-change revocation, account lockout, and late authorized requests after logout. Frontend checks cover synchronous guard updates, return route, reload/direct-route protection, startup policy, stale initialization, and HTTP interception.

Manual browser check: sign in, open Billing, lock, try a wrong passcode, then the correct passcode. Billing should reopen without visiting sign-in. Repeat with startup password enabled, refresh while locked, then explicitly sign out. The final step must require full sign-in. These automated tests exercise the controller/route decisions and HTTP endpoints; they are not a substitute for a browser visual acceptance pass.
