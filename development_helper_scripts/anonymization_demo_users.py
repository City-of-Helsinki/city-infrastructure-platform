"""Creates or deletes local demo users for trying out the anonymization of deactivated users (LIIK-372).

The script uses the test factories and creates these inactive users, each with personal data:
    * ``demo372-local``: a local user deactivated 10 years and 1 day ago. It also has a group, an API token, a
      session, axes login records with an IP address, an audit log entry and an admin log entry where it is the
      actor (with an IP address), and admin log entries about it. The anonymization selects it.
    * ``demo372-ad``: an AD user (a "tunnistamo" social auth row, username derived from its uuid) deactivated
      10 years and 1 day ago. The anonymization selects it, and gives it a new uuid and username.
    * ``demo372-almost``: deactivated 10 years minus 1 day ago. The 10-year rule does not select it yet.
    * ``demo372-recent``: deactivated 6 months ago. The admin action lists it as skipped.
    * ``demo372-no-status``: inactive without a deactivation time. The run log counts it among the inactive users
      without a deactivation time, the admin user list shows it with the deactivation time filter, and it can only
      be anonymized from the shell.

The users have fixed ids, which anonymization does not change, so ``--delete`` finds them also after they have been
anonymized. Running the script again first deletes the earlier demo users, so it always starts from the same state.
The anonymization run log entries are not deleted: they are the audit trail, and the admin lists them as read-only.
Because the ids are fixed, run log entries from before a reset point to the recreated demo users, which are not
anonymized. Look at the latest run only.

If a user with a demo username already exists under another id, for example created by hand, the script refuses to
run instead of taking that user over.

The script refuses to run unless ``settings.DEBUG`` is on, so it cannot write to a shared or production database
by accident.

Usage (from the repository root):
    python development_helper_scripts/anonymization_demo_users.py            # create the demo users
    python development_helper_scripts/anonymization_demo_users.py --delete   # delete the demo users

Then for example:
    python manage.py anonymize_deactivated_users --dry-run
    python manage.py anonymize_deactivated_users

Local development only.
"""

import argparse
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cityinfra.settings")

import django  # noqa: E402

django.setup()

from auditlog.models import LogEntry  # noqa: E402
from axes.models import AccessAttempt, AccessFailureLog, AccessLog  # noqa: E402
from dateutil.relativedelta import relativedelta  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.admin.models import CHANGE, LogEntry as AdminLogEntry  # noqa: E402
from django.contrib.auth.models import Group  # noqa: E402
from django.contrib.contenttypes.models import ContentType  # noqa: E402
from django.db import transaction  # noqa: E402
from django.db.models import Q  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402
from helusers.utils import uuid_to_username  # noqa: E402
from rest_framework.authtoken.models import Token  # noqa: E402
from social_django.models import UserSocialAuth  # noqa: E402

from traffic_control.tests.factories import UserDeactivationStatusFactory, UserFactory  # noqa: E402
from users.models import User, UserDeactivationStatus, UserSession  # noqa: E402
from users.utils import get_system_user  # noqa: E402

TAG = "LOCAL_DEMO_LIIK_372"
USERNAME_PREFIX = "demo372-"
# Fixed ids, so the users are found also after anonymization has replaced their username and uuid
ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "liik-372.anonymization-demo.local")
DEMO_IP_ADDRESS = "192.0.2.10"
DEMO_GROUP_NAME = f"{USERNAME_PREFIX}editors"

ELIGIBLE = relativedelta(years=10, days=1)
ALMOST_ELIGIBLE = relativedelta(years=10, days=-1)
RECENT = relativedelta(months=6)

# Demo user name: (deactivation age, or None for no deactivation time; expected outcome)
DEMO_USERS: dict[str, tuple[Optional[relativedelta], str]] = {
    "local": (ELIGIBLE, "anonymized by the command and the admin action"),
    "ad": (ELIGIBLE, "anonymized by the command and the admin action, gets a new uuid and username"),
    "almost": (ALMOST_ELIGIBLE, "not selected yet, the admin action lists it as skipped"),
    "recent": (RECENT, "not selected, the admin action lists it as skipped"),
    "no-status": (None, "shown by the user list's deactivation time filter, anonymize it from the shell"),
}


def demo_user_id(name: str) -> uuid.UUID:
    """Returns the fixed id of a demo user.

    Args:
        name (str): Name of the demo user, a key of ``DEMO_USERS``.

    Returns:
        uuid.UUID: The user id.
    """
    return uuid.uuid5(ID_NAMESPACE, name)


