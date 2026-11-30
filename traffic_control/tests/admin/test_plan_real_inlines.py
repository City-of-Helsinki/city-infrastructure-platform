"""Tests for the read-only inlines that list linked reals on plan admin change pages."""

from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib import admin
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.geos import Point
from django.db.models import Model
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from factory.django import DjangoModelFactory
from pytest_django.fixtures import SettingsWrapper

from city_furniture.models import FurnitureSignpostPlan
from city_furniture.tests.factories import FurnitureSignpostPlanFactory, FurnitureSignpostRealFactory
from traffic_control.models import (
    AdditionalSignPlan,
    BarrierPlan,
    BarrierReal,
    MountPlan,
    RoadMarkingPlan,
    SignpostPlan,
    TrafficLightPlan,
    TrafficSignPlan,
)
from traffic_control.tests.admin.admin_form_data import change_page_post_data
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    BarrierPlanFactory,
    BarrierRealFactory,
    MountPlanFactory,
    MountRealFactory,
    RoadMarkingPlanFactory,
    RoadMarkingRealFactory,
    SignpostPlanFactory,
    SignpostRealFactory,
    TrafficLightPlanFactory,
    TrafficLightRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
    UserFactory,
)

PLAN_REAL_CASES = [
    pytest.param(TrafficSignPlanFactory, TrafficSignRealFactory, "traffic_sign_plan", id="traffic_sign"),
    pytest.param(AdditionalSignPlanFactory, AdditionalSignRealFactory, "additional_sign_plan", id="additional_sign"),
    pytest.param(MountPlanFactory, MountRealFactory, "mount_plan", id="mount"),
    pytest.param(SignpostPlanFactory, SignpostRealFactory, "signpost_plan", id="signpost"),
    pytest.param(BarrierPlanFactory, BarrierRealFactory, "barrier_plan", id="barrier"),
    pytest.param(RoadMarkingPlanFactory, RoadMarkingRealFactory, "road_marking_plan", id="road_marking"),
    pytest.param(TrafficLightPlanFactory, TrafficLightRealFactory, "traffic_light_plan", id="traffic_light"),
    pytest.param(
        FurnitureSignpostPlanFactory,
        FurnitureSignpostRealFactory,
        "furniture_signpost_plan",
        id="furniture_signpost",
    ),
]

PLAN_MODELS = [
    TrafficSignPlan,
    AdditionalSignPlan,
    MountPlan,
    SignpostPlan,
    BarrierPlan,
    RoadMarkingPlan,
    TrafficLightPlan,
    FurnitureSignpostPlan,
]


@pytest.fixture(autouse=True)
def english_language(settings: SettingsWrapper) -> None:
    """Forces English so that assertions on inline labels are stable.

    Args:
        settings (SettingsWrapper): The pytest-django settings fixture.
    """
    settings.LANGUAGE_CODE = "en"


