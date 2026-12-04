"""Tests for the anonymization of users who have been deactivated for 10 years."""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import datetime

import pytest
from auditlog.models import LogEntry
from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from dateutil.relativedelta import relativedelta
from django.contrib.admin.models import ADDITION, DELETION, LogEntry as AdminLogEntry
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import OperationalError
from django.db.models import Q
from django.utils import timezone
from guardian.models import UserObjectPermission
from guardian.shortcuts import assign_perm
from helusers.models import ADGroup, OIDCBackChannelLogoutEvent
from helusers.user_utils import get_or_create_user
from helusers.utils import uuid_to_username
from rest_framework.authtoken.models import Token, TokenProxy
from social_django.models import Code, UserSocialAuth

from traffic_control.tests.factories import (
    OperationalAreaFactory,
    ResponsibleEntityFactory,
    UserDeactivationStatusFactory,
    UserFactory,
)
from users.enums import UserAnonymizationRunStatus, UserAnonymizationSkipReason, UserAnonymizationSource
from users.models import User, UserDeactivationStatus, UserSession
from users.services import anonymization
from users.services.anonymization import (
    anonymize_user,
    anonymize_users,
    get_users_to_anonymize,
    run_anonymization,
)
from users.utils import get_system_user

pytestmark = pytest.mark.django_db


def _run(users: list[User], **kwargs: object) -> "anonymization.UserAnonymizationRun":
    """Runs anonymization as the shell source with a test initiator.

    Args:
        users (list[User]): The users to anonymize.
        **kwargs (object): Extra arguments for ``run_anonymization``.

    Returns:
        UserAnonymizationRun: The run log entry.
    """
    return run_anonymization(users, source=UserAnonymizationSource.SHELL, initiated_by=get_system_user(), **kwargs)


def _failing_step(user: User, now: datetime) -> None:
    """Fails for the user named "fails", with personal data in the message.

    Args:
        user (User): The user being anonymized.
        now (datetime): The anonymization time.

    Raises:
        ValueError: For the user named "fails".
    """
    if user.username == "fails":
        raise ValueError(f"Key (email)=({user.email}) is broken")


@pytest.mark.parametrize(
    "deactivated_ago, expected",
    (
        (relativedelta(years=10, days=1), True),
        (relativedelta(years=10), True),
        (relativedelta(years=10, days=-1), False),
        (relativedelta(months=6), False),
        (None, False),
    ),
)
def test_get_users_to_anonymize_uses_10_year_rule(
    make_deactivated_user: Callable[..., User], deactivated_ago: relativedelta, expected: bool
) -> None:
    user = make_deactivated_user("old_user", deactivated_ago=deactivated_ago)

    assert (user in get_users_to_anonymize(timezone.now())) is expected


@pytest.mark.parametrize(
    "user_fields",
    (
        {"is_active": True},
        {"anonymized_at": timezone.now()},
    ),
)
def test_get_users_to_anonymize_excludes_active_and_anonymized_users(
    make_deactivated_user: Callable[..., User], user_fields: dict
) -> None:
    user = make_deactivated_user("old_user")
    User.objects.filter(pk=user.pk).update(**user_fields)

    assert user not in get_users_to_anonymize(timezone.now())


def test_get_users_to_anonymize_excludes_system_user(make_deactivated_user: Callable[..., User]) -> None:
    system_user = make_deactivated_user("system")

    assert system_user not in get_users_to_anonymize(timezone.now())


def test_anonymize_ad_user_removes_ad_identity_and_personal_data(
    make_deactivated_user: Callable[..., User],
) -> None:
    user_uuid = uuid.uuid4()
    user = make_deactivated_user(
        uuid_to_username(user_uuid),
        uuid=user_uuid,
        department_name="Kaupunkiympäristö",
        additional_information="Phone 040 123 4567",
        last_login=timezone.now(),
        last_api_use=timezone.now().date(),
        reactivated_at=timezone.now(),
        is_staff=True,
        is_superuser=True,
        bypass_operational_area=True,
        bypass_responsible_entity=True,
        receives_admin_notification_emails=True,
    )
    UserSocialAuth.objects.create(user=user, provider="tunnistamo", uid=str(user_uuid), extra_data={"id_token": "x"})

    assert anonymize_user(user) is None

    user.refresh_from_db()
    assert user.username == f"anonymized-{user.pk.hex}"
    assert user.uuid != user_uuid
    assert (user.first_name, user.last_name, user.email, user.additional_information) == ("", "", "", "")
    assert user.department_name is None
    assert user.last_login is None
    assert user.last_api_use is None
    assert user.reactivated_at is None
    assert not any(
        (
            user.is_staff,
            user.is_superuser,
            user.bypass_operational_area,
            user.bypass_responsible_entity,
            user.receives_admin_notification_emails,
        )
    )
    assert not user.has_usable_password()
    assert user.is_anonymized
    assert not UserSocialAuth.objects.filter(user=user).exists()


