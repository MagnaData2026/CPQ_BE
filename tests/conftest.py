import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def staff(db, django_user_model):
    return django_user_model.objects.create_user("staff@example.com", "correct-horse-battery-1", is_staff=True)


@pytest.fixture
def api():
    from rest_framework.test import APIClient

    return APIClient()


@pytest.fixture
def csrf_api():
    """A client that enforces CSRF like a browser."""
    from rest_framework.test import APIClient

    return APIClient(enforce_csrf_checks=True)


@pytest.fixture
def tenant_a(db):
    from tests.factories import make_tenant

    return make_tenant("Acme", "owner@acme.test")


@pytest.fixture
def tenant_b(db):
    from tests.factories import make_tenant

    return make_tenant("Globex", "owner@globex.test")


@pytest.fixture
def login(api):
    def _login(user, client=None, **headers):
        c = client or api
        c.force_login(user)
        if headers:
            c.credentials(**headers)
        return c

    return _login
