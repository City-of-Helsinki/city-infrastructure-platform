"""Tests for the audit logging of maintenance mode changes."""

from http import HTTPStatus

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse

from cityinfra.tests.test_auditlog_gdpr_compliance import user_pii_leaks
from maintenance_mode.models import MaintenanceMode
from traffic_control.tests.factories import UserFactory


@pytest.mark.django_db
def test_admin_change_is_logged_with_actor_and_without_personal_data(client: Client) -> None:
    """Checks that activating maintenance mode in the admin logs the change and the user, but no personal data.

    Args:
        client (Client): The Django test client.
    """
    maintenance_mode = MaintenanceMode.get_instance()
    user = UserFactory(
        username="erika_esimerkinen",
        first_name="Erika",
        last_name="Esimerkinen",
        email="erika.esimerkinen@example.com",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)

    response = client.post(
        reverse("admin:maintenance_mode_maintenancemode_change", args=[maintenance_mode.pk]),
        data={"is_active": "on", "message_fi": "Huolto", "message_en": "Maintenance", "message_sv": "Underhåll"},
    )

    assert response.status_code == HTTPStatus.FOUND
    log = LogEntry.objects.get_for_object(maintenance_mode).get(action=LogEntry.Action.UPDATE)
    assert log.actor == user
    assert log.changes_dict["is_active"] == ["False", "True"]
    assert log.changes_dict["message_en"][1] == "Maintenance"
    assert log.changes_dict["updated_by"] == ["None", str(user.pk)]
    assert user_pii_leaks(user, log) == []


@pytest.mark.django_db
def test_saving_new_instance_over_existing_row_is_logged() -> None:
    """Checks that saving a new instance when the row already exists is logged as an update of that row."""
    maintenance_mode = MaintenanceMode.get_instance()

    MaintenanceMode(is_active=True).save()

    log = LogEntry.objects.get_for_object(maintenance_mode).get(action=LogEntry.Action.UPDATE)
    assert log.changes_dict["is_active"] == ["False", "True"]
