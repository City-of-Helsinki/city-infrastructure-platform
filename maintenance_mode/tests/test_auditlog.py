"""Tests for the audit logging of maintenance mode changes."""

from http import HTTPStatus

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse

from cityinfra.tests.test_auditlog_gdpr_compliance import user_pii_leaks
from maintenance_mode.models import MaintenanceMode
from traffic_control.tests.factories import UserFactory
from users.models import User

MESSAGES = {"message_fi": "Huolto", "message_en": "Maintenance", "message_sv": "Underhåll"}


@pytest.fixture
def superuser(client: Client) -> User:
    """Creates a superuser with personal data and logs them in.

    Args:
        client (Client): The Django test client.

    Returns:
        User: The logged in superuser.
    """
    user = UserFactory(
        username="erika_esimerkinen",
        first_name="Erika",
        last_name="Esimerkinen",
        email="erika.esimerkinen@example.com",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)
    return user


@pytest.mark.django_db
def test_admin_creation_is_logged_with_actor_and_without_personal_data(client: Client, superuser: User) -> None:
    """Checks that creating the configuration in the admin logs the values and the user, but no personal data.

    Args:
        client (Client): The Django test client.
        superuser (User): The logged in superuser.
    """
    response = client.post(
        reverse("admin:maintenance_mode_maintenancemode_add"),
        data={"is_active": "on", **MESSAGES},
    )

    assert response.status_code == HTTPStatus.FOUND
    log = LogEntry.objects.get_for_object(MaintenanceMode.objects.get()).get()
    assert log.action == LogEntry.Action.CREATE
    assert log.actor == superuser
    assert log.changes_dict["is_active"] == ["None", "True"]
    assert user_pii_leaks(superuser, log) == []


@pytest.mark.django_db
def test_admin_change_is_logged_with_actor_and_without_personal_data(
    client: Client, superuser: User, maintenance_mode: MaintenanceMode
) -> None:
    """Checks that activating maintenance mode in the admin logs the change and the user, but no personal data.

    Args:
        client (Client): The Django test client.
        superuser (User): The logged in superuser.
        maintenance_mode (MaintenanceMode): The inactive maintenance mode instance.
    """
    old_messages = {field: getattr(maintenance_mode, field) for field in MESSAGES}

    response = client.post(
        reverse("admin:maintenance_mode_maintenancemode_change", args=[maintenance_mode.pk]),
        data={"is_active": "on", **MESSAGES},
    )

    assert response.status_code == HTTPStatus.FOUND
    log = LogEntry.objects.get_for_object(maintenance_mode).get(action=LogEntry.Action.UPDATE)
    assert log.actor == superuser
    assert log.changes_dict == {
        "is_active": ["False", "True"],
        "updated_by": ["None", str(superuser.pk)],
        **{field: [old_messages[field], new_message] for field, new_message in MESSAGES.items()},
    }
    assert user_pii_leaks(superuser, log) == []


@pytest.mark.django_db
def test_admin_deactivation_during_maintenance_is_logged_with_actor(client: Client, superuser: User) -> None:
    """Checks that a superuser can deactivate an active maintenance mode, and that the change and the user are logged.

    Args:
        client (Client): The Django test client.
        superuser (User): The logged in superuser.
    """
    maintenance_mode = MaintenanceMode(is_active=True)
    maintenance_mode.save()

    response = client.post(
        reverse("admin:maintenance_mode_maintenancemode_change", args=[maintenance_mode.pk]),
        data=MESSAGES,
    )

    assert response.status_code == HTTPStatus.FOUND
    log = LogEntry.objects.get_for_object(maintenance_mode).get(action=LogEntry.Action.UPDATE)
    assert log.actor == superuser
    assert log.changes_dict["is_active"] == ["True", "False"]


@pytest.mark.django_db
def test_saving_new_instance_over_existing_row_is_logged(maintenance_mode: MaintenanceMode) -> None:
    """Checks that saving a new instance when the row already exists is logged as an update of that row.

    Args:
        maintenance_mode (MaintenanceMode): The inactive maintenance mode instance.
    """
    MaintenanceMode(is_active=True).save()

    log = LogEntry.objects.get_for_object(maintenance_mode).get(action=LogEntry.Action.UPDATE)
    assert log.changes_dict == {"is_active": ["False", "True"]}


@pytest.mark.django_db
def test_saving_identical_new_instance_over_existing_row_is_not_logged(maintenance_mode: MaintenanceMode) -> None:
    """Checks that saving a new instance with the same values as the existing row creates no update entry.

    Args:
        maintenance_mode (MaintenanceMode): The inactive maintenance mode instance.
    """
    MaintenanceMode().save()

    assert not LogEntry.objects.get_for_object(maintenance_mode).filter(action=LogEntry.Action.UPDATE).exists()
