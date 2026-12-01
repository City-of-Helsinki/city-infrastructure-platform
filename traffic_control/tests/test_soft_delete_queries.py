"""Tests that soft deletes and other save loops do not read the audit-logged parents of each row one by one."""

import datetime
import re
from typing import Callable, Optional

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from factory.django import DjangoModelFactory

from city_furniture.models.common import CityFurnitureDeviceType
from city_furniture.tests.factories import FurnitureSignpostPlanFactory, FurnitureSignpostRealFactory
from traffic_control.models import (
    MountPlan,
    MountReal,
    MountType,
    Plan,
    TrafficControlDeviceType,
    TrafficSignPlan,
)
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    MountPlanFactory,
    MountRealFactory,
    PlanFactory,
    SignpostPlanFactory,
    SignpostRealFactory,
    TrafficLightPlanFactory,
    TrafficLightRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
    UserFactory,
)

# Tables of the related objects that the audit log signals read for each saved row. Rows of these tables are
# only read, never saved, by the soft deletes below, so every SELECT on them is a lookup of a related object.
RELATED_TABLES = tuple(
    model._meta.db_table
    for model in (MountPlan, MountReal, MountType, Plan, TrafficControlDeviceType, CityFurnitureDeviceType)
)


def _related_selects(queries: list[dict[str, str]]) -> int:
    """Counts the SELECT queries that read the related object tables.

    Args:
        queries (list[dict[str, str]]): The captured queries.

    Returns:
        int: The number of SELECT queries whose FROM clause names one of ``RELATED_TABLES``.
    """
    from_table = re.compile(r'^SELECT .*? FROM "(?P<table>\w+)"')
    count = 0
    for query in queries:
        match = from_table.match(query["sql"])
        if match and match.group("table") in RELATED_TABLES:
            count += 1
    return count


def _signpost_plans(count: int) -> Callable[[object], None]:
    """Creates mounted signpost plans under parents, each with a mounted additional sign plan.

    Args:
        count (int): The number of signpost plans.

    Returns:
        Callable[[object], None]: Soft deletes the signpost plans as a queryset.
    """
    signposts = [SignpostPlanFactory(parent=SignpostPlanFactory(), mount_plan=MountPlanFactory()) for _ in range(count)]
    for signpost in signposts:
        AdditionalSignPlanFactory(
            signpost_plan=signpost, parent=TrafficSignPlanFactory(), mount_plan=MountPlanFactory()
        )
    model = type(signposts[0])
    return lambda user: model.objects.filter(pk__in=[s.pk for s in signposts]).soft_delete(user)


def _signpost_reals(count: int) -> Callable[[object], None]:
    """Creates mounted signpost reals under parents, each with a mounted additional sign real.

    Args:
        count (int): The number of signpost reals.

    Returns:
        Callable[[object], None]: Soft deletes the signpost reals as a queryset.
    """
    signposts = [SignpostRealFactory(parent=SignpostRealFactory(), mount_real=MountRealFactory()) for _ in range(count)]
    for signpost in signposts:
        AdditionalSignRealFactory(
            signpost_real=signpost, parent=TrafficSignRealFactory(), mount_real=MountRealFactory()
        )
    model = type(signposts[0])
    return lambda user: model.objects.filter(pk__in=[s.pk for s in signposts]).soft_delete(user)


def _traffic_sign_plans(count: int) -> Callable[[object], None]:
    """Creates mounted traffic sign plans, each with a mounted additional sign plan.

    Args:
        count (int): The number of traffic sign plans.

    Returns:
        Callable[[object], None]: Soft deletes the traffic sign plans as a queryset.
    """
    signs = [TrafficSignPlanFactory(mount_plan=MountPlanFactory()) for _ in range(count)]
    for sign in signs:
        AdditionalSignPlanFactory(parent=sign, signpost_plan=None, mount_plan=MountPlanFactory())
    model = type(signs[0])
    return lambda user: model.objects.filter(pk__in=[s.pk for s in signs]).soft_delete(user)


