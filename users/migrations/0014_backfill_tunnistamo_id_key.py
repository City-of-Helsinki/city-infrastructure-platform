"""Sets id_key on Tunnistamo associations created before social-auth-core 6.

social_django 0020_backfill_id_keys only fills providers it knows or that SOCIAL_AUTH_OLD_ID_KEYS lists.
Databases that ran it before SOCIAL_AUTH_OLD_ID_KEYS was set keep an empty id_key on Tunnistamo rows, and
logging in with such a row fails. This migration fills them in and does nothing where 0020 already did.
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

PROVIDER = "tunnistamo"
ID_KEY = "sub"


def backfill_tunnistamo_id_key(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Sets id_key to "sub" on Tunnistamo associations that have no id_key.

    Args:
        apps (Apps): The historical app registry.
        schema_editor (BaseDatabaseSchemaEditor): The schema editor of the database being migrated.

    Returns:
        None
    """
    user_social_auth = apps.get_model("social_django", "UserSocialAuth")
    user_social_auth.objects.using(schema_editor.connection.alias).filter(provider=PROVIDER, id_key="").update(
        id_key=ID_KEY
    )


class Migration(migrations.Migration):
    """Backfills id_key on Tunnistamo associations after social_django 0020."""

    dependencies = [
        ("users", "0013_copy_existing_sessions"),
        ("social_django", "0020_backfill_id_keys"),
    ]

    operations = [migrations.RunPython(backfill_tunnistamo_id_key, migrations.RunPython.noop)]
