"""Tests for finding the devices that use a device type."""

import pytest
from django.utils import timezone
from factory.django import DjangoModelFactory

from city_furniture.models import CityFurnitureDeviceType, FurnitureSignpostPlan, FurnitureSignpostReal
from city_furniture.tests.factories import CityFurnitureDeviceTypeFactory
from traffic_control.models import (
    AdditionalSignPlan,
    AdditionalSignReal,
    BarrierPlan,
    BarrierReal,
    RoadMarkingPlan,
    RoadMarkingReal,
    SignpostPlan,
    SignpostReal,
    TrafficControlDeviceType,
    TrafficLightPlan,
    TrafficLightReal,
    TrafficSignPlan,
    TrafficSignReal,
)
from traffic_control.services.device_type import (
    DEVICE_MODEL_NAME_KEY,
    device_type_device_counts,
    device_type_device_models,
    device_type_devices,
)
from traffic_control.tests.factories import (
    TrafficControlDeviceTypeFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
)


def test_device_type_device_models() -> None:
    """Every plan and real model with a device type is found, ordered by name."""
    assert device_type_device_models(TrafficControlDeviceType) == [
        AdditionalSignPlan,
        AdditionalSignReal,
        BarrierPlan,
        BarrierReal,
        RoadMarkingPlan,
        RoadMarkingReal,
        SignpostPlan,
        SignpostReal,
        TrafficLightPlan,
        TrafficLightReal,
        TrafficSignPlan,
        TrafficSignReal,
    ]
    assert device_type_device_models(CityFurnitureDeviceType) == [FurnitureSignpostPlan, FurnitureSignpostReal]


@pytest.mark.django_db
def test_device_type_devices_combines_plans_and_reals_newest_first() -> None:
    """Plans and reals of the device type, soft deleted ones included, are one list ordered newest first."""
    device_type = TrafficControlDeviceTypeFactory()
    deleted_real = TrafficSignRealFactory(device_type=device_type, is_active=False, deleted_at=timezone.now())
    plan = TrafficSignPlanFactory(device_type=device_type)
    newest_real = TrafficSignRealFactory(device_type=device_type)
    TrafficSignRealFactory(device_type=TrafficControlDeviceTypeFactory())

    devices = device_type_devices(device_type, [TrafficSignPlan, TrafficSignReal])

    assert [(device["id"], device[DEVICE_MODEL_NAME_KEY]) for device in devices] == [
        (newest_real.pk, "trafficsignreal"),
        (plan.pk, "trafficsignplan"),
        (deleted_real.pk, "trafficsignreal"),
    ]
    assert device_type_device_counts(device_type, TrafficSignReal) == {"total": 2, "active": 1}


@pytest.mark.django_db
@pytest.mark.parametrize("device_type_factory", [TrafficControlDeviceTypeFactory, CityFurnitureDeviceTypeFactory])
def test_device_type_devices_combines_every_device_model(device_type_factory: type[DjangoModelFactory]) -> None:
    """The combined query runs over all device models, so their listed fields have compatible column types."""
    device_type = device_type_factory()

    assert list(device_type_devices(device_type, device_type_device_models(type(device_type)))) == []


def test_device_type_devices_requires_device_models() -> None:
    """Asking for the devices of no models is an error instead of an empty list."""
    with pytest.raises(ValueError):
        device_type_devices(TrafficControlDeviceType(), [])
