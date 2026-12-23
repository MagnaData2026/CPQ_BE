from django.db import migrations


def seed(apps, schema_editor):
    Plan = apps.get_model("tenants", "Plan")
    Plan.objects.get_or_create(
        code="free",
        defaults={
            "name": "Free",
            "description": "Everything you need to start quoting from email.",
            "max_users": 1,
            "quotes_per_week": 30,
            "max_mailboxes": 1,
            "max_quote_templates": 1,
            "max_products": 100,
            "followup_reminders_per_quote": 1,
        },
    )


class Migration(migrations.Migration):
    dependencies = [("tenants", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
