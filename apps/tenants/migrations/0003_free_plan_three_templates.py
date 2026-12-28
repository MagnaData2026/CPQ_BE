from django.db import migrations


def set_limit(apps, schema_editor):
    # Only move the seeded value, so a limit changed by hand in the admin is left alone.
    apps.get_model("tenants", "Plan").objects.filter(code="free", max_quote_templates=1).update(max_quote_templates=3)


class Migration(migrations.Migration):
    dependencies = [("tenants", "0002_seed_free_plan")]
    operations = [migrations.RunPython(set_limit, migrations.RunPython.noop)]
