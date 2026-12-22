"""Tests for OIDC API authentication of active and inactive users."""

from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework import status

from drf_custom_auth.tests.utils import OWNER_DATA, patch_oidc_claims
from traffic_control.models import Owner
from traffic_control.tests.factories import UserDeactivationStatusFactory, UserFactory
from users.models import User, UserDeactivationStatus

TOKEN_FIRST_NAME = "Token name"


@pytest.fixture
def deactivation_status(superuser: User) -> UserDeactivationStatus:
    """Deactivates the user.

    Args:
        superuser (User): The user to deactivate.

    Returns:
        UserDeactivationStatus: The deactivation status of the user.
    """
    superuser.is_active = False
    superuser.save(update_fields=["is_active"])
    return UserDeactivationStatusFactory(user=superuser)


def _oidc_request(client: Client, user: User, method: str) -> HttpResponse:
    """Sends an OIDC-authenticated request to the owner list endpoint.

    Only the token verification is replaced. helusers still finds the user, updates its name from the token and saves
    last_api_use.

    Args:
        client (Client): Test client.
        user (User): The user that the token belongs to.
        method (str): "get" or "post".

    Returns:
        HttpResponse: The response.
    """
    data = OWNER_DATA if method == "post" else None
    with patch_oidc_claims(user, given_name=TOKEN_FIRST_NAME):
        return getattr(client, method)(
            reverse("v1:owner-list"),
            data=data,
            content_type="application/json",
            headers={"Authorization": "Bearer token", "Accept-Language": "fi"},
        )


@pytest.mark.parametrize("atomic_requests", (True, False))
@pytest.mark.parametrize("method", ("get", "post"))
def test_inactive_user_is_rejected(
    client: Client,
    superuser: User,
    deactivation_status: UserDeactivationStatus,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    atomic_requests: bool,
) -> None:
    """Test that an inactive user gets 401 and that the request changes nothing.

    helusers updates the user before the user is rejected, which also deletes the deactivation status. The changes must
    be rolled back even if the view does not run in a transaction.
    """
    monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", atomic_requests)
    first_name = superuser.first_name
    log_entry_count = LogEntry.objects.count()

    with patch("drf_custom_auth.authentication._set_audit_log_actor") as set_audit_log_actor:
        response = _oidc_request(client, superuser, method)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.content
    assert response.json() == {"detail": "Käyttäjä ei-aktiivinen tai poistettu."}
    assert response.headers["WWW-Authenticate"] == 'Bearer realm="api"'
    assert not Owner.objects.filter(**OWNER_DATA).exists()
    superuser.refresh_from_db()
    assert superuser.last_api_use is None
    assert superuser.first_name == first_name
    saved_status = UserDeactivationStatus.objects.get(user=superuser)
    assert saved_status.deactivated_at == deactivation_status.deactivated_at
    assert LogEntry.objects.count() == log_entry_count
    set_audit_log_actor.assert_not_called()


@pytest.mark.usefixtures("deactivation_status")
def test_inactive_user_is_rejected_despite_session_of_active_user(client: Client, superuser: User) -> None:
    """Test that a rejected token does not fall back to the session of another, active user."""
    client.force_login(UserFactory(username="session_user", is_staff=True, is_superuser=True))

    response = _oidc_request(client, superuser, "post")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.content
    assert not Owner.objects.filter(**OWNER_DATA).exists()


@pytest.mark.parametrize(
    ("method", "expected_status"), (("get", status.HTTP_200_OK), ("post", status.HTTP_201_CREATED))
)
def test_active_user_is_authenticated(client: Client, superuser: User, method: str, expected_status: int) -> None:
    """Test that an active user's request succeeds and that the changes made by helusers are saved."""
    response = _oidc_request(client, superuser, method)

    assert response.status_code == expected_status, response.content
    assert Owner.objects.filter(**OWNER_DATA).exists() is (method == "post")
    superuser.refresh_from_db()
    assert superuser.last_api_use == timezone.now().date()
    assert superuser.first_name == TOKEN_FIRST_NAME
