"""Creates or deletes local demo data for checking the plan admin "reals" inlines (LIIK-719).

The script uses the test factories and creates:
    * For TrafficSignPlan, AdditionalSignPlan, BarrierPlan, RoadMarkingPlan, SignpostPlan, TrafficLightPlan and
      FurnitureSignpostPlan: one plan instance with one active and one soft-deleted real linked to it. A plan
      instance can have only one active real (unique constraint).
    * Additional sign plans under the TrafficSignPlan above: a few active ones at different heights and one
      soft-deleted one.
    * One MountPlan with a linked MountReal. Both carry a few traffic signs at different heights (plans on the
      MountPlan, reals on the MountReal), and each traffic sign has three additional signs below it. For the
      mount plan's "Traffic sign plans and additional sign plans" table, the sign plans also include edge cases:
      the lowest additional sign plan of the first traffic sign plan is linked to the mount only through its
      parent, the lowest one of the second is soft-deleted, and one extra traffic sign plan has no height (listed
      last).

All plan instances belong to a dedicated demo Plan with ``derive_location`` turned off, so no existing plan's
location is touched. Existing owner, mount type and device types from the database are reused when available.
Every created row gets ``source_name = "LOCAL_DEMO_LIIK_719"`` so it can be removed afterwards.

Usage (from the repository root):
    python development_helper_scripts/plan_real_demo_data.py            # create demo data and print admin links
    python development_helper_scripts/plan_real_demo_data.py --delete   # delete the demo data

Local development only.
"""

import argparse
import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cityinfra.settings")

import django  # noqa: E402

django.setup()

from django.contrib.gis.geos import Point  # noqa: E402
from django.db import models, transaction  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402
from factory.django import DjangoModelFactory  # noqa: E402

