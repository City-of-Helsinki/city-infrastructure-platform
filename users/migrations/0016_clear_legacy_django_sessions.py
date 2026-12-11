"""Deletes the expired sessions left in django_session after sessions moved to users_usersession.

Sessions are stored in ``users.UserSession`` since migration 0013, which copied the sessions but kept the originals.
``clearsessions`` no longer cleans django_session, so its rows would stay forever. They can hold personal data, such
as the OIDC id token with the user's name and email, which user anonymization does not reach.

Only expired rows are deleted, as ``clearsessions`` did before. A session that is still valid is never touched, so a
rollback to code that reads django_session can't log anyone out. Rows that were still valid when this migration ran
expire later and can be removed with the same query from the shell.
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.utils import timezone


def delete_expired_legacy_sessions(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Deletes the expired rows of django_session.

    Args:
        apps (Apps): The historical app registry.
        schema_editor (BaseDatabaseSchemaEditor): The schema editor.
    """
    apps.get_model("sessions", "Session").objects.filter(expire_date__lt=timezone.now()).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("sessions", "0001_initial"),
        ("users", "0015_user_anonymization"),
    ]

    operations = [
        migrations.RunPython(delete_expired_legacy_sessions, migrations.RunPython.noop),
    ]