def _traffic_sign_reals(count: int) -> Callable[[object], None]:
    """Creates mounted traffic sign reals, each with a mounted additional sign real.

    Args:
        count (int): The number of traffic sign reals.

    Returns:
        Callable[[object], None]: Soft deletes the traffic sign reals as a queryset.
    """
    signs = [TrafficSignRealFactory(mount_real=MountRealFactory()) for _ in range(count)]
    for sign in signs:
        AdditionalSignRealFactory(parent=sign, signpost_real=None, mount_real=MountRealFactory())
    model = type(signs[0])
    return lambda user: model.objects.filter(pk__in=[s.pk for s in signs]).soft_delete(user)


def _signpost_real_instance(count: int) -> Callable[[object], None]:
    """Creates one signpost real with mounted additional sign reals under traffic signs.

    Args:
        count (int): The number of additional sign reals.

    Returns:
        Callable[[object], None]: Soft deletes the signpost real as an instance.
    """
    signpost = SignpostRealFactory()
    for _ in range(count):
        AdditionalSignRealFactory(
            signpost_real=signpost, parent=TrafficSignRealFactory(), mount_real=MountRealFactory()
        )
    return signpost.soft_delete


def _mounted_devices(
    device_factory: type[DjangoModelFactory],
    mount_field: str,
    mount_factory: type[DjangoModelFactory],
    parent_factory: Optional[type[DjangoModelFactory]] = None,
) -> Callable[[int], Callable[[object], None]]:
    """Returns a function that creates mounted devices, each under its own parent if a parent factory is given.

    Args:
        device_factory (type[DjangoModelFactory]): Factory of the device model.
        mount_field (str): The device's foreign key to its mount.
        mount_factory (type[DjangoModelFactory]): Factory of the mount model.
        parent_factory (Optional[type[DjangoModelFactory]]): Factory of the device's parent, None for no parent.

    Returns:
        Callable[[int], Callable[[object], None]]: Creates the given number of devices and returns a function
            that soft deletes them as a queryset.
    """

    def make(count: int) -> Callable[[object], None]:
        """Creates the devices.

        Args:
            count (int): The number of devices.

        Returns:
            Callable[[object], None]: Soft deletes the devices as a queryset.
        """
        devices = []
        for _ in range(count):
            fields = {mount_field: mount_factory()}
            if parent_factory:
                fields["parent"] = parent_factory()
            devices.append(device_factory(**fields))
        model = type(devices[0])
        return lambda user: model.objects.filter(pk__in=[d.pk for d in devices]).soft_delete(user)

    return make


def _related_selects_of_soft_delete(make_soft_delete: Callable[[int], Callable[[object], None]], count: int) -> int:
    """Creates the rows, soft deletes them and counts the SELECTs on the related object tables.

    Args:
        make_soft_delete (Callable[[int], Callable[[object], None]]): Creates the rows and returns the soft delete.
        count (int): The number of rows to create.

    Returns:
        int: The number of SELECT queries on the related object tables during the soft delete.
    """
    soft_delete = make_soft_delete(count)
    user = UserFactory()
    with CaptureQueriesContext(connection) as context:
        soft_delete(user)
    return _related_selects(context.captured_queries)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "make_soft_delete",
    [
        pytest.param(_signpost_plans, id="signpost-plans"),
        pytest.param(_signpost_reals, id="signpost-reals"),
        pytest.param(_traffic_sign_plans, id="traffic-sign-plans"),
        pytest.param(_traffic_sign_reals, id="traffic-sign-reals"),
        pytest.param(_signpost_real_instance, id="signpost-real-instance"),
        pytest.param(
            _mounted_devices(TrafficLightPlanFactory, "mount_plan", MountPlanFactory), id="traffic-light-plans"
        ),
        pytest.param(
            _mounted_devices(TrafficLightRealFactory, "mount_real", MountRealFactory), id="traffic-light-reals"
        ),
        pytest.param(
            _mounted_devices(
                FurnitureSignpostPlanFactory, "mount_plan", MountPlanFactory, FurnitureSignpostPlanFactory
            ),
            id="furniture-signpost-plans",
        ),
        pytest.param(
            _mounted_devices(
                FurnitureSignpostRealFactory, "mount_real", MountRealFactory, FurnitureSignpostRealFactory
            ),
            id="furniture-signpost-reals",
        ),
    ],
)
def test_soft_delete_does_not_read_related_objects_per_row(
    make_soft_delete: Callable[[int], Callable[[object], None]],
) -> None:
    """Checks that soft deleting more rows does not read more related objects one by one.

    Args:
        make_soft_delete (Callable[[int], Callable[[object], None]]): Creates the rows and returns the soft delete.
    """
    assert _related_selects_of_soft_delete(make_soft_delete, 1) == _related_selects_of_soft_delete(make_soft_delete, 3)


