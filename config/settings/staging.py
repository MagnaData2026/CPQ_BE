"""Staging mirrors production exactly; only labels and (optionally) public API docs differ."""

import os

os.environ.setdefault("APP_ENV", "staging")

from .production import *  # noqa: E402,F401,F403
