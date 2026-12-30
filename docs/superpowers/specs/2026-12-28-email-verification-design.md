# Email verification and password management — design

Date: 2026-12-28 · Branch: `email-verification`

## Intent and rationale

Today Nova AI gives everyone who signs up an account that works immediately: nobody ever
checks whether the email is real or whether it belongs to the user. There is also no way at
all to change a password — neither from within a session nor when it has been forgotten. This
work aims to guarantee that a real mailbox stands behind every account and to make the
password securely changeable.

## Goals

- An account cannot be used until ownership of the registered email address is verified.
- A user who forgot their password can recover the account through their mailbox.
- A signed-in user can change their password.
- When the password changes, every session except the current one is dropped.
- A user can change their email address by proving they own the new address.
- If the user wants, sign-in can be tied to a second step with a code sent by mail (2FA).
- Critical events on the account are reported to the user by mail: a sign-in happened,
  the password changed, the email changed.

## Non-goals

- TOTP (authenticator app on the phone), backup codes, QR. In this work 2FA is only a mail code.
- "Remember me", device list, session management screen.
- Social login (Google, etc.).
- Welcome mail, mail template management, marketing mail.
- Location/city information in the sign-in notification (requires a geo-IP service) and
  device/browser information. The notification states only the IP and the time.
- Touching the existing `is_blocked` / suspension flow.

## What counts as failure (anti-goals)

- Existing users getting locked out of their accounts.
- Leaking "is this email registered" through the new endpoints.
- An unverified user seeing the "your account has been suspended" screen.
- A user error (wrong code, wrong password) causing the session to drop.
- Codes ending up in the logs.

## Constraints

- The backend runs on Render's free plan: outbound SMTP ports (25/465/587) have been closed
  since September 2025. Mail can only be sent over HTTPS.
- The existing `CacheService` swallows Redis errors and silently moves on (`cache_service.py`:
  `set_json`, `get_json`). Writing a code cannot silently fail in this flow.
- All error responses use the `{"success": false, "message": ..., "error": ...}` envelope;
  new errors will also follow this envelope and the existing `AppError` class hierarchy.
- Today the frontend interprets **every** 403 as "account suspended" (`lib/api.ts`).

## Approaches

Decisions were made on two axes.

**1. Where should the codes live?**
- *(Chosen)* **Redis**, through the existing `CacheService`. No migration, repository or
  cleanup job needed; the code deletes itself when the TTL expires. Cost: if Redis restarts,
  pending codes are lost (the user requests a new code).
- A new `verification_codes` table. Persistent and auditable, but requires a migration + a
  repository + a job that deletes expired rows. Too much for single-use 10-minute codes.

**2. How should we connect to Brevo?**
- *(Chosen)* **HTTP API** (`POST https://api.brevo.com/v3/smtp/email`), with `httpx` — already
  installed. This is the only option that works on Render's free plan; it is also Render's own
  recommendation. Cost: the code becomes Brevo-specific.
- SMTP relay (`aiosmtplib`, also installed). This was the first choice, eliminated because of
  Render's SMTP block. Port 2525 is a path the community reports as working but that Render
  does not document — not chosen because it could be closed at any moment.

User decisions: an unverified account **cannot sign in** (it is not allowed in with a warning);
verification uses an **8-digit code**; **both** forgot-password **and** in-session password
change require a code. On email change the code goes **only to the new address**; the old
address receives a notification mail after the change. 2FA is turned on and off per user via
the `users.is_twofa_active` column.

## Agreed behavior

### Registration and verification

1. `POST /auth/register` opens the account as it does today, but with `is_verified = false`,
   and mails an 8-digit code for the "verify" purpose. The response is 201 + `UserRead` as today.
2. `POST /auth/login`, even if the password is correct, returns **403 `EMAIL_NOT_VERIFIED`**
   if the account is unverified, and issues no token. Like today's `is_blocked` check, this
   check is done **after the password is verified** — otherwise the endpoint would tell
   someone guessing emails that the address is registered.