def _related_selects_of_decision_date_change(count: int) -> int:
    """Creates a plan with mounted devices, changes its decision date and counts the SELECTs on related tables.

    Args:
        count (int): The number of each kind of device in the plan.

    Returns:
        int: The number of SELECT queries on the related object tables during the save of the plan.
    """
    plan = PlanFactory(decision_date=datetime.date(2026, 1, 1))
    for _ in range(count):
        sign = TrafficSignPlanFactory(plan=plan, mount_plan=MountPlanFactory())
        signpost = SignpostPlanFactory(plan=plan, parent=SignpostPlanFactory(), mount_plan=MountPlanFactory())
        AdditionalSignPlanFactory(plan=plan, parent=sign, signpost_plan=signpost, mount_plan=MountPlanFactory())
        TrafficLightPlanFactory(plan=plan, mount_plan=MountPlanFactory())
        FurnitureSignpostPlanFactory(plan=plan, parent=FurnitureSignpostPlanFactory(), mount_plan=MountPlanFactory())
    plan = Plan.objects.get(pk=plan.pk)
    plan.decision_date = datetime.date(2026, 6, 1)
    with CaptureQueriesContext(connection) as context:
        plan.save()
    return _related_selects(context.captured_queries)


@pytest.mark.django_db
def test_plan_decision_date_change_does_not_read_related_objects_per_device() -> None:
    """Checks that a plan with more devices does not read more related objects when its decision date changes."""
    assert _related_selects_of_decision_date_change(1) == _related_selects_of_decision_date_change(3)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "restrict",
    [
        pytest.param(lambda qs: qs.only("id", "is_active", "deleted_at", "deleted_by"), id="only"),
        pytest.param(lambda qs: qs.select_for_update(), id="select-for-update"),
    ],
)
def test_soft_delete_of_restricted_queryset(restrict: Callable[[object], object]) -> None:
    """Checks that soft delete works on querysets that cannot be combined with select_related.

    Args:
        restrict (Callable[[object], object]): Restricts the queryset with only() or select_for_update().
    """
    signs = [TrafficSignPlanFactory(mount_plan=MountPlanFactory()) for _ in range(2)]
    user = UserFactory()
    queryset = TrafficSignPlan.objects.filter(pk__in=[s.pk for s in signs])
    with transaction.atomic():
        restricted = restrict(queryset)
        assert restricted.with_save_relations().query.select_related is False
        restricted.soft_delete(user)
    assert not TrafficSignPlan.objects.filter(pk__in=[s.pk for s in signs], is_active=True).exists()


@pytest.mark.django_db
def test_with_save_relations_loads_relations() -> None:
    """Checks that with_save_relations() loads the relations in save_select_related."""
    queryset = TrafficSignPlan.objects.with_save_relations()
    assert queryset.query.select_related == {"device_type": {}, "plan": {}, "mount_plan": {"mount_type": {}}}
