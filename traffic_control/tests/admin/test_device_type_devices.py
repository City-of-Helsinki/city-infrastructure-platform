"""Tests for the list of devices on the traffic control and city furniture device type admin change pages."""

from dataclasses import dataclass

import pytest
from django.contrib import admin
from django.contrib.admin import AdminSite
from django.contrib.auth.models import Permission
from django.db.models import Model
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from factory.django import DjangoModelFactory

from city_furniture.tests.factories import (
    CityFurnitureDeviceTypeFactory,
    FurnitureSignpostPlanFactory,
    FurnitureSignpostRealFactory,
)
from traffic_control.admin import device_type_devices
from traffic_control.enums import Lifecycle
from traffic_control.tests.factories import (
    get_user,
    TrafficControlDeviceTypeFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
    UserFactory,
)


@dataclass(frozen=True)
class Factories:
    """The factories of a device type and of a plan and a real that use it."""

    device_type: type[DjangoModelFactory]
    plan: type[DjangoModelFactory]
    real: type[DjangoModelFactory]


@pytest.fixture(
    params=[
        pytest.param(
            Factories(TrafficControlDeviceTypeFactory, TrafficSignPlanFactory, TrafficSignRealFactory),
            id="traffic_control",
        ),
        pytest.param(
            Factories(CityFurnitureDeviceTypeFactory, FurnitureSignpostPlanFactory, FurnitureSignpostRealFactory),
            id="city_furniture",
        ),
    ]
)
def factories(request: pytest.FixtureRequest) -> Factories:
    """Runs a test for both device type admins that list their devices.

    Args:
        request (pytest.FixtureRequest): The fixture request carrying the parameter.

    Returns:
        Factories: The factories of the device type family under test.
    """
    return request.param


def _admin_url(obj: Model | type[Model], view: str = "change") -> str:
    """Builds an admin URL of a model instance or, for the add page and the changelist, of a model.

    Args:
        obj (Model | type[Model]): The model instance or class.
        view (str): The admin view name suffix.

    Returns:
        str: The admin URL.
    """
    args = [obj.pk] if isinstance(obj, Model) else []
    return reverse(f"admin:{obj._meta.app_label}_{obj._meta.model_name}_{view}", args=args)


def _devices_url(device_type: Model, page: int = 1) -> str:
    """Builds the URL of a device type's change page with a page of its device list shown.

    Args:
        device_type (Model): The device type.
        page (int): The page of the device list.

    Returns:
        str: The admin change URL with the ``devices`` parameter.
    """
    return f"{_admin_url(device_type)}?devices={page}"


def _staff_client(*view_models: type[Model]) -> Client:
    """Logs in a non-superuser staff user with view permission on the given models.

    Args:
        *view_models (type[Model]): Models the user may view.

    Returns:
        Client: The logged in test client.
    """
    user = UserFactory(is_staff=True)
    codenames = [f"view_{model._meta.model_name}" for model in view_models]
    user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_change_page_lists_devices_only_when_asked(admin_client: Client, factories: Factories) -> None:
    """The change page links to its device list, which replaces the link with one that hides the list again."""
    device_type = factories.device_type()
    device = factories.real(device_type=device_type)

    filters = {"_changelist_filters": "q=x"}

    content = admin_client.get(_admin_url(device_type), filters).content.decode()
    with_devices = admin_client.get(_admin_url(device_type), {**filters, "devices": 1}).content.decode()
    add_page = admin_client.get(_admin_url(type(device_type), "add"))

    assert 'href="?_changelist_filters=q%3Dx&amp;devices=1#devices">Show devices</a>' in content
    assert _admin_url(device) not in content
    assert 'href="?_changelist_filters=q%3Dx#devices">Hide devices</a>' in with_devices
    assert _admin_url(device) in with_devices
    assert add_page.status_code == 200
    assert "Show devices" not in add_page.content.decode()


@pytest.mark.django_db
def test_device_list_shows_plans_and_reals_in_one_table_newest_first(
    admin_client: Client, factories: Factories
) -> None:
    """Plans and reals, soft deleted ones included, are one table where each row links to its device.

    Only a soft deleted device has a time in the "Marked as deleted" column: a restored device keeps its
    old deletion time but is not deleted.
    """
    device_type = factories.device_type()
    deleted_at = timezone.now()
    deleted_real = factories.real(
        device_type=device_type,
        lifecycle=Lifecycle.TEMPORARILY_ACTIVE,
        is_active=False,
        deleted_at=deleted_at,
    )
    restored_plan = factories.plan(device_type=device_type, is_active=True, deleted_at=deleted_at)
    newest_real = factories.real(device_type=device_type)
    other = factories.real(device_type=factories.device_type())

    response = admin_client.get(_devices_url(device_type))

    content = response.content.decode()
    rows = response.context["device_list"]["rows"]
    assert [(row["id"], row["type"], row["marked_as_deleted"]) for row in rows] == [
        (newest_real.pk, type(newest_real)._meta.verbose_name, None),
        (restored_plan.pk, type(restored_plan)._meta.verbose_name, None),
        (deleted_real.pk, type(deleted_real)._meta.verbose_name, deleted_at),
    ]
    for device in (newest_real, restored_plan, deleted_real):
        assert f'<a href="{_admin_url(device)}">{device.pk}</a>' in content
    assert _admin_url(other) not in content
    assert f"<td>{type(restored_plan)._meta.verbose_name}</td>" in content
    assert "<td>Temporarily active</td>" in content
    assert '<th scope="col">Marked as deleted</th>' in content


