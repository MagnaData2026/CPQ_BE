from django.conf import settings


def get_client_ip(request) -> str | None:
    """Client IP, honouring only the configured number of trusted proxies.

    X-Forwarded-For is attacker-controlled up to the first trusted hop, so we take the
    entry that the Nth trusted proxy appended, never the left-most value.
    """
    proxies = getattr(settings, "TRUSTED_PROXY_COUNT", 0)
    if proxies:
        parts = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        if len(parts) >= proxies:
            return parts[-proxies]
    return request.META.get("REMOTE_ADDR")
