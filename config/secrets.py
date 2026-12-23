"""Load configuration secrets from AWS Secrets Manager into the process environment.

Used by the staging and production settings modules *before* the base settings
read the environment. Nothing is ever written to disk or logged.

The secret must be a JSON object of ``{"ENV_VAR_NAME": "value"}`` pairs, for example::

    {"DJANGO_SECRET_KEY": "...", "DATABASE_URL": "postgres://...", "REDIS_URL": "rediss://..."}

Variables that are already set in the environment are left alone, so an explicit
override (for example from an ECS task definition) always wins.
"""

from __future__ import annotations

import json
import os
import re

_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


def load_aws_secrets(environ: dict | None = None, client=None) -> list[str]:
    """Return the names of the variables that were loaded."""
    environ = os.environ if environ is None else environ
    secret_id = environ.get("AWS_SECRETS_MANAGER_SECRET_ID")
    if not secret_id:
        return []

    if client is None:
        import boto3

        client = boto3.client("secretsmanager", region_name=environ.get("AWS_REGION") or environ.get("AWS_DEFAULT_REGION"))

    raw = client.get_secret_value(SecretId=secret_id).get("SecretString")
    if not raw:
        raise RuntimeError("Secrets Manager secret has no SecretString")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:  # never include the payload in the message
        raise RuntimeError("Secrets Manager secret is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Secrets Manager secret must be a JSON object")

    loaded = []
    for name, value in payload.items():
        if not _NAME.match(str(name)) or not isinstance(value, (str, int, float, bool)):
            raise RuntimeError(f"Invalid secret key name or value type for {name!r}")
        if name not in environ:
            environ[name] = str(value)
            loaded.append(name)
    return loaded
