"""Tests that API changes are logged with the authenticated user as the actor."""

import base64
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse
from helusers.oidc import ApiTokenAuthentication
from rest_framework import status
from rest_framework.authtoken.models import Token

from drf_custom_auth.authentication import _set_audit_log_actor
from traffic_control.models import Owner, Plan
from traffic_control.tests.factories import UserFactory
from traffic_control.tests.test_plan_bulk_insert_api import plan_payload
from users.models import User

PASSWORD = "testpass123"


@pytest.fixture
def user() -> User:
    api_user = UserFactory(username="api_user", is_staff=True, is_superuser=True)
    api_user.set_password(PASSWORD)
    api_user.save()
    return api_user


def _post_as(client: Client, user: User, auth_method: str, url: str, data: dict) -> None:
    """Posts JSON to the API as the user, authenticated with the given method.

    Args:
        client (Client): Test client.
        user (User): User making the request.
        auth_method (str): "session", "token", "basic" or "oidc".
        url (str): URL to post to.
        data (dict): Request data.
    """
    headers = {}
    if auth_method == "session":
        client.force_login(user)
    elif auth_method == "token":
        headers["Authorization"] = f"Token {Token.objects.create(user=user).key}"
    elif auth_method == "basic":
        credentials = base64.b64encode(f"{user.username}:{PASSWORD}".encode()).decode()
        headers["Authorization"] = f"Basic {credentials}"

    # Only the JWT verification of helusers is replaced, the request goes through our middleware and authentication
    oidc_result = (user, None) if auth_method == "oidc" else None
    with patch.object(ApiTokenAuthentication, "authenticate", return_value=oidc_result):
        response = client.post(url, data=data, content_type="application/json", headers=headers)

    assert response.status_code == status.HTTP_201_CREATED, response.content


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", ("session", "token", "basic", "oidc"))
def test_plan_bulk_insert_logs_actor(client: Client, user: User, auth_method: str) -> None:
    _post_as(client, user, auth_method, reverse("v1:plan-bulk-insert"), {"plan": plan_payload()})

    entry = LogEntry.objects.get_for_object(Plan.objects.get()).get(action=LogEntry.Action.CREATE)
    assert entry.actor == user


@pytest.mark.django_db
@pytest.mark.parametrize("auth_method", ("session", "token", "basic", "oidc"))
def test_view_without_audit_logging_mixin_logs_actor(client: Client, user: User, auth_method: str) -> None:
    _post_as(client, user, auth_method, reverse("v1:owner-list"), {"name_fi": "Omistaja", "name_en": "Owner"})

    entry = LogEntry.objects.get_for_object(Owner.objects.get(name_fi="Omistaja")).get()
    assert entry.actor == user


def test_set_audit_log_actor_without_audit_log_context() -> None:
    with patch("drf_custom_auth.authentication.auditlog_value") as auditlog_value:
        auditlog_value.get.return_value = None

        _set_audit_log_actor(User(username="api_user"))

    auditlog_value.get.assert_called_once_with(None)