def _demo_user_ids() -> list[uuid.UUID]:
    """Returns the ids of all demo users.

    Returns:
        list[uuid.UUID]: The user ids.
    """
    return [demo_user_id(name) for name in DEMO_USERS]


def _demo_usernames() -> list[str]:
    """Returns the usernames the demo users are created with.

    Returns:
        list[str]: The usernames.
    """
    return [_demo_username(name) for name in DEMO_USERS]


def _demo_username(name: str) -> str:
    """Returns the username of a demo user. The AD user gets the username helusers derives from its uuid.

    Args:
        name (str): Name of the demo user.

    Returns:
        str: The username.
    """
    return uuid_to_username(_demo_ad_uuid(name)) if name == "ad" else f"{USERNAME_PREFIX}{name}"


def _demo_ad_uuid(name: str) -> uuid.UUID:
    """Returns the fixed uuid (AD object id) of a demo user.

    Args:
        name (str): Name of the demo user.

    Returns:
        uuid.UUID: The uuid.
    """
    return uuid.uuid5(ID_NAMESPACE, f"{name}-ad-object")


def _check_no_foreign_demo_usernames() -> None:
    """Checks that no other user has the username of a demo user.

    UserFactory gets an existing user by username, so it would take over such a user. The demo data would then be
    attached to that user, and ``--delete`` would not find it.

    Raises:
        ValueError: If a user other than a demo user has a demo username.
    """
    foreign = list(
        User.objects.filter(username__in=_demo_usernames())
        .exclude(pk__in=_demo_user_ids())
        .values_list("username", flat=True)
    )
    if foreign:
        raise ValueError(
            f"Refusing to create the demo users: these usernames belong to other users: {', '.join(sorted(foreign))}"
        )


def _create_user(name: str, deactivated_ago: Optional[relativedelta], now: datetime) -> User:
    """Creates an inactive demo user with personal data and the deactivation time.

    Args:
        name (str): Name of the demo user.
        deactivated_ago (Optional[relativedelta]): How long ago the user was deactivated, or None for no deactivation
            time.
        now (datetime): Current time.

    Returns:
        User: The created user.
    """
    user = UserFactory(
        id=demo_user_id(name),
        uuid=_demo_ad_uuid(name),
        username=_demo_username(name),
        first_name="Demo",
        last_name=f"Käyttäjä {name}",
        email=f"{USERNAME_PREFIX}{name}@example.com",
        department_name="Demo department",
        additional_information=TAG,
        is_active=False,
        last_login=now - (deactivated_ago or ELIGIBLE) - relativedelta(days=180),
    )
    if deactivated_ago is not None:
        deactivated_at = now - deactivated_ago
        UserDeactivationStatusFactory(
            user=user,
            deactivated_at=deactivated_at,
            one_month_email_sent_at=deactivated_at - relativedelta(days=30),
            one_week_email_sent_at=deactivated_at - relativedelta(days=7),
            one_day_email_sent_at=deactivated_at - relativedelta(days=1),
        )
    return user


def _add_ad_identity(user: User) -> None:
    """Adds the social auth row that makes the user an AD user.

    Args:
        user (User): The AD demo user.
    """
    UserSocialAuth.objects.create(
        user=user, provider="tunnistamo", uid=str(user.uuid), extra_data={"email": user.email, "demo": TAG}
    )


def _add_login_traces(user: User, now: datetime) -> None:
    """Adds a group, an API token, a session and axes login records with an IP address to the user.

    Args:
        user (User): The demo user.
        now (datetime): Current time.
    """
    group, _created = Group.objects.get_or_create(name=DEMO_GROUP_NAME)
    user.groups.add(group)
    Token.objects.create(user=user)
    UserSession.objects.create(
        session_key=uuid.uuid4().hex, session_data="", expire_date=now - relativedelta(years=10), user=user
    )
    common = {
        # axes stores get_username(), which is the email for the AD user's helusers-generated username
        "username": user.get_username(),
        "ip_address": DEMO_IP_ADDRESS,
        "user_agent": "Demo browser",
        "path_info": "/admin/login/",
    }
    AccessAttempt.objects.create(get_data="", post_data="", failures_since_start=1, **common)
    AccessFailureLog.objects.create(**common)
    AccessLog.objects.create(**common)


