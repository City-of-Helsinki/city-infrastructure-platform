"""Tests for the anonymization admin action, the run log admin and the reactivation guards."""

import re
import uuid
from collections.abc import Callable
from datetime import datetime

import pytest
from dateutil.relativedelta import relativedelta
from django.contrib.admin.sites import site
from django.contrib.auth.models import Permission
from django.contrib.messages import constants, get_messages
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import formats, timezone, translation

from traffic_control.tests.factories import UserAnonymizationRunFactory, UserFactory
from users.admin import UserAdmin
from users.enums import UserAnonymizationRunStatus, UserAnonymizationSkipReason, UserAnonymizationSource
from users.models import User, UserAnonymizationRun
from users.services import anonymization

pytestmark = pytest.mark.django_db

CHANGELIST_URL = reverse("admin:users_user_changelist")


def _post_action(client: Client, action: str, users: list[User], confirm: bool = False) -> HttpResponse:
    """Posts an admin action for the given users on the user changelist.

    Args:
        client (Client): The logged in test client.
        action (str): Name of the admin action.
        users (list[User]): The selected users.
        confirm (bool): If True, post the confirmation of the action.

    Returns:
        HttpResponse: The response.
    """
    data = {"action": action, "_selected_action": [str(user.pk) for user in users]}
    if confirm:
        data["post"] = "yes"
    return client.post(CHANGELIST_URL, data)


def _confirm_on_page(client: Client, users: list[User]) -> HttpResponse:
    """Opens the confirmation page of the anonymize action and posts its form back as a browser would.

    Args:
        client (Client): The logged in test client.
        users (list[User]): The users selected on the user list.

    Returns:
        HttpResponse: The response to the confirmation.
    """
    page = _post_action(client, "anonymize_selected_users", users).content.decode()
    form = page[page.index('<form method="post">') :]
    data: dict[str, list[str]] = {}
    for name, value in re.findall(r'<input type="hidden"\s+name="([^"]+)"\s+value="([^"]*)"', form):
        data.setdefault(name, []).append(value)
    return client.post(CHANGELIST_URL, data)


def test_anonymize_action_shows_confirmation_page(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    eligible = make_deactivated_user("eligible")
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))

    response = _post_action(admin_client, "anonymize_selected_users", [eligible, recent])

    assert response.status_code == 200
    assert "admin/users/user/anonymize_confirmation.html" in [template.name for template in response.templates]
    assert [user.pk for user in response.context["eligible_users"]] == [eligible.pk]
    assert [user.pk for user, _reason in response.context["skipped_users"]] == [recent.pk]
    eligible.refresh_from_db()
    assert not eligible.is_anonymized
    assert not UserAnonymizationRun.objects.exists()


def _local_short_date(value: datetime, response: HttpResponse) -> str:
    """Formats a time as a local short date in the language the response was rendered in.

    Args:
        value (datetime): The time to format.
        response (HttpResponse): The rendered response.

    Returns:
        str: The date as the page shows it.
    """
    with translation.override(response.wsgi_request.LANGUAGE_CODE):
        return formats.date_format(timezone.localtime(value), "SHORT_DATE_FORMAT")


def test_anonymize_confirmation_page_identifies_users(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    eligible = make_deactivated_user("u-abcdefghijklmnopqrstuvwxyz", email="matti@example.com")
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6), first_name="Maija")

    response = _post_action(admin_client, "anonymize_selected_users", [eligible, recent])

    content = response.content.decode()
    for text in (
        "u-abcdefghijklmnopqrstuvwxyz",
        "Matti Meikäläinen",
        "matti@example.com",
        _local_short_date(eligible.deactivation_status.deactivated_at, response),
    ):
        assert text in content
    assert "Maija Meikäläinen" in content
    assert "recent@example.com" in content


def test_anonymize_action_anonymizes_only_eligible_users_after_confirmation(
    admin_client: Client, admin_user: User, make_deactivated_user: Callable[..., User]
) -> None:
    eligible = make_deactivated_user("eligible")
    recent = make_deactivated_user("recent", deactivated_ago=relativedelta(months=6))

    response = _confirm_on_page(admin_client, [eligible, recent])

    assert response.status_code == 302
    eligible.refresh_from_db()
    recent.refresh_from_db()
    assert eligible.is_anonymized
    assert not recent.is_anonymized
    run = UserAnonymizationRun.objects.get()
    assert run.source == UserAnonymizationSource.ADMIN
    assert run.initiated_by == admin_user
    assert run.anonymized_users == [str(eligible.pk)]
    # The user shown as skipped on the confirmation page is recorded as skipped in the run log
    assert run.skipped_users == [{"user_id": str(recent.pk), "reason": UserAnonymizationSkipReason.NOT_ELIGIBLE}]
    [message] = get_messages(response.wsgi_request)
    assert message.level == constants.WARNING


