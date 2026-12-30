# Nova AI — Email verification, password management, 2FA and notification mails

This is a feature set added to an **existing, working** application. No project will be set
up from scratch; the existing structure, layers and patterns will be preserved.

## Project

- Root: this repository. Backend: `Nova-AI-Backend/`, frontend: `Nova-AI-Frontend/`.
- Backend: FastAPI + SQLAlchemy (async) + Alembic + PostgreSQL + Redis. Python 3.13.
- Frontend: React + TypeScript + Vite + Tailwind + Zustand + axios.
- Working branch: `email-verification`.

## Specification (binding)

What needs to be done is written **entirely** here:

> `docs/superpowers/specs/2026-12-28-email-verification-design.md`

This document is the output of a long design discussion with the user. The decisions in it
will **not be reopened**. The following decisions in particular are closed to debate; do not
change them as "something better":

- An unverified account **cannot sign in** (403 `EMAIL_NOT_VERIFIED`, no token is issued).
- Codes are **8 digits**, in Redis, HMAC-SHA256'd with `jwt_secret`, valid for 10 minutes,
  5 wrong attempts per code, single-use.
- Mail is sent with the **Brevo HTTP API** (`POST https://api.brevo.com/v3/smtp/email`, `httpx`).
  Do not use SMTP: ports 25/465/587 are closed on Render's free plan.
- On email change the code goes **only to the new address**; the old address receives a
  notification mail when the operation is done. A second confirmation from the old address
  will **not be requested**.
- 2FA is only a mail code (no TOTP/QR/backup codes) and requests a code only for
  **sign-in** and **account deletion**.
- The sign-in notification is sent on **every** successful sign-in, even if the IP is the same.
- The migration sets existing rows to `is_verified = true` (otherwise everyone gets locked out).

The items in the specification's "Left to the implementer" section are free to choose (file
names, mail text, screen layout, number of migrations).

## Roadmap

`PLAN.md` is split into phases and is **already prepared**. Do not re-plan, do not rewrite
`PLAN.md` from scratch; continue from the first phase whose status is not ✅.

## Commands

```bash
# Backend tests (from inside Nova-AI-Backend/)
python -m pytest -q
python -m pytest tests/test_auth.py -v

# Frontend build (from inside Nova-AI-Frontend/) — includes type checking
npm run build
```

The frontend has no test infrastructure; the acceptance criterion for frontend phases is that
`npm run build` passes without errors and that the changed screens are reviewed by hand. Do
**not set up** new test infrastructure (vitest, etc.); it is out of scope.

## Environment variables

New keys to be added to the `Nova-AI-Backend/env.example` file:

```
BREVO_API_KEY=
MAIL_FROM_EMAIL=noreply@nova-ai.app
MAIL_FROM_NAME=Nova AI
```

All three will have **defaults** in `app/config.py`; otherwise `Settings()` blows up in
existing environments and tests.

## Boundaries

- **Do not commit/push/deploy.** Leave the changes in the working tree.
- Do not send requests to the real Brevo. In tests the mail sender is injected as a FastAPI
  dependency and replaced with a fake sender.
- Do not touch the `is_blocked` / account suspension flow (sole exception: fixing the 403
  check in `lib/api.ts` to look at the value `error === "ACCOUNT_BLOCKED"` instead of the
  status code — this is in the specification and is mandatory).
- No deleting database data, no dropping tables. The migration only adds columns.

## Two prerequisites outside this work (not solvable with code, leave to the user)

1. If the `ENVIRONMENT` value on Render is `development`, mails in production are printed to
   the console and reach no one. Remind about this in the final report.
2. The `MAIL_FROM_EMAIL` address must be a verified sender in the Brevo panel, otherwise
   Brevo rejects the send. Remind about this in the final report.

## Release order (note for the user)

The frontend must be released **before** the backend. In the reverse order, the old frontend,
which does not recognize the new 403 `EMAIL_NOT_VERIFIED` response, shows it as the "your
account has been suspended" screen. State this in the final report.
