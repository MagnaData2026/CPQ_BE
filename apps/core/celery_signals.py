"""Carry the correlation id from the web request into the Celery tasks it enqueues."""

from celery.signals import before_task_publish, task_postrun, task_prerun

from .context import get_correlation_id, new_correlation_id, reset_correlation_id, sanitize, set_correlation_id

_tokens: dict[str, object] = {}


@before_task_publish.connect
def _publish(headers=None, **kwargs):
    cid = get_correlation_id()
    if headers is not None and cid != "-":
        headers["correlation_id_ctx"] = cid


@task_prerun.connect
def _prerun(task_id=None, task=None, **kwargs):
    cid = sanitize(getattr(task.request, "correlation_id_ctx", None)) or new_correlation_id()
    _tokens[task_id] = set_correlation_id(cid)


@task_postrun.connect
def _postrun(task_id=None, **kwargs):
    token = _tokens.pop(task_id, None)
    if token is not None:
        reset_correlation_id(token)
