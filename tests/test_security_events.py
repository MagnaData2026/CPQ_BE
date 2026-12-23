import pytest
from django.test import override_settings

from apps.core.models import SecurityEvent
from apps.core.net import get_client_ip


@pytest.mark.django_db
def test_login_success_and_failure_recorded(client, staff):
    client.post("/admin/login/", {"username": "staff@example.com", "password": "wrong-password"})
    assert SecurityEvent.objects.filter(event_type="auth.login_failed", actor_identifier="staff@example.com").exists()
    client.force_login(staff)
    assert SecurityEvent.objects.filter(event_type="auth.login_success", actor=staff).exists()


@pytest.mark.django_db
def test_failed_login_never_stores_password(client, staff):
    client.post("/admin/login/", {"username": "staff@example.com", "password": "hunter2-hunter2"})
    for e in SecurityEvent.objects.all():
        assert "hunter2" not in str(e.detail) + e.actor_identifier + e.path


@pytest.mark.django_db
def test_lockout_after_repeated_failures(client, staff):
    for _ in range(6):
        client.post("/admin/login/", {"username": "staff@example.com", "password": "nope-nope-nope"}, REMOTE_ADDR="9.9.9.9")
    r = client.post("/admin/login/", {"username": "staff@example.com", "password": "correct-horse-battery-1"}, REMOTE_ADDR="9.9.9.9")
    assert r.status_code == 429  # locked out even with the right password
    assert SecurityEvent.objects.filter(event_type="auth.account_locked").exists()


@pytest.mark.django_db
def test_security_event_is_append_only():
    e = SecurityEvent.objects.create(event_type="x")
    e.event_type = "y"
    with pytest.raises(PermissionError):
        e.save()


@pytest.mark.django_db
def test_security_events_are_read_only_in_admin(client, django_user_model):
    su = django_user_model.objects.create_superuser("root@example.com", "correct-horse-battery-1")
    client.force_login(su)
    assert client.get("/admin/core/securityevent/").status_code == 200
    assert client.get("/admin/core/securityevent/add/").status_code == 403


@pytest.mark.django_db
def test_retention_task_purges_old_events(settings):
    from datetime import timedelta

    from django.utils import timezone

    from apps.core.tasks import purge_old_security_events

    old = SecurityEvent.objects.create(event_type="old")
    SecurityEvent.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=settings.SECURITY_EVENT_RETENTION_DAYS + 1))
    SecurityEvent.objects.create(event_type="new")
    assert purge_old_security_events() == 1
    assert list(SecurityEvent.objects.values_list("event_type", flat=True)) == ["new"]


def test_client_ip_ignores_spoofed_forwarded_for_when_no_proxy(rf):
    req = rf.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6", REMOTE_ADDR="10.0.0.5")
    assert get_client_ip(req) == "10.0.0.5"


@override_settings(TRUSTED_PROXY_COUNT=1)
def test_client_ip_uses_proxy_appended_entry(rf):
    req = rf.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6, 203.0.113.9", REMOTE_ADDR="10.0.0.5")
    assert get_client_ip(req) == "203.0.113.9"  # attacker-supplied left entry is ignored
