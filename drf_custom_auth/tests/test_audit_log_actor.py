"""Tests that API changes are logged with the authenticated user as the actor."""

from contextvars import Context
from unittest.mock import patch

import pytest
from auditlog.context import auditlog_value
from auditlog.models import LogEntry
from django.db.models.signals import pre_save
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from helusers.oidc import ApiTokenAuthentication
from rest_framework import status

from drf_custom_auth.authentication import _set_audit_log_actor
from drf_custom_auth.tests.utils import basic_auth_header, USER_PASSWORD
from traffic_control.models import Owner, Plan
from traffic_control.tests.factories import PlanFactory, TokenFactory, UserFactory
from traffic_control.tests.utils import plan_payload
from users.models import User

AUTH_METHODS = ("session", "token", "basic", "oidc")


@pytest.fixture
def user(user: User) -> User:
    """Makes the shared user a superuser, so that it can use every endpoint.

    Args:
        user (User): The user from the conftest fixture.

    Returns:
        User: The same user as a superuser.
    """
    user.is_staff = True
    user.is_superuser = True
    user.save()
    return user


def _request_as(
    client: Client, user: User, auth_method: str, method: str, url: str, data: dict | None = None
) -> HttpResponse:
    """Sends JSON to the API as the user, authenticated with the given method.

    Args:
        client (Client): Test client.
        user (User): User making the request.
        auth_method (str): "session", "token", "basic" or "oidc".
        method (str): HTTP method name of the test client, e.g. "post".
        url (str): URL to send the request to.
        data (dict | None): Request data.

    Returns:
        HttpResponse: The response.
    """
    headers = {}
    if auth_method == "session":
        client.force_login(user)
    elif auth_method == "token":
        token = TokenFactory(user=user)
        headers["Authorization"] = f"Token {token.key}"
    elif auth_method == "basic":
        headers["Authorization"] = basic_auth_header(user.username, USER_PASSWORD)

    # Only the JWT verification of helusers is replaced, the request goes through our middleware and authentication
    oidc_result = (user, None) if auth_method == "oidc" else None
    with patch.object(ApiTokenAuthentication, "authenticate", return_value=oidc_result):
        return getattr(client, method)(url, data=data, content_type="application/json", headers=headers)


def _post_as(client: Client, user: User, auth_method: str, url: str, data: dict) -> None:
    """Posts JSON to the API as the user and checks that an object was created.

    Args:
        client (Client): Test client.
        user (User): User making the request.
        auth_method (str): "session", "token", "basic" or "oidc".
        url (str): URL to post to.
        data (dict): Request data.
    """
    response = _request_as(client, user, auth_method, "post", url, data)
    assert response.status_code == status.HTTP_201_CREATED, response.content


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", AUTH_METHODS)
def test_plan_bulk_insert_logs_actor(client: Client, user: User, auth_method: str) -> None:
    """Test that a plan created by bulk insert is logged with the authenticated user as the actor."""
    _post_as(client, user, auth_method, reverse("v1:plan-bulk-insert"), {"plan": plan_payload()})

    entry = LogEntry.objects.get_for_object(Plan.objects.get()).get(action=LogEntry.Action.CREATE)
    assert entry.actor == user


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", AUTH_METHODS)
def test_view_without_audit_logging_mixin_logs_actor(client: Client, user: User, auth_method: str) -> None:
    """Test that a view without AuditLoggingMixin logs the authenticated user as the actor."""
    _post_as(client, user, auth_method, reverse("v1:owner-list"), {"name_fi": "Omistaja", "name_en": "Owner"})

    entry = LogEntry.objects.get_for_object(Owner.objects.get(name_fi="Omistaja")).get()
    assert entry.actor == user


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", AUTH_METHODS)
def test_audit_logging_mixin_logs_actor_without_leaking_receivers(client: Client, user: User, auth_method: str) -> None:
    """Test that AuditLoggingMixin logs the actor and leaves no pre_save receivers behind."""
    receiver_count = len(pre_save.receivers)

    _post_as(client, user, auth_method, reverse("v1:plan-list"), {"name": "Suunnitelma", "decision_id": "DEC-2026"})

    entry = LogEntry.objects.get_for_object(Plan.objects.get()).get(action=LogEntry.Action.CREATE)
    assert entry.actor == user
    assert len(pre_save.receivers) == receiver_count


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", ("token", "basic", "oidc"))
def test_actor_is_authenticated_user_instead_of_session_user(client: Client, user: User, auth_method: str) -> None:
    """Test that the API-authenticated user, not the session user, is logged as the actor."""
    client.force_login(UserFactory(username="session_user"))

    _post_as(client, user, auth_method, reverse("v1:owner-list"), {"name_fi": "Omistaja", "name_en": "Owner"})

    entry = LogEntry.objects.get_for_object(Owner.objects.get(name_fi="Omistaja")).get()
    assert entry.actor == user


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", AUTH_METHODS)
def test_update_logs_actor(client: Client, user: User, auth_method: str) -> None:
    """Test that an update is logged with the authenticated user as the actor."""
    plan = PlanFactory()

    response = _request_as(
        client, user, auth_method, "patch", reverse("v1:plan-detail", kwargs={"pk": plan.pk}), {"name": "Uusi nimi"}
    )

    assert response.status_code == status.HTTP_200_OK, response.content
    entry = LogEntry.objects.get_for_object(plan).get(action=LogEntry.Action.UPDATE)
    assert entry.actor == user


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", AUTH_METHODS)
def test_soft_delete_logs_actor(client: Client, user: User, auth_method: str) -> None:
    """Test that a soft delete is logged with the authenticated user as the actor."""
    plan = PlanFactory()

    response = _request_as(client, user, auth_method, "delete", reverse("v1:plan-detail", kwargs={"pk": plan.pk}))

    assert response.status_code == status.HTTP_204_NO_CONTENT, response.content
    entry = LogEntry.objects.get_for_object(plan).get(action=LogEntry.Action.UPDATE)
    assert entry.actor == user


def test_set_audit_log_actor_without_audit_log_context() -> None:
    """Test that setting the actor outside a request does not create an audit log context."""

    def set_actor_in_fresh_context() -> dict | None:
        """Sets the actor and returns the audit log context afterwards.

        Returns:
            dict | None: The audit log context of the current context.
        """
        _set_audit_log_actor(User(username="api_user"))
        return auditlog_value.get(None)

    # A fresh context has no audit log context, like a thread that has not handled a request yet
    assert Context().run(set_actor_in_fresh_context) is None
