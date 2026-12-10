"""Tests for how AD/Tunnistamo login errors are shown to the user and logged."""

import logging
from collections.abc import Callable, Iterator
from typing import NoReturn
from unittest.mock import patch

import pytest
from django.conf import settings as django_settings
from django.http import HttpResponse
from django.test import Client
from django.urls import reverse
from helusers.tunnistamo_oidc import TunnistamoOIDCAuth
from pytest_django.fixtures import SettingsWrapper
from social_core.exceptions import (
    AuthAssociationError,
    AuthConfigurationError,
    AuthSessionError,
    SocialAuthBaseException,
)
from social_core.utils import social_logger

COMPLETE_URL = reverse("social:complete", args=[TunnistamoOIDCAuth.name])


@pytest.fixture(autouse=True)
def debug_off(settings: SettingsWrapper) -> SettingsWrapper:
    """Turns DEBUG off, because the middleware lets errors through when it is on.

    Args:
        settings (SettingsWrapper): The pytest-django settings fixture.

    Returns:
        SettingsWrapper: The modified settings fixture.
    """
    settings.DEBUG = False
    return settings


@pytest.fixture
def social_log(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Captures the records of the social logger, which does not propagate to the root logger.

    Args:
        caplog (pytest.LogCaptureFixture): The pytest log capture fixture.

    Yields:
        pytest.LogCaptureFixture: The log capture fixture, with the social logger's records.
    """
    social_logger.addHandler(caplog.handler)
    try:
        yield caplog
    finally:
        social_logger.removeHandler(caplog.handler)


def _raising(error_class: type[SocialAuthBaseException], code: str) -> Callable[..., NoReturn]:
    """Builds a replacement for the backend's ``complete`` that raises a social-auth error.

    Args:
        error_class (type[SocialAuthBaseException]): The error class to raise.
        code (str): The social-auth error code, which selects the error message.

    Returns:
        Callable[..., NoReturn]: A function that takes the backend and raises the error.
    """

    def complete(backend: TunnistamoOIDCAuth, *args: object, **kwargs: object) -> NoReturn:
        raise error_class(backend, code=code, stage="callback")

    return complete


def _complete_login(client: Client, error_class: type[SocialAuthBaseException], code: str) -> HttpResponse:
    """Completes a Tunnistamo login that raises the given social-auth error.

    Args:
        client (Client): The Django test client.
        error_class (type[SocialAuthBaseException]): The error class to raise.
        code (str): The social-auth error code.

    Returns:
        HttpResponse: The response to the login completion request.
    """
    with patch.object(TunnistamoOIDCAuth, "complete", autospec=True, side_effect=_raising(error_class, code)):
        return client.get(COMPLETE_URL)


@pytest.mark.django_db
def test__social_auth_complete__login_error_is_redirected_to_admin_login_with_message(client: Client) -> None:
    """Checks that a social-auth error redirects to the admin login page, which shows the error message.

    Args:
        client (Client): The Django test client.
    """
    response = _complete_login(client, AuthSessionError, "state_mismatch")

    assert response.status_code == 302
    assert response.url == django_settings.LOGIN_URL
    login_page = client.get(response.url, follow=True)
    assert login_page.status_code == 200
    assert "The authentication response does not match the session." in login_page.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error_class", "code", "level", "has_traceback"),
    (
        (AuthSessionError, "state_mismatch", logging.WARNING, False),
        (AuthAssociationError, "identifier_migration_conflict", logging.ERROR, True),
        (AuthConfigurationError, "invalid_setting", logging.ERROR, True),
    ),
    ids=("session_error", "association_error", "configuration_error"),
)
def test__social_auth_complete__login_error_is_logged_once(
    client: Client,
    social_log: pytest.LogCaptureFixture,
    error_class: type[SocialAuthBaseException],
    code: str,
    level: int,
    has_traceback: bool,
) -> None:
    """Checks that each handled login error is logged once, association and server errors at ERROR level.

    ERROR records reach Sentry. The base middleware logs server errors, ours logs the others.

    Args:
        client (Client): The Django test client.
        social_log (pytest.LogCaptureFixture): The captured records of the social logger.
        error_class (type[SocialAuthBaseException]): The error class to raise.
        code (str): The social-auth error code.
        level (int): The expected log level.
        has_traceback (bool): Whether the record should include the traceback.
    """
    response = _complete_login(client, error_class, code)

    assert response.status_code == 302
    failures = [record for record in social_log.records if record.levelno >= logging.WARNING]
    assert len(failures) == 1
    assert failures[0].levelno == level
    assert f"code={code}" in failures[0].getMessage()
    assert (failures[0].exc_info is not None) is has_traceback


@pytest.mark.django_db
def test__social_auth_complete__login_error_is_raised_when_debug_is_on(
    client: Client, settings: SettingsWrapper
) -> None:
    """Checks that social-auth errors are not caught when DEBUG is on, so that developers see them.

    Args:
        client (Client): The Django test client.
        settings (SettingsWrapper): The pytest-django settings fixture.
    """
    settings.DEBUG = True

    with pytest.raises(AuthSessionError):
        _complete_login(client, AuthSessionError, "state_mismatch")
