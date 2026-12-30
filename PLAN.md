# PLAN.md — Email verification, password management, 2FA and notification mails

**Spec:** `docs/superpowers/specs/2026-12-28-email-verification-design.md` (binding)
**Requirements:** `PROMPT.md`
**Branch:** `email-verification`

Status key: `⬜ not done` · `🔄 in progress` · `✅ done` · `⛔ BLOCKED`

Phases are in dependency order. Do not move on to a dependent phase before the phase it depends on is finished.
Do not start `[frontend]` phases before the `[backend]` phases are finished.

**Risky phases** (orchestrator: run a short review loop right after these phases):
Phase 3, Phase 4, Phase 7.

---

## Shared rules (apply to every phase)

- New logic is tested. Backend tests run from inside `Nova-AI-Backend/` with
  `python -m pytest -q`, and a phase is not ✅ until **all** of them are green.
- Codes (8-digit verification codes) are never written to any log line, any error message,
  or any test output. The only exception: printing to the console when
  `environment == "development"` and `BREVO_API_KEY` is empty.
- New endpoints **never return 401** on a user error (on the frontend, 401 triggers the silent token
  refresh + "session expired" flow). Wrong code and wrong password → **400**.
- Mail sending happens outside the request flow (`BackgroundTasks`) and its errors are swallowed; it
  never changes the response under any condition.
- The existing layer structure is kept: endpoint → service → repository. No business logic in the endpoint.

## Inputs likely to be overlooked

Situations the spec does not state explicitly but that will come up in real use. Each one
was added, together with its test, to the acceptance criteria of the phase that owns it:

1. **A `verify-email` / `reset-password` call for an address that does not exist.** Returning 404 leaks
   which addresses are registered; the response must be 400 `INVALID_CODE`. (Phase 3, Phase 4)
2. **Upper/lower case differences in the email address.** The per-address quota is keyed by the address;
   if it is not lowercased, `Ali@x.com` and `ali@x.com` become separate buckets and the limit is bypassed.
   (Phase 2)
3. **The user trying to switch to their own current address.** The uniqueness check finds their own
   account; the response must be 409, not 500. (Phase 6)
4. **Code verification while Redis cannot be read.** `CacheService.get_json` swallows the error and returns
   `None`, so the code is rejected — that is the correct side, but a test must pin it; it must not fail open.
   (Phase 2)
5. **A suspended (`is_blocked`) account calling `verify-2fa`.** It may have passed the login step; this
   endpoint must also go through the `is_blocked` and `is_verified` checks. (Phase 7)

---

## Phase 1 — Database columns and migration ✅ `[backend]`

**Files**
- Modify: `Nova-AI-Backend/app/models/user.py`
- Create: `Nova-AI-Backend/alembic/versions/0006_add_email_verification_and_twofa.py`
- Modify: `Nova-AI-Backend/app/schemas/user.py` (`UserRead`)

**To do**
- Three columns on the `User` model: `is_verified: bool` (`default=False`,
  `server_default=text("true")`), `is_twofa_active: bool` (`default=False`,
  `server_default=text("false")`), `password_changed_at: datetime | None`
  (`DateTime(timezone=True)`, nullable).
- Mind the `server_default` values: the `is_verified` server default is **true**
  (so existing rows are not locked out), but the Python-side default is **False** (so new
  registrations start unverified). The two differ on purpose; do not make them equal.
- The migration adds the three columns. `password_changed_at` stays `NULL` on existing rows, and
  `NULL` means "never changed".
- `is_verified` and `is_twofa_active` fields are added to `UserRead` (the frontend will read them).

**Acceptance criteria**
- `python -m pytest -q` green (behavior does not change in this phase, so the existing tests must pass).
- The migration runs forward and backward: `alembic upgrade head` and `alembic downgrade -1`.

---

## Phase 2 — Code infrastructure, mail sender and configuration ✅ `[backend]`

**Files**
- Create: `Nova-AI-Backend/app/services/verification_code_service.py`
- Create: `Nova-AI-Backend/app/services/mail_service.py`
- Modify: `Nova-AI-Backend/app/config.py`, `Nova-AI-Backend/env.example`
- Modify: `Nova-AI-Backend/app/core/exceptions.py`
- Modify: `Nova-AI-Backend/app/core/limiter.py`
- Modify: `Nova-AI-Backend/app/main.py` (`lifespan`)
- Modify: `Nova-AI-Backend/tests/conftest.py`
- Test: `Nova-AI-Backend/tests/test_verification_codes.py`

**To do**
- `CodePurpose(StrEnum)`: `VERIFY = "verify"`, `RESET = "reset"`, `PASSWORD = "password"`,
  `LOGIN = "login"`, `EMAIL_CHANGE = "email_change"`, `DELETE = "delete"`.
- `VerificationCodeService(cache: CacheService)`:
  - `async def issue(user_id: str, purpose: CodePurpose, payload: dict | None = None) -> str`
    — generates the 8-digit code with `secrets.randbelow(10**8)`, formats it zero-padded,
    writes its HMAC-SHA256 hash keyed with `jwt_secret` (+ `payload`, if any) to the
    `auth:code:{purpose}:{user_id}` key with a 600-second TTL, deletes the wrong-attempt counter and **returns
    the plain code**. Because `CacheService.set_json` swallows errors, it reads the value back after writing
    and verifies it; if it cannot verify, it raises an exception (the caller does not send the mail).
  - `async def verify(user_id: str, purpose: CodePurpose, code: str) -> dict`
    — compares with `hmac.compare_digest`. On success it deletes the key and the counter and returns the
    stored `payload` (`{}` if none). On failure it increments the
    `auth:code:{purpose}:{user_id}:attempts` counter with `increment_with_expiry`, deletes the code once it
    exceeds 5, and raises `InvalidCodeError` in every case.
  - `async def enforce_email_quota(email: str) -> None` — per address, 1 per 60 seconds, 5 per
    hour. With `increment_with_expiry`; `RateLimitError` if exceeded. The key is built from the address
    **lowercased**; otherwise `Ali@x.com` and `ali@x.com` become separate buckets and the limit is
    bypassed.
