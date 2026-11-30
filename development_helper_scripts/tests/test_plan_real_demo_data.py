"""Tests for the plan admin "reals" demo data script (development_helper_scripts/plan_real_demo_data.py)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from django.db import models
from django.urls import reverse
from pytest_django.fixtures import SettingsWrapper

from city_furniture.enums import CityFurnitureDeviceTypeTargetModel
from city_furniture.models import CityFurnitureDeviceType
from city_furniture.tests.factories import CityFurnitureDeviceTypeFactory
from traffic_control.enums import DeviceTypeTargetModel
from traffic_control.models import (
    AdditionalSignPlan,
    AdditionalSignReal,
    MountPlan,
    MountReal,
    MountType,
    Owner,
    Plan,
    TrafficControlDeviceType,
    TrafficSignPlan,
    TrafficSignReal,
)
from traffic_control.tests.factories import MountTypeFactory, OwnerFactory, TrafficControlDeviceTypeFactory

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "plan_real_demo_data.py"


def _load_script() -> ModuleType:
    """Imports the demo data script as a module. It is a standalone script, not part of a package.

    Returns:
        ModuleType: The imported script module.
    """
    spec = importlib.util.spec_from_file_location("plan_real_demo_data", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = _load_script()

TAGGED_REFERENCE_DATA: list[tuple[type[models.Model], dict[str, str]]] = demo.DELETE_FILTERS[-4:]


def _demo_count(model: type[models.Model]) -> int:
    """Counts the rows of a model tagged with the demo source name.

    Args:
        model (type[models.Model]): The model to count.

    Returns:
        int: The number of demo rows, soft-deleted ones included.
    """
    return model.objects.filter(source_name=demo.SOURCE_NAME).count()


def _tagged_reference_data_count() -> int:
    """Counts the reference data rows the script creates tagged when the database has none to reuse.

    Returns:
        int: The number of tagged owners, mount types and device types.
    """
    return sum(model.objects.filter(**filters).count() for model, filters in TAGGED_REFERENCE_DATA)


@pytest.fixture
def existing_reference_data() -> None:
    """Creates reference data that the script reuses instead of creating tagged rows."""
    OwnerFactory()
    MountTypeFactory()
    for target in DeviceTypeTargetModel:
        TrafficControlDeviceTypeFactory(code=f"EXISTING_{target.value}", target_model=target, icon_file=None)
    CityFurnitureDeviceTypeFactory(
        code="EXISTING_FURNITURE_SIGNPOST",
        target_model=CityFurnitureDeviceTypeTargetModel.FURNITURE_SIGNPOST,
        icon_file=None,
    )


@pytest.fixture
def no_reference_data() -> None:
    """Removes the reference data the script would otherwise reuse, so it has to create tagged rows."""
    TrafficControlDeviceType.objects.filter(target_model__isnull=False).delete()
    CityFurnitureDeviceType.objects.filter(target_model__isnull=False).delete()
    MountType.objects.all().delete()
    Owner.objects.all().delete()


@pytest.mark.django_db
@pytest.mark.usefixtures("existing_reference_data")
def test_create_demo_data_creates_plans_with_reals_and_mount_signs(capsys: pytest.CaptureFixture[str]) -> None:
    """The demo data covers every plan model, the mount sign tables and their edge cases."""
    demo.create_demo_data()

    assert _demo_count(Plan) == 1
    assert not Plan.objects.get(source_name=demo.SOURCE_NAME).derive_location
    for case in demo.CASES:
        plan_model = case.plan_factory._meta.model
        real_model = case.real_factory._meta.model
        plan_instance = plan_model.objects.filter(source_name=demo.SOURCE_NAME, source_id__startswith="DEMO_PLAN_")
        assert plan_instance.count() == 1
        reals = real_model.objects.filter(**{case.plan_field: plan_instance.get()})
        assert sorted(reals.values_list("is_active", flat=True)) == [False, True]
    mount_plan = MountPlan.objects.get(source_name=demo.SOURCE_NAME)
    assert MountReal.objects.get(source_name=demo.SOURCE_NAME).mount_plan == mount_plan
    assert TrafficSignPlan.objects.filter(mount_plan=mount_plan).count() == demo.TRAFFIC_SIGNS_PER_MOUNT + 1
    assert TrafficSignPlan.objects.filter(mount_plan=mount_plan, height__isnull=True).count() == 1
    assert AdditionalSignPlan.objects.filter(parent__mount_plan=mount_plan, mount_plan__isnull=True).count() == 1
    assert AdditionalSignReal.objects.filter(parent__mount_real__mount_plan=mount_plan, is_active=False).count() == 1
    assert TrafficSignReal.objects.filter(mount_real__mount_plan=mount_plan, height__isnull=True).count() == 1
    mount_plan_url = reverse("admin:traffic_control_mountplan_change", args=[mount_plan.pk])
    assert f"mountplan: http://127.0.0.1:8000{mount_plan_url}" in capsys.readouterr().out


@pytest.mark.django_db
@pytest.mark.usefixtures("existing_reference_data")
def test_create_demo_data_reuses_existing_reference_data() -> None:
    """Existing owners, mount types and device types are used, so no tagged reference data is created."""
    demo.create_demo_data()

    assert _tagged_reference_data_count() == 0


@pytest.mark.django_db
@pytest.mark.usefixtures("no_reference_data")
def test_create_demo_data_creates_tagged_reference_data_when_missing() -> None:
    """Missing reference data is created tagged, with one device type per target model the script uses."""
    demo.create_demo_data()

    assert Owner.objects.get().name_fi == demo.SOURCE_NAME
    assert MountType.objects.get().code == demo.SOURCE_NAME
    used_targets = set(DeviceTypeTargetModel) - {DeviceTypeTargetModel.OTHER}
    assert set(TrafficControlDeviceType.objects.filter(target_model__isnull=False).values_list("code", flat=True)) == {
        f"{demo.DEVICE_TYPE_CODE_PREFIX}{target.value}" for target in used_targets
    }
    assert CityFurnitureDeviceType.objects.get(target_model__isnull=False).code.startswith(demo.DEVICE_TYPE_CODE_PREFIX)


@pytest.mark.django_db
@pytest.mark.parametrize("reference_data", ["existing_reference_data", "no_reference_data"])
def test_delete_demo_data_removes_all_demo_rows(
    request: pytest.FixtureRequest, reference_data: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Deleting removes every demo row and every tagged reference row."""
    request.getfixturevalue(reference_data)
    demo.create_demo_data()

    demo.delete_demo_data()

    for model, filters in demo.DELETE_FILTERS:
        assert not model.objects.filter(**filters).exists(), model.__name__
    assert "Plan: 1 deleted" in capsys.readouterr().out