3. `POST /auth/verify-email` takes `{email, code}`, verifies the code, sets `is_verified = true`
   and returns **204**. It does not return a token: the user signs in normally. (My decision —
   returning a token would mean giving a passwordless session to anyone with access to the code.)
4. `POST /auth/resend-verification` takes `{email}`. It **always returns 204**, regardless of
   whether the account exists or is already verified; mail is only sent if a genuinely
   unverified account exists.

### Forgot password

5. `POST /auth/forgot-password` `{email}` — always 204, mail is only sent if the account exists.
6. `POST /auth/reset-password` `{email, code, new_password}` — verifies the code, changes the
   password, **marks the account as verified** (ownership of the mailbox has been proven; this
   is also the way out when someone registers with another person's address and holds the
   account hostage), drops all other sessions, returns 204.

### In-session password change

7. Requesting a code is done through the shared `POST /users/me/code` endpoint in item 15
   below (`purpose: "password"`).
8. `PUT /users/me/password` `{current_password, code, new_password}` — verifies the current
   password **and** the code, changes the password, drops the other sessions and **returns a
   new token pair for this session** (`TokenResponse`), so the user is not kicked out after
   the change.

### Changing the email address

9. `POST /users/me/email/request-code` `{new_email, current_password}` (authenticated) —
   verifies the current password, returns 409 if the new address is registered to another
   account, sends the `email_change` purpose code **to the new address**, returns 204. The
   pending change lives in Redis under the same key as the code (new address + code together),
   so there is no need to add a "pending email" column to the database. (My decision.)
10. `PUT /users/me/email` `{code}` (authenticated) — verifies the code, changes the address,
    `is_verified` stays true (the new address was proven with the code), sends a "your email
    address was changed" notification mail **to the old address** and returns the updated
    `UserRead`.

Also requiring the current password is my decision: the email is the root that everything,
including password reset, depends on: it should not be movable with just an open session.

Known gap, accepted by user decision: someone who hijacks the session (a computer left
unlocked, a stolen token) and also knows the current password can move the address to their
own; the old address only learns about it after the fact and there is no way to undo it,
because the account's address is now the attacker's. Also requesting a code from the old
address (double confirmation) would close this; the user chose to settle for a single mail. If
the decision changes later, what needs to be added is a second code with the `email_change_old`
purpose to the old address and a second field on the screen.

Concurrency: if two accounts confirm the same new address at the same time, the uniqueness
index on `email` rejects the loser; this is caught as `IntegrityError` and turned into 409,
the same way as the existing pattern in `UserRepository.create`. (My decision.)

### Two-factor authentication (mail code)

An `is_twofa_active` column is added to the `users` table (default and `server_default`: false).
When it is off, sign-in works as it does today. When it is on, a code is requested **in only
two operations**:

- **Sign-in.** This is where the real gain is; no token is issued even if the password is correct.
- **Account deletion.** The only irreversible operation, and today its only protection is the
  current password. (My decision — the user had not listed this.)

The other operations already require a code: password change, password reset and email change
require a code independently of 2FA, so 2FA changes nothing in them.

11. The `POST /auth/login` response becomes `LoginResponse`: `access_token`, `refresh_token`
    (both optional) and `twofa_required: bool = False`. If 2FA is off, the response has the
    same shape as today. If it is on, no token is issued, a `login` purpose code is mailed and
    `{"twofa_required": true}` is returned — **with 200**, because this is not an error but a
    step in the flow. (My decision: one model, the frontend looks at a single flag; the new
    backend does not break the old frontend, because when the flag is undefined it behaves
    like `false`.)
12. `POST /auth/verify-2fa` `{email, code}` — verifies the code and returns `TokenResponse`.
    The password is not requested again here: a `login` purpose code can only have been
    generated **if the password was entered correctly**, so the existence of the code is proof
    that the password is known. The code is single-use, valid for 10 minutes, with 5 attempts.
13. `PUT /users/me/2fa` `{enabled, current_password}` — turns 2FA on or off. Both directions
    require the current password. (My decision.) This is a sufficient barrier, because someone
    who hijacks the session cannot turn off 2FA without knowing the current password; and the
    route they would try for changing the password already requires both the current password
    and the mailbox.