- `MailService` and the `get_mail_service()` FastAPI dependency. Single entry point:
  `async def send(to_email: str, subject: str, html: str) -> None`. Thin wrappers on top:
  `send_code(to_email, purpose, code)`, `send_login_notice(to_email, ip, when)`,
  `send_password_changed(to_email)`, `send_email_changed(to_old_email, new_email)`.
  Sending is done with `httpx` via `POST https://api.brevo.com/v3/smtp/email`, with the `api-key` header.
  Errors are swallowed and logged (the code is not logged). If `environment == "development"` and the key is
  empty, it prints to the console instead of sending.
- `app/core/exceptions.py`: `EmailNotVerifiedError` (403, `EMAIL_NOT_VERIFIED`),
  `InvalidCodeError` (400, `INVALID_CODE`), `InvalidPasswordError` (400, `INVALID_PASSWORD`).
- `app/core/limiter.py`: `_client_ip` → `client_ip` (made public). Its usage inside the module
  is updated too.
- `app/config.py`: `brevo_api_key: str = ""`, `mail_from_email: str = "noreply@nova-ai.app"`,
  `mail_from_name: str = "Nova AI"`. All three are added to `env.example`.
- `app/main.py` `lifespan`: if `environment` is **not** exactly `development` and
  `brevo_api_key` is empty, it raises an exception at startup (fails closed: `prod`, `staging`,
  empty value, typo — the key is required in all of them).
- `tests/conftest.py`: TTL support for the fake Redis (for the expired-code test) and a fake mail
  sender. The fake sender keeps a list of sent mails; tests read the code from there.
  It is wired in with `app.dependency_overrides[get_mail_service]`. Tests do not make real HTTP
  requests.

**Acceptance criteria**
- `python -m pytest tests/test_verification_codes.py -v` green and covering: the generated
  code being 8 digits, the correct code passing, a wrong code raising `InvalidCodeError`, even the
  correct code being rejected after 5 wrong attempts, a code for one purpose not
  working for another purpose, an expired code being rejected, the counter being reset when a new code is issued,
  an exception being raised when the Redis write cannot be verified; verification **rejecting** (not failing
  open) while Redis cannot be read (the fake Redis returning `None`); the quota not being bypassable via
  upper/lower case differences.
- `python -m pytest -q` all green.

---

## Phase 3 — Registration verification and the login gate ✅ `[backend]` **(risky)**

**Files**
- Modify: `Nova-AI-Backend/app/api/auth.py`, `app/services/auth_service.py`,
  `app/schemas/auth.py`, `app/repositories/user_repository.py`
- Modify: `Nova-AI-Backend/tests/conftest.py` and **all existing tests that register+log in**
- Test: `Nova-AI-Backend/tests/test_auth.py` (extended)

**To do**
- `register`: creates the user with `is_verified=False`, calls `enforce_email_quota`,
  generates a code with `issue(..., VERIFY)` and mails it in the background. The response is 201 +
  `UserRead`, as today. It returns 201 even if the mail does not go out. For an already registered address, 409 as today (no new code
  is sent).
- `login`: **after** the password is verified, next to the `is_blocked` check,
  `if not user.is_verified: raise EmailNotVerifiedError()`. Order matters: checking before the
  password tells someone guessing emails that the address is registered.
- `POST /auth/verify-email` `{email, code}` → `VerifyEmailRequest`. Verifies the code,
  calls `UserRepository.set_verified(user)`, returns **204**, does not return a token. If the address
  is not registered or the account is already verified, the response is **400 `INVALID_CODE`**, not
  404: 404 leaks which addresses are registered.
- `POST /auth/resend-verification` `{email}` → **always 204**, even if the account does not exist or is already
  verified; the mail only goes out if a genuinely unverified account exists.
  `enforce_email_quota` is called **before checking** whether the account exists.
- Both new endpoints also take the existing `_AUTH_RATE_LIMIT` dependency.
- `UserRepository.set_verified(user: User) -> User`.
- **The existing test suite is repaired:** tests that register and immediately log in will now get 403.
  The registration helper in `tests/conftest.py` is updated to mark the user as verified using the existing
  `set_user_field` helper — do not make each test verify a code
  individually.

**Acceptance criteria**
- New tests: logging in with the correct password on an unverified account giving 403 + `EMAIL_NOT_VERIFIED`
  and producing no token; login working after verification; `verify-email` not returning a
  token; `resend-verification` returning 204 for a nonexistent address; `resend-verification` returning 204
  for a verified account without sending a mail (verified via the fake sender);
  `verify-email` giving 400 `INVALID_CODE` for a nonexistent address (not 404);
  the response for wrong password + unverified account being "invalid credentials" (i.e. the unverified
  status not leaking without knowing the password).
- `python -m pytest -q` **all** green (including existing tests).

---

## Phase 4 — Forgot password and session revocation ✅ `[backend]` **(risky)**

**Files**
- Modify: `app/api/auth.py`, `app/services/auth_service.py`, `app/schemas/auth.py`,
  `app/repositories/user_repository.py`, `app/core/dependencies.py`
- Test: `Nova-AI-Backend/tests/test_password_reset.py`

**To do**
- `POST /auth/forgot-password` `{email}` — always 204. `enforce_email_quota` before the existence
  check. If the account exists, `issue(..., RESET)` and mail.
- Both endpoints take the existing `_AUTH_RATE_LIMIT` dependency (per-IP limit).
- A `reset-password` call with a nonexistent address returns 400 `INVALID_CODE`, not 404.
- `POST /auth/reset-password` `{email, code, new_password}` — verifies the code, changes the
  password, **treats the account as verified**, revokes other sessions, returns 204.
  `new_password` validation is the same as `RegisterRequest`: `min_length=8, max_length=128`.
- `UserRepository.update_password(user, password_hash) -> User`: writes the password and
  `password_changed_at` together. The value is produced from the **application clock** and **rounded
  to whole seconds** (`datetime.now(timezone.utc).replace(microsecond=0)`), not from the database
  clock — `iat` is also whole seconds, and mixing two clock sources misjudges a valid token issued in
  the same second.
