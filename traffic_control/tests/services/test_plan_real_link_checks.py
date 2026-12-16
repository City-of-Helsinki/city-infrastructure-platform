import pytest
from django.conf import settings
from django.contrib.gis.geos import Point

from traffic_control.enums import Lifecycle
from traffic_control.models import MountPlan, MountReal, TrafficSignPlan
from traffic_control.services.plan_real_link_checks import find_suspicious_links
from traffic_control.tests.factories import (
    get_traffic_sign_plan,
    MountPlanFactory,
    MountRealFactory,
    TrafficControlDeviceTypeFactory,
    TrafficSignRealFactory,
)

BASE_X = 25496000.0
BASE_Y = 6673000.0


def _point(dx: float = 0.0) -> Point:
    """Return a point ``dx`` metres east of a fixed location in Helsinki."""
    return Point(BASE_X + dx, BASE_Y, 0.0, srid=settings.SRID)


@pytest.mark.django_db
def test_find_suspicious_links_flags_only_reals_of_another_sign() -> None:
    new_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="361")
    old_type = TrafficControlDeviceTypeFactory(code="361", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="C33", legacy_code="")
    same_type_plan = get_traffic_sign_plan(location=_point(), device_type=new_type, source_id="100")
    TrafficSignRealFactory(location=_point(), device_type=new_type, traffic_sign_plan=same_type_plan)
    old_code_plan = get_traffic_sign_plan(location=_point(100), device_type=new_type, source_id="101")
    TrafficSignRealFactory(location=_point(100), device_type=old_type, traffic_sign_plan=old_code_plan)
    wrong_plan = get_traffic_sign_plan(location=_point(200), device_type=new_type, source_id="102")
    wrong_real = TrafficSignRealFactory(location=_point(203), device_type=other_type, traffic_sign_plan=wrong_plan)

    (link,) = find_suspicious_links()

    assert (link.plan_id, link.real_id) == (wrong_plan.id, wrong_real.id)
    assert (link.plan_code, link.real_code) == ("C32", "C33")
    assert link.reasons == ["different_sign"]
    assert link.distance == pytest.approx(3)
    assert link.suggested_real is None


@pytest.mark.django_db
def test_find_suspicious_links_ignores_links_not_in_use() -> None:
    plan_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="C33", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=plan_type, source_id="100")
    TrafficSignRealFactory(
        location=_point(), device_type=other_type, traffic_sign_plan=plan, lifecycle=Lifecycle.INACTIVE
    )

    assert find_suspicious_links() == []


@pytest.mark.django_db
def test_find_suspicious_links_suggests_nearest_real_of_the_plans_sign() -> None:
    plan_type = TrafficControlDeviceTypeFactory(code="E1", legacy_code="5111")
    old_plan_type = TrafficControlDeviceTypeFactory(code="5111", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="E1_2", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=plan_type, source_id="100")
    TrafficSignRealFactory(location=_point(), device_type=other_type, traffic_sign_plan=plan)
    TrafficSignRealFactory(location=_point(0.5), device_type=plan_type)
    nearest = TrafficSignRealFactory(location=_point(0.1), device_type=old_plan_type)
    TrafficSignRealFactory(location=_point(0.05), device_type=other_type)
    TrafficSignRealFactory(location=_point(0.02), device_type=plan_type, lifecycle=Lifecycle.INACTIVE)

    (link,) = find_suspicious_links()

    assert link.suggested_real.real_id == nearest.id
    assert link.suggested_real.code == "5111"
    assert link.suggested_real.distance_to_linked_real == pytest.approx(0.1)
    assert link.suggested_real.plan_id is None


@pytest.mark.django_db
def test_find_suspicious_links_suggestion_is_near_and_may_be_linked_to_another_plan() -> None:
    plan_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="C33", legacy_code="")
    far_plan = get_traffic_sign_plan(location=_point(), device_type=plan_type, source_id="100")
    TrafficSignRealFactory(location=_point(), device_type=other_type, traffic_sign_plan=far_plan)
    TrafficSignRealFactory(location=_point(1.5), device_type=plan_type)
    taken_plan = get_traffic_sign_plan(location=_point(100), device_type=plan_type, source_id="101")
    TrafficSignRealFactory(location=_point(100), device_type=other_type, traffic_sign_plan=taken_plan)
    owner_plan = get_traffic_sign_plan(location=_point(105), device_type=plan_type, source_id="102")
    TrafficSignRealFactory(location=_point(100.2), device_type=plan_type, traffic_sign_plan=owner_plan)

    links = {link.plan_id: link for link in find_suspicious_links()}

    assert set(links) == {far_plan.id, taken_plan.id}
    assert links[far_plan.id].suggested_real is None
    assert links[taken_plan.id].suggested_real.plan_id == owner_plan.id