14. `DELETE /users/me` requires the current password as it does today; if `is_twofa_active` is
    on, `code` is also added to the body and the `delete` purpose code is verified.
15. `POST /users/me/code` `{purpose}` (authenticated), `purpose` ∈ `password | delete` —
    sends a code for that purpose to the signed-in user's address, 204. This replaces the
    `request-code` endpoint from item 7: a single endpoint instead of two separate ones,
    because both do the same job. (My decision.) Email change stays on its own endpoint,
    because its body contains the new address and the current password.

Password reset does not bypass 2FA: reset does not return a token (204), the user then goes
through normal sign-in, and if 2FA is on, a code is requested there.

### Dropping sessions

Today the only revocation mechanism is blacklisting the `jti` of the refresh token being
logged out; there is no list of a user's tokens, and access tokens live for 24 hours.
Therefore `password_changed_at` is added to the `users` table, and tokens whose `iat` value is
**older** than it are rejected in both `AuthService.refresh` and `get_current_user`
(`UnauthorizedError`). Because `iat` has second precision, the comparison is done with `<`,
and after the change the new tokens are generated **after** `password_changed_at` is written.
`password_changed_at` is written from the application clock, not the database clock, rounded
to the whole second — since `iat` is also a whole second, mixing two clock sources would lead
to rejecting a valid token generated in the same second, or conversely accepting one.
(My decision.)

### Code rules

- **Every code is 8 digits**, whatever its purpose. It is generated with
  `secrets.randbelow(10**8)` and formatted with leading zeros. A single constant, no branching
  by purpose. The rationale comes from the reset flow: guessing a reset code directly means
  account takeover, and since `forgot-password` requires no authentication, the attacker can
  trigger codes themselves; at 6 digits the product of the limits (5 attempts per code × 5
  codes per hour = ~600 guesses per day) reached ~20% in a persistent attack spread over a
  year. 8 digits makes this statistically meaningless and adds no new counter, lock or new
  state the user could get stuck in. This length is not necessary for `verify` and `password`
  (the first only marks the address as verified, the second also requires the current
  password), but keeping them all the same length costs less code than carrying different
  lengths per purpose.
- The Redis key is separated by purpose: `auth:code:{purpose}:{user_id}` — `purpose` ∈
  `verify | reset | password | login | email_change | delete`. A code from one flow cannot be
  used in another.
- The stored value is an **HMAC-SHA256** keyed with the server secret (`jwt_secret`), not plain
  sha256: an eight-digit code has only 100,000,000 possibilities, and a plain hash is reversed
  in seconds on an ordinary machine. Comparison is done with `hmac.compare_digest`.
- Lifetime: 10 minutes. Requesting a new code invalidates the old one (it is written to the
  same key).
- Wrong attempt limit: 5 per code. The counter is kept with the existing atomic
  `increment_with_expiry` (`auth:code:{purpose}:{user_id}:attempts`). When the limit is
  exceeded, the code is deleted.
- On successful verification the code is deleted (single-use).
- When a new code is issued, the wrong attempt counter is also reset; otherwise an exhausted
  counter would reject the fresh code on the very first attempt. (My decision.)
- If the code **cannot be written** to Redis, **no mail is sent**: because
  `CacheService.set_json` swallows the error, this flow uses a path that reads back after
  writing to verify, or one that does not swallow the error. Otherwise the user would receive
  a code that will never work.
- Codes are never logged under any circumstances.
- The per-address limit is counted **before checking** whether the account exists; otherwise
  429 appearing only for registered addresses would break the "always the same response" rule.
  (My decision.)
- The code request endpoints (`register`, `resend-verification`, `forgot-password`,
  `request-code`) are limited both per IP and per target address: per address 1 per 60
  seconds, 5 per hour. The IP limit uses the existing `rate_limit` dependency; the address
  limit uses `increment_with_expiry` in the service layer, since `rate_limit` only supports
  `ip` and `user`.

### Error codes

The new endpoints **never return 401** on user error — 401 triggers the frontend's silent
token refresh and "your session has expired" flow. They all return 400:

| Situation | HTTP | `error` |
|---|---|---|
| Sign-in attempt by an unverified account | 403 | `EMAIL_NOT_VERIFIED` |
| Code wrong / expired / missing | 400 | `INVALID_CODE` |
| Too many wrong attempts | 400 | `INVALID_CODE` (code is deleted, no separate code given) |
| Current password wrong on in-session change/deletion | 400 | `INVALID_PASSWORD` |
| New email registered to another account | 409 | `conflict` (existing `ConflictError`) |
| Per-address code request limit | 429 | `rate_limited` (existing `RateLimitError`) |

No error is returned when 2FA is required: `login` responds with 200 + `twofa_required: true`.

New `AppError` subclasses: `EmailNotVerifiedError` (403), `InvalidCodeError` (400),
`InvalidPasswordError` (400).

### Existing users

The migration writes `is_verified = true` and `is_twofa_active = false` for all existing rows.
Otherwise every current
user would be locked out of their account. (My decision.) `password_changed_at` stays `NULL`
on existing rows, and `NULL` means "never changed" — the token `iat` check is skipped in this
case. 2FA comes enabled for no one: turning it on is the user's own business.

### Registering with an already registered and unverified address

`register` keeps its current behavior: 409 `conflict`. It does not send a new code. The real
owner of the address can take over the account through the "forgot password" flow (item 6).
Note: `register`'s 409 already reveals which addresses are registered; the new endpoints
always giving the same response is meant not to widen this leak; closing the existing one is
outside the scope of this work.

### Notification mails

Besides the codes, three notification mails are sent. None of them contain a code, none of
them change the response (all are sent outside the request flow, with errors swallowed):

- **New sign-in to your account.** On every successful sign-in, to the account's address, with
  the information "a sign-in to your account was made from this IP address". The IP is read
  with the existing `_client_ip` helper in `limiter.py` — according to the comments there,
  Cloudflare's `cf-connecting-ip` header is the only trustworthy source in this deployment;
  `X-Forwarded-For` is deliberately not used. The helper is currently private (`_` prefixed);
  it is made public for this flow. The endpoint needs to pass the `Request` object to the
  service.
  - For a user with 2FA on, the notification is sent not when the code is sent, but when the
    sign-in is **actually completed** (i.e. when `verify-2fa` issues a token). (My decision:
    otherwise the mail would also be sent on every password attempt that does not complete
    the sign-in.)
  - `POST /auth/refresh` produces no notification: it is not a new sign-in but the
    continuation of an existing session. (My decision.)
- **Your password was changed.** Both on in-session change and on password reset, to the
  account's address.
- **Your email address was changed.** Only to the **old** address, after the change is
  completed.

User decision and its known cost: the notification is sent on **every** sign-in, even if the
IP is the same as before. Brevo's free plan has a limit of 300 mails per day and the codes also
come out of the same quota; if the quota runs out, registration verification and password reset
are among the things that stop. So as the user count grows, this feature first forces the
quota, and then a move to a paid plan. Sending only when the IP changes (a `last_login_ip`
column) would reduce this considerably; the user preferred to receive a notification on every
sign-in.

### Sending mail

Mail is sent **outside** the request flow (FastAPI `BackgroundTasks`) and errors returned from
Brevo are swallowed and only logged. The reason is the "always return the same response"
anti-goal: reflecting the send error in the response would leak which addresses are registered
and what Brevo said about that address. `register` also returns 201 even if sending fails — the
account has been opened, retrying would give 409; the user's path is "resend code".
(My decision.)

Prerequisite (unrelated to the code, but this work does not function without it): the sender
address must be verified in Brevo. Sending from an unverified address is rejected by Brevo.

### Configuration

New settings (`app/config.py`), all with defaults — otherwise `Settings()` blows up in existing
environments and tests:

- `brevo_api_key: str = ""`
- `mail_from_email: str = "noreply@nova-ai.app"`
- `mail_from_name: str = "Nova AI"`

