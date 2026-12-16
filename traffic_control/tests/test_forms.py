from enum import member

import pytest
from django.conf import settings
from django.contrib.gis.geos import Point
from django.forms import forms, ModelForm
from enumfields import Enum, EnumIntegerField

from traffic_control.enums import Lifecycle
from traffic_control.forms import (
    AdminEnumChoiceField,
    MountPlanModelForm,
    MountRealModelForm,
    TrafficSignRealModelForm,
)
from traffic_control.models.mount import PORTAL_MOUNT_TYPE_CODE
from traffic_control.tests.factories import (
    get_owner,
    get_user,
    MountTypeFactory,
    PortalTypeFactory,
    TrafficControlDeviceTypeFactory,
    TrafficSignRealFactory,
)
from traffic_control.tests.utils import MIN_X, MIN_Y


class _TestEnum(Enum):
    RED = 1
    GREEN = 2
    BLUE = 3

    @member
    class Labels:
        RED = "Red"
        GREEN = "Green"
        # BLUE label is left out on purpose


class _TestForm(forms.Form):
    test_field = EnumIntegerField(_TestEnum).formfield(choices_form_class=AdminEnumChoiceField)


def test_admin_enum_choice_field():
    form = _TestForm()
    widget = form.fields["test_field"].widget
    context = widget.get_context("test_field", "", {})

    options = context["widget"]["optgroups"]

    assert options[0][1][0]["label"] == "---------"
    assert options[1][1][0]["label"] == "Red (1)"
    assert options[2][1][0]["label"] == "Green (2)"
    assert options[3][1][0]["label"] == "Blue (3)"


@pytest.mark.django_db
def test_update_traffic_sign_real_3d_location_location_field():
    user = get_user()
    owner = get_owner()
    data = {
        "location": Point(MIN_X + 5, MIN_Y + 5, 0.0, srid=settings.SRID),
        "z_coord": 20,
        "direction": 0,
        "created_by": user.id,
        "updated_by": user.id,
        "owner": owner.pk,
        "lifecycle": Lifecycle.ACTIVE,
        "device_type": TrafficControlDeviceTypeFactory().pk,
    }
    traffic_sign_real = TrafficSignRealFactory(
        location=Point(MIN_X + 10, MIN_Y + 10, 5, srid=settings.SRID),
        direction=0,
        created_by=user,
        updated_by=user,
        owner=owner,
        lifecycle=Lifecycle.ACTIVE,
    )
    form = TrafficSignRealModelForm(data=data, instance=traffic_sign_real)
    assert form.fields["z_coord"].initial == 5
    assert form.is_valid()


@pytest.mark.django_db
def test_update_traffic_sign_real_3d_location_location_ewkt_field():
    user = get_user()
    owner = get_owner()
    data = {
        "location": Point(MIN_X + 5, MIN_Y + 5, 0.0, srid=settings.SRID),
        "location_ewkt": Point(MIN_X + 8, MIN_Y + 8, 0.0, srid=settings.SRID).ewkt,
        "z_coord": 20,
        "direction": 0,
        "created_by": user.id,
        "updated_by": user.id,
        "owner": owner.pk,
        "lifecycle": Lifecycle.ACTIVE,
        "device_type": TrafficControlDeviceTypeFactory().pk,
    }
    traffic_sign_real = TrafficSignRealFactory(
        location=Point(MIN_X + 10, MIN_Y + 10, 5, srid=settings.SRID),
        direction=0,
        created_by=user,
        updated_by=user,
        owner=owner,
        lifecycle=Lifecycle.ACTIVE,
    )
    form = TrafficSignRealModelForm(data=data, instance=traffic_sign_real)
    assert form.fields["z_coord"].initial == 5
    assert form.is_valid()

    instance = form.save()
    assert instance.location == Point(MIN_X + 8, MIN_Y + 8, 20, srid=settings.SRID)


@pytest.mark.django_db
def test_create_traffic_sign_real_3d_location():
    user = get_user()
    data = {
        "location": Point(MIN_X + 10, MIN_Y + 10, 0.0, srid=settings.SRID),
        "z_coord": 20,
        "direction": 0,
        "created_by": user.id,
        "updated_by": user.id,
        "owner": get_owner().pk,
        "lifecycle": Lifecycle.ACTIVE,
        "device_type": TrafficControlDeviceTypeFactory().pk,
    }
    form = TrafficSignRealModelForm(data=data)
    assert form.is_valid()
    instance = form.save()
    assert instance.location == Point(MIN_X + 10, MIN_Y + 10, 20, srid=settings.SRID)


@pytest.mark.django_db
@pytest.mark.parametrize("form_class", (MountPlanModelForm, MountRealModelForm))
@pytest.mark.parametrize(
    ("mount_type_code", "expected_valid"),
    ((PORTAL_MOUNT_TYPE_CODE, True), ("WALL", False), (None, False)),
    ids=("portal", "other_mount_type", "no_mount_type"),
)
def test_mount_form_allows_portal_type_only_on_portal(
    form_class: type[ModelForm], mount_type_code: str | None, expected_valid: bool
) -> None:
    """The admin form reports a portal type on a mount that is not a portal as a `portal_type` field error."""
    user = get_user()
    data = {
        "location": Point(MIN_X + 10, MIN_Y + 10, 0.0, srid=settings.SRID),
        "z_coord": 0,
        "created_by": user.id,
        "updated_by": user.id,
        "owner": get_owner().pk,
        "lifecycle": Lifecycle.ACTIVE,
        "portal_type": PortalTypeFactory().pk,
    }
    if mount_type_code:
        data["mount_type"] = MountTypeFactory(code=mount_type_code).pk

    form = form_class(data=data)

    assert form.is_valid() is expected_valid
    if not expected_valid:
        assert form.errors == {"portal_type": ["Portal type can only be set when the mount type is Portal."]}