def _change_url(obj: Model) -> str:
    """Builds the admin change URL of an object.

    Args:
        obj (Model): The object to build the URL for.

    Returns:
        str: The admin change URL.
    """
    return reverse(f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change", args=[obj.pk])


def _real_inline(plan_model: type[Model]) -> admin.options.InlineModelAdmin:
    """Returns the inline class that lists linked reals on the given plan model's admin.

    Args:
        plan_model (type[Model]): The plan model whose admin is inspected.

    Returns:
        admin.options.InlineModelAdmin: The inline class whose model is the plan's real model.
    """
    model_admin = admin.site._registry[plan_model]
    real_model_name = plan_model.__name__.replace("Plan", "Real")
    return next(inline for inline in model_admin.inlines if inline.model.__name__ == real_model_name)


@pytest.mark.django_db
@pytest.mark.parametrize("plan_factory, real_factory, plan_field", PLAN_REAL_CASES)
def test_plan_change_page_lists_linked_reals(
    admin_client: Client,
    plan_factory: type[DjangoModelFactory],
    real_factory: type[DjangoModelFactory],
    plan_field: str,
) -> None:
    """The plan change page links to reals of that plan and not to reals of other plans."""
    plan = plan_factory()
    linked_real = real_factory(**{plan_field: plan})
    other_real = real_factory(**{plan_field: plan_factory()})

    response = admin_client.get(_change_url(plan))

    assert response.status_code == 200
    content = response.content.decode()
    assert _change_url(linked_real) in content
    assert _change_url(other_real) not in content


@pytest.mark.django_db
def test_traffic_sign_plan_uses_traffic_sign_real_inline(admin_client: Client) -> None:
    """The traffic sign plan page lists its reals as "Traffic Sign Reals", not as ordered traffic signs."""
    plan = TrafficSignPlanFactory()
    TrafficSignRealFactory(traffic_sign_plan=plan)

    content = admin_client.get(_change_url(plan)).content.decode()

    assert "Traffic Sign Reals" in content
    assert "Ordered traffic signs" not in content


@pytest.mark.django_db
@pytest.mark.parametrize("plan_model", PLAN_MODELS, ids=lambda model: model.__name__)
def test_real_inline_does_not_allow_adding(
    rf: RequestFactory, admin_user: AbstractBaseUser, plan_model: type[Model]
) -> None:
    """Reals cannot be added through the read-only inline on the plan page."""
    inline_class = _real_inline(plan_model)
    inline = inline_class(plan_model, admin.site)
    request = rf.get("/")
    request.user = admin_user

    assert inline.has_add_permission(request, None) is False


def _inline_instance(plan_model: type[Model]) -> admin.options.InlineModelAdmin:
    """Instantiates the real inline of the given plan model's admin.

    Args:
        plan_model (type[Model]): The plan model whose admin is inspected.

    Returns:
        admin.options.InlineModelAdmin: The inline instance.
    """
    return _real_inline(plan_model)(plan_model, admin.site)


@pytest.mark.django_db
@pytest.mark.parametrize("plan_model", PLAN_MODELS, ids=lambda model: model.__name__)
def test_real_inline_columns(rf: RequestFactory, admin_user: AbstractBaseUser, plan_model: type[Model]) -> None:
    """Every real inline shows the UUID, an identity column, lifecycle and the soft delete status, all read-only."""
    inline = _inline_instance(plan_model)
    request = rf.get("/")
    request.user = admin_user
    identity_column = "mount_type" if plan_model is MountPlan else "device_type_preview"

    fields = inline.get_fields(request)

    assert fields[:2] == ("object_id", identity_column)
    assert fields[-3:] == ("lifecycle", "is_active", "deleted_at")
    assert inline.get_readonly_fields(request) == fields


@pytest.mark.django_db
@pytest.mark.parametrize("plan_factory, real_factory, plan_field", PLAN_REAL_CASES)
def test_real_inline_lists_active_real_before_soft_deleted(
    admin_client: Client,
    plan_factory: type[DjangoModelFactory],
    real_factory: type[DjangoModelFactory],
    plan_field: str,
) -> None:
    """Soft-deleted reals are listed with their status, after the active real."""
    plan = plan_factory()
    deleted_real = real_factory(**{plan_field: plan}, is_active=False, deleted_at=timezone.now())
    active_real = real_factory(**{plan_field: plan})

    content = admin_client.get(_change_url(plan)).content.decode()

    assert str(active_real.pk) in content
    assert content.index(_change_url(active_real)) < content.index(_change_url(deleted_real))
    for column in ("object_id", "lifecycle", "is_active", "deleted_at"):
        assert f'class="column-{column}"' in content


@pytest.mark.django_db
def test_traffic_sign_plan_additional_sign_plan_inline_columns(admin_client: Client) -> None:
    """Additional sign plans on the traffic sign plan page use the same columns as the real inlines."""
    plan = TrafficSignPlanFactory()
    deleted_sign = AdditionalSignPlanFactory(parent=plan, is_active=False, deleted_at=timezone.now())
    active_sign = AdditionalSignPlanFactory(parent=plan)

    content = admin_client.get(_change_url(plan)).content.decode()
    group = content[content.index('id="additional_signs-group"') :]

    for column in ("object_id", "device_type_preview", "content", "lifecycle", "is_active", "deleted_at"):
        assert f'class="column-{column}"' in group
    assert str(active_sign.pk) in group
    assert group.index(_change_url(active_sign)) < group.index(_change_url(deleted_sign))


# ------------------------------------------------------------------------------
# Saving the parent form, empty inlines and non-superuser access
# ------------------------------------------------------------------------------


def _real_inline_formset(response: HttpResponse, real_model: type[Model]) -> Any | None:
    """Finds the inline admin formset that lists the given real model on a rendered change page.

    Args:
        response (HttpResponse): The GET response of the change page.
        real_model (type[Model]): The model listed by the inline.

    Returns:
        Any | None: The matching InlineAdminFormSet, or None if the page has no such inline.
    """
    return next(
        (formset for formset in response.context["inline_admin_formsets"] if formset.opts.model is real_model),
        None,
    )


def _staff_client(permissions: dict[type[Model], tuple[str, ...]]) -> Client:
    """Logs in a non-superuser staff user that has the given model permissions.

    Args:
        permissions (dict[type[Model], tuple[str, ...]]): Permission actions (e.g. "view") per model.

    Returns:
        Client: The logged in test client.
    """
    user = UserFactory(is_staff=True)
    for model, actions in permissions.items():
        content_type = ContentType.objects.get_for_model(model)
        codenames = [f"{action}_{model._meta.model_name}" for action in actions]
        user.user_permissions.add(*Permission.objects.filter(content_type=content_type, codename__in=codenames))
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.django_db
@pytest.mark.parametrize("plan_factory, real_factory, plan_field", PLAN_REAL_CASES)
@pytest.mark.parametrize("delete_listed_real", [False, True], ids=["unchanged", "real_deleted_after_get"])
def test_saving_plan_with_listed_reals(
    admin_client: Client,
    plan_factory: type[DjangoModelFactory],
    real_factory: type[DjangoModelFactory],
    plan_field: str,
    delete_listed_real: bool,
) -> None:
    """The plan saves with listed reals, even if a listed real is deleted between opening and saving the page."""
    plan = plan_factory()
    active_real = real_factory(**{plan_field: plan})
    deleted_real = real_factory(**{plan_field: plan}, is_active=False, deleted_at=timezone.now())
    response = admin_client.get(_change_url(plan))
    data = change_page_post_data(response)
    if delete_listed_real:
        type(deleted_real).objects.filter(pk=deleted_real.pk).delete()

    response = admin_client.post(_change_url(plan), data=data)

    assert response.status_code == 302, response.context and response.context["errors"]
    active_real_after = type(active_real).objects.get(pk=active_real.pk)
    assert getattr(active_real_after, f"{plan_field}_id") == plan.pk
    assert active_real_after.updated_at == active_real.updated_at


@pytest.mark.django_db
def test_saving_traffic_sign_plan_after_listed_additional_sign_plan_is_deleted(admin_client: Client) -> None:
    """The traffic sign plan saves even if one of its listed additional sign plans is deleted after opening the page."""
    plan = TrafficSignPlanFactory()
    kept_sign = AdditionalSignPlanFactory(parent=plan)
    deleted_sign = AdditionalSignPlanFactory(parent=plan)
    data = change_page_post_data(admin_client.get(_change_url(plan)))
    AdditionalSignPlan.objects.filter(pk=deleted_sign.pk).delete()

    response = admin_client.post(_change_url(plan), data=data)

    assert response.status_code == 302, response.context and response.context["errors"]
    assert AdditionalSignPlan.objects.get(pk=kept_sign.pk).updated_at == kept_sign.updated_at


@pytest.mark.django_db
@pytest.mark.parametrize("plan_factory, real_factory, plan_field", PLAN_REAL_CASES)
def test_plan_without_reals_shows_empty_inline(
    admin_client: Client,
    plan_factory: type[DjangoModelFactory],
    real_factory: type[DjangoModelFactory],
    plan_field: str,
) -> None:
    """A plan with no linked reals renders the real inline without rows."""
    plan = plan_factory()

    response = admin_client.get(_change_url(plan))

    assert response.status_code == 200
    inline_formset = _real_inline_formset(response, real_factory._meta.model)
    assert inline_formset is not None
    assert len(inline_formset.formset.forms) == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "real_actions, inline_shown",
    [
        pytest.param(("view",), True, id="view_real"),
        pytest.param(("view", "change"), True, id="change_real"),
        pytest.param((), False, id="no_real_permission"),
    ],
)
def test_real_inline_for_staff_user(real_actions: tuple[str, ...], inline_shown: bool) -> None:
    """Staff users who can change the plan see the real inline only with view permission on reals, never editable."""
    plan = BarrierPlanFactory()
    BarrierRealFactory(barrier_plan=plan)
    client = _staff_client({BarrierPlan: ("view", "change"), BarrierReal: real_actions})

    response = client.get(_change_url(plan))

    assert response.status_code == 200
    inline_formset = _real_inline_formset(response, BarrierReal)
    assert (inline_formset is not None) is inline_shown
    if inline_formset is not None:
        assert inline_formset.has_change_permission is False
        assert inline_formset.has_add_permission is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    "plan_model, extra_column",
    [
        pytest.param(BarrierPlan, "connection_type", id="barrier"),
        pytest.param(RoadMarkingPlan, "color", id="road_marking"),
        pytest.param(SignpostPlan, "mount_type", id="signpost"),
        pytest.param(TrafficLightPlan, "type", id="traffic_light"),
    ],
)
def test_real_inline_type_specific_column(
    rf: RequestFactory, admin_user: AbstractBaseUser, plan_model: type[Model], extra_column: str
) -> None:
    """Some real inlines show a type-specific column right after the device type."""
    request = rf.get("/")
    request.user = admin_user

    fields = _inline_instance(plan_model).get_fields(request)

    assert fields[:3] == ("object_id", "device_type_preview", extra_column)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "traffic_sign_factory, additional_sign_factory",
    [
        pytest.param(TrafficSignPlanFactory, AdditionalSignPlanFactory, id="plan"),
        pytest.param(TrafficSignRealFactory, AdditionalSignRealFactory, id="real"),
    ],
)
def test_traffic_sign_page_lists_additional_signs_by_height(
    admin_client: Client,
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
) -> None:
    """Additional signs on the traffic sign page are listed highest first, soft-deleted mixed in, no height last."""
    traffic_sign = traffic_sign_factory()
    middle = additional_sign_factory(parent=traffic_sign, height=200)
    no_height = additional_sign_factory(parent=traffic_sign, height=None)
    top = additional_sign_factory(parent=traffic_sign, height=300)
    deleted = additional_sign_factory(parent=traffic_sign, height=250, is_active=False, deleted_at=timezone.now())

    content = admin_client.get(_change_url(traffic_sign)).content.decode()
    group = content[content.index('id="additional_signs-group"') :]

    assert 'class="column-height"' in group
    positions = [group.index(_change_url(sign)) for sign in (top, deleted, middle, no_height)]
    assert positions == sorted(positions)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "traffic_sign_factory, additional_sign_factory",
    [
        pytest.param(TrafficSignPlanFactory, AdditionalSignPlanFactory, id="plan"),
        pytest.param(TrafficSignRealFactory, AdditionalSignRealFactory, id="real"),
    ],
)
def test_traffic_sign_page_lists_additional_signs_without_height_by_z_coordinate(
    admin_client: Client,
    traffic_sign_factory: type[DjangoModelFactory],
    additional_sign_factory: type[DjangoModelFactory],
) -> None:
    """Additional signs without a height follow the others, highest z coordinate first, not newest first."""
    traffic_sign = traffic_sign_factory()
    upper = additional_sign_factory(parent=traffic_sign, height=None, location=_at_elevation(25.0))
    lower = additional_sign_factory(parent=traffic_sign, height=None, location=_at_elevation(15.0))
    with_height = additional_sign_factory(parent=traffic_sign, height=100, location=_at_elevation(1.0))

    content = admin_client.get(_change_url(traffic_sign)).content.decode()
    group = content[content.index('id="additional_signs-group"') :]

    positions = [group.index(_change_url(sign)) for sign in (with_height, upper, lower)]
    assert positions == sorted(positions)


def _at_elevation(z: float) -> Point:
    """Builds a 3D location at the given elevation.

    Args:
        z (float): The z coordinate in metres.

    Returns:
        Point: The location.
    """
    return Point(25496000.0, 6673000.0, z, srid=django_settings.SRID)
