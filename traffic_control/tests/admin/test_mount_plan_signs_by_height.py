"""Tests for the traffic sign and additional sign table on the mount plan admin change page."""

import pytest
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import SettingsWrapper

from traffic_control.tests.factories import AdditionalSignPlanFactory, MountPlanFactory, TrafficSignPlanFactory


@pytest.fixture(autouse=True)
def english_language(settings: SettingsWrapper) -> None:
    """Forces English so that assertions on labels are stable.

    Args:
        settings (SettingsWrapper): The pytest-django settings fixture.
    """
    settings.LANGUAGE_CODE = "en"


def _change_url(model_name: str, pk: object) -> str:
    """Builds the admin change URL of a traffic_control object.

    Args:
        model_name (str): The lowercase model name.
        pk (object): The primary key of the object.

    Returns:
        str: The admin change URL.
    """
    return reverse(f"admin:traffic_control_{model_name}_change", args=[pk])


@pytest.mark.django_db
def test_mount_plan_page_lists_signs_by_height(admin_client: Client) -> None:
    """The mount plan page lists its traffic sign plans and additional sign plans top to bottom, linked."""
    mount_plan = MountPlanFactory()
    traffic_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=300)
    additional_sign = AdditionalSignPlanFactory(mount_plan=mount_plan, parent=traffic_sign, height=270)
    lower_sign = TrafficSignPlanFactory(mount_plan=mount_plan, height=200)

    response = admin_client.get(_change_url("mountplan", mount_plan.pk))

    assert response.status_code == 200
    content = response.content.decode()
    assert "Traffic sign plans and additional sign plans" in content
    urls = [
        _change_url("trafficsignplan", traffic_sign.pk),
        _change_url("additionalsignplan", additional_sign.pk),
        _change_url("trafficsignplan", lower_sign.pk),
    ]
    positions = [content.index(url) for url in urls]
    assert positions == sorted(positions)


@pytest.mark.django_db
def test_mount_plan_page_without_signs(admin_client: Client) -> None:
    """A mount plan without signs shows a note instead of an empty table."""
    mount_plan = MountPlanFactory()

    content = admin_client.get(_change_url("mountplan", mount_plan.pk)).content.decode()

    assert "No traffic sign plans or additional sign plans on this mount plan." in content


@pytest.mark.django_db
def test_mount_plan_add_page_renders(admin_client: Client) -> None:
    """The add page renders without a saved mount plan to list signs for."""
    response = admin_client.get(reverse("admin:traffic_control_mountplan_add"))

    assert response.status_code == 200
