import pytest
from django.conf import settings
from django.contrib.gis.geos import Point

from traffic_control.enums import Lifecycle
from traffic_control.models import MountPlan, MountReal, MountType, TrafficSignPlan
from traffic_control.services.mount_link_derivation import derive_mount_links, existing_mount_votes, new_mount_votes
from traffic_control.services.plan_real_matching import match_unlinked_plans
from traffic_control.tests.factories import (
    get_mount_plan,
    get_signpost_plan,
    get_signpost_real,
    get_traffic_sign_plan,
    MountPlanFactory,
    MountRealFactory,
    MountTypeFactory,
    TrafficControlDeviceTypeFactory,
    TrafficSignRealFactory,
)

BASE_X, BASE_Y = 25496000.0, 6673000.0


def _point(dx: float = 0.0) -> Point:
    """Return a point ``dx`` metres east of a fixed location in Helsinki."""
    return Point(BASE_X + dx, BASE_Y, 0.0, srid=settings.SRID)


def _pole() -> MountType:
    return MountTypeFactory(code="POLE")


def _mount_plan(dx: float = 0.0, mount_type: MountType | None = None) -> MountPlan:
    return MountPlanFactory(location=_point(dx), mount_type=mount_type or _pole(), lifecycle=Lifecycle.ACTIVE)


def _mount_real(dx: float = 0.0, mount_type: MountType | None = None, mount_plan: MountPlan | None = None) -> MountReal:
    return MountRealFactory(
        location=_point(dx), mount_type=mount_type or _pole(), lifecycle=Lifecycle.ACTIVE, mount_plan=mount_plan
    )


def _linked_sign(mount_plan: MountPlan, mount_real: MountReal, source_id: str = "1") -> TrafficSignPlan:
    """Create a traffic sign plan on the mount plan, linked to a traffic sign real on the mount real."""
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(
        location=mount_plan.location, device_type=device_type, mount_plan=mount_plan, source_id=source_id
    )
    TrafficSignRealFactory(
        location=mount_real.location, device_type=device_type, mount_real=mount_real, traffic_sign_plan=plan
    )
    return plan


@pytest.mark.django_db
def test_derive_mount_links_agreeing_votes_give_a_link():
    mount_plan, mount_real = _mount_plan(), _mount_real(1)
    _linked_sign(mount_plan, mount_real, "1")
    _linked_sign(mount_plan, mount_real, "2")

    (match,) = derive_mount_links(existing_mount_votes(), [])

    assert (match.mount_plan_id, match.mount_real_id) == (mount_plan.id, mount_real.id)
    assert match.existing_votes == 2
    assert match.distance == pytest.approx(1)
    assert match.status == "link"


@pytest.mark.django_db
def test_derive_mount_links_skips_linked_mount_plans():
    mount_plan = _mount_plan()
    _linked_sign(mount_plan, _mount_real(mount_plan=mount_plan))

    assert derive_mount_links(existing_mount_votes(), []) == []


@pytest.mark.django_db
def test_derive_mount_links_skips_mount_plans_with_an_inactive_real() -> None:
    mount_plan = _mount_plan()
    MountRealFactory(location=_point(), mount_type=_pole(), lifecycle=Lifecycle.INACTIVE, mount_plan=mount_plan)
    _linked_sign(mount_plan, _mount_real(1))

    assert derive_mount_links(existing_mount_votes(), []) == []


@pytest.mark.django_db
def test_derive_mount_links_skips_replaced_mount_plans() -> None:
    old = _mount_plan()
    _linked_sign(old, _mount_real(1))
    get_mount_plan(location=_point(), replaces=old)

    assert derive_mount_links(existing_mount_votes(), []) == []


@pytest.mark.django_db
def test_derive_mount_links_conflicting_votes_need_review():
    mount_plan, first, second = _mount_plan(), _mount_real(), _mount_real(5)
    _linked_sign(mount_plan, first, "1")
    _linked_sign(mount_plan, first, "2")
    _linked_sign(mount_plan, second, "3")

    (match,) = derive_mount_links(existing_mount_votes(), [])

    assert match.mount_real_id == first.id
    assert match.other_votes == 1
    assert match.reasons == ["conflicting votes"]
    assert match.status == "review"


@pytest.mark.django_db
def test_derive_mount_links_review_reasons():
    portal = MountTypeFactory(code="PORTAL")
    linked_elsewhere, shared, other_type = _mount_plan(), _mount_plan(100), _mount_plan(200)
    shared_too = _mount_plan(101)
    _linked_sign(linked_elsewhere, _mount_real(mount_plan=_mount_plan(-50)), "1")
    shared_real = _mount_real(100)
    _linked_sign(shared, shared_real, "2")
    _linked_sign(shared_too, shared_real, "3")
    _linked_sign(other_type, _mount_real(200, mount_type=portal), "4")

    reasons = {match.mount_plan_id: match.reasons for match in derive_mount_links(existing_mount_votes(), [])}

    assert reasons[linked_elsewhere.id] == ["mount real already linked"]
    assert reasons[shared.id] == reasons[shared_too.id] == ["shared with another mount plan"]
    assert reasons[other_type.id] == ["different mount type"]


@pytest.mark.django_db
def test_derive_mount_links_counts_signpost_links():
    mount_plan, mount_real = _mount_plan(), _mount_real()
    device_type = TrafficControlDeviceTypeFactory(code="F24.1", legacy_code="")
    signpost_plan = get_signpost_plan(location=_point(), mount_plan=mount_plan, device_type=device_type)
    get_signpost_real(location=_point(), device_type=device_type, signpost_plan=signpost_plan, mount_real=mount_real)

    (match,) = derive_mount_links(existing_mount_votes(), [])

    assert match.mount_real_id == mount_real.id
    assert match.existing_votes == 1


@pytest.mark.django_db
def test_derive_mount_links_uses_new_high_sign_matches():
    mount_plan, mount_real = _mount_plan(), _mount_real(1)
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    get_traffic_sign_plan(location=_point(), device_type=device_type, mount_plan=mount_plan)
    TrafficSignRealFactory(location=_point(1), device_type=device_type, mount_real=mount_real)

    matches = match_unlinked_plans()
    votes = new_mount_votes(matches)

    assert votes == [(mount_plan.id, mount_real.id)]
    assert derive_mount_links(existing_mount_votes(), []) == []
    (match,) = derive_mount_links(existing_mount_votes(), votes)
    assert (match.existing_votes, match.new_votes, match.status) == (0, 1, "link")


@pytest.mark.django_db
def test_derive_mount_links_missing_mount_type_is_not_a_difference():
    mount_plan = _mount_plan()
    mount_real = _mount_real()
    MountReal.objects.filter(id=mount_real.id).update(mount_type=None)
    _linked_sign(mount_plan, mount_real)

    (match,) = derive_mount_links(existing_mount_votes(), [])

    assert match.real_mount_type == ""
    assert match.status == "link"


@pytest.mark.django_db
def test_derive_mount_links_own_deleted_real_is_not_linked_elsewhere() -> None:
    mount_plan = _mount_plan()
    own_real = _mount_real(1, mount_plan=mount_plan)
    _linked_sign(mount_plan, own_real)
    MountReal.objects.filter(id=own_real.id).update(is_active=False)

    (match,) = derive_mount_links(existing_mount_votes(), [])

    assert match.mount_real_id == own_real.id
    assert match.reasons == ["mount real not in use"]
