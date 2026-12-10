"""Tests for logging in with Tunnistamo associations created before social-auth-core 6.

social_django migration 0018 adds ``UserSocialAuth.id_key``. Associations created before it have an empty
``id_key`` until it is backfilled, and the login pipeline looks them up with the backend's ``id_key()``.
"""

import importlib
import uuid
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.apps.registry import Apps
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.http import HttpResponse
from django.test import RequestFactory
from helusers.tunnistamo_oidc import TunnistamoOIDCAuth
from social_core.pipeline.social_auth import social_user
from social_django.models import UserSocialAuth
from social_django.utils import load_strategy

from traffic_control.tests.factories import UserSocialAuthFactory

users_backfill = importlib.import_module("users.migrations.0014_backfill_tunnistamo_id_key")
social_django_backfill = importlib.import_module("social_django.migrations.0020_backfill_id_keys")

# Old associations store the token subject in extra_data["id"]. helusers turns a non-UUID subject into a UUID
# uid, so the stored subject can differ from the uid.
EXTRA_DATA_CASES = {
    "subject_is_uid": lambda uid: {"id": uid},
    "no_stored_subject": lambda uid: {},
    "subject_differs_from_uid": lambda uid: {"id": "pairwise-subject"},
}


@pytest.fixture
def tunnistamo_backend(rf: RequestFactory) -> TunnistamoOIDCAuth:
    """Builds a Tunnistamo backend bound to a request that has a session.

    Args:
        rf (RequestFactory): Django request factory.

    Returns:
        TunnistamoOIDCAuth: The backend, as the login pipeline receives it.
    """
    request = rf.get("/auth/complete/tunnistamo/")
    SessionMiddleware(lambda _request: HttpResponse()).process_request(request)
    return TunnistamoOIDCAuth(load_strategy(request))


def _run_migration_function(function: Callable[[Apps, BaseDatabaseSchemaEditor], None]) -> None:
    """Runs a RunPython migration function against the current test database.

    Args:
        function (Callable[[Apps, BaseDatabaseSchemaEditor], None]): The migration function.

    Returns:
        None
    """
    function(apps, SimpleNamespace(connection=connection))


def _log_in(backend: TunnistamoOIDCAuth, uid: str) -> dict:
    """Runs the social_user login pipeline step for a Tunnistamo subject.

    Args:
        backend (TunnistamoOIDCAuth): The backend the pipeline receives.
        uid (str): The user identifier from the token.

    Returns:
        dict: The pipeline step's result, with the found association and user.
    """
    return social_user(backend, uid, id_key=backend.id_key(), response={"sub": uid})


def test_backend_id_key_matches_backfilled_id_key(tunnistamo_backend: TunnistamoOIDCAuth) -> None:
    """Test that the backfill uses the id_key that the Tunnistamo backend logs in with.

    Args:
        tunnistamo_backend (TunnistamoOIDCAuth): The backend the pipeline receives.

    Returns:
        None
    """
    assert tunnistamo_backend.id_key() == users_backfill.ID_KEY


@pytest.mark.django_db
@pytest.mark.parametrize("make_extra_data", EXTRA_DATA_CASES.values(), ids=EXTRA_DATA_CASES.keys())
def test_login_finds_old_tunnistamo_association_after_backfill(
    tunnistamo_backend: TunnistamoOIDCAuth, make_extra_data: Callable[[str], dict]
) -> None:
    """Test that the login pipeline returns an old Tunnistamo association once its id_key is backfilled.

    Args:
        tunnistamo_backend (TunnistamoOIDCAuth): The backend the pipeline receives.
        make_extra_data (Callable[[str], dict]): Builds the old association's extra data from its uid.

    Returns:
        None
    """
    uid = str(uuid.uuid4())
    social = UserSocialAuthFactory(uid=uid, extra_data=make_extra_data(uid))

    _run_migration_function(users_backfill.backfill_tunnistamo_id_key)
    result = _log_in(tunnistamo_backend, uid)

    assert result["social"] == social
    assert result["user"] == social.user
    assert result["is_new"] is False


@pytest.mark.django_db
def test_social_django_backfill_sets_tunnistamo_id_key_from_settings() -> None:
    """Test that social_django 0020 backfills Tunnistamo associations through SOCIAL_AUTH_OLD_ID_KEYS.

    This is the path that fixes environments that have not run the social_django migrations yet.

    Returns:
        None
    """
    social = UserSocialAuthFactory()

    _run_migration_function(social_django_backfill.backfill_id_keys)

    assert UserSocialAuth.objects.get(pk=social.pk).id_key == users_backfill.ID_KEY


@pytest.mark.django_db
def test_backfill_only_changes_tunnistamo_associations_without_id_key() -> None:
    """Test that the users 0014 backfill leaves other providers and already keyed associations unchanged.

    Returns:
        None
    """
    tunnistamo = UserSocialAuthFactory()
    other_provider = UserSocialAuthFactory(provider="other-provider")
    already_keyed = UserSocialAuthFactory(id_key="custom")

    _run_migration_function(users_backfill.backfill_tunnistamo_id_key)

    assert UserSocialAuth.objects.get(pk=tunnistamo.pk).id_key == "sub"
    assert UserSocialAuth.objects.get(pk=other_provider.pk).id_key == ""
    assert UserSocialAuth.objects.get(pk=already_keyed.pk).id_key == "custom"
