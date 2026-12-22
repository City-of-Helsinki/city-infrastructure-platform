"""Tests for OIDC API authentication of active and inactive users."""

from unittest.mock import patch

import pytest
from django.db import connection
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from helusers.oidc import ApiTokenAuthentication
from rest_framework import status

from traffic_control.models import Owner
from traffic_control.tests.factories import UserDeactivationStatusFactory
from users.models import User, UserDeactivationStatus

OWNER_DATA = {"name_fi": "Omistaja", "name_en": "Owner"}


@pytest.fixture
def user(user: User) -> User:
    """Makes the shared user a superuser, so that only authentication can reject its requests.

    Args:
        user (User): The user from the conftest fixture.

    Returns:
        User: The same user as a superuser.
    """
    user.is_staff = True
    user.is_superuser = True
    user.save()
    return user


@pytest.fixture
def deactivation_status(user: User) -> UserDeactivationStatus:
    """Deactivates the user.

    Args:
        user (User): The user to deactivate.

    Returns:
        UserDeactivationStatus: The deactivation status of the user.
    """
    user.is_active = False
    user.save(update_fields=["is_active"])
    return UserDeactivationStatusFactory(user=user)


def _oidc_request(client: Client, user: User, method: str) -> HttpResponse:
    """Sends an OIDC-authenticated request to the owner list endpoint.

    Only the token verification is replaced. helusers still finds the user and saves last_api_use.

    Args:
        client (Client): Test client.
        user (User): The user that the token belongs to.
        method (str): "get" or "post".

    Returns:
        HttpResponse: The response.
    """
    data = OWNER_DATA if method == "post" else None
    with patch.object(ApiTokenAuthentication, "decode_jwt", return_value={"sub": str(user.uuid)}):
        return getattr(client, method)(
            reverse("v1:owner-list"),
            data=data,
            content_type="application/json",
            headers={"Authorization": "Bearer token"},
        )


@pytest.mark.parametrize("method", ("get", "post"))
def test_inactive_user_is_rejected(
    client: Client, user: User, deactivation_status: UserDeactivationStatus, method: str
) -> None:
    """Test that an inactive user gets 401 and that the request changes nothing.

    helusers saves last_api_use before the user is rejected, which also deletes the deactivation status. Both are
    restored only because ATOMIC_REQUESTS rolls the request back.
    """
    assert connection.settings_dict["ATOMIC_REQUESTS"] is True

    response = _oidc_request(client, user, method)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED, response.content
    assert not Owner.objects.filter(**OWNER_DATA).exists()
    user.refresh_from_db()
    assert user.last_api_use is None
    saved_status = UserDeactivationStatus.objects.get(user=user)
    assert saved_status.deactivated_at == deactivation_status.deactivated_at


@pytest.mark.parametrize(
    ("method", "expected_status"), (("get", status.HTTP_200_OK), ("post", status.HTTP_201_CREATED))
)
def test_active_user_is_authenticated(client: Client, user: User, method: str, expected_status: int) -> None:
    """Test that an active user's request succeeds and updates last_api_use."""
    response = _oidc_request(client, user, method)

    assert response.status_code == expected_status, response.content
    assert Owner.objects.filter(**OWNER_DATA).exists() is (method == "post")
    user.refresh_from_db()
    assert user.last_api_use == timezone.now().date()