@pytest.mark.django_db
@pytest.mark.usefixtures("existing_reference_data")
def test_delete_demo_data_keeps_reused_reference_data() -> None:
    """Reference data that existed before the script ran is not deleted."""
    reference_counts = [Owner.objects.count(), MountType.objects.count(), TrafficControlDeviceType.objects.count()]
    demo.create_demo_data()

    demo.delete_demo_data()

    assert [Owner.objects.count(), MountType.objects.count(), TrafficControlDeviceType.objects.count()] == (
        reference_counts
    )


@pytest.mark.parametrize(
    "argv, expected_call",
    [
        pytest.param([], "create_demo_data", id="create"),
        pytest.param(["--delete"], "delete_demo_data", id="delete"),
    ],
)
def test_main_runs_the_selected_action(
    monkeypatch: pytest.MonkeyPatch, settings: SettingsWrapper, argv: list[str], expected_call: str
) -> None:
    """With DEBUG on, ``main`` creates the demo data, or deletes it with ``--delete``."""
    settings.DEBUG = True
    calls: list[str] = []
    monkeypatch.setattr(sys, "argv", ["plan_real_demo_data.py", *argv])
    for name in ("create_demo_data", "delete_demo_data"):
        monkeypatch.setattr(demo, name, lambda name=name: calls.append(name))

    demo.main()

    assert calls == [expected_call]


@pytest.mark.parametrize("argv", [[], ["--delete"]])
def test_main_refuses_to_run_without_debug(
    monkeypatch: pytest.MonkeyPatch,
    settings: SettingsWrapper,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    """With DEBUG off, ``main`` exits with an error before touching the database."""
    settings.DEBUG = False
    calls: list[str] = []
    monkeypatch.setattr(sys, "argv", ["plan_real_demo_data.py", *argv])
    for name in ("create_demo_data", "delete_demo_data"):
        monkeypatch.setattr(demo, name, lambda name=name: calls.append(name))

    with pytest.raises(SystemExit) as exc_info:
        demo.main()

    assert exc_info.value.code == 1
    assert calls == []
    assert "Refusing to run" in capsys.readouterr().err