from city_furniture.enums import CityFurnitureDeviceTypeTargetModel  # noqa: E402
from city_furniture.models import (  # noqa: E402
    CityFurnitureDeviceType,
    FurnitureSignpostPlan,
    FurnitureSignpostReal,
)
from city_furniture.tests.factories import FurnitureSignpostPlanFactory, FurnitureSignpostRealFactory  # noqa: E402
from traffic_control.enums import DeviceTypeTargetModel  # noqa: E402
from traffic_control.models import (  # noqa: E402
    AdditionalSignPlan,
    AdditionalSignReal,
    BarrierPlan,
    BarrierReal,
    MountPlan,
    MountReal,
    MountType,
    Owner,
    Plan,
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
from traffic_control.tests.factories import (  # noqa: E402
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    BarrierPlanFactory,
    BarrierRealFactory,
    MountPlanFactory,
    MountRealFactory,
    PlanFactory,
    RoadMarkingPlanFactory,
    RoadMarkingRealFactory,
    SignpostPlanFactory,
    SignpostRealFactory,
    TrafficLightPlanFactory,
    TrafficLightRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
)

SOURCE_NAME = "LOCAL_DEMO_LIIK_719"
TRAFFIC_SIGNS_PER_MOUNT = 3
ADDITIONAL_SIGNS_PER_TRAFFIC_SIGN = 3
TOP_SIGN_HEIGHT_CM = 400
TRAFFIC_SIGN_SPACING_CM = 120
ADDITIONAL_SIGN_SPACING_CM = 30
ADDITIONAL_SIGN_PLANS_PER_TRAFFIC_SIGN_PLAN = 3
TRAFFIC_SIGN_PLAN_HEIGHT_CM = 280


@dataclass(frozen=True)
class PlanRealCase:
    """One plan model and its real model to create demo data for.

    Attributes:
        plan_factory (type[DjangoModelFactory]): Factory of the plan model.
        real_factory (type[DjangoModelFactory]): Factory of the real model.
        plan_field (str): Name of the real model's foreign key to the plan model.
        device_type (Callable[[], models.Model | None]): Returns an existing device type to use, if any.
        plan_overrides (dict[str, Any]): Extra plan factory arguments, e.g. to skip SubFactories that would create
            untagged related rows.
        real_overrides (dict[str, Any]): Extra real factory arguments, for the same purpose.
    """

    plan_factory: type[DjangoModelFactory]
    real_factory: type[DjangoModelFactory]
    plan_field: str
    device_type: Callable[[], models.Model | None]
    plan_overrides: dict[str, Any] = field(default_factory=dict)
    real_overrides: dict[str, Any] = field(default_factory=dict)


def _device_type(target: DeviceTypeTargetModel) -> TrafficControlDeviceType | None:
    """Finds an existing device type for the target model, or any device type.

    Args:
        target (DeviceTypeTargetModel): The target model the device type should belong to.

    Returns:
        TrafficControlDeviceType | None: A matching device type, any device type, or None if there are none.
    """
    return (
        TrafficControlDeviceType.objects.filter(target_model=target).first() or TrafficControlDeviceType.objects.first()
    )


def _furniture_device_type() -> CityFurnitureDeviceType | None:
    """Finds an existing furniture signpost device type, or any city furniture device type.

    Returns:
        CityFurnitureDeviceType | None: A matching device type, any device type, or None if there are none.
    """
    return (
        CityFurnitureDeviceType.objects.filter(
            target_model=CityFurnitureDeviceTypeTargetModel.FURNITURE_SIGNPOST
        ).first()
        or CityFurnitureDeviceType.objects.first()
    )


CASES: list[PlanRealCase] = [
    PlanRealCase(
        TrafficSignPlanFactory,
        TrafficSignRealFactory,
        "traffic_sign_plan",
        lambda: _device_type(DeviceTypeTargetModel.TRAFFIC_SIGN),
        real_overrides={"mount_real": None},
    ),
    PlanRealCase(
        AdditionalSignPlanFactory,
        AdditionalSignRealFactory,
        "additional_sign_plan",
        lambda: _device_type(DeviceTypeTargetModel.ADDITIONAL_SIGN),
        plan_overrides={"parent": None},
        real_overrides={"parent": None, "mount_real": None},
    ),
    PlanRealCase(
        BarrierPlanFactory, BarrierRealFactory, "barrier_plan", lambda: _device_type(DeviceTypeTargetModel.BARRIER)
    ),
    PlanRealCase(
        RoadMarkingPlanFactory,
        RoadMarkingRealFactory,
        "road_marking_plan",
        lambda: _device_type(DeviceTypeTargetModel.ROAD_MARKING),
    ),
    PlanRealCase(
        SignpostPlanFactory,
        SignpostRealFactory,
        "signpost_plan",
        lambda: _device_type(DeviceTypeTargetModel.SIGNPOST),
        real_overrides={"mount_real": None},
    ),
    PlanRealCase(
        TrafficLightPlanFactory,
        TrafficLightRealFactory,
        "traffic_light_plan",
        lambda: _device_type(DeviceTypeTargetModel.TRAFFIC_LIGHT),
    ),
    PlanRealCase(
        FurnitureSignpostPlanFactory,
        FurnitureSignpostRealFactory,
        "furniture_signpost_plan",
        _furniture_device_type,
        plan_overrides={"mount_plan": None, "created_by": None, "updated_by": None},
    ),
]

# Children before parents: the foreign keys between these models use on_delete=PROTECT.
DELETE_ORDER: list[type[models.Model]] = [
    AdditionalSignReal,
    TrafficSignReal,
    BarrierReal,
    RoadMarkingReal,
    SignpostReal,
    TrafficLightReal,
    FurnitureSignpostReal,
    MountReal,
    AdditionalSignPlan,
    TrafficSignPlan,
    BarrierPlan,
    RoadMarkingPlan,
    SignpostPlan,
    TrafficLightPlan,
    FurnitureSignpostPlan,
    MountPlan,
    Plan,
]


def _without_none(**kwargs: Any) -> dict[str, Any]:
    """Drops None values so that the factory falls back to its own SubFactory.

    Args:
        **kwargs (Any): Candidate factory keyword arguments.

    Returns:
        dict[str, Any]: The keyword arguments whose value is not None.
    """
    return {key: value for key, value in kwargs.items() if value is not None}


def _source_id(prefix: str) -> str:
    """Builds a unique source id so that factory get_or_create always creates a new row.

    Args:
        prefix (str): The prefix of the source id.

    Returns:
        str: The unique source id.
    """
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _demo_ids(prefix: str) -> dict[str, str]:
    """Builds the source id and source name keyword arguments shared by all demo rows.

    Args:
        prefix (str): The prefix of the source id.

    Returns:
        dict[str, str]: The ``source_id`` and ``source_name`` keyword arguments.
    """
    return {"source_id": _source_id(prefix), "source_name": SOURCE_NAME}


def _soft_delete_fields(soft_deleted: bool) -> dict[str, Any]:
    """Builds the factory keyword arguments that mark a row as soft-deleted.

    Args:
        soft_deleted (bool): Whether the row should be soft-deleted.

    Returns:
        dict[str, Any]: The soft delete fields, or an empty dict for an active row.
    """
    return {"is_active": False, "deleted_at": timezone.now()} if soft_deleted else {}


def _at_height(base: Point, height_cm: int) -> Point:
    """Returns a copy of the point with the z coordinate set to the given height.

    Args:
        base (Point): The point whose x and y coordinates are used.
        height_cm (int): The height in centimetres.

    Returns:
        Point: A 3D point at the given height.
    """
    return Point(base.x, base.y, height_cm / 100, srid=base.srid)


def _print_admin_link(obj: models.Model) -> None:
    """Prints the local admin change link of an object.

    Args:
        obj (models.Model): The object to link to.
    """
    meta = obj._meta
    url = reverse(f"admin:{meta.app_label}_{meta.model_name}_change", args=[obj.pk])
    print(f"{meta.model_name}: http://127.0.0.1:8000{url}")


def _create_plan_with_reals(owner: Owner | None, plan: Plan | None) -> dict[type[models.Model], models.Model]:
    """Creates one plan instance with linked reals for each case in ``CASES`` and prints the plan links.

    Args:
        owner (Owner | None): The owner to use, or None to let the factory create one.
        plan (Plan | None): The plan to attach plan instances to, or None to let the factory create one.

    Returns:
        dict[type[models.Model], models.Model]: The created plan instances keyed by their model.
    """
    plan_instances: dict[type[models.Model], models.Model] = {}
    for case in CASES:
        device_type = case.device_type()
        plan_instance = case.plan_factory(
            **_demo_ids("DEMO_PLAN"),
            **_without_none(owner=owner, plan=plan, device_type=device_type),
            **case.plan_overrides,
        )
        # Only one active real per plan instance is allowed, so the second one is soft-deleted.
        for soft_deleted in (True, False):
            case.real_factory(
                **_demo_ids("DEMO_REAL"),
                **{case.plan_field: plan_instance},
                **_without_none(owner=owner, device_type=device_type),
                **_soft_delete_fields(soft_deleted),
                **case.real_overrides,
            )
        plan_instances[type(plan_instance)] = plan_instance
        _print_admin_link(plan_instance)
    return plan_instances


def _create_additional_sign_plans(traffic_sign_plan: TrafficSignPlan, owner: Owner | None, plan: Plan | None) -> None:
    """Creates additional sign plans below a traffic sign plan: active ones and one soft-deleted one.

    Args:
        traffic_sign_plan (TrafficSignPlan): The parent traffic sign plan.
        owner (Owner | None): The owner to use, or None to let the factory create one.
        plan (Plan | None): The plan to attach the additional sign plans to, or None to let the factory create one.
    """
    device_type = _device_type(DeviceTypeTargetModel.ADDITIONAL_SIGN)
    # The last one, lowest on the pole, is soft-deleted.
    for index in range(1, ADDITIONAL_SIGN_PLANS_PER_TRAFFIC_SIGN_PLAN + 2):
        height = TRAFFIC_SIGN_PLAN_HEIGHT_CM - index * ADDITIONAL_SIGN_SPACING_CM
        AdditionalSignPlanFactory(
            **_demo_ids("DEMO_ADDITIONAL_SIGN_PLAN"),
            parent=traffic_sign_plan,
            location=_at_height(traffic_sign_plan.location, height),
            height=height,
            **_without_none(owner=owner, plan=plan, device_type=device_type),
            **_soft_delete_fields(index > ADDITIONAL_SIGN_PLANS_PER_TRAFFIC_SIGN_PLAN),
        )


def _create_additional_signs(traffic_sign: TrafficSignReal, owner: Owner | None, mount_type: MountType | None) -> None:
    """Creates additional sign reals below a traffic sign real on the same mount.

    Args:
        traffic_sign (TrafficSignReal): The parent traffic sign real.
        owner (Owner | None): The owner to use, or None to let the factory create one.
        mount_type (MountType | None): The mount type to use, or None to let the factory create one.
    """
    device_type = _device_type(DeviceTypeTargetModel.ADDITIONAL_SIGN)
    for index in range(1, ADDITIONAL_SIGNS_PER_TRAFFIC_SIGN + 1):
        height = traffic_sign.height - index * ADDITIONAL_SIGN_SPACING_CM
        AdditionalSignRealFactory(
            **_demo_ids("DEMO_ADDITIONAL_SIGN_REAL"),
            parent=traffic_sign,
            mount_real=traffic_sign.mount_real,
            location=_at_height(traffic_sign.location, height),
            height=height,
            **_without_none(owner=owner, device_type=device_type, mount_type=mount_type),
        )


def _create_mount_plan_signs(mount_plan: MountPlan, owner: Owner | None, plan: Plan | None) -> None:
    """Creates traffic sign plans on a mount plan, each with additional sign plans below it.

    Args:
        mount_plan (MountPlan): The mount plan carrying the signs.
        owner (Owner | None): The owner to use, or None to let the factory create one.
        plan (Plan | None): The plan to attach the sign plans to, or None to let the factory create one.
    """
    traffic_sign_device_type = _device_type(DeviceTypeTargetModel.TRAFFIC_SIGN)
    additional_sign_device_type = _device_type(DeviceTypeTargetModel.ADDITIONAL_SIGN)
    for index in range(TRAFFIC_SIGNS_PER_MOUNT):
        height = TOP_SIGN_HEIGHT_CM - index * TRAFFIC_SIGN_SPACING_CM
        traffic_sign_plan = TrafficSignPlanFactory(
            **_demo_ids("DEMO_MOUNT_TRAFFIC_SIGN_PLAN"),
            mount_plan=mount_plan,
            location=_at_height(mount_plan.location, height),
            height=height,
            **_without_none(owner=owner, plan=plan, device_type=traffic_sign_device_type),
        )
        for sub_index in range(1, ADDITIONAL_SIGNS_PER_TRAFFIC_SIGN + 1):
            additional_height = height - sub_index * ADDITIONAL_SIGN_SPACING_CM
            is_lowest = sub_index == ADDITIONAL_SIGNS_PER_TRAFFIC_SIGN
            AdditionalSignPlanFactory(
                **_demo_ids("DEMO_MOUNT_ADDITIONAL_SIGN_PLAN"),
                # Edge case: linked to the mount only through its parent traffic sign plan.
                mount_plan=None if is_lowest and index == 0 else mount_plan,
                parent=traffic_sign_plan,
                location=_at_height(mount_plan.location, additional_height),
                height=additional_height,
                **_without_none(owner=owner, plan=plan, device_type=additional_sign_device_type),
                # Edge case: soft-deleted, still listed.
                **_soft_delete_fields(is_lowest and index == 1),
            )
    # Edge case: no height, listed last.
    TrafficSignPlanFactory(
        **_demo_ids("DEMO_MOUNT_TRAFFIC_SIGN_PLAN"),
        mount_plan=mount_plan,
        location=mount_plan.location,
        height=None,
        **_without_none(owner=owner, plan=plan, device_type=traffic_sign_device_type),
    )


def _create_mount_with_signs(owner: Owner | None, plan: Plan | None) -> None:
    """Creates a mount plan and a linked mount real carrying traffic signs with additional signs.

    Args:
        owner (Owner | None): The owner to use, or None to let the factory create one.
        plan (Plan | None): The plan to attach the mount plan to, or None to let the factory create one.
    """
    mount_type = MountType.objects.first()
    mount_plan = MountPlanFactory(
        **_demo_ids("DEMO_MOUNT_PLAN"),
        **_without_none(owner=owner, plan=plan, mount_type=mount_type),
    )
    _create_mount_plan_signs(mount_plan, owner, plan)
    mount_real = MountRealFactory(
        **_demo_ids("DEMO_MOUNT_REAL"),
        mount_plan=mount_plan,
        portal_type=None,
        **_without_none(owner=owner, mount_type=mount_type),
    )
    device_type = _device_type(DeviceTypeTargetModel.TRAFFIC_SIGN)
    for index in range(TRAFFIC_SIGNS_PER_MOUNT):
        height = TOP_SIGN_HEIGHT_CM - index * TRAFFIC_SIGN_SPACING_CM
        traffic_sign = TrafficSignRealFactory(
            **_demo_ids("DEMO_TRAFFIC_SIGN_REAL"),
            mount_real=mount_real,
            location=_at_height(mount_real.location, height),
            height=height,
            **_without_none(owner=owner, device_type=device_type, mount_type=mount_type),
        )
        _create_additional_signs(traffic_sign, owner, mount_type)
    _print_admin_link(mount_plan)
    _print_admin_link(mount_real)


def _create_demo_plan() -> Plan:
    """Creates the demo Plan that groups the demo plan instances.

    ``derive_location`` is off so that saving plan instances does not recalculate the plan's location.

    Returns:
        Plan: The created demo plan.
    """
    return PlanFactory(
        **_demo_ids("DEMO_PLAN"),
        name=f"Demo plan ({SOURCE_NAME})",
        derive_location=False,
        created_by=None,
        updated_by=None,
    )


@transaction.atomic
def create_demo_data() -> None:
    """Creates all demo data and prints the admin change links of the created plan instances and mount real."""
    owner = Owner.objects.first()
    plan = _create_demo_plan()
    _print_admin_link(plan)
    plan_instances = _create_plan_with_reals(owner, plan)
    _create_additional_sign_plans(plan_instances[TrafficSignPlan], owner, plan)
    _create_mount_with_signs(owner, plan)


@transaction.atomic
def delete_demo_data() -> None:
    """Deletes all rows created by ``create_demo_data`` and prints the deletion counts."""
    for model in DELETE_ORDER:
        deleted, _ = model.objects.filter(source_name=SOURCE_NAME).delete()
        print(f"{model.__name__}: {deleted} deleted")


def main() -> None:
    """Parses the command line arguments and creates or deletes the demo data."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--delete", action="store_true", help="delete the demo data instead of creating it")
    if parser.parse_args().delete:
        delete_demo_data()
    else:
        create_demo_data()


if __name__ == "__main__":
    main()
