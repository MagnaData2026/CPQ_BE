# Quoteline backend (`cpq_be`)

Django 5.2 + DRF API for the multi-tenant AI email quote-to-order platform. Django Admin is the internal super-admin panel.

**Status: Phase 1 (auth, tenants, Free Plan) on top of the Phase 0 security baseline.** Mailboxes, RFQs and quotes start in Phase 2.

## Run locally
```bash
make install                  # python 3.13 venv + dependencies
cp .env.example .env          # then set DJANGO_SECRET_KEY (see the comment in the file)
createdb cpq                  # Postgres, Redis must be running
make migrate
.venv/bin/python manage.py createsuperuser
make run                      # http://localhost:8000
make worker                   # Celery worker (separate terminal)
```
Or `docker compose up` for Postgres (pgvector), Redis, web, worker and beat.

| URL | What |
|---|---|
| `/healthz` | liveness (no dependencies) |
| `/readyz` | readiness: database + cache, 503 on failure |
| `/api/docs/`, `/api/redoc/`, `/api/schema/` | OpenAPI (open in DEBUG, otherwise staff only) |
| `/<ADMIN_URL>` | Django Admin |

## API (Phase 1), all under `/api/v1/`
Session cookie auth. Call `GET auth/csrf/` first and send the token as `X-CSRFToken` on every POST/PATCH/DELETE.

| Endpoint | Who |
|---|---|
| `auth/signup/` · `auth/verify-email/` · `auth/resend-verification/` | public (throttled, never reveal whether an email exists) |
| `auth/login/` · `auth/logout/` · `auth/me/` · `auth/google/` | public / any user |
| `auth/password-reset/` · `auth/password-reset/confirm/` | public (1 hour, single-use link) |
| `plans/` | public price list |
| `tenant/` (GET, PATCH) · `tenant/entitlements/` | any member; PATCH needs Owner/Admin |
| `tenant/members/` (list, invite, PATCH role/active, DELETE) | list: any member; changes: Owner/Admin |

Roles: Platform Super Admin (Django superuser, admin only) · Tenant Owner · Tenant Admin · Sales Representative · Read-Only User.
A user with several companies sends `X-Company-ID`; the id is honoured only if it is one of their own active memberships.
Plan limits are rows in the `Plan` table (blank = unlimited), edited in Django Admin. Free Plan: 1 user, **30** quotes/week, 1 mailbox, 1 template, 100 products, 1 follow-up per quote.

## Mailbox API (Phase 2), under `/api/v1/`

| Endpoint | Who | Purpose |
|---|---|---|
| `GET mailboxes/`, `GET mailboxes/{id}/` | any member | connection status (no token data) |
| `GET mailboxes/providers/`, `PUT/DELETE mailboxes/providers/{provider}/` | admin+ | the company's own Google/Microsoft OAuth app (secret is write-only) |
| `POST mailboxes/oauth/start/` `{provider}` | admin+ | returns `authorization_url` for `gmail` or `outlook` |
| `POST mailboxes/oauth/callback/` `{state, code}` or `{state, error}` | admin+ | frontend `/connect-email/callback` posts here |
| `POST mailboxes/{id}/disconnect/`, `POST mailboxes/{id}/sync/` | admin+ | revoke and delete tokens / queue a sync |
| `POST webhooks/gmail/`, `webhooks/outlook/`, `webhooks/outlook/lifecycle/` | providers | signed push notifications |
| `POST auth/microsoft/` `{id_token}` | public | sign in with Microsoft (Google: `auth/google/`) |

Add the redirect URI `OAUTH_REDIRECT_URI` (default `$FRONTEND_URL/connect-email/callback`) to the Google and Entra app registrations. Providers
live in `apps/mailboxes/providers/` behind the `MailProvider` interface; Phase 3 listens to `apps.mailboxes.signals.new_messages_discovered`.

## AI quoting

| Endpoint | Who | Purpose |
|---|---|---|
| `products/` (+ `products/import/` with `{csv}`) | read: member; write: sales+ | item list with `price` (list) and `min_price` |
| `inbox/{id}/draft-quote/` (POST, GET) | sales+ / member | queue an AI draft from an email, and poll its result |
| `inbox/{id}/conversation/` | member | the whole email thread, read live from the mailbox |
| `quotes/{id}/ai-notes/` | sales+ | what to check on an AI draft (never emailed) |

Set `OPENROUTER_API_KEY` (and optionally `OPENROUTER_MODEL`) for web and worker. Automatic drafting of new mail is off until
switched on in the quote settings. Drafts are never sent automatically.

The model reads the email, matches items and writes the reply to a price objection. It is never given prices or costs.
`apps/ai/services.py` sets prices: list price by default; a customer's figure is accepted down to `min_price`; below that
the quote uses `min_price`. A reply asking for a cheaper price with no figure moves the price halfway to `min_price`. An item without `min_price` is never discounted. Attachments are not read.

## Follow-ups

`followups/` lists one reminder per sent quote, due 3 days after sending; `{id}/pause|resume|cancel|draft|send/` act on it.
Beat drafts due reminders (`run-followups`); only a person sends them. A reply from the customer stops the reminder.

## Quality gates
`make test` · `make lint` (ruff + bandit) · `make audit` (pip-audit) · `make check` (migrations). CI runs all of them plus an image scan.

## Layout
```
config/            settings/{base,local,test,staging,production}.py, celery.py, secrets.py, urls.py
apps/core/         middleware, security events, health, error envelope, telemetry, Celery signals
apps/accounts/     custom email-login User (set early: changing AUTH_USER_MODEL later is painful)
docs/              SECURITY.md (checklist), INCIDENT_LOGGING.md (strategy + runbook)
```

## Production processes

Run three processes from the same image and env file: web (`gunicorn config.wsgi`), a worker (`celery -A config worker -l info`) and
**one** beat (`celery -A config beat -l info`). Without the worker, emails are never sent; without beat, mailbox polling and watch renewals never run.
Celery's broker must be a **non-cluster** Redis (or SQS): on a cluster-mode Redis the queue fails with "Keys in request don't hash to the same slot".
Set `CELERY_BROKER_URL` to a separate Redis when `REDIS_URL` is a cluster (the cache and sessions work fine on a cluster).

## Environments
`manage.py` defaults to `config.settings.local`; `wsgi`, `asgi` and Celery default to **production** so a missing variable fails closed. Staging = production settings with `APP_ENV=staging`.
Production reads secrets from AWS Secrets Manager (`AWS_SECRETS_MANAGER_SECRET_ID`). See `docs/SECURITY.md`.

## Conventions for later phases
- Every new model gets its migration, admin registration, tests and OpenAPI annotations in the same change.
- Every queryset on tenant data is scoped by company (Phase 1 adds a manager that enforces it).
- Use `transaction.atomic` explicitly; `ATOMIC_REQUESTS` is off by design.
- Emit security-relevant actions with `log_security_event`.
# CPQ_BE