@pytest.mark.django_db
def test_find_suspicious_links_flags_links_whose_mounts_are_linked_elsewhere_unless_planned_twice() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")

    def link(dx: float, mount_plan: MountPlan | None, mount_real: MountReal | None) -> TrafficSignPlan:
        plan = get_traffic_sign_plan(
            location=_point(dx), device_type=device_type, mount_plan=mount_plan, source_id=str(dx)
        )
        TrafficSignRealFactory(
            location=_point(dx), device_type=device_type, mount_real=mount_real, traffic_sign_plan=plan
        )
        return plan

    def mounts(dx: float) -> tuple[MountPlan, MountReal]:
        mount_plan = MountPlanFactory(location=_point(dx), lifecycle=Lifecycle.ACTIVE)
        return mount_plan, MountRealFactory(location=_point(dx), lifecycle=Lifecycle.ACTIVE, mount_plan=mount_plan)

    plan_mount, plan_mount_real = mounts(0)
    other_mount, other_mount_real = mounts(3)
    agreeing = link(0, plan_mount, plan_mount_real)
    on_other_linked_mount = link(1, plan_mount, other_mount_real)
    unlinked_mount_plan = MountPlanFactory(location=_point(100), lifecycle=Lifecycle.ACTIVE)
    mount_real_of_other_plan = link(100, unlinked_mount_plan, other_mount_real)
    unlinked_mount_real = MountRealFactory(location=_point(200), lifecycle=Lifecycle.ACTIVE)
    mount_plan_with_unlinked_real = link(200, other_mount, unlinked_mount_real)
    neither_linked = link(300, MountPlanFactory(location=_point(300), lifecycle=Lifecycle.ACTIVE), unlinked_mount_real)
    no_mount_real = link(400, plan_mount, None)
    # The same mount planned twice: another mount plan 0.5 m from the one the mount real is linked to.
    duplicate_mount_plan = MountPlanFactory(location=_point(3.5), lifecycle=Lifecycle.ACTIVE)
    on_duplicate_mount_plan = link(500, duplicate_mount_plan, other_mount_real)

    links = {link.plan_id: link for link in find_suspicious_links()}

    assert set(links) == {on_other_linked_mount.id, mount_real_of_other_plan.id, mount_plan_with_unlinked_real.id}
    assert {agreeing.id, neither_linked.id, no_mount_real.id, on_duplicate_mount_plan.id}.isdisjoint(links)
    flagged = links[on_other_linked_mount.id]
    assert flagged.reasons == ["mount_mismatch"]
    assert (flagged.plan_mount_real_id, flagged.real_mount_real_id) == (plan_mount_real.id, other_mount_real.id)
    assert flagged.real_mount_plan_id == other_mount.id
    assert flagged.mount_distance == pytest.approx(3)
    assert flagged.suggested_real is None
    assert links[mount_real_of_other_plan.id].plan_mount_real_id is None
    assert links[mount_real_of_other_plan.id].mount_distance is None


@pytest.mark.django_db
def test_find_suspicious_links_reports_a_duplicate_of_the_linked_real() -> None:
    plan_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    real_type = TrafficControlDeviceTypeFactory(code="C33", legacy_code="333")
    old_real_type = TrafficControlDeviceTypeFactory(code="333", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=plan_type, source_id="100")
    TrafficSignRealFactory(location=_point(), device_type=real_type, direction=90, traffic_sign_plan=plan)
    TrafficSignRealFactory(location=_point(0.1), device_type=real_type, direction=270)
    TrafficSignRealFactory(location=_point(1.5), device_type=real_type, direction=90)
    duplicate = TrafficSignRealFactory(location=_point(0.5), device_type=old_real_type, direction=130)

    (link,) = find_suspicious_links()

    assert link.duplicate_real_id == duplicate.id
