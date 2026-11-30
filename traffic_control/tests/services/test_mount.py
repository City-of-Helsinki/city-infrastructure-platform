"""Tests for mount service functions."""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from django.conf import settings
from django.contrib.gis.geos import Point
from django.db.models import Model
from django.utils import timezone
from factory.django import DjangoModelFactory

from traffic_control.services.mount import mount_plan_signs_by_height, mount_real_signs_by_height
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    MountPlanFactory,
    MountRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
)


@dataclass(frozen=True)
class MountSignCase:
    """Factories and service of one mount kind (plan or real).

    Attributes:
        mount_factory (type[DjangoModelFactory]): Factory of the mount.
        traffic_sign_factory (type[DjangoModelFactory]): Factory of the traffic sign.
        additional_sign_factory (type[DjangoModelFactory]): Factory of the additional sign.
        mount_field (str): Name of the signs' foreign key to the mount.
        signs_by_height (Callable[[Model], list[Model]]): The service under test.
    """

    mount_factory: type[DjangoModelFactory]
    traffic_sign_factory: type[DjangoModelFactory]
    additional_sign_factory: type[DjangoModelFactory]
    mount_field: str
    signs_by_height: Callable[[Model], list[Model]]

    def traffic_sign(self, mount: Model | None, height: int | None, **kwargs: object) -> Model:
        """Creates a traffic sign on the mount.

        Args:
            mount (Model | None): The mount carrying the sign.
            height (int | None): The sign height.
            **kwargs (object): Extra factory arguments.

        Returns:
            Model: The created traffic sign.
        """
        return self.traffic_sign_factory(**{self.mount_field: mount}, height=height, **kwargs)

    def additional_sign(self, mount: Model | None, parent: Model, height: int | None, **kwargs: object) -> Model:
        """Creates an additional sign under a traffic sign.

        Args:
            mount (Model | None): The mount carrying the sign, or None to link it only through its parent.
            parent (Model): The parent traffic sign.
            height (int | None): The sign height.
            **kwargs (object): Extra factory arguments.

        Returns:
            Model: The created additional sign.
        """
        return self.additional_sign_factory(**{self.mount_field: mount}, parent=parent, height=height, **kwargs)


MOUNT_SIGN_CASES = [
    pytest.param(
        MountSignCase(
            MountPlanFactory,
            TrafficSignPlanFactory,
            AdditionalSignPlanFactory,
            "mount_plan",
            mount_plan_signs_by_height,
        ),
        id="plan",
    ),
    pytest.param(
        MountSignCase(
            MountRealFactory,
            TrafficSignRealFactory,
            AdditionalSignRealFactory,
            "mount_real",
            mount_real_signs_by_height,
        ),
        id="real",
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize("case", MOUNT_SIGN_CASES)
def test_signs_by_height_orders_top_to_bottom(case: MountSignCase) -> None:
    """Signs are ordered highest first, traffic sign before additional sign at the same height, no height last."""
    mount = case.mount_factory()
    upper_sign = case.traffic_sign(mount, 300)
    upper_additional = case.additional_sign(mount, upper_sign, 270)
    lower_sign = case.traffic_sign(mount, 200)
    same_height_additional = case.additional_sign(mount, lower_sign, 200)
    no_height_sign = case.traffic_sign(mount, None)

    signs = case.signs_by_height(mount)

    assert signs == [upper_sign, upper_additional, lower_sign, same_height_additional, no_height_sign]


@pytest.mark.django_db
@pytest.mark.parametrize("case", MOUNT_SIGN_CASES)
def test_signs_by_height_includes_additional_signs_of_mounted_traffic_signs(case: MountSignCase) -> None:
    """An additional sign under a traffic sign on the mount is listed once, even without its own mount."""
    mount = case.mount_factory()
    traffic_sign = case.traffic_sign(mount, 300)
    via_parent = case.additional_sign(None, traffic_sign, 270)
    via_both = case.additional_sign(mount, traffic_sign, 240)

    signs = case.signs_by_height(mount)

    assert signs == [traffic_sign, via_parent, via_both]


@pytest.mark.django_db
@pytest.mark.parametrize("case", MOUNT_SIGN_CASES)
def test_signs_by_height_excludes_other_mounts_and_includes_soft_deleted(case: MountSignCase) -> None:
    """Only signs of the given mount are listed, soft-deleted ones included."""
    mount = case.mount_factory()
    deleted_sign = case.traffic_sign(mount, 300, is_active=False, deleted_at=timezone.now())
    other_mount_sign = case.traffic_sign(case.mount_factory(), 300)
    case.additional_sign(None, other_mount_sign, 270)

    assert case.signs_by_height(mount) == [deleted_sign]


@pytest.mark.django_db
@pytest.mark.parametrize("case", MOUNT_SIGN_CASES)
def test_signs_by_height_orders_equal_heights_of_same_kind_newest_first(case: MountSignCase) -> None:
    """Signs of the same kind at the same height are listed newest first, like the additional sign inlines."""
    mount = case.mount_factory()
    traffic_sign = case.traffic_sign(mount, 300)
    older = case.additional_sign(mount, traffic_sign, 200)
    newer = case.additional_sign(mount, traffic_sign, 200)

    assert case.signs_by_height(mount) == [traffic_sign, newer, older]


def _at_elevation(z: float) -> Point:
    """Builds a 3D location at the given elevation.

    Args:
        z (float): The z coordinate in metres.

    Returns:
        Point: The location.
    """
    return Point(25496000.0, 6673000.0, z, srid=settings.SRID)


@pytest.mark.django_db
@pytest.mark.parametrize("case", MOUNT_SIGN_CASES)
def test_signs_by_height_orders_signs_without_height_by_z_coordinate(case: MountSignCase) -> None:
    """Signs without a height are listed after the others, highest z coordinate first, whatever their kind or age."""
    mount = case.mount_factory()
    with_height = case.traffic_sign(mount, 100, location=_at_elevation(1.0))
    middle = case.traffic_sign(mount, None, location=_at_elevation(20.0))
    top = case.additional_sign(mount, middle, None, location=_at_elevation(25.0))
    bottom = case.traffic_sign(mount, None, location=_at_elevation(15.0))

    assert case.signs_by_height(mount) == [with_height, top, middle, bottom]
