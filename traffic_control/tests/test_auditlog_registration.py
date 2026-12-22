"""Tests that models which must be audit logged are registered with django-auditlog."""

import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.db import models

from city_furniture.models import FurnitureSignpostRealOperation
from maintenance_mode.models import MaintenanceMode
from map.models import FeatureTypeEditMapping, IconDrawingConfig, Layer
from traffic_control.models import (
    GroupOperationalArea,
    MountType,
    OperationType,
    Owner,
    PortalType,
    TrafficSignPlanReplacement,
)
from traffic_control.tests.factories import (
    GroupOperationalAreaFactory,
    GroupResponsibleEntityFactory,
    OperationalAreaFactory,
    ResponsibleEntityFactory,
)
from users.models import User, UserDeactivationStatus


@pytest.mark.parametrize(
    "model",
    [
        TrafficSignPlanReplacement,
        FurnitureSignpostRealOperation,
        Owner,
        OperationType,
        MountType,
        PortalType,
        GroupOperationalArea,
        User,
        UserDeactivationStatus,
        Layer,
        FeatureTypeEditMapping,
        IconDrawingConfig,
        MaintenanceMode,
    ],
)
def test_model_is_registered_in_auditlog(model: type[models.Model]) -> None:
    """Checks that the model is registered with auditlog when the apps are ready.

    Args:
        model (type[models.Model]): The model that must be audit logged.
    """
    assert auditlog.contains(model)


@pytest.mark.django_db
def test_group_operational_area_logs_area_changes() -> None:
    """Checks that adding an operational area to a group is logged on the group's operational area settings."""
    group_operational_area = GroupOperationalAreaFactory()

    group_operational_area.areas.add(OperationalAreaFactory())

    log = LogEntry.objects.get_for_object(group_operational_area).order_by("-id").first()
    assert log and "areas" in log.changes_dict


@pytest.mark.django_db
def test_group_responsible_entity_logs_responsible_entity_changes() -> None:
    """Checks that adding a responsible entity to a group is logged on the group's responsible entity settings."""
    group_responsible_entity = GroupResponsibleEntityFactory()

    group_responsible_entity.responsible_entities.add(ResponsibleEntityFactory())

    log = LogEntry.objects.get_for_object(group_responsible_entity).order_by("-id").first()
    assert log and "responsible_entities" in log.changes_dict
