"""Tests for the traffic sign and additional sign tables on the mount plan and mount real admin change pages."""

import pytest
from django.contrib.admin import AdminSite
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db.models import Model
from django.test import Client, RequestFactory
from django.urls import reverse
from factory.django import DjangoModelFactory
from pytest_django.fixtures import SettingsWrapper

from traffic_control.admin.mount import MountPlanAdmin, MountSignTableAdminMixin
from traffic_control.admin.utils import can_view_in_admin
from traffic_control.enums import Lifecycle
from traffic_control.models import MountPlan, TrafficSignPlan
from traffic_control.tests.admin.admin_form_data import change_page_post_data
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    get_user,
    MountPlanFactory,
    MountRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
    UserFactory,
)

MOUNT_PAGE_CASES = [
    pytest.param(
        MountPlanFactory,
        TrafficSignPlanFactory,
        AdditionalSignPlanFactory,
        "mount_plan",
        "Traffic sign plans and additional sign plans",
        "No traffic sign plans or additional sign plans on this mount plan.",
        id="plan",
    ),
    pytest.param(
        MountRealFactory,
        TrafficSignRealFactory,
        AdditionalSignRealFactory,
        "mount_real",
        "Traffic sign reals and additional sign reals",
        "No traffic sign reals or additional sign reals on this mount real.",
        id="real",
    ),
]


@pytest.fixture(autouse=True)
def english_language(settings: SettingsWrapper) -> None:
    """Forces English so that assertions on labels are stable.

    Args:
        settings (SettingsWrapper): The pytest-django settings fixture.
    """
    settings.LANGUAGE_CODE = "en"


def _change_url(obj: object) -> str:
    """Builds the admin change URL of a model instance.

    Args:
        obj (object): The model instance.

    Returns:
        str: The admin change URL.
    """
    meta = obj._meta
    return reverse(f"admin:{meta.app_label}_{meta.model_name}_change", args=[obj.pk])


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mount_factory, traffic_sign_factory, additional_sign_factory, mount_field, title, empty_message",
    MOUNT_PAGE_CASES,
)
def test_mount_page_lists_signs_by_height(
    admin_client: Client,
    mount_factory: type[DjangoModelFactory],
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
    mount_field: str,
    title: str,
    empty_message: str,
) -> None:
    """The mount page lists its traffic signs and additional signs top to bottom, each linked to its page."""
    mount = mount_factory()
    traffic_sign = traffic_sign_factory(**{mount_field: mount}, height=300)
    additional_sign = additional_sign_factory(**{mount_field: mount}, parent=traffic_sign, height=270)
    lower_sign = traffic_sign_factory(**{mount_field: mount}, height=200)

    response = admin_client.get(_change_url(mount))

    assert response.status_code == 200
    content = response.content.decode()
    assert title in content
    positions = [content.index(_change_url(sign)) for sign in (traffic_sign, additional_sign, lower_sign)]
    assert positions == sorted(positions)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mount_factory, traffic_sign_factory, additional_sign_factory, mount_field, title, empty_message",
    MOUNT_PAGE_CASES,
)
def test_mount_page_without_signs(
    admin_client: Client,
    mount_factory: type[DjangoModelFactory],
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
    mount_field: str,
    title: str,
    empty_message: str,
) -> None:
    """A mount without signs shows a note instead of an empty table."""
    mount = mount_factory()

    content = admin_client.get(_change_url(mount)).content.decode()

    assert empty_message in content


@pytest.mark.django_db
@pytest.mark.parametrize("model_name", ["mountplan", "mountreal"])
def test_mount_add_page_renders(admin_client: Client, model_name: str) -> None:
    """The add page renders without a saved mount to list signs for."""
    response = admin_client.get(reverse(f"admin:traffic_control_{model_name}_add"))

    assert response.status_code == 200


