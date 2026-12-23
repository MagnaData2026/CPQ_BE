import sentry_sdk

_SENSITIVE_HEADERS = {"authorization", "cookie", "x-csrftoken", "x-api-key", "proxy-authorization"}


def _scrub(event, hint):
    request = event.get("request") or {}
    headers = request.get("headers")
    if isinstance(headers, dict):
        request["headers"] = {k: ("[Filtered]" if k.lower() in _SENSITIVE_HEADERS else v) for k, v in headers.items()}
    request.pop("cookies", None)
    request.pop("data", None)  # request bodies can hold PII, tokens and customer emails
    return event


def init_sentry(dsn: str, environment: str, release: str, traces_sample_rate: float) -> None:
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release,
        traces_sample_rate=traces_sample_rate,
        send_default_pii=False,
        before_send=_scrub,
    )
