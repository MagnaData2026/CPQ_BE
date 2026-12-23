import pytest
from django.db import IntegrityError


@pytest.mark.django_db
def test_email_normalised_and_unique(django_user_model):
    u = django_user_model.objects.create_user("  Mixed@Example.COM ", "correct-horse-battery-1")
    assert u.email == "mixed@example.com"
    assert u.check_password("correct-horse-battery-1") and u.password.startswith(("md5", "argon2", "pbkdf2"))
    with pytest.raises(IntegrityError):
        django_user_model.objects.create_user("mixed@example.com", "x" * 14)


@pytest.mark.django_db
def test_superuser_flags(django_user_model):
    su = django_user_model.objects.create_superuser("a@b.co", "correct-horse-battery-1")
    assert su.is_staff and su.is_superuser
    with pytest.raises(ValueError):
        django_user_model.objects.create_superuser("c@d.co", "x", is_staff=False)
