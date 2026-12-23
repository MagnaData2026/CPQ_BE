# Security baseline (Phase 0)

Status: ✅ done and covered by a test · 🟡 configured, needs an AWS/infra decision · ⬜ planned (phase noted)

## Secrets
- ✅ No secret has a default in code. `DJANGO_SECRET_KEY` and `DATABASE_URL` are required; production refuses to boot without them (`tests/test_config.py`).
- ✅ Local: `.env` (git-ignored). Production/staging: `config/secrets.py` loads one JSON secret from AWS Secrets Manager (`AWS_SECRETS_MANAGER_SECRET_ID`) before settings are read. Explicit env vars win; malformed payloads are rejected and never echoed.
- 🟡 Give the ECS task role `secretsmanager:GetSecretValue` on that one secret only. Rotate the DB password with the RDS rotation Lambda.
- ⬜ KMS envelope encryption for mailbox OAuth tokens (Phase on mail connections).

## Transport and cookies
- ✅ HTTPS only in production: SSL redirect (health probes exempt), HSTS 1 year + subdomains + preload, `Secure`/`HttpOnly`/`SameSite=Lax` cookies with `__Secure-` prefixes, TLS to Postgres (`sslmode=require`).
- ✅ `SECURE_PROXY_SSL_HEADER` trusts the ALB's `X-Forwarded-Proto` only. Client IPs use `TRUSTED_PROXY_COUNT` (spoofed left-most `X-Forwarded-For` entries are ignored).
- 🟡 Security groups must allow the app port only from the ALB.

## Application
- ✅ CSRF on (session auth), `CSRF_TRUSTED_ORIGINS` allowlist. CORS is an explicit allowlist; `*` fails `check --deploy`.
- ✅ Headers: CSP (`default-src 'none'` for the API; admin/docs get a scoped policy), `X-Frame-Options: DENY`, nosniff, `Referrer-Policy`, COOP/CORP, `Permissions-Policy`, `Cache-Control: no-store`.
- ✅ DRF is deny-by-default (`IsAuthenticated`); only the two probes are public. One JSON error envelope; no stack traces leave the process; 500s carry only a correlation id.
- ✅ Rate limiting: DRF throttles on Redis (`THROTTLE_ANON`, `THROTTLE_USER`) and django-axes lockout on login (5 failures / 15 min per IP+username).
- ✅ Argon2id password hashing, 12 character minimum, Django's common-password validators.
- ✅ `DEBUG` is False everywhere except `config.settings.local`. Admin lives at `ADMIN_URL` (non-default path enforced by deploy check).
- ✅ API docs (`/api/docs`, `/api/schema`) are staff-only unless `API_DOCS_PUBLIC=true`.
- ✅ `ATOMIC_REQUESTS` is off on purpose: DRF would roll back audit rows written during error responses. Use `transaction.atomic` explicitly.
- ⬜ 2FA for admin (django-otp) and IP/VPN allowlist for `ADMIN_URL`: next phase, plus WAF rules at the ALB/CloudFront.
- ⬜ Tenant isolation (row-level scoping on every queryset, tests per model): Phase 1.

## Phase 1: identity and tenancy
- ✅ Signup/verify/reset never reveal whether an email has an account (same response; an existing owner gets an "already registered" email). Residual: response timing is not equalised.
- ✅ Email verification required before password login; Google login accepts only signature-verified ID tokens with `email_verified=true` and never auto-links to a different Google `sub`.
- ✅ Reset links: Django token bound to the password hash (single use, 1 hour). A reset logs out every existing session (session hash). Verification links are signed, 3 days, bound to the email address.
- ✅ Tokens are built inside the Celery worker; only the user id crosses the broker.
- ✅ Anonymous auth endpoints enforce CSRF (blocks login CSRF) and are throttled per IP; login additionally locks out via django-axes.
- ✅ Sliding session expiry: 8 hours idle (`SESSION_COOKIE_AGE` + `SESSION_SAVE_EVERY_REQUEST`), HttpOnly, SameSite=Lax, Secure in production.
- ✅ Tenant isolation, layered: `TenantMiddleware` resolves the tenant from the user's own memberships (spoofed `X-Company-ID` rejected and audited) → `IsTenantMember` / role permissions → `TenantScopedViewSetMixin` filters every queryset by tenant (fails closed) → object-level check → services re-check ownership. Cross-tenant ids return 404. `tests/test_tenant_isolation.py` covers each layer.
- ✅ All tenant tables must inherit `TenantOwnedModel` (non-null `company` FK).
- ✅ Django Admin: tenant models are Platform Super Admin only, even for staff who are granted model permissions. Tenant users are never `is_staff`.
- ✅ Audited: login, logout, failed login, lockout, signup, email verified, password reset requested/completed, Google login, member added/role changed/removed, tenant settings and status changes. Each row carries the tenant id.
- Known trade-off: inviting an email that already has an account returns a generic 400 to Owners/Admins (one company per user for now), which hints that the address is registered.
- ⬜ Admin 2FA + IP allowlist, per-account (not just per-IP) reset throttling, invitation consent flow for users who already belong to a company.