- The session revocation check is in **two places**: `AuthService.refresh` and
  `core/dependencies.get_current_user`. If the token's `iat` value is less than `password_changed_at`,
  `UnauthorizedError`. If `password_changed_at` is `NULL`, the check is skipped.
  Because access tokens live for 24 hours, checking in a single place is not enough.

**Acceptance criteria**
- New tests: `forgot-password` for a nonexistent address → 204; resetting with a valid code enabling login with the new
  password; the old password no longer working; an access token obtained **before** the reset
  getting 401 on a protected endpoint; `refresh` with the same token getting
  401; an unverified account being able to log in after the reset (the account
  is treated as verified); a new password shorter than 8 characters being rejected with 422; `reset-password`
  with a nonexistent address giving 400 `INVALID_CODE` (not 404).
- `python -m pytest -q` all green.

---

## Phase 5 — In-session password change and the shared code endpoint ✅ `[backend]`

**Files**
- Modify: `Nova-AI-Backend/app/api/users.py`, `app/services/account_service.py`,
  `app/schemas/account.py`
- Test: `Nova-AI-Backend/tests/test_password_change.py`

**To do**
- `POST /users/me/code` `{purpose}` (authenticated) — `purpose` ∈ `password | delete`
  (restricted via Pydantic; any other value 422). Sends a code to the signed-in user's address,
  204. The per-address quota applies here too.
- `PUT /users/me/password` `{current_password, code, new_password}` — verifies the current password **and**
  the `PASSWORD`-purpose code, changes the password with `update_password` (other sessions
  are revoked) and returns **a new token pair for this session** (`TokenResponse`). The new tokens
  are generated **after** `password_changed_at` is written, otherwise they would invalidate themselves.
- Wrong current password → `InvalidPasswordError` (400). **Not 401.**

**Acceptance criteria**
- New tests: the protected endpoint working with the new token returned after a successful change;
  the token from before the change getting 401; a wrong current password giving 400 +
  `INVALID_PASSWORD` (not 401); a wrong code giving 400 + `INVALID_CODE`;
  a change attempt made without requesting a code giving 400; a `/users/me/code` call with
  `purpose: "verify"` getting 422.
- `python -m pytest -q` all green.

---

## Phase 6 — Changing the email address ✅ `[backend]`

**Files**
- Modify: `app/api/users.py`, `app/services/account_service.py`, `app/schemas/account.py`,
  `app/repositories/user_repository.py`
- Test: `Nova-AI-Backend/tests/test_email_change.py`

**To do**
- `POST /users/me/email/request-code` `{new_email, current_password}` — verifies the current
  password; if `new_email` is registered to another account, `ConflictError` (409); generates the code
  with `issue(..., EMAIL_CHANGE, payload={"new_email": new_email})` and sends it **to the new address**;
  204. The new address is stored lowercased (the existing `create` pattern).
- `PUT /users/me/email` `{code}` — verifies the code, takes `payload["new_email"]`,
  changes the address with `UserRepository.update_email`, `is_verified` stays true, sends an informational
  mail **to the old address** and returns the updated `UserRead`.
- If the user gives their own current address as `new_email`, the uniqueness check finds their own
  account and the response is 409. This is the accepted behavior; do not write a special case.
- `update_email` catches the uniqueness index rejection the same way as the existing pattern in
  `UserRepository.create`: `IntegrityError` → `rollback` → `ConflictError`. (Two accounts confirming
  the same new address at the same time.)

**Acceptance criteria**
- New tests: after a successful change, `GET /users/me` returning the new address and being able to log in
  with the new address; login with the old address now failing; a wrong current
  password giving 400 `INVALID_PASSWORD`; an address belonging to someone else giving 409; verifying via the fake
  sender that the code goes to the **new** address and the informational mail goes to the **old**
  address; the `EMAIL_CHANGE` code not working for the `PASSWORD` purpose; the user giving their own
  current address being rejected with 409 (not 500).
- `python -m pytest -q` all green.

---

## Phase 7 — 2FA (mail code) ✅ `[backend]` **(risky)**

**Files**
- Modify: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`,
  `app/services/account_service.py`, `app/schemas/auth.py`, `app/schemas/account.py`,
  `app/repositories/user_repository.py`
- Test: `Nova-AI-Backend/tests/test_twofa.py`

**To do**
- `LoginResponse`: `access_token: str | None = None`, `refresh_token: str | None = None`,
  `token_type: str = "bearer"`, `twofa_required: bool = False`. This becomes the `response_model` of
  `/auth/login`. With 2FA off, the response keeps today's shape.
- With 2FA on, `login` does not produce tokens: `issue(..., LOGIN)` + mail, response **200** and
  `{"twofa_required": true}`. It is **not** an error; do not return 4xx.
- `POST /auth/verify-2fa` `{email, code}` — verifies the `LOGIN`-purpose code and returns `TokenResponse`.
  The password is not asked for again (the existence of the code is proof that the password was entered correctly).
  This endpoint also goes through the `is_blocked` and `is_verified` checks and takes the existing
  `_AUTH_RATE_LIMIT` dependency.
- `PUT /users/me/2fa` `{enabled, current_password}` — both directions require the current password.
  `UserRepository.set_twofa(user, enabled)`. Returns the updated `UserRead`.
- `DELETE /users/me`: `code: str | None = None` is added to `DeleteAccountRequest`.
  If `is_twofa_active` is on, the `DELETE`-purpose code is verified; if off, only the password, as
  today. If the code is required and missing/wrong, 400 `INVALID_CODE`.

**Acceptance criteria**
- New tests: with 2FA on, login **not giving** a token and returning `twofa_required: true`
  (with 200); `verify-2fa` giving a token with a valid code; a wrong code giving 400; with 2FA
  off, the login response staying the same as before; with 2FA on, an account deletion attempt without a code
  getting 400 and the account **not being deleted**; turning 2FA off with a wrong password
  getting 400; on an unverified account, login still giving 403
  `EMAIL_NOT_VERIFIED` even with 2FA on (the check order must not break); a suspended account's
  `verify-2fa` call getting 403 `ACCOUNT_BLOCKED`.
- `python -m pytest -q` all green.

---

## Phase 8 — Notification mails ✅ `[backend]`

**Files**
- Modify: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`,
  `app/services/account_service.py`
