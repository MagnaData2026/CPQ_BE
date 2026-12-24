"""Queue helpers. A broker outage must never turn a successful request into a 500."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def enqueue(task, *args, **kwargs) -> bool:
    """Queue a Celery task. On failure, log an error (task name only, never arguments) and return False."""
    try:
        task.delay(*args, **kwargs)
    except Exception:
        logger.exception("Could not queue task %s; the broker may be down", getattr(task, "name", repr(task)))
        return False
    return True