## Phase 2: mailbox connections (Gmail / Outlook)

- **Tokens at rest:** refresh and access tokens are encrypted with AWS KMS (`TOKEN_ENCRYPTION_BACKEND=kms`, `KMS_KEY_ID`). Each blob is bound by
  an encryption context (`company_id`, `connection_id`), so a ciphertext copied to another row or tenant will not decrypt. Production refuses to
  start without KMS. A local AES-256-GCM backend exists for dev/test only and is refused elsewhere.
- **Never reaches the browser:** serializers are explicit allowlists with no token, cursor or watch-secret fields; the Django Admin excludes the
  token columns entirely (not even ciphertext). Tests assert no token string appears in API responses, logs or audit rows.
- **OAuth:** state is signed, expires after 10 minutes, is bound to user and company, and is single use (nonce in the server session). PKCE (S256) on
  both providers. `redirect_uri` comes from `OAUTH_REDIRECT_URI` only (https enforced by deploy check cpq.E005); the client cannot supply one.
- **Least privilege:** Gmail `gmail.readonly` + `gmail.compose` (no modify/delete, no full `mail.google.com`); Graph `Mail.ReadWrite` (drafts),
  `Mail.Send`, `User.Read`, `offline_access`. The granted scopes are verified after the exchange; a shortfall rejects the connection.
- **Webhooks:** Gmail Pub/Sub pushes are verified as Google-signed OIDC JWTs for our audience and the configured service account. Outlook
  notifications are matched on subscription id and a per-subscription `clientState` secret (stored only as a SHA-256 hash, constant-time compared).
  Rejections are audited as `webhook.rejected`. Bodies are size-capped and processed asynchronously.
- **Revocation:** an admin can disconnect at any time. Local tokens are deleted immediately and unconditionally, even if the provider calls fail.
  Gmail: watch stopped and token revoked. Graph: subscription deleted; Microsoft has no per-app token revocation endpoint for delegated tokens,
  so the user can also remove the app at myaccount.microsoft.com.
- **Audit:** `mailbox.connected/disconnected/reauth_required/oauth_failed/watch_*` and `webhook.rejected` record ids and provider only, never email
  addresses, tokens or message content. Provider HTTP calls log method, host, path and status only.
- **Company-supplied OAuth apps:** each company enters its own Google/Microsoft client id and secret in the UI (admins only). The secret is
  encrypted with the same KMS/context scheme (bound to the company and provider), is write-only (never returned by any endpoint, not shown in
  Admin), and is locked while a mailbox is connected, because tokens are bound to the client that issued them. Changes are audited
  (`mailbox.provider_configured/removed`). The `GMAIL_*`/`MS_*` environment variables are only an optional platform-wide fallback.
  Gmail push needs a Pub/Sub topic in the OAuth client's own Google project, so mailboxes on a company's Google app are polled every 5 minutes.
- **Secrets Manager keys (production):** `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET`, `MS_TENANT`, `KMS_KEY_ID`,
  `GMAIL_PUBSUB_TOPIC`, `GMAIL_PUBSUB_AUDIENCE`, `GMAIL_PUBSUB_SERVICE_ACCOUNT`, `WEBHOOK_BASE_URL`, `OAUTH_REDIRECT_URI`,
  `MICROSOFT_LOGIN_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_ID`.
- **Sign in with Microsoft:** the ID token is verified against Microsoft's JWKS (audience, expiry, tenant-specific issuer). The `email` claim is not
  trusted to create or link an account unless Microsoft marks the domain verified (`xms_edov`) or it is a personal account; otherwise only the
  immutable tenant+object id is accepted (protects against the "nOAuth" account takeover).

## Supply chain
- ✅ CI: ruff, bandit, `pip-audit` (fails on known CVEs), `makemigrations --check`, tests on real Postgres + Redis with an 80% coverage gate, image build + Trivy scan.
- ✅ Dependabot for pip, Docker and Actions. `constraints.txt` pins the exact tree used in the image (`make lock`).
- ✅ Container runs as a non-root user, multi-stage, no secrets baked in.

## Before each production release
1. `python manage.py check --deploy --fail-level WARNING` passes with production settings.
2. `ADMIN_URL`, `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS` set to real values.
3. Sentry DSN and OTLP endpoint set; log group retention configured.
4. Migrations run as a separate one-off task before rolling the service.