- Test: `Nova-AI-Backend/tests/test_mail_notifications.py`

**To do**
- **Sign-in notification:** on every successful login, to the account's address, with IP and time. The IP
  is read with `client_ip(request)` in `app/core/limiter.py` (made public in Phase 2);
  `X-Forwarded-For` is not used. The endpoint passes the `Request` object to the service.
  - For a user with 2FA on, the notification goes out **not** at the `login` step, but when `verify-2fa` produces
    tokens.
  - `POST /auth/refresh` produces no notification.
- **Password changed notification:** after both `PUT /users/me/password` and `POST /auth/reset-password`,
  to the account's address.
- **Email changed notification:** added in Phase 6; here it is only verified by a test.

**Acceptance criteria**
- New tests: exactly one notification mail going out on a successful login, with the test request's IP
  appearing in its body; no notification going out on `refresh`; with 2FA on, no notification going out at the `login` step
  but one going out after `verify-2fa`; a notification going out on password change and on password reset;
  no notification at all on a failed login attempt.
- No code appearing in the body of any notification mail.
- `python -m pytest -q` all green.

---

## Phase 9 — API client and error shape ✅ `[frontend]`

**Files**
- Modify: `Nova-AI-Frontend/src/lib/api.ts`, `src/types/api.ts`

**To do**
- An `error?: string` field is added to `ApiErrorShape`, and `normalizeError` fills it in.
- The 403 check looks **not at the status code** but at the value `response.data.error === "ACCOUNT_BLOCKED"`.
  This fix is made in **three places**: the response interceptor, the 403 branch inside
  `refreshAccessToken`, and the `init()` startup check in `store/useAppStore.ts`. All three look at the status
  code today, and because of that an unverified user would see the wrong screen.
- `normalizeError`: clear messages for `EMAIL_NOT_VERIFIED` and `INVALID_CODE`; the 403
  "your account has been suspended" message remains only for `ACCOUNT_BLOCKED`.
- New unauthenticated endpoints are added to the `AUTH_ENDPOINTS` list:
  `/auth/verify-email`, `/auth/resend-verification`, `/auth/forgot-password`,
  `/auth/reset-password`, `/auth/verify-2fa`.
- `is_verified` and `is_twofa_active` are added to `UserRead` in `types/api.ts`;
  a `LoginResponse` type next to `TokenResponse` (optional tokens + `twofa_required`).

**Acceptance criteria**
- `npm run build` without errors.
- Manually verify that an attempt to access someone else's conversation (403 `forbidden`) no longer opens the
  suspension screen.

---

## Phase 10 — Verification screen and redirects ✅ `[frontend]`

**Files**
- Create: `Nova-AI-Frontend/src/pages/VerifyEmailPage.tsx`
- Modify: `src/App.tsx`, `src/pages/RegisterPage.tsx`, `src/pages/LoginPage.tsx`,
  `src/store/useAppStore.ts`

**To do**
- `/verify` route (unprotected). The email address is carried via router state; if there is no state,
  it is asked from the user.
- 8-digit code input, submit button, "resend" (60-second countdown, disabled until the countdown
  ends).
- `RegisterPage`: on success goes to `/verify` instead of `/login`, carrying the email.
- `LoginPage`: on an `EMAIL_NOT_VERIFIED` error redirects to `/verify`, carrying the email.
- On successful verification goes to `/login` (the endpoint does not return a token).
- Store actions: `verifyEmail(email, code)`, `resendVerification(email)`.

**Acceptance criteria**
- `npm run build` without errors.
- Manually: login attempt with an unverified account → verification screen (**not** the suspension screen).

---

## Phase 11 — Forgot password screen ✅ `[frontend]`

**Files**
- Create: `Nova-AI-Frontend/src/pages/ForgotPasswordPage.tsx`
- Modify: `src/App.tsx`, `src/pages/LoginPage.tsx`, `src/store/useAppStore.ts`

**To do**
- `/forgot-password` route (unprotected), two steps on a single page: address → code + new password.
- A "Forgot password" link on `LoginPage`.
- The first step always shows a success message (the endpoint does not reveal whether the account exists).
- After a successful reset goes to `/login`.
- Store actions: `forgotPassword(email)`, `resetPassword(email, code, newPassword)`.

**Acceptance criteria**
- `npm run build` without errors.
- Manually: the first step still showing a success message with a nonexistent address.

---

## Phase 12 — 2FA login screen ✅ `[frontend]`

**Files**
- Create: `Nova-AI-Frontend/src/pages/TwoFactorPage.tsx`
- Modify: `src/App.tsx`, `src/store/useAppStore.ts`

**To do**
- `/login/2fa` route (unprotected). The email is carried via router state.
- The `login` action now looks at the `twofa_required` flag: if true, it does not write tokens and redirects
  to this screen; if false, it writes the tokens and signs the user in, as today.
- Store action: `verifyTwoFactor(email, code)` → writes the returned token pair with `tokenStorage.set`
  and loads the user.

**Acceptance criteria**
- `npm run build` without errors.
- Manually: login with a 2FA-enabled account → code screen; correct code → signs in.

---

## Phase 13 — Settings: password, email, 2FA and deletion ✅ `[frontend]`

**Files**
- Modify: `Nova-AI-Frontend/src/pages/SettingsPage.tsx`, `src/store/useAppStore.ts`

**To do**
- **Password change section:** "send code" → current password + code + new password. The returned new
  token pair is written with `tokenStorage.set` (otherwise the user gets signed out of their own session).
- **Email change section:** new address + current password → "send code" (the code goes to the **new**
  address) → confirm with the code. On success the user in the store is updated.
- **2FA toggle:** on/off, both directions require the current password. The state is
  read from `user.is_twofa_active`.
- **Account deletion:** a "send code" step and a code field are added to the existing flow while
  `user.is_twofa_active` is on.
- Store actions: `requestAccountCode(purpose)`, `changePassword(...)`,
  `requestEmailChange(newEmail, currentPassword)`, `confirmEmailChange(code)`,
  `setTwoFactor(enabled, currentPassword)`.

**Acceptance criteria**
- `npm run build` without errors.
- Manually: all four flows working end to end; the user staying signed in after a password
  change.

