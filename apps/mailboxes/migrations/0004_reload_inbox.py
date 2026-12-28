from django.db import migrations


def reload_inbox(apps, schema_editor):
    """The first-load window grew to 30 days: make every mailbox list recent mail again on its next sync."""
    apps.get_model("mailboxes", "MailboxConnection").objects.update(inbox_backfilled_at=None)


class Migration(migrations.Migration):
    dependencies = [("mailboxes", "0003_inbox_messages")]
    operations = [migrations.RunPython(reload_inbox, migrations.RunPython.noop)]