@pytest.mark.parametrize("fails, expected_level", ((False, constants.SUCCESS), (True, constants.ERROR)))
def test_anonymize_action_result_message_level(
    admin_client: Client,
    make_deactivated_user: Callable[..., User],
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
    expected_level: int,
) -> None:
    def _failing_step(user: User, now: object) -> None:
        raise ValueError(user.email)

    if fails:
        monkeypatch.setattr(anonymization, "ANONYMIZATION_STEPS", (_failing_step,))
    user = make_deactivated_user("eligible")

    response = _post_action(admin_client, "anonymize_selected_users", [user], confirm=True)

    run = UserAnonymizationRun.objects.get()
    assert (run.anonymized_count, run.skipped_count, run.failed_count) == (int(not fails), 0, int(fails))
    [message] = get_messages(response.wsgi_request)
    assert message.level == expected_level
    assert f'href="{reverse("admin:users_useranonymizationrun_change", args=[run.pk])}"' in str(message)
    assert "eligible@example.com" not in str(message)


def test_anonymize_action_is_not_available_to_staff_users(
    client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    staff_user = UserFactory(username="staff", is_staff=True)
    staff_user.user_permissions.add(*Permission.objects.filter(codename__in=["view_user", "change_user"]))
    client.force_login(staff_user)
    user = make_deactivated_user("eligible")

    _post_action(client, "anonymize_selected_users", [user], confirm=True)

    user.refresh_from_db()
    assert not user.is_anonymized
    assert not UserAnonymizationRun.objects.exists()
    request = RequestFactory().get(CHANGELIST_URL)
    request.user = staff_user
    assert "anonymize_selected_users" not in UserAdmin(User, site).get_actions(request)


def test_reactivate_action_skips_anonymized_users(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    user = make_deactivated_user("anonymized")
    User.objects.filter(pk=user.pk).update(anonymized_at=timezone.now())

    _post_action(admin_client, "reactivate_selected_users", [user])

    user.refresh_from_db()
    assert not user.is_active


def test_anonymized_user_can_be_viewed_but_not_changed(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    user = make_deactivated_user("anonymized")
    User.objects.filter(pk=user.pk).update(anonymized_at=timezone.now(), first_name="", email="")
    change_url = reverse("admin:users_user_change", args=[user.pk])

    view_response = admin_client.get(change_url)
    # A change form opened before the anonymization still holds the personal data
    post_response = admin_client.post(
        change_url, {"username": user.username, "first_name": "Matti", "email": "matti@example.com", "is_active": "on"}
    )

    assert view_response.status_code == 200
    assert not view_response.context["has_change_permission"]
    assert post_response.status_code == 403
    user.refresh_from_db()
    assert (user.first_name, user.email, user.is_active) == ("", "", False)


def test_saving_user_anonymized_after_form_was_opened_is_refused(
    admin_user: User, make_deactivated_user: Callable[..., User]
) -> None:
    user = make_deactivated_user("matti")
    stale_user = User.objects.get(pk=user.pk)
    User.objects.filter(pk=user.pk).update(anonymized_at=timezone.now(), first_name="", email="")
    stale_user.is_active = True
    request = RequestFactory().post("/")
    request.user = admin_user

    with pytest.raises(PermissionDenied):
        UserAdmin(User, site).save_model(request, stale_user, form=None, change=True)

    user.refresh_from_db()
    assert (user.first_name, user.email, user.is_active) == ("", "", False)


def _post_password_change(client: Client, user_id: str) -> HttpResponse:
    """Posts a new password on the admin password change page of a user.

    Args:
        client (Client): A client logged in as a superuser.
        user_id (str): The primary key of the user.

    Returns:
        HttpResponse: The response.
    """
    password = "N3w-Secure-P@ssw0rd"
    return client.post(
        reverse("admin:auth_user_password_change", args=[user_id]),
        {"usable_password": "true", "password1": password, "password2": password},
    )


def test_password_change_of_anonymized_user_is_refused(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    user = make_deactivated_user("anonymized")
    User.objects.filter(pk=user.pk).update(anonymized_at=timezone.now(), first_name="", email="")
    old_password = User.objects.get(pk=user.pk).password

    response = _post_password_change(admin_client, str(user.pk))

    assert response.status_code == 403
    user.refresh_from_db()
    assert (user.password, user.first_name, user.email, user.is_anonymized) == (old_password, "", "", True)


def test_password_change_locks_user_row_before_reading_it(admin_client: Client) -> None:
    user = UserFactory(username="matti")

    with CaptureQueriesContext(connection) as context:
        response = _post_password_change(admin_client, str(user.pk))

    queries_on_user = [query["sql"] for query in context.captured_queries if str(user.pk) in query["sql"]]
    assert response.status_code == 302
    assert queries_on_user[0].startswith("SELECT") and queries_on_user[0].endswith("FOR UPDATE")
    user.refresh_from_db()
    assert user.check_password("N3w-Secure-P@ssw0rd")


def test_password_change_of_malformed_user_id_is_not_found(admin_client: Client) -> None:
    response = _post_password_change(admin_client, "not-a-uuid")

    assert response.status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "action, patched_name, expected_in_transaction",
    (
        ("anonymize_selected_users", "users.admin.run_anonymization", False),
        ("delete_selected", "users.admin.UserAdmin.delete_queryset", True),
    ),
)
def test_only_anonymize_action_runs_outside_request_transaction(
    admin_client: Client,
    make_deactivated_user: Callable[..., User],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    patched_name: str,
    expected_in_transaction: bool,
) -> None:
    in_transaction = []

    def _record_transaction_state(*args: object, **kwargs: object) -> UserAnonymizationRun:
        in_transaction.append(connection.in_atomic_block)
        return UserAnonymizationRunFactory()

    monkeypatch.setattr(patched_name, _record_transaction_state)

    _post_action(admin_client, action, [make_deactivated_user("eligible")], confirm=True)

    assert in_transaction == [expected_in_transaction]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "posted_actions, index, expected_in_transaction",
    (
        (["delete_selected", "anonymize_selected_users"], "0", True),
        (["delete_selected", "anonymize_selected_users"], "1", False),
        (["anonymize_selected_users", "delete_selected"], "1", True),
        # Django uses the first action for an invalid index, and the last posted one for an index out of range
        (["delete_selected", "anonymize_selected_users"], "invalid", True),
        (["delete_selected", "anonymize_selected_users"], "5", False),
    ),
    ids=["index_0", "index_1", "index_1_other_order", "invalid_index", "index_out_of_range"],
)
def test_request_transaction_follows_action_chosen_by_index(
    admin_client: Client,
    make_deactivated_user: Callable[..., User],
    monkeypatch: pytest.MonkeyPatch,
    posted_actions: list[str],
    index: str,
    expected_in_transaction: bool,
) -> None:
    in_transaction = []

    def _record_transaction_state(*args: object, **kwargs: object) -> UserAnonymizationRun:
        in_transaction.append(connection.in_atomic_block)
        return UserAnonymizationRunFactory()

    monkeypatch.setattr("users.admin.run_anonymization", _record_transaction_state)
    monkeypatch.setattr("users.admin.UserAdmin.delete_queryset", _record_transaction_state)
    user = make_deactivated_user("eligible")

    admin_client.post(
        CHANGELIST_URL, {"action": posted_actions, "index": index, "_selected_action": [str(user.pk)], "post": "yes"}
    )

    assert in_transaction == [expected_in_transaction]


@pytest.mark.django_db(transaction=True)
def test_anonymize_action_reports_users_skipped_after_confirmation(
    admin_client: Client, make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    eligible = make_deactivated_user("eligible")
    reactivated = make_deactivated_user("reactivated")
    original_lock_user = anonymization._lock_user

    def _reactivate_before_lock(user: User) -> User:
        if user.pk == reactivated.pk:
            # Reactivated by someone else after the confirmation page was shown
            User.objects.filter(pk=user.pk).update(is_active=True)
        return original_lock_user(user)

    monkeypatch.setattr(anonymization, "_lock_user", _reactivate_before_lock)

    response = _post_action(admin_client, "anonymize_selected_users", [eligible, reactivated], confirm=True)

    run = UserAnonymizationRun.objects.get()
    assert (run.anonymized_count, run.skipped_count, run.failed_count) == (1, 1, 0)
    [message] = get_messages(response.wsgi_request)
    assert message.level == constants.WARNING
    assert f'href="{reverse("admin:users_useranonymizationrun_change", args=[run.pk])}"' in str(message)


@pytest.mark.django_db(transaction=True)
def test_anonymize_action_keeps_run_log_when_run_crashes_on_database_error(
    admin_client: Client, make_deactivated_user: Callable[..., User], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _crash(*args: object) -> None:
        # A database error aborts the transaction, so nothing more can be saved in it
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table")

    monkeypatch.setattr(anonymization, "get_skip_reason", _crash)
    user = make_deactivated_user("eligible")

    response = _post_action(admin_client, "anonymize_selected_users", [user], confirm=True)

    assert response.status_code == 302
    run = UserAnonymizationRun.objects.get()
    assert run.status == UserAnonymizationRunStatus.FAILED
    assert run.error_message == "ProgrammingError, see application logs"
    run_log_url = reverse("admin:users_useranonymizationrun_changelist")
    [message] = get_messages(response.wsgi_request)
    assert message.level == constants.ERROR
    assert f'href="{run_log_url}"' in str(message)


@pytest.mark.parametrize("url_name", ("add", "delete"))
def test_run_log_admin_is_read_only(admin_client: Client, url_name: str) -> None:
    run = UserAnonymizationRunFactory()
    args = [run.pk] if url_name == "delete" else []

    response = admin_client.get(reverse(f"admin:users_useranonymizationrun_{url_name}", args=args))

    assert response.status_code == 403


def test_run_log_admin_shows_run(admin_client: Client) -> None:
    run = UserAnonymizationRunFactory()

    response = admin_client.get(reverse("admin:users_useranonymizationrun_change", args=[run.pk]))

    assert response.status_code == 200


def test_run_log_admin_shows_count_without_deactivation_time_with_link_to_current_users(admin_client: Client) -> None:
    run = UserAnonymizationRunFactory(without_deactivation_time_count=3)

    response = admin_client.get(reverse("admin:users_useranonymizationrun_change", args=[run.pk]))

    filter_url = f'{reverse("admin:users_user_changelist")}?deactivation_time=missing'
    assert f'3 &middot; <a href="{filter_url}">Show the current users</a>' in response.content.decode()


def test_user_list_filters_inactive_users_without_deactivation_time(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    without_status = make_deactivated_user("without_status", deactivated_ago=None)
    make_deactivated_user("active_without_status", deactivated_ago=None, is_active=True)
    make_deactivated_user("with_deactivation_time")
    make_deactivated_user("system", deactivated_ago=None)
    anonymized = make_deactivated_user("anonymized", deactivated_ago=None)
    User.objects.filter(pk=anonymized.pk).update(anonymized_at=timezone.now())

    response = admin_client.get(reverse("admin:users_user_changelist"), {"deactivation_time": "missing"})

    assert response.status_code == 200
    assert list(response.context["cl"].result_list) == [without_status]


def test_run_log_admin_links_stored_user_ids_to_users(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    would_anonymize = make_deactivated_user("would_anonymize")
    skipped = make_deactivated_user("skipped_user", is_active=True)
    failed = make_deactivated_user("failed_user")
    deleted_id = str(uuid.uuid4())
    run = UserAnonymizationRunFactory(
        source=UserAnonymizationSource.COMMAND,
        dry_run=True,
        anonymized_users=[str(would_anonymize.pk), deleted_id],
        skipped_users=[{"user_id": str(skipped.pk), "reason": UserAnonymizationSkipReason.ACTIVE}],
        failures=[{"user_id": str(failed.pk), "step": "_scrub_audit_logs", "error_type": "IntegrityError"}],
    )

    response = admin_client.get(reverse("admin:users_useranonymizationrun_change", args=[run.pk]))

    content = response.content.decode()
    for user in (would_anonymize, skipped, failed):
        assert f'href="{reverse("admin:users_user_change", args=[user.pk])}"' in content
        assert f">{user.username}</a>" in content
    assert f"{deleted_id} &middot; User not found" in content
    assert "User is active" in content
    assert "_scrub_audit_logs (IntegrityError)" in content


def test_run_log_admin_shows_unknown_skip_reason_as_stored(
    admin_client: Client, make_deactivated_user: Callable[..., User]
) -> None:
    """A skip reason stored by an older version, which is no longer a known reason, is shown as it was stored."""
    skipped = make_deactivated_user("skipped")
    run = UserAnonymizationRunFactory(skipped_users=[{"user_id": str(skipped.pk), "reason": "removed_reason"}])

    response = admin_client.get(reverse("admin:users_useranonymizationrun_change", args=[run.pk]))

    assert response.status_code == 200
    assert f">{skipped.username}</a>" in response.content.decode()
    assert "&middot; removed_reason" in response.content.decode()