While `environment == "development"`, if the key is empty the code is printed to the console
and no mail is sent. In production, if the key is empty the application fails **loudly at
startup** (`main.py` `lifespan`) — a production environment that silently sends no mail
renders this entire work useless. This check fails closed: if the `environment` value is not
exactly `development` (a typo, an empty value, `prod`, `staging` — all of them), the key is
required. (My decision.) Printing the code to the console in development is a deliberate
exception to the "codes are not logged" rule.

### Frontend

- `lib/api.ts`: the 403 branch now looks **not at the status code** but at the value
  `response.data.error === "ACCOUNT_BLOCKED"`; the same applies to `normalizeError`. (Side
  benefit: the two `ForbiddenError`s in `chat_service.py` — access to someone else's chat —
  mistakenly open the suspension screen today; this fix closes that too.)
- `types/api.ts`: an `error` field is added to `ApiErrorShape` — so that screens can tell
  `EMAIL_NOT_VERIFIED` apart from `INVALID_CODE`. (My decision.)
- The 403 check is fixed not only in the interceptor, but also in `refreshAccessToken` and in
  the startup check inside `init()`, to look at the `error` value in the same way — all three
  look at the status code today. (My decision.)
- The new unauthenticated endpoints are added to the `AUTH_ENDPOINTS` list.
- `RegisterPage`: on success goes to the verification screen instead of `/login`, carrying the
  email.
- `LoginPage`: redirects to the verification screen on an `EMAIL_NOT_VERIFIED` error.
- New screen `/verify`: 8-digit input, "resend" (with a 60 s countdown).
- New screen `/forgot-password`: address → code + new password, two steps on one page.
- New screen `/login/2fa`: if login returns `twofa_required`, the user goes here, with the
  email carried over.
- `SettingsPage`: password change section (request code → current password + code + new
  password), email change section (new address + current password → code sent to the new
  address), 2FA on/off toggle (requires the current password) and a code field in the account
  deletion flow when 2FA is on.
- `store/useAppStore.ts`: actions for each flow; the new token pair returned on password change
  is written with `tokenStorage.set`.

### Tests

- Most existing tests register and immediately sign in; all of them will break. Using the
  existing `set_user_field` helper in `tests/conftest.py`, users are marked as verified after
  registration (or the registration helper does this on its own).
- The mail sender is injected as a FastAPI dependency; tests capture the code with a fake
  sender. Tests make no real HTTP requests.
- The fake Redis in the tests needs to support TTL (for the expired code test).
- Notification tests: that a notification mail is sent on successful sign-in and contains the
  test request's IP, that it is not sent on `refresh`, that with 2FA on it is sent only after
  `verify-2fa`, that it is sent on password change and reset — all verified from the fake
  sender.
- New tests (2FA and email): with 2FA on, sign-in not issuing a token and returning
  `twofa_required`, `verify-2fa` issuing a token, the flow being unchanged with 2FA off,
  rejection of an account deletion attempt without a code with 2FA on, wrong password on email
  change, an address belonging to someone else (409), the address actually changing after the
  code, and verification from the fake sender that a notification was sent to the old address.
- New tests: rejection of unverified sign-in, code verification, expired/wrong code, attempt
  limit, codes not usable across purposes, rejection of the old token after password reset,
  wrong current password on in-session change, requesting a code for a nonexistent address → 204.

### Release order

The frontend is released **before** the backend. In the reverse order, the old frontend, which
does not yet recognize the new 403 `EMAIL_NOT_VERIFIED` response, shows it as the "your account
has been suspended" screen, and everyone who signs up during the release window sees that
screen. (My decision.)

All three columns in the migration come with a `server_default` (`is_verified` → `true`,
`is_twofa_active` → `false`, `password_changed_at` → none/`NULL`), so the old and the new code
can be up at the same time.

## Left to the implementer

- File/module layout and names (to fit the existing `services/`, `repositories/`, `schemas/`,
  `api/` structure).
- The mail text and HTML.
- The visual layout of the verification/reset screens (follows the existing
  `LoginPage`/`RegisterPage` patterns).
- One migration or several (`is_verified`, `is_twofa_active` and `password_changed_at` can be
  in the same file).
