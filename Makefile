PY=.venv/bin/python
.PHONY: install run migrate test lint audit check lock
install: ; python3.13 -m venv .venv && .venv/bin/pip install -r requirements/dev.txt
run: ; $(PY) manage.py runserver
migrate: ; $(PY) manage.py migrate
test: ; .venv/bin/pytest --cov=apps --cov-report=term-missing
lint: ; .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/bandit -q -r apps config
audit: ; .venv/bin/pip-audit -r requirements/prod.txt
check: ; $(PY) manage.py makemigrations --check --dry-run
lock: ; .venv/bin/pip freeze --exclude-editable > constraints.txt
worker: ; DJANGO_SETTINGS_MODULE=config.settings.local .venv/bin/celery -A config worker -l info
beat: ; DJANGO_SETTINGS_MODULE=config.settings.local .venv/bin/celery -A config beat -l info
