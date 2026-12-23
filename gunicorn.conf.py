import multiprocessing
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
workers = int(os.environ.get("WEB_CONCURRENCY", multiprocessing.cpu_count() * 2 + 1))
worker_tmp_dir = "/dev/shm"  # noqa: S108 - recommended by gunicorn for containers
timeout = 60
graceful_timeout = 30
keepalive = 75  # longer than the ALB idle timeout (60s)
accesslog = None  # access lines come from RequestLoggingMiddleware (structured, with correlation id)
errorlog = "-"
forwarded_allow_ips = os.environ.get("GUNICORN_FORWARDED_ALLOW_IPS", "*")  # network access is limited to the ALB by security groups


def post_fork(server, worker):
    # OpenTelemetry providers must be created after fork, once per worker.
    import django

    django.setup()
    from apps.core.telemetry import setup_telemetry

    setup_telemetry()