---

## Decisions

A short list of what is written in the spec with its rationale. These are **not reopened**:

1. An unverified account cannot log in; the option of allowing use with a warning was dropped.
2. Codes are 8 digits (because of the brute-force math in the reset flow), all the same length.
3. Codes are in Redis, HMAC'd, 10 minutes, 5 attempts, single use.
4. Mail via the Brevo HTTP API (SMTP ports are closed on Render's free plan).
5. On email change, a code goes only to the new address; the old address is informed afterwards. The known
   gap was accepted by user decision (spec, "Changing the email address").
6. 2FA is mail code only; it only kicks in for login and account deletion.
7. The sign-in notification goes out on every login; the 300/day limit of Brevo's free plan was accepted by the
   user.
8. The migration treats existing rows as verified.
9. `verify-email` and `reset-password` do not return tokens; the user goes through normal login.
10. New endpoints return 400 on user errors, never 401.

## Open prerequisites (outside the code, owned by the user)

- The `ENVIRONMENT` value on Render has not been verified. If it is `development`, no mail goes out in production.
- A verified sender is required in Brevo for `MAIL_FROM_EMAIL`.
- Release order: frontend before backend.

## Progress log

### 2026-12-29 — Plan prepared
The design document and this plan were written. No phase was started. No code changes.

### 2026-12-29 — Phase 1
- Done: added `is_verified` (default False / server_default true), `is_twofa_active`
  (False / false), `password_changed_at` (nullable, timezone) to `User`; migration 0006
  (revision `0006`, down `0005`); added `is_verified`, `is_twofa_active` to `UserRead`
  (required fields, no defaults).
- Files: `Nova-AI-Backend/app/models/user.py`, `app/schemas/user.py`,
  `alembic/versions/0006_add_email_verification_and_twofa.py`.
- Verification: `python -m pytest -q` → PASSED (65 passed). Migration: no local Postgres;
  0001-0005 do not run on SQLite (Postgres-specific check constraint). 0006 on its own on SQLite
  after `stamp 0005`, upgrade/downgrade/upgrade → PASSED, the existing row got `is_verified=1`,
  `is_twofa_active=0`, `password_changed_at=NULL`. `alembic upgrade head` on real Postgres
  → NOT RUN.
- Deviations and notes: none. Note: tests build the schema on SQLite with `create_all`; new
  users are created with `is_verified=False`; no effect on behavior until the login gate is added in
  Phase 3 (65 tests green).

### 2026-12-29 — Phase 2
- Done: `VerificationCodeService` (issue/verify/enforce_email_quota, `CodePurpose`,
  `get_verification_code_service` dependency), `MailService` (Brevo HTTP, errors swallowed, dev+no key
  prints to console) + `get_mail_service`; `EmailNotVerifiedError`/`InvalidCodeError`/`InvalidPasswordError`;
  `_client_ip` -> `client_ip`; 3 Brevo keys in config + env.example; `main.check_mail_config`
  is called in lifespan; fake Redis with TTL in conftest (`advance(sn)`) and `FakeMailService`
  (`client.fake_mail.sent`, `client.fake_cache`).
- Files: `app/services/verification_code_service.py`, `app/services/mail_service.py`,
  `app/config.py`, `env.example`, `app/core/exceptions.py`, `app/core/limiter.py`, `app/main.py`,
  `tests/conftest.py`, `tests/test_verification_codes.py` (new, 13 tests),
  `tests/test_concurrency_and_limits.py` (only the `client_ip` rename).
- Verification: `python -m pytest -q` -> PASSED (78 passed). Real Brevo call -> NOT RUN (by rule);
  no test for the `MailService.send` HTTP path.
- Deviations and notes: (1) The fake `delete` now also deletes counters (so the attempt counter can be deleted).
  (2) On the 5th wrong attempt the code is deleted (`attempts >= 5`). (3) If Redis `increment_with_expiry` errors, it returns 0
  (fail open): in that case the quota and attempt limit do not work; code reads still fail closed.
  (4) The HMAC is taken over `purpose:user_id:code`. (5) Mail texts are in English. (6) Services
  will be injected via `get_verification_code_service`; Phase 3 can use it.
  (7) The `send_login_notice(to, ip, when: datetime)` signature.

### 2026-12-29 — Phase 3
- Done: `register` now creates an unverified user, applies the address quota, generates a VERIFY code and
  mails it via `BackgroundTasks` (if the code write cannot be verified, it is logged, still 201). `login` raises `EmailNotVerifiedError` (403) after the password and
  `is_blocked` checks. New: `POST /auth/verify-email` (204, no token;
  unknown address/already verified -> 400 INVALID_CODE), `POST /auth/resend-verification` (always 204,
  quota before the existence check). `UserRepository.set_verified`. `codes` and `mail` added to the `AuthService` ctor;
  `register`/`resend_verification` take `background: BackgroundTasks`.
- Files: `app/api/auth.py`, `app/services/auth_service.py`, `app/schemas/auth.py`,
  `app/repositories/user_repository.py`, `tests/conftest.py` (`register_verified` helper),
  `tests/test_auth.py` (+9 tests; `_register` now registers as verified, `_register_unverified` added),
  `tests/test_chat.py`, `tests/test_account.py`.
- Verification: `python -m pytest -q` -> PASSED (87 passed).
- Deviations and notes: (1) There was no registration helper in conftest before; `register_verified` was added, test_auth._register
  and test_chat._auth_headers use it. (2) Because registration consumes the address quota (1/min), tests that immediately
  register/resend again with the same address use `client.fake_cache.advance(61)` (including registration after deletion in test_account).
  (3) The quota runs after the existing-address 409 check. (4) 403 EMAIL_NOT_VERIFIED only after the correct password.

## Next step (current)
- Phases 1-13 completed. Remaining: manual end-to-end verification (the four settings flows, 2FA login) and release (frontend before backend).

### 2026-12-29 — Debug
- BUG-001: `verify` increments the attempt counter before comparing, rejects if the counter returns 0, consumes the code atomically via the `delete` return value (`verification_code_service.py`, `cache_service.delete` now returns the number of deleted keys, fake cache compatible).
- BUG-002: `issue` + mail sending moved into a single background task (`auth_service._issue_and_send`), for register and resend.
- TEST-001/002: added tests for concurrency, 409, verified verify-email, 201 when the code write fails, and quota.
- Verification: `python -m pytest -q` -> 95 passed.

### 2026-12-29 — Phase 4
- Done: `POST /auth/forgot-password` (always 204, quota before the existence check, issue+mail in the background) and `POST /auth/reset-password` (unknown address/wrong code 400 INVALID_CODE; changes the password, treats an unverified account as verified, 204). `UserRepository.update_password` (password + `password_changed_at`, application clock, whole seconds). `core/jwt.issued_before(payload, changed_at)`; the check is inside `get_current_user` and `AuthService.refresh`. `_issue_and_send` now takes `purpose` (Phase 7/8 can use it too).
- Files: `app/api/auth.py`, `app/services/auth_service.py`, `app/schemas/auth.py`, `app/repositories/user_repository.py`, `app/core/dependencies.py`, `app/core/jwt.py`, `tests/test_password_reset.py` (new, 6 tests).
- Verification: `python -m pytest -q` -> PASSED (101 passed).
- Deviations and notes: (1) `issued_before` was added to `jwt.py` (shared between the two places). (2) The check is `iat < password_changed_at`; an old token obtained in the SAME second as the reset stays valid (that is what the spec says). That is why the tests wait 1.1 s. (3) SQLite returns tz-naive values; `issued_before` treats a naive value as UTC. (4) There are two commits in the reset (update_password, set_verified if needed).

### 2026-12-29 — Debug
- BUG-001: `login` re-reads the user after bcrypt (`UserRepository.refresh`); 401 if `password_hash`/`password_changed_at` changed. Race test `test_login_racing_a_reset_gets_no_tokens`. In the `refresh` flow there is no await between get_by_id and token generation, so no extra read was done. Phase 5 can use the same pattern (snapshot first, bcrypt, `repo.refresh`, compare).
- BUG-002: reset is a single commit with `update_password(..., mark_verified=True)` (Phase 4 deviation note 4 is now obsolete).
- SEC-001: left as is.
- Verification: `python -m pytest -q` -> 102 passed.

### 2026-12-29 — Phase 5
- Done: `POST /users/me/code` (`purpose` Literal `password|delete`, 204, `enforce_email_quota(user.email)`, issue+mail in the background) and `PUT /users/me/password` (current password + PASSWORD code; `update_password`; new token pair `TokenResponse`, generated after `password_changed_at` is written). The race pattern from login in the current password check: `(password_hash, password_changed_at)` snapshot before bcrypt, then `repo.refresh`, `InvalidPasswordError` (400) if it changed. Order: verify password -> race check -> verify code (a wrong password does not spend a code attempt).
- Files: `app/api/users.py`, `app/services/account_service.py` (`codes`, `mail` added to the ctor), `app/schemas/account.py`, `tests/test_password_change.py` (new, 7 tests).
- Verification: `python -m pytest -q` -> PASSED (110 passed).
- Deviations and notes: (1) `AccountService._issue_and_send` is a copy of `AuthService._issue_and_send` (6 lines); Phase 6/7 can use it in AccountService (the DELETE code goes through the same path too, consumed in Phase 7). (2) The password change notification mail is Phase 8. (3) `delete_account` still gives 401 on a wrong password (existing behavior, can be evaluated within the scope of Phase 7).

### 2026-12-29 — Phase 6
- Done: `POST /users/me/email/request-code` (verify password + race check, lowercase, 409 if on another account/own address, quota based on the NEW address, `_issue_and_send(..., EMAIL_CHANGE, payload)` in the background to the new address) and `PUT /users/me/email` (verify code, `update_email`, `send_email_changed` to the old address in the background, returns `UserRead`). `UserRepository.update_email` (IntegrityError -> rollback -> ConflictError). The password + race check was extracted into the `AccountService._check_current_password` helper; `change_password` uses it too. `_issue_and_send` takes an optional `payload`.
- Files: `app/api/users.py`, `app/services/account_service.py`, `app/schemas/account.py`, `app/repositories/user_repository.py`, `tests/test_email_change.py` (new, 8 tests).
- Verification: `python -m pytest -q` -> PASSED (118 passed).
- Deviations and notes: (1) Order: password -> 409 check -> quota; a 409 does not consume the quota. (2) The 409 check leaks registered addresses (to an authenticated user, per the spec). (3) On success the tokens stay valid (email change does not revoke sessions). (4) The Phase 8 notification (`send_email_changed`) was added here; Phase 8 only tests it.

### 2026-12-29 — Phase 7
- Done: `LoginResponse` (optional tokens + `twofa_required`); `login` 2FA branch after password -> race check -> is_blocked -> is_verified: `enforce_email_quota` + LOGIN code in the background, 200 `{"twofa_required": true}`. `POST /auth/verify-2fa` (rate limit; the code is verified, then the is_blocked/is_verified check, `TokenResponse`; unknown address 400 INVALID_CODE). `PUT /users/me/2fa` (`_check_current_password`, `UserRepository.set_twofa`, `UserRead`). `code` in the `DELETE /users/me` body; if `is_twofa_active`, the DELETE code is verified AFTER the password is verified (missing/wrong -> 400 INVALID_CODE); deletion starts after code verification.
- Files: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`, `app/services/account_service.py`, `app/schemas/auth.py`, `app/schemas/account.py`, `app/repositories/user_repository.py`, `tests/test_twofa.py` (new, 15 tests).
- Verification: `python -m pytest -q` -> PASSED (133 passed).
- Deviations and notes: (1) `AuthService.login` now takes `background` and returns `None` under 2FA. (2) `verify-2fa` verifies the code FIRST, the blocked/verified check comes after: someone without the code cannot learn that an address is suspended. (3) The 2FA login code uses the address quota (1/min); requesting a code and logging in again right away gives 429. (4) On DELETE a wrong password is STILL 401 (not changed); the frontend must not treat a `DELETE /users/me` 401 as "session expired" (must not trigger silent refresh/logout), it must show a wrong password message. (5) A pending LOGIN code is not revoked by a password reset (10 min TTL, 5 attempts). (6) The account deletion loop commits per conversation (existing behavior); since code verification comes before it, nothing is deleted on a code error.

### 2026-12-29 — Debug
- Fixed: BUG-001 the login 2FA branch no longer consumes the shared address quota; separate `auth:quota:login:{email}` (1/min), when exceeded it returns `twofa_required` without sending a mail. BUG-002/004 `VerificationCodeService.revoke_all(user_id)`: all pending codes are deleted on email change, on reset and on in-session password change. BUG-003 10/min per user (`account`) on the `/users/me` code/password/2FA/delete/email endpoints, and additionally 10/min per IP on the two that request codes. BUG-005 wrong password on account deletion is 400 INVALID_PASSWORD (`_check_current_password`); Phase 7 notes (3), (4), (5) are now obsolete. BUG-007 only the first two segments of the key in the Redis error log. BUG-006 left on purpose (code consumption before deletion).
- Files: `app/services/{auth,account,verification_code,cache}_service.py`, `app/api/users.py`, `tests/test_review_fixes.py` (new, 9 tests), `tests/test_account.py`, `tests/test_twofa.py`.
- Verification: `python -m pytest -q` -> PASSED (142 passed).

### 2026-12-29 — Debug
- Fixed: MED-001 even if the login quota is exceeded, a new code/mail is generated if there is no pending LOGIN code (`VerificationCodeService.has_pending`); staying silent only in the "quota exceeded AND a pending code exists" case. LOW-001 `exc_info` removed from the Redis error log, `type(exc).__name__` is logged (the ResponseError message could carry an email). LOW-002 left untouched on purpose.
- Files: `app/services/{auth,verification_code,cache}_service.py`, `tests/test_review_fixes.py` (+2 tests).
- Verification: `python -m pytest -q` -> PASSED (144 passed).

### 2026-12-29 — Phase 8
- Done: sign-in notification (`AuthService._notify_login`, `client_ip(request)` + UTC time; if 2FA is off at `login`, if on only when `verify-2fa` produces tokens; none on refresh/failed login). Password changed notification after `AccountService.change_password` and `AuthService.reset_password`. All via BackgroundTasks. The email changed notification (Phase 6) was verified with a test.
- Files: `app/api/auth.py`, `app/api/users.py`, `app/services/auth_service.py`, `app/services/account_service.py`, `tests/test_mail_notifications.py` (new, 8 tests), `tests/test_review_fixes.py` (a count assert fixed to count only code mails).
- Verification: `python -m pytest -q` -> PASSED (152 passed).
- Deviations and notes: service signatures changed: `login(..., background, request)`, `verify_2fa(email, code, background, request)`, `reset_password(..., background)`, `change_password(..., background)`. Notifications are queued only after the related operation is committed.


### 2026-12-29 — Debug

HIGH-001: the mail console exception applies only if ENVIRONMENT is set explicitly (`Settings.dev_mail_console`; `check_mail_config` and `MailService.send`). MED-001: an hourly limit of 5 mails for the 2FA login code (`auth:quota:login:1h:{email}`, counted only when a mail is about to be sent). LOW-001: MockTransport tests for the real `MailService.send` (`tests/test_mail_service_http.py`). LOW-002: a test that no mail is sent on ACCOUNT_BLOCKED / EMAIL_NOT_VERIFIED logins. Verification: `python -m pytest -q` → 161 passed.

### 2026-12-29 — Debug

MED-002: when the hourly 2FA code limit is exceeded and there is no pending code, `/auth/login` now returns 429 (`RateLimitError`) (if a pending code exists, the silent 200 is the same); `reset_password` and `change_password` delete the `auth:quota:login:{email}` and `auth:quota:login:1h:{email}` counters after success (keys in `cache_service.login_quota_keys`). LOW-003: tests for the limit exceeded + pending code path and the two unlock paths (`tests/test_review_fixes.py`; the old hourly limit test updated for 429). Verification: `python -m pytest -q` → 164 passed.

### 2026-12-29 — Phase 9
- Done: `ApiErrorShape.error`; `normalizeError` fills in the backend `error` code, messages for `EMAIL_NOT_VERIFIED` / `INVALID_CODE`, the 403 "suspended" message only for `ACCOUNT_BLOCKED`. New `isAccountBlocked(err)` helper (`api.ts`, exported); the interceptor 403 branch and `refreshAccessToken` use it; `useAppStore.init()` checks `normalized.error === "ACCOUNT_BLOCKED"`. 5 new endpoints in `AUTH_ENDPOINTS`. `is_verified`, `is_twofa_active` in `UserRead`; `LoginResponse` type.
- Files: `Nova-AI-Frontend/src/lib/api.ts`, `src/types/api.ts`, `src/store/useAppStore.ts`.
- Verification: `npm run build` -> PASSED (`npm install` was needed first). Manual 403 `forbidden` check -> NOT RUN (ensured by code: only ACCOUNT_BLOCKED opens the suspension screen).
- Deviations and notes: the backend error body is `{success, message, error}`; the error code is in the `error` field. Messages are in English, matching the project's existing language. `DELETE /users/me` wrong password is now 400 INVALID_PASSWORD, the server message is shown. 429 `rate_limited` falls back to the generic "Too many requests" message. The `login` store action still does not handle `LoginResponse` (Phase 12).

### 2026-12-29 — Phase 10
- Done: `/verify` route (unprotected, `VerifyEmailPage`): the email comes from router state, otherwise an input field is shown; 8-digit code (digits only), "Verify Email", "Resend code" with a 60 s countdown (if arrived with state, the countdown starts on open, since registration/login will already have sent a code). On success goes to `/login`. `RegisterPage` on success goes to `/verify` after 1200 ms (email in state). `LoginPage` redirects to `/verify` if `error === "EMAIL_NOT_VERIFIED"`. Store: `verifyEmail`, `resendVerification`.
- Files: `Nova-AI-Frontend/src/pages/VerifyEmailPage.tsx` (new), `src/App.tsx`, `src/pages/RegisterPage.tsx`, `src/pages/LoginPage.tsx`, `src/store/useAppStore.ts`.
- Verification: `npm run build` -> PASSED. Manual unverified login flow -> NOT RUN (ensured by code).
- Deviations and notes: the Resend success message is neutral so as not to reveal whether the account exists ("If this address needs verification..."). When arriving from login, the countdown also starts at 60 s (the code may not have been sent on the login attempt; the user may have to wait 60 s). 429 falls back to the generic "Too many requests" message. `tsconfig.tsbuildinfo` was rewritten by the build (it was already among the changes).

### 2026-12-29 — Phase 11
- Done: `/forgot-password` route (unprotected, `ForgotPasswordPage`): step 1 email -> `forgotPassword` (always a neutral success message), step 2 8-digit code + new password (min 8, show/hide) -> `resetPassword` (`new_password` field); on success goes to `/login`. 400 INVALID_CODE / 422 / 429 are shown with the server/normalized message. A "Forgot password?" link on `LoginPage`. Store: `forgotPassword`, `resetPassword`.
- Phase 10 fix: `RegisterPage` sends `{ email, fromRegister: true }` to `/verify`. `VerifyEmailPage` starts the 60 s countdown only if `fromRegister`; when arriving from login, "Resend code" is active immediately, and the hint ("Your email isn't verified yet. Click Resend code to get a new code.") and title text are different.
- Files: `Nova-AI-Frontend/src/pages/ForgotPasswordPage.tsx` (new), `src/App.tsx`, `src/pages/LoginPage.tsx`, `src/pages/RegisterPage.tsx`, `src/pages/VerifyEmailPage.tsx`, `src/store/useAppStore.ts`.
- Verification: `npm run build` -> PASSED. Manual flow -> NOT RUN.
- Deviations and notes: for requesting a code again in step 2, the "Use a different email or resend code" button returns to step 1 (no separate countdown; the backend rate limit protects).

### 2026-12-29 — Phase 12
- Done: `/login/2fa` route (unprotected, `TwoFactorPage`): 8-digit code -> `verifyTwoFactor` -> tokens are written, the user is loaded, goes to the `from` path (otherwise `/`). The email comes via router state; otherwise redirects to `/login`. `login` now returns `Promise<boolean>` (true = 2FA required, tokens not written); `LoginPage` goes to `/login/2fa` if true. Token writing + user/conversation loading was extracted into the `startSession` action (shared by login and 2FA). 400 INVALID_CODE, 403, 429 messages are shown with the server/normalized message; EMAIL_NOT_VERIFIED redirects to `/verify`. There is a "Back to Sign In" link.
- Files: `Nova-AI-Frontend/src/pages/TwoFactorPage.tsx` (new), `src/App.tsx`, `src/pages/LoginPage.tsx`, `src/store/useAppStore.ts`.
- Verification: `npm run build` -> PASSED. Manual flow -> NOT RUN.
- Deviations and notes: no resend code button (not requested in the spec); if the code does not arrive, the user retries login from the start. If the page is refreshed, the state is lost and it returns to `/login`.

### 2026-12-29 — Phase 13
- Done: a "Security" section in Settings (password change: send code -> current password + code + new password; email change: new address + password -> code to the new address -> confirm; 2FA on/off, both directions require the password, state `user.is_twofa_active`). In the account deletion modal, "Send code" + a code field while `is_twofa_active`; `deleteAccount(password, code?)`. Store: `requestAccountCode`, `changePassword` (the returned token pair is written with `tokenStorage.set`, the session is not dropped), `requestEmailChange`, `confirmEmailChange` (user updated), `setTwoFactor` (user updated). Error messages are shown from `normalizeError` (400 INVALID_PASSWORD/INVALID_CODE, 429, 422); no 'session expired'.
- Files: `Nova-AI-Frontend/src/pages/SettingsPage.tsx`, `src/store/useAppStore.ts`.
- Verification: `npm run build` -> PASSED. Manual flows -> NOT RUN.
- Deviations and notes: the security cards are inside SettingsPage (`SecuritySection`, `useAction`, `Field`); no separate file was created. A new password shorter than 8 characters is blocked on the client side. No test infrastructure, no tests added.

### 2026-12-29 — Debug
Frontend code review: LOW-001 in Settings, the password/email confirmation and account deletion send no request if the code length is not 8. LOW-002 a "Change address" button in the email code step. LOW-003 `/verify` does not submit while the email is empty. LOW-004 `/users/me` is refreshed when the deletion modal opens. LOW-005 the countdown also starts on a resend 429. Nit: App.tsx whitespace, `login` looks only at `twofa_required` (error if no token), `Nova-AI-Frontend/.gitignore` (`.ts-build/`). Files: `SettingsPage.tsx`, `VerifyEmailPage.tsx`, `App.tsx`, `useAppStore.ts`, `.gitignore`. Verification: `npm run build` PASSED.

### 2026-12-29 — Debug (security)
SEC-06: `Settings.is_development` (explicit ENVIRONMENT=development); the logging level and /docs were tied to it, groq/httpcore INFO. SEC-10: `CacheService` only logs the key prefix + error type in all Redis log lines. SEC-03: in-session code requests in the `auth:quota:user:{id}` bucket (`enforce_user_quota`). SEC-07: 2FA on/off notification mail (`send_twofa_changed`). Files: config.py, core/logging.py, main.py, cache_service.py, verification_code_service.py, account_service.py, mail_service.py, api/users.py, tests/test_review_fixes.py. Full pytest green (in one run the random email/digit regex in the existing test_mail_notifications came out flaky). Left as is: SEC-01, 02, 04, 05, 08, 09.

### 2026-12-29 — Debug (final review)
CR-01: `request_email_change` now also consumes the user bucket (`enforce_user_quota`, after the 409 check). CR-02: `set_twofa` returns without mail/write if the state is the same. CR-03: the user bucket 429 message is neutral ("Too many code requests. Try again later."). CR-04: `main.docs_urls(settings)` is a pure function, both branches tested. Flaky: `unique_email` has no digits, `assert_no_code_in_notices` (conftest) searches for the real codes, strips email addresses and checks `\d{6,}`. Files: account_service.py, verification_code_service.py, main.py, tests/conftest.py, test_mail_notifications.py, test_review_fixes.py. Verification: `python -m pytest -q` 171 passed.
