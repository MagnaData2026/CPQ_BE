import os

from celery import Celery

# Safe default: anything that forgets to set the module gets production rules.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")

app = Celery("cpq")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
