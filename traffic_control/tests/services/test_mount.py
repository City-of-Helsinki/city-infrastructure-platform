"""Tests for mount plan service functions."""

import pytest
from django.utils import timezone

from traffic_control.services.mount import mount_plan_signs_by_height
from traffic_control.tests.factories import AdditionalSignPlanFactory, MountPlanFactory, TrafficSignPlanFactory


@pytest.mark.django_db
def test_mount_plan_signs_by_height_orders_top_to_bottom() -> None:
    """Signs are ordered highest first, traffic sign before additional sign at the same height, no height last."""
    mount_plan = MountPlanFactory()
    upper_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=300)
    upper_additional = AdditionalSignPlanFactory(mount_plan=mount_plan, parent=upper_sign, height=270)
    lower_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=200)
    same_height_additional = AdditionalSignPlanFactory(mount_plan=mount_plan, parent=lower_sign, height=200)
    no_height_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=None)

    signs = mount_plan_signs_by_height(mount_plan)

    assert signs == [upper_sign, upper_additional, lower_sign, same_height_additional, no_height_sign]


@pytest.mark.django_db
def test_mount_plan_signs_by_height_includes_additional_signs_of_mounted_traffic_signs() -> None:
    """An additional sign under a traffic sign on the mount is listed once, even without its own mount plan."""
    mount_plan = MountPlanFactory()
    traffic_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=300)
    via_parent = AdditionalSignPlanFactory(mount_plan=None, parent=traffic_sign, height=270)
    via_both = AdditionalSignPlanFactory(mount_plan=mount_plan, parent=traffic_sign, height=240)

    signs = mount_plan_signs_by_height(mount_plan)

    assert signs == [traffic_sign, via_parent, via_both]


@pytest.mark.django_db
def test_mount_plan_signs_by_height_excludes_other_mounts_and_includes_soft_deleted() -> None:
    """Only signs of the given mount plan are listed, soft-deleted ones included."""
    mount_plan = MountPlanFactory()
    deleted_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=300, is_active=False, deleted_at=timezone.now())
    other_mount_sign = TrafficSignPlanFactory(mount_plan=MountPlanFactory(), height=300)
    AdditionalSignPlanFactory(mount_plan=None, parent=other_mount_sign, height=270)

    assert mount_plan_signs_by_height(mount_plan) == [deleted_sign]