@pytest.mark.django_db
def test_device_list_without_devices(admin_client: Client, factories: Factories) -> None:
    """A device type without devices shows a note instead of an empty table."""
    response = admin_client.get(_devices_url(factories.device_type()))

    assert "No devices use this device type." in response.content.decode()
    assert response.context["device_list"]["rows"] == []


@pytest.mark.django_db
def test_device_list_is_paged_across_plans_and_reals(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch, factories: Factories
) -> None:
    """A long list is paged as a whole, so a page can mix plans and reals."""
    monkeypatch.setattr(device_type_devices, "DEVICES_PER_PAGE", 2)
    device_type = factories.device_type()
    oldest_real = factories.real(device_type=device_type)
    plan = factories.plan(device_type=device_type)
    newest_real = factories.real(device_type=device_type)

    first_page = admin_client.get(_devices_url(device_type))
    second_page = admin_client.get(_devices_url(device_type, page=2))

    assert [row["id"] for row in first_page.context["device_list"]["rows"]] == [newest_real.pk, plan.pk]
    assert '<a href="?devices=2#devices">2</a>' in first_page.content.decode()
    assert [row["id"] for row in second_page.context["device_list"]["rows"]] == [oldest_real.pk]
    assert '<span class="this-page">2</span>' in second_page.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("page, expected_page", [("abc", 1), ("999", 2)])
def test_device_list_falls_back_to_a_valid_page(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch, factories: Factories, page: str, expected_page: int
) -> None:
    """A page that is not a number shows the first page and a page past the end shows the last one."""
    monkeypatch.setattr(device_type_devices, "DEVICES_PER_PAGE", 2)
    device_type = factories.device_type()
    factories.real.create_batch(3, device_type=device_type)

    response = admin_client.get(_admin_url(device_type), {"devices": page})

    assert response.status_code == 200
    assert response.context["device_list"]["page"].number == expected_page


@pytest.mark.django_db
def test_device_list_links_to_changelist_filtered_by_device_type(admin_client: Client, factories: Factories) -> None:
    """The "Open in list view" link opens only the device type's devices and shows how many the list has.

    The changelist hides soft deleted devices, so they are not in the count either, and a model with only
    soft deleted devices gets no link.
    """
    device_type = factories.device_type()
    device = factories.real(device_type=device_type)
    factories.real(device_type=device_type, is_active=False, deleted_at=timezone.now())
    factories.plan(device_type=device_type, is_active=False, deleted_at=timezone.now())
    factories.real(device_type=factories.device_type())

    response = admin_client.get(_devices_url(device_type))
    (changelist,) = response.context["device_list"]["changelists"]

    assert f"{type(device)._meta.verbose_name_plural} (1)</a>" in response.content.decode()
    assert changelist["url"].startswith(_admin_url(type(device), "changelist"))
    assert list(admin_client.get(changelist["url"]).context["cl"].result_list) == [device]


@pytest.mark.django_db
def test_device_list_shows_only_models_the_user_may_view(factories: Factories) -> None:
    """Devices of a model the user may not view are left out of the table and the list view links."""
    device_type = factories.device_type()
    plan = factories.plan(device_type=device_type)
    real = factories.real(device_type=device_type)

    content = _staff_client(type(device_type), type(real)).get(_devices_url(device_type)).content.decode()

    assert _admin_url(real) in content
    assert _admin_url(plan) not in content
    assert _admin_url(type(plan), "changelist") not in content
    assert "Devices that you do not have permission to view are not listed." in content


@pytest.mark.django_db
def test_device_list_does_not_claim_no_devices_when_models_are_hidden(factories: Factories) -> None:
    """A user who may not view every device model is not told that the device type has no devices."""
    device_type = factories.device_type()
    factories.plan(device_type=device_type)

    content = _staff_client(type(device_type)).get(_devices_url(device_type)).content.decode()

    assert "Devices that you do not have permission to view are not listed." in content
    assert "No devices use this device type." not in content


@pytest.mark.django_db
def test_device_list_skips_models_not_registered_in_admin(rf: RequestFactory, factories: Factories) -> None:
    """On an admin site without the device model admins the devices are left out, not an error."""
    device_type = factories.device_type()
    factories.real(device_type=device_type)
    request = rf.get("/", {"devices": 1})
    request.user = get_user(admin=True)
    model_admin = type(admin.site.get_model_admin(type(device_type)))(type(device_type), AdminSite(name="empty_admin"))

    device_list = model_admin._device_list(request, device_type)

    assert device_list["rows"] == []
    assert device_list["changelists"] == []
    assert device_list["has_hidden_models"] is True
