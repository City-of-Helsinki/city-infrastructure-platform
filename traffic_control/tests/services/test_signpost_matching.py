import pytest
from django.conf import settings
from django.contrib.gis.geos import Point

from traffic_control.enums import Lifecycle
from traffic_control.models import MountReal, SignpostReal, TrafficControlDeviceType
from traffic_control.services.signpost_matching import list_signpost_candidates
from traffic_control.tests.factories import (
    get_signpost_plan,
    get_signpost_real,
    MountPlanFactory,
    MountRealFactory,
    SignpostRealFactory,
    TrafficControlDeviceTypeFactory,
)

BASE_X, BASE_Y = 25496000.0, 6673000.0


def _point(dx: float = 0.0) -> Point:
    """Return a point ``dx`` metres east of a fixed location in Helsinki."""
    return Point(BASE_X + dx, BASE_Y, 0.0, srid=settings.SRID)


def _unlinked_real(dx: float, device_type: TrafficControlDeviceType, mount_real: MountReal, txt: str) -> SignpostReal:
    return SignpostRealFactory(
        location=_point(dx),
        device_type=device_type,
        mount_real=mount_real,
        txt=txt,
        signpost_plan=None,
        lifecycle=Lifecycle.ACTIVE,
    )


@pytest.mark.django_db
def test_list_signpost_candidates_lists_nearest_same_sign_reals():
    device_type = TrafficControlDeviceTypeFactory(code="F24.1", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="F24.3", legacy_code="")
    mount_plan = MountPlanFactory(location=_point(), lifecycle=Lifecycle.ACTIVE)
    plans_mount = MountRealFactory(location=_point(3), lifecycle=Lifecycle.ACTIVE, mount_plan=mount_plan)
    other_mount = MountRealFactory(location=_point(1), lifecycle=Lifecycle.ACTIVE)
    plan = get_signpost_plan(location=_point(), device_type=device_type, mount_plan=mount_plan, txt="Keskusta")
    linked_plan = get_signpost_plan(location=_point(500), device_type=device_type)
    get_signpost_real(location=_point(500), device_type=device_type, signpost_plan=linked_plan)
    nearer = _unlinked_real(1, device_type, other_mount, "Keskusta")
    on_mount = _unlinked_real(3, device_type, plans_mount, "Kesk")
    _unlinked_real(0.5, other_type, other_mount, "")

    (result,) = list_signpost_candidates()

    assert result.plan_id == plan.id
    assert result.plan_txt == "Keskusta"
    assert result.candidate_count == 2
    assert [c.candidate.real_id for c in result.candidates] == [nearer.id, on_mount.id]
    assert [c.on_plans_mount for c in result.candidates] == [False, True]
    assert result.candidates[1].txt == "Kesk"


@pytest.mark.django_db
def test_list_signpost_candidates_skips_plans_with_an_inactive_real() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="F24.1", legacy_code="")
    plan = get_signpost_plan(location=_point(), device_type=device_type)
    SignpostRealFactory(location=_point(), device_type=device_type, signpost_plan=plan, lifecycle=Lifecycle.INACTIVE)
    _unlinked_real(1, device_type, MountRealFactory(location=_point(1), lifecycle=Lifecycle.ACTIVE), "")

    assert list_signpost_candidates() == []


@pytest.mark.django_db
def test_list_signpost_candidates_skips_replaced_plans() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="F24.1", legacy_code="")
    old = get_signpost_plan(location=_point(), device_type=device_type)
    new = get_signpost_plan(location=_point(), device_type=device_type, replaces=old)

    assert [result.plan_id for result in list_signpost_candidates()] == [new.id]