def _add_log_entries(user: User) -> None:
    """Adds an audit log entry and an admin log entry where the user is the actor, and admin log entries about it.

    The entries where the user is the actor are about the demo group. They stay and keep pointing to the anonymized
    user, so the change history stays, and only the actor email and IP data are removed.

    Args:
        user (User): The demo user.
    """
    group = Group.objects.get(name=DEMO_GROUP_NAME)
    entry = LogEntry.objects.create(
        content_type=ContentType.objects.get_for_model(Group),
        object_pk=str(group.pk),
        object_repr=group.name,
        action=LogEntry.Action.UPDATE,
        changes={"name": ["editors", group.name]},
        actor=user,
        remote_addr=DEMO_IP_ADDRESS,
        remote_port=54321,
        additional_data={"demo": TAG},
    )
    # Entries written before the actor email was dropped still hold it, see users.audit_log.drop_audit_log_actor_email
    LogEntry.objects.filter(pk=entry.pk).update(actor_email=user.email)
    AdminLogEntry.objects.create(
        user=user,
        content_type=ContentType.objects.get_for_model(Group),
        object_id=str(group.pk),
        object_repr=group.name,
        action_flag=CHANGE,
        change_message="Changed name.",
    )
    for actor in (get_system_user(), user):
        AdminLogEntry.objects.create(
            user=actor,
            content_type=ContentType.objects.get_for_model(User),
            object_id=str(user.pk),
            object_repr=str(user),
            action_flag=CHANGE,
            change_message=f"Changed email of {user.email}",
        )


def _print_summary() -> None:
    """Prints the demo users with their expected outcome and admin link, and the commands to try."""
    print("Created demo users:")
    for name, (_deactivated_ago, outcome) in DEMO_USERS.items():
        url = reverse("admin:users_user_change", args=[demo_user_id(name)])
        print(f"  {name:<10} {demo_user_id(name)}  {outcome}")
        print(f"             {url}")
    print()
    print("Try for example:")
    print("  python manage.py anonymize_deactivated_users --dry-run")
    print("  python manage.py anonymize_deactivated_users")
    print('  or the "Anonymize selected users" action on the user list, after searching for "demo372"')
    print(f"Anonymization run log: {reverse('admin:users_useranonymizationrun_changelist')}")


@transaction.atomic
def create_demo_users() -> list[User]:
    """Deletes earlier demo users and creates them again, and prints a summary.

    Returns:
        list[User]: The created users.

    Raises:
        ValueError: If a user other than a demo user has a demo username.
    """
    _check_no_foreign_demo_usernames()
    delete_demo_users(verbose=False)
    now = timezone.now()
    users = []
    for name, (deactivated_ago, _outcome) in DEMO_USERS.items():
        user = _create_user(name, deactivated_ago, now)
        if name == "ad":
            _add_ad_identity(user)
        if name in ("local", "ad"):
            _add_login_traces(user, now)
            _add_log_entries(user)
        users.append(user)
    _print_summary()
    return users


@transaction.atomic
def delete_demo_users(verbose: bool = True) -> None:
    """Deletes the demo users and the data created with them, also after they have been anonymized.

    Deleting a user also deletes its deactivation status, token, sessions, social auth rows and admin log entries.
    The axes records and log entries are not linked to the user, so they are deleted separately. auditlog logs both
    the users and their deactivation statuses, and a status uses its user's id as its primary key.

    Args:
        verbose (bool): If True, print the deletion counts.
    """
    user_ids = _demo_user_ids()
    logged_content_types = ContentType.objects.get_for_models(User, UserDeactivationStatus).values()
    usernames = list(User.objects.filter(pk__in=user_ids).values_list("username", flat=True))
    # Users are deleted first, because auditlog logs their deletion
    deleted = {
        "users": User.objects.filter(pk__in=user_ids).delete()[1].get(User._meta.label, 0),
        "audit log entries": LogEntry.objects.filter(
            Q(additional_data__demo=TAG)
            | Q(content_type__in=logged_content_types, object_pk__in=[str(pk) for pk in user_ids])
        ).delete()[0],
        "admin log entries": AdminLogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(User), object_id__in=[str(pk) for pk in user_ids]
        ).delete()[0],
        "axes records": sum(
            model.objects.filter(Q(username__startswith=USERNAME_PREFIX) | Q(username__in=usernames)).delete()[0]
            for model in (AccessAttempt, AccessFailureLog, AccessLog)
        ),
        "groups": Group.objects.filter(name=DEMO_GROUP_NAME).delete()[0],
    }
    if verbose:
        for label, count in deleted.items():
            print(f"{label}: {count} deleted")


def main() -> None:
    """Parses the command line arguments and creates or deletes the demo users."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--delete", action="store_true", help="delete the demo users instead of creating them")
    args = parser.parse_args()
    if not settings.DEBUG:
        parser.exit(1, "Refusing to run: settings.DEBUG is off, this script is for local development only.\n")
    if args.delete:
        delete_demo_users()
        return
    try:
        create_demo_users()
    except ValueError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
