"""Tests for the anonymization demo users script (development_helper_scripts/anonymization_demo_users.py)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from auditlog.models import LogEntry
from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from django.contrib.admin.models import LogEntry as AdminLogEntry
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from pytest_django.fixtures import SettingsWrapper

from traffic_control.tests.factories import UserFactory
from users.enums import UserAnonymizationSource
from users.models import User
from users.services.anonymization import (
    get_inactive_users_without_deactivation_time,
    get_users_to_anonymize,
    run_anonymization,
)
from users.utils import get_system_user

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "anonymization_demo_users.py"

pytestmark = pytest.mark.django_db


def _load_script() -> ModuleType:
    """Imports the demo users script as a module. It is a standalone script, not part of a package.

    Returns:
        ModuleType: The imported script module.
    """
    spec = importlib.util.spec_from_file_location("anonymization_demo_users", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = _load_script()


def _demo_user(name: str) -> User:
    """Returns a demo user by its demo name.

    Args:
        name (str): Name of the demo user.

    Returns:
        User: The user.
    """
    return User.objects.get(pk=demo.demo_user_id(name))


def test_created_users_hit_each_anonymization_case() -> None:
    demo.create_demo_users()

    selected = set(get_users_to_anonymize(timezone.now()).values_list("pk", flat=True))
    without_time = set(get_inactive_users_without_deactivation_time().values_list("pk", flat=True))
    assert selected == {demo.demo_user_id("local"), demo.demo_user_id("ad")}
    assert without_time == {demo.demo_user_id("no-status")}
    assert _demo_user("ad").is_oidc_user()
    assert not _demo_user("local").is_oidc_user()


def test_anonymization_of_demo_users_removes_their_traces() -> None:
    demo.create_demo_users()
    local = _demo_user("local")
    ad = _demo_user("ad")

    run = run_anonymization(
        get_users_to_anonymize(timezone.now()), source=UserAnonymizationSource.COMMAND, initiated_by=get_system_user()
    )

    assert sorted(run.anonymized_users) == sorted([str(demo.demo_user_id("local")), str(demo.demo_user_id("ad"))])
    assert not AccessLog.objects.filter(ip_address=demo.DEMO_IP_ADDRESS).exists()
    assert not AccessLog.objects.filter(username__in=[local.email, ad.email]).exists()
    # The entries the users made about the demo group stay and point to the anonymized users
    actor_entries = LogEntry.objects.filter(additional_data__demo=demo.TAG)
    assert set(actor_entries.values_list("actor", "actor_email", "remote_addr")) == {
        (local.pk, None, None),
        (ad.pk, None, None),
    }
    group_type = ContentType.objects.get_for_model(Group)
    assert set(AdminLogEntry.objects.filter(content_type=group_type).values_list("user", flat=True)) == {
        local.pk,
        ad.pk,
    }
    assert not AdminLogEntry.objects.filter(object_id=str(local.pk)).exists()


def test_create_twice_starts_from_the_same_state() -> None:
    demo.create_demo_users()
    demo.create_demo_users()

    assert User.objects.filter(pk__in=demo._demo_user_ids()).count() == len(demo.DEMO_USERS)
    assert AccessLog.objects.count() == 2


@pytest.mark.parametrize("anonymize_first", (False, True))
def test_delete_removes_demo_data(anonymize_first: bool) -> None:
    other_user = UserFactory(username="other_user")
    other_access_log = AccessLog.objects.create(username="other_user", ip_address="198.51.100.1")
    # auditlog logged the creation of the other user
    other_user_entries = set(LogEntry.objects.get_for_object(other_user).values_list("pk", flat=True))
    assert other_user_entries
    demo.create_demo_users()
    if anonymize_first:
        run_anonymization(
            get_users_to_anonymize(timezone.now()),
            source=UserAnonymizationSource.COMMAND,
            initiated_by=get_system_user(),
        )

    demo.delete_demo_users()

    assert not User.objects.filter(pk__in=demo._demo_user_ids()).exists()
    assert User.objects.filter(pk=other_user.pk).exists()
    assert not Group.objects.filter(name=demo.DEMO_GROUP_NAME).exists()
    assert not AccessAttempt.objects.exists()
    assert not AccessFailureLog.objects.exists()
    assert list(AccessLog.objects.values_list("pk", flat=True)) == [other_access_log.pk]
    assert not LogEntry.objects.filter(additional_data__demo=demo.TAG).exists()
    assert not LogEntry.objects.filter(object_pk__in=[str(pk) for pk in demo._demo_user_ids()]).exists()
    assert set(LogEntry.objects.get_for_object(other_user).values_list("pk", flat=True)) == other_user_entries


def test_create_refuses_to_take_over_a_user_with_a_demo_username() -> None:
    other_user = UserFactory(username=f"{demo.USERNAME_PREFIX}local", email="someone@example.com", is_active=True)

    with pytest.raises(ValueError, match=f"{demo.USERNAME_PREFIX}local"):
        demo.create_demo_users()

    other_user.refresh_from_db()
    assert other_user.email == "someone@example.com"
    assert other_user.is_active
    assert not User.objects.filter(pk__in=demo._demo_user_ids()).exists()


def test_main_refuses_to_run_without_debug(settings: SettingsWrapper, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.DEBUG = False
    monkeypatch.setattr("sys.argv", ["anonymization_demo_users.py"])

    with pytest.raises(SystemExit) as exit_info:
        demo.main()

    assert exit_info.value.code == 1
    assert not User.objects.filter(pk__in=demo._demo_user_ids()).exists()
