"""Tests for the anonymize_deactivated_users management command."""

from collections.abc import Callable
from datetime import datetime, timezone as dt_timezone
from io import StringIO

import pytest
from dateutil.relativedelta import relativedelta
from django.core.management import call_command
from django.core.management.base import CommandError

from users.enums import UserAnonymizationRunStatus, UserAnonymizationSource
from users.models import User, UserAnonymizationRun, UserDeactivationStatus
from users.services import anonymization
from users.utils import get_system_user

pytestmark = pytest.mark.django_db


def _call(*args: str) -> str:
    """Runs the command and returns its output.

    Args:
        *args (str): Command arguments.

    Returns:
        str: The standard output of the command.
    """
    stdout = StringIO()
    call_command("anonymize_deactivated_users", *args, stdout=stdout, stderr=StringIO())
    return stdout.getvalue()


def test_command_anonymizes_eligible_users_and_logs_run(make_deactivated_user: Callable[..., User]) -> None:
    eligible = make_deactivated_user("eligible")
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))

    output = _call()

    eligible.refresh_from_db()
    recent.refresh_from_db()
    assert eligible.is_anonymized
    assert not recent.is_anonymized
    run = UserAnonymizationRun.objects.get()
    assert run.source == UserAnonymizationSource.COMMAND
    assert run.initiated_by == get_system_user()
    assert run.status == UserAnonymizationRunStatus.SUCCESS
    assert run.anonymized_users == [str(eligible.pk)]
    assert str(eligible.pk) in output
    assert "eligible@example.com" not in output


def test_command_dry_run_changes_no_users(make_deactivated_user: Callable[..., User]) -> None:
    user = make_deactivated_user("eligible")

    output = _call("--dry-run")

    user.refresh_from_db()
    assert not user.is_anonymized
    run = UserAnonymizationRun.objects.get()
    assert run.dry_run
    assert run.anonymized_users == [str(user.pk)]
    assert "DRY RUN" in output


def test_command_dry_run_lists_users_that_would_be_anonymized(make_deactivated_user: Callable[..., User]) -> None:
    eligible = make_deactivated_user("eligible")
    # Late evening UTC is already the next day in Helsinki
    UserDeactivationStatus.objects.filter(user=eligible).update(
        deactivated_at=datetime(2015, 6, 1, 22, 30, tzinfo=dt_timezone.utc)
    )
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))

    output = _call("--dry-run")

    assert "Would anonymize: 1" in output
    assert f"  {eligible.pk}  deactivated 2015-06-02" in output
    # No usernames, which can hold personal data or encode the AD object id
    assert "eligible" not in output
    assert str(recent.pk) not in output


def test_command_logs_run_without_eligible_users() -> None:
    _call()

    run = UserAnonymizationRun.objects.get()
    assert run.status == UserAnonymizationRunStatus.SUCCESS
    assert run.requested_count == 0


def test_command_fails_without_original_traceback(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _crash(*args: object) -> None:
        raise RuntimeError("eligible@example.com")

    monkeypatch.setattr(anonymization, "get_skip_reason", _crash)
    make_deactivated_user("eligible")

    with pytest.raises(CommandError, match=r"Anonymization run failed \(RuntimeError\)") as error_info:
        _call()

    assert "eligible@example.com" not in str(error_info.value)
    assert error_info.value.__cause__ is None
    assert error_info.value.__suppress_context__
    assert UserAnonymizationRun.objects.get().status == UserAnonymizationRunStatus.FAILED


def test_command_exits_with_error_when_a_user_fails(
    make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _failing_step(user: User, now: object) -> None:
        raise ValueError(user.email)

    monkeypatch.setattr(anonymization, "ANONYMIZATION_STEPS", (_failing_step,))
    make_deactivated_user("eligible")

    with pytest.raises(CommandError, match=r"Anonymization of 1 user\(s\) failed") as error_info:
        _call()

    run = UserAnonymizationRun.objects.get()
    assert f"see run {run.pk}" in str(error_info.value)
    assert "eligible@example.com" not in str(error_info.value)


def test_command_warns_about_inactive_users_without_deactivation_time(
    make_deactivated_user: Callable[..., User],
) -> None:
    user = make_deactivated_user("without_status", deactivated_ago=None)
    stderr = StringIO()

    call_command("anonymize_deactivated_users", stdout=StringIO(), stderr=stderr)

    # Only the number, so the daily cron output doesn't repeat the same users
    assert "Inactive users without a deactivation time: 1." in stderr.getvalue()
    assert str(user.pk) not in stderr.getvalue()
    assert "without_status" not in stderr.getvalue()
    assert UserAnonymizationRun.objects.get().without_deactivation_time_count == 1