def _staff_client(*view_models: type[Model], change_models: tuple[type[Model], ...] = ()) -> Client:
    """Logs in a non-superuser staff user with view (and optionally change) permission on the given models.

    Args:
        *view_models (type[Model]): Models the user may view.
        change_models (tuple[type[Model], ...]): Models the user may also change.

    Returns:
        Client: The logged in test client.
    """
    user = UserFactory(is_staff=True)
    grants = [(model, "view") for model in view_models] + [(model, "change") for model in change_models]
    for model, action in grants:
        content_type = ContentType.objects.get_for_model(model)
        user.user_permissions.add(
            Permission.objects.get(content_type=content_type, codename=f"{action}_{model._meta.model_name}")
        )
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mount_factory, traffic_sign_factory, additional_sign_factory, mount_field, title, empty_message",
    MOUNT_PAGE_CASES,
)
def test_mount_page_shows_lifecycle_label(
    admin_client: Client,
    mount_factory: type[DjangoModelFactory],
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
    mount_field: str,
    title: str,
    empty_message: str,
) -> None:
    """The lifecycle column shows the translated label, not the stored number."""
    mount = mount_factory()
    traffic_sign_factory(**{mount_field: mount}, height=300, lifecycle=Lifecycle.TEMPORARILY_ACTIVE)

    content = admin_client.get(_change_url(mount)).content.decode()

    assert "<td>Temporarily active</td>" in content
    assert f"<td>{Lifecycle.TEMPORARILY_ACTIVE.value}</td>" not in content


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mount_factory, traffic_sign_factory, additional_sign_factory, mount_field, title, empty_message",
    MOUNT_PAGE_CASES,
)
@pytest.mark.parametrize(
    "can_view_traffic_signs, can_view_additional_signs",
    [
        pytest.param(True, True, id="both"),
        pytest.param(True, False, id="traffic_signs_only"),
        pytest.param(False, True, id="additional_signs_only"),
        pytest.param(False, False, id="neither"),
    ],
)
def test_mount_page_lists_only_signs_the_user_may_view(
    mount_factory: type[DjangoModelFactory],
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
    mount_field: str,
    title: str,
    empty_message: str,
    can_view_traffic_signs: bool,
    can_view_additional_signs: bool,
) -> None:
    """A staff user who may change the mount only sees rows of the sign models they may view."""
    mount = mount_factory()
    traffic_sign = traffic_sign_factory(**{mount_field: mount}, height=300)
    additional_sign = additional_sign_factory(**{mount_field: mount}, parent=traffic_sign, height=270)
    view_models = [type(mount)]
    if can_view_traffic_signs:
        view_models.append(type(traffic_sign))
    if can_view_additional_signs:
        view_models.append(type(additional_sign))

    response = _staff_client(*view_models, change_models=(type(mount),)).get(_change_url(mount))

    assert response.status_code == 200
    content = response.content.decode()
    assert (title in content) is (can_view_traffic_signs or can_view_additional_signs)
    assert (_change_url(traffic_sign) in content) is can_view_traffic_signs
    assert (_change_url(additional_sign) in content) is can_view_additional_signs


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mount_factory, traffic_sign_factory, additional_sign_factory, mount_field, title, empty_message",
    MOUNT_PAGE_CASES,
)
def test_mount_page_for_view_only_user_lists_signs(
    mount_factory: type[DjangoModelFactory],
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
    mount_field: str,
    title: str,
    empty_message: str,
) -> None:
    """A user who may only view the mount and its signs still gets the sign table."""
    mount = mount_factory()
    traffic_sign = traffic_sign_factory(**{mount_field: mount}, height=300)
    additional_sign = additional_sign_factory(**{mount_field: mount}, parent=traffic_sign, height=270)

    response = _staff_client(type(mount), type(traffic_sign), type(additional_sign)).get(_change_url(mount))

    assert response.status_code == 200
    content = response.content.decode()
    assert title in content
    assert _change_url(traffic_sign) in content
    assert _change_url(additional_sign) in content


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mount_factory, traffic_sign_factory, additional_sign_factory, mount_field, title, empty_message",
    MOUNT_PAGE_CASES,
)
def test_saving_mount_with_listed_signs(
    admin_client: Client,
    mount_factory: type[DjangoModelFactory],
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
    mount_field: str,
    title: str,
    empty_message: str,
) -> None:
    """The mount page saves unchanged while its sign table lists signs, and the signs are not touched."""
    mount = mount_factory()
    traffic_sign = traffic_sign_factory(**{mount_field: mount}, height=300)
    data = change_page_post_data(admin_client.get(_change_url(mount)))

    response = admin_client.post(_change_url(mount), data=data)

    assert response.status_code == 302, response.context and response.context["errors"]
    assert type(traffic_sign).objects.get(pk=traffic_sign.pk).updated_at == traffic_sign.updated_at


def test_mount_sign_table_mixin_requires_get_mount_signs() -> None:
    """A subclass that does not implement ``get_mount_signs`` fails loudly instead of listing nothing."""
    with pytest.raises(NotImplementedError):
        MountSignTableAdminMixin().get_mount_signs(MountPlan())


@pytest.mark.django_db
def test_mount_sign_table_is_empty_when_sign_models_are_not_registered(rf: RequestFactory) -> None:
    """On an admin site without the sign model admins the sign table is left out, not an error."""
    request = rf.get("/")
    request.user = get_user(admin=True)
    model_admin = MountPlanAdmin(MountPlan, AdminSite(name="empty_admin"))

    assert can_view_in_admin(model_admin.admin_site, request, TrafficSignPlan) is False
    assert model_admin._render_sign_table(request, MountPlanFactory()) == ""