def test_ad_login_after_anonymization_creates_new_user(make_deactivated_user: Callable[..., User]) -> None:
    user_uuid = uuid.uuid4()
    user = make_deactivated_user(uuid_to_username(user_uuid), uuid=user_uuid)
    anonymize_user(user)

    new_user = get_or_create_user({"sub": str(user_uuid), "given_name": "Matti", "email": "matti@example.com"})

    assert new_user.pk != user.pk
    user.refresh_from_db()
    assert (user.first_name, user.email) == ("", "")
    assert user.is_anonymized


def test_anonymize_local_user_replaces_username(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti.meikalainen")
    user.set_password("SecureP@ssw0rd123")
    user.save()

    anonymize_user(user)

    user.refresh_from_db()
    assert user.username == f"anonymized-{user.pk.hex}"
    assert not user.has_usable_password()


def test_anonymize_user_scrubs_audit_logs(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    other_user = UserFactory(username="other_admin")
    group_type = ContentType.objects.get_for_model(Group)
    user_type = ContentType.objects.get_for_model(User)
    action_entry = LogEntry.objects.create(
        content_type=group_type,
        object_pk="1",
        object_repr="Some group",
        action=LogEntry.Action.UPDATE,
        actor=user,
        actor_email=user.email,
        remote_addr="192.0.2.1",
        remote_port=443,
        changes={},
    )
    AdminLogEntry.objects.create(
        user=user, content_type=group_type, object_id="1", object_repr="Some group", action_flag=ADDITION
    )
    AdminLogEntry.objects.create(
        user=other_user, content_type=user_type, object_id=str(user.pk), object_repr="matti", action_flag=ADDITION
    )
    # Creating the user with the factory already wrote auditlog entries about the user
    assert LogEntry.objects.filter(content_type=user_type, object_pk=str(user.pk)).exists()

    anonymize_user(user)

    action_entry.refresh_from_db()
    assert action_entry.actor is None
    assert action_entry.actor_email is None
    assert action_entry.remote_addr is None
    assert action_entry.remote_port is None
    assert not LogEntry.objects.filter(Q(actor=user) | Q(content_type=user_type, object_pk=str(user.pk))).exists()
    assert not AdminLogEntry.objects.filter(Q(user=user) | Q(object_id=str(user.pk))).exists()


def test_anonymize_user_deletes_admin_log_entries_of_related_objects(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("matti")
    other_user = make_deactivated_user("other")
    admin_user = UserFactory(username="other_admin")
    social_auth = UserSocialAuth.objects.create(user=user, provider="tunnistamo", uid=str(user.uuid))
    token = Token.objects.create(user=user)
    session = UserSession.objects.create(session_key="a" * 32, session_data="", expire_date=timezone.now(), user=user)
    object_permission = assign_perm("change_group", user, Group.objects.create(name="Editors"))
    object_ids_by_model = (
        (UserDeactivationStatus, user.deactivation_status.pk),
        (UserSocialAuth, social_auth.pk),
        (Token, token.pk),
        (TokenProxy, user.pk),
        (UserSession, session.pk),
        (UserObjectPermission, object_permission.pk),
    )
    for model, object_id in object_ids_by_model:
        AdminLogEntry.objects.create(
            user=admin_user,
            content_type=ContentType.objects.get_for_model(model, for_concrete_model=False),
            object_id=str(object_id),
            object_repr="Matti Meikäläinen (matti@example.com)",
            action_flag=ADDITION,
        )
    other_entry = AdminLogEntry.objects.create(
        user=admin_user,
        content_type=ContentType.objects.get_for_model(UserDeactivationStatus),
        object_id=str(other_user.deactivation_status.pk),
        object_repr="other",
        action_flag=ADDITION,
    )

    anonymize_user(user)

    assert list(AdminLogEntry.objects.filter(user=admin_user)) == [other_entry]


def test_anonymize_user_deletes_admin_log_entries_of_deleted_deactivation_status(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("matti")
    admin_user = UserFactory(username="other_admin")
    AdminLogEntry.objects.create(
        user=admin_user,
        content_type=ContentType.objects.get_for_model(UserDeactivationStatus),
        object_id=str(user.deactivation_status.pk),
        object_repr="matti - deactivated",
        action_flag=DELETION,
    )
    user.deactivation_status.delete()

    anonymize_user(User.objects.get(pk=user.pk), skip_retention_check=True)

    assert not AdminLogEntry.objects.filter(user=admin_user).exists()


def test_anonymize_user_deletes_only_own_login_traces(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    other_user = UserFactory(username="other_user")
    for username in (user.username, other_user.username):
        common = {"username": username, "ip_address": "192.0.2.1", "user_agent": "Browser", "path_info": "/admin/"}
        AccessAttempt.objects.create(get_data="", post_data="", failures_since_start=1, **common)
        AccessLog.objects.create(**common)
        AccessFailureLog.objects.create(**common)

    anonymize_user(user)

    for model in (AccessAttempt, AccessLog, AccessFailureLog):
        assert not model.objects.filter(username=user.username).exists()
        assert model.objects.filter(username=other_user.username).exists()
    # Records are matched by the original username
    assert not AccessLog.objects.filter(username="matti").exists()


def test_anonymize_user_deletes_oidc_logout_events_and_email_codes(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    other_user = UserFactory(username="other_user", email="other@example.com")
    for owner in (user, other_user):
        OIDCBackChannelLogoutEvent.objects.create(iss="https://tunnistamo.example.com", sub=str(owner.uuid))
        Code.objects.create(email=owner.email, code=f"code-{owner.username}")

    anonymize_user(user)

    assert list(OIDCBackChannelLogoutEvent.objects.values_list("sub", flat=True)) == [str(other_user.uuid)]
    assert list(Code.objects.values_list("email", flat=True)) == ["other@example.com"]


def test_anonymize_user_deletes_admin_log_entries_naming_user_of_deleted_rows(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("matti")
    admin_user = UserFactory(username="other_admin")
    user_description = str(user)
    descriptions_by_model = {
        AccessFailureLog: ["Failed access: user matti on 2020-01-01 from 192.0.2.1", "Failed access: user mattix on x"],
        AccessLog: ["Access Log for matti @ 2020-01-01", "Access Log for matti2 @ 2020-01-01"],
        UserSocialAuth: [user_description, "Other Person (other@example.com)"],
    }
    for model, descriptions in descriptions_by_model.items():
        for description in descriptions:
            AdminLogEntry.objects.create(
                user=admin_user,
                content_type=ContentType.objects.get_for_model(model),
                object_id="123",
                object_repr=description,
                action_flag=DELETION,
            )

    anonymize_user(user)

    assert sorted(AdminLogEntry.objects.filter(user=admin_user).values_list("object_repr", flat=True)) == sorted(
        ["Failed access: user mattix on x", "Access Log for matti2 @ 2020-01-01", "Other Person (other@example.com)"]
    )


def test_anonymize_user_removes_credentials_and_relations(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    group = Group.objects.create(name="Editors")
    user.groups.add(group)
    user.user_permissions.add(Permission.objects.get(codename="view_user"))
    user.ad_groups.add(ADGroup.objects.create(name="ad-editors", display_name="AD editors"))
    user.operational_areas.add(OperationalAreaFactory())
    user.responsible_entities.add(ResponsibleEntityFactory())
    assign_perm("change_group", user, group)
    Token.objects.create(user=user)
    UserSession.objects.create(session_key="a" * 32, session_data="", expire_date=timezone.now(), user=user)

    anonymize_user(user)

    for field_name in ("groups", "user_permissions", "ad_groups", "operational_areas", "responsible_entities"):
        assert not getattr(user, field_name).exists(), field_name
    assert not UserObjectPermission.objects.filter(user=user).exists()
    assert not Token.objects.filter(user=user).exists()
    assert not UserSession.objects.filter(user=user).exists()


def test_anonymize_user_keeps_deactivation_time_and_clears_email_times(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("matti")
    deactivated_at = user.deactivation_status.deactivated_at

    anonymize_user(user)

    status = UserDeactivationStatus.objects.get(user=user)
    assert status.deactivated_at == deactivated_at
    assert status.one_month_email_sent_at is None
    assert status.one_week_email_sent_at is None
    assert status.one_day_email_sent_at is None


def test_anonymize_user_skips_already_anonymized_user(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    anonymize_user(user)
    user.refresh_from_db()
    anonymized_at = user.anonymized_at

    assert anonymize_user(user) == UserAnonymizationSkipReason.ALREADY_ANONYMIZED
    user.refresh_from_db()
    assert user.anonymized_at == anonymized_at


def test_run_skips_user_reactivated_after_eligibility_check(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    stale_user = User.objects.select_related("deactivation_status").get(pk=user.pk)
    # Reactivated after the run read the user list, but before the user was locked
    User.objects.filter(pk=user.pk).update(is_active=True)
    UserDeactivationStatus.objects.filter(user=user).delete()

    run = _run([stale_user])

    user.refresh_from_db()
    assert not user.is_anonymized
    assert user.email == "matti@example.com"
    assert run.anonymized_users == []
    assert run.skipped_users == [{"user_id": str(user.pk), "reason": UserAnonymizationSkipReason.ACTIVE}]


def test_anonymize_user_records_deleted_user_as_failure(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")
    stale_user = User.objects.select_related("deactivation_status").get(pk=user.pk)
    User.objects.filter(pk=user.pk).delete()

    run = _run([stale_user])

    assert run.failures == [{"user_id": str(user.pk), "step": "_lock_user", "error_type": "DoesNotExist"}]


def test_run_records_anonymized_and_skipped_users(make_deactivated_user: Callable[..., User]) -> None:
    eligible = make_deactivated_user("eligible")
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))
    active = make_deactivated_user("active", is_active=True)

    run = _run([eligible, recent, active])

    assert run.status == UserAnonymizationRunStatus.SUCCESS
    assert run.source == UserAnonymizationSource.SHELL
    assert run.initiated_by == get_system_user()
    assert run.completed_at is not None
    assert run.anonymized_users == [str(eligible.pk)]
    assert run.skipped_users == [
        {"user_id": str(recent.pk), "reason": UserAnonymizationSkipReason.NOT_ELIGIBLE},
        {"user_id": str(active.pk), "reason": UserAnonymizationSkipReason.ACTIVE},
    ]
    assert (run.requested_count, run.anonymized_count, run.skipped_count, run.failed_count) == (3, 1, 2, 0)


def test_run_dry_run_changes_no_users(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("matti")

    run = _run([user], dry_run=True)

    user.refresh_from_db()
    assert not user.is_anonymized
    assert user.email == "matti@example.com"
    assert run.dry_run
    assert run.anonymized_users == [str(user.pk)]


def test_run_rolls_back_failed_user_and_stores_no_personal_data(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(anonymization, "ANONYMIZATION_STEPS", (*anonymization.ANONYMIZATION_STEPS, _failing_step))
    ok_user = make_deactivated_user("ok")
    failing_user = make_deactivated_user("fails")

    run = _run([ok_user, failing_user])

    failing_user.refresh_from_db()
    assert not failing_user.is_anonymized
    assert failing_user.email == "fails@example.com"
    assert run.status == UserAnonymizationRunStatus.PARTIALLY_FAILED
    assert run.anonymized_users == [str(ok_user.pk)]
    assert run.failures == [{"user_id": str(failing_user.pk), "step": "_failing_step", "error_type": "ValueError"}]
    assert "fails@example.com" not in json.dumps(run.failures)


def test_run_logs_failure_without_traceback_at_error_level(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(anonymization, "ANONYMIZATION_STEPS", (_failing_step,))
    caplog.set_level(logging.DEBUG, logger=anonymization.__name__)

    _run([make_deactivated_user("fails")])

    error_records = [record for record in caplog.records if record.levelno == logging.ERROR]
    debug_records = [record for record in caplog.records if record.levelno == logging.DEBUG]
    assert len(error_records) == 1
    assert error_records[0].exc_info is None
    assert "fails@example.com" not in error_records[0].getMessage()
    assert debug_records[0].exc_info is not None


def test_run_continues_after_database_error_of_one_user(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_user = anonymization._lock_user

    def _lock_or_time_out(user: User) -> User:
        if user.username == "fails":
            raise OperationalError("canceling statement due to lock timeout")
        return lock_user(user)

    monkeypatch.setattr(anonymization, "_lock_user", _lock_or_time_out)
    failing_user = make_deactivated_user("fails")
    ok_user = make_deactivated_user("ok")

    run = _run([failing_user, ok_user])

    assert run.status == UserAnonymizationRunStatus.PARTIALLY_FAILED
    assert run.anonymized_users == [str(ok_user.pk)]
    assert run.failures == [{"user_id": str(failing_user.pk), "step": "transaction", "error_type": "OperationalError"}]


def test_run_does_not_list_users_it_anonymized_as_without_deactivation_time(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("without_status", deactivated_ago=None)

    run = _run([user], skip_retention_check=True)

    assert run.anonymized_users == [str(user.pk)]
    assert run.users_without_deactivation_time == []
    assert run.without_deactivation_time_count == 0


def test_run_log_keeps_users_anonymized_before_run_was_killed(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _killed_at_second_user(user: User, now: datetime) -> None:
        if user.username == "second":
            # Not an Exception, so it stops the run like a killed process, without recording the run as failed
            raise SystemExit(1)

    monkeypatch.setattr(anonymization, "ANONYMIZATION_STEPS", (_killed_at_second_user,))
    first = make_deactivated_user("first")
    second = make_deactivated_user("second")

    with pytest.raises(SystemExit):
        _run([first, second])

    run = anonymization.UserAnonymizationRun.objects.get()
    assert run.status == UserAnonymizationRunStatus.IN_PROGRESS
    assert (run.anonymized_users, run.anonymized_count) == ([str(first.pk)], 1)


def test_run_records_inactive_users_without_deactivation_time(make_deactivated_user: Callable[..., User]) -> None:
    without_status = make_deactivated_user("without_status", deactivated_ago=None)
    warned_only = make_deactivated_user("warned_only", deactivated_ago=None)
    UserDeactivationStatusFactory(user=warned_only, deactivated_at=None, one_month_email_sent_at=timezone.now())
    make_deactivated_user("active_without_status", deactivated_ago=None, is_active=True)
    make_deactivated_user("with_deactivation_time")
    anonymized = make_deactivated_user("anonymized", deactivated_ago=None)
    User.objects.filter(pk=anonymized.pk).update(anonymized_at=timezone.now())

    run = _run([])

    assert sorted(run.users_without_deactivation_time) == sorted([str(without_status.pk), str(warned_only.pk)])
    assert run.without_deactivation_time_count == 2


def test_run_fails_when_every_user_fails(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(anonymization, "ANONYMIZATION_STEPS", (_failing_step,))

    run = _run([make_deactivated_user("fails")])

    assert run.status == UserAnonymizationRunStatus.FAILED
    assert run.failed_count == 1


def test_run_records_crash_of_whole_run(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _crash(*args: object) -> None:
        raise RuntimeError("matti@example.com")

    monkeypatch.setattr(anonymization, "get_skip_reason", _crash)

    with pytest.raises(RuntimeError):
        _run([make_deactivated_user("matti")])

    run = anonymization.UserAnonymizationRun.objects.get()
    assert run.status == UserAnonymizationRunStatus.FAILED
    assert run.error_message == "RuntimeError, see application logs"


def test_anonymize_users_from_shell_skips_retention_check(make_deactivated_user: Callable[..., User]) -> None:
    initiator = UserFactory(username="admin.person")
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))
    no_status = make_deactivated_user("no_status", deactivated_ago=None)
    active = make_deactivated_user("active", is_active=True)

    run = anonymize_users([recent.pk, str(no_status.pk), active.pk], initiated_by=initiator, skip_retention_check=True)

    assert run.source == UserAnonymizationSource.SHELL
    assert run.initiated_by == initiator
    assert run.retention_check_skipped
    assert sorted(run.anonymized_users) == sorted([str(recent.pk), str(no_status.pk)])
    assert run.skipped_users == [{"user_id": str(active.pk), "reason": UserAnonymizationSkipReason.ACTIVE}]


def test_anonymize_users_from_shell_applies_retention_check_by_default(
    make_deactivated_user: Callable[..., User],
) -> None:
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))

    run = anonymize_users([recent.pk], initiated_by=UserFactory(username="admin.person"))

    assert not run.retention_check_skipped
    assert run.skipped_users == [{"user_id": str(recent.pk), "reason": UserAnonymizationSkipReason.NOT_ELIGIBLE}]


def test_anonymize_users_accepts_ids_in_any_uuid_format(make_deactivated_user: Callable[..., User]) -> None:
    upper_case_user = make_deactivated_user("upper")
    dashless_user = make_deactivated_user("dashless")

    run = anonymize_users(
        [str(upper_case_user.pk).upper(), dashless_user.pk.hex], initiated_by=UserFactory(username="admin.person")
    )

    assert sorted(run.anonymized_users) == sorted([str(upper_case_user.pk), str(dashless_user.pk)])


def test_anonymize_users_rejects_unknown_ids_and_missing_initiator(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("matti")

    with pytest.raises(ValueError, match="No users found"):
        anonymize_users([user.pk, uuid.uuid4()], initiated_by=UserFactory(username="admin.person"))
    with pytest.raises(ValueError, match="badly formed"):
        anonymize_users(["not-a-uuid"], initiated_by=UserFactory(username="admin.person"))
    with pytest.raises(ValueError, match="initiated_by"):
        anonymize_users([user.pk], initiated_by=None)
    assert not anonymization.UserAnonymizationRun.objects.exists()
