# Security incident logging strategy

## Two sinks, one call
Everything goes through `apps.core.security.log_security_event(...)`:
1. **Structured log line** on the `security` logger (JSON on stdout, shipped to CloudWatch by the ECS `awslogs` driver). This is the real-time channel.
2. **Append-only `SecurityEvent` row** in Postgres, viewable read-only in Django Admin. This is the durable, queryable trail. Rows are purged after `SECURITY_EVENT_RETENTION_DAYS` (default 400) by a daily Celery beat task. Ship CloudWatch logs to S3 (Object Lock) if you need a longer immutable archive.

Recording never raises: a database failure is logged and the request carries on.

## What is recorded
| event_type | severity | trigger |
|---|---|---|
| `auth.login_success` / `auth.logout` | info | Django auth signals |
| `auth.login_failed` | warning | failed credentials (attempted identifier only, never the password) |
| `auth.account_locked` | **critical** | django-axes lockout |
| `api.rate_limited` | warning | DRF throttle (429) |
| `api.permission_denied` | warning | DRF 403 |
| `http.csrf_failure` | warning | CSRF rejection |
| `app.unhandled_error` | **critical** | uncaught exception |

Each carries: UTC time, IP (proxy-aware), user agent, method, path (no query string), actor, correlation id, small JSON `detail`.
**Never logged:** passwords, tokens, cookies, request bodies, query strings, email content.

## Correlation
Every request gets an `X-Request-ID` (accepted from the ALB only if well-formed, otherwise generated). It appears in every log line, the response header, error envelopes, Sentry tags, the active OpenTelemetry span and Celery task logs, so one id ties together a user report, a log search and a trace.

## Alerting (CloudWatch metric filters → SNS), to create with Terraform
- `severity = "critical"` on logger `security`: page immediately.
- 10+ `auth.login_failed` from one IP in 5 min: notify.
- Any `app.unhandled_error` spike over baseline: notify (Sentry also alerts).

## Response runbook (first hour)
1. Find the id from the user report or alert; search CloudWatch Logs Insights: `fields @timestamp, event_type, ip, path | filter correlation_id = "<id>"`.
2. In Admin → Security events, filter by IP/identifier to see the sequence.
3. Contain: lock the account (Admin → Users → untick active), block the IP at WAF, rotate affected secrets in Secrets Manager and redeploy.
4. Record timeline and root cause; add a test for the gap.
