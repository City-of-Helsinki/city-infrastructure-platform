import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import SettingsWrapper
from requests_mock import Mocker

from traffic_control.models import TrafficSignReal, TrafficSignRealFile
from traffic_control.services.virus_scan import get_clam_av_scan_url
from traffic_control.tests.factories import TrafficSignRealFactory
from users.models import User

VIRUS_SCAN_ERROR = {"detail": "virus.txt is infected", "viruses": ["Eicar-Test-Signature"], "file_name": "virus.txt"}


@pytest.fixture(autouse=True)
def english(settings: SettingsWrapper) -> SettingsWrapper:
    settings.LANGUAGE_CODE = "en"
    return settings


def _file_inline_post_data(traffic_sign: TrafficSignReal, admin_client: Client, upload: SimpleUploadedFile) -> dict:
    """Builds admin change form POST data of the traffic sign with a file added to the file inline.

    Args:
        traffic_sign: Traffic sign to edit.
        admin_client: Logged in admin client.
        upload: File to add.

    Returns:
        POST data of the change form.
    """
    response = admin_client.get(reverse("admin:traffic_control_trafficsignreal_change", args=[traffic_sign.pk]))
    forms = [response.context["adminform"].form]
    for inline_formset in response.context["inline_admin_formsets"]:
        forms += [inline_formset.formset.management_form, *inline_formset.formset.forms]

    data = {}
    for form in forms:
        for bound_field in form:
            value = bound_field.value()
            if value is not None and not bound_field.field.disabled:
                data[bound_field.html_name] = getattr(value, "ewkt", value)
    data["files-0-file"] = upload
    return data


@pytest.mark.django_db
def test__admin_file_inline__virus_scan_failure_is_logged_with_parent_object(
    admin_client: Client, admin_user: User, requests_mock: Mocker
) -> None:
    requests_mock.post(
        get_clam_av_scan_url("v1"),
        status_code=200,
        json={"data": {"result": [{"is_infected": True, "name": "virus.txt", "viruses": ["Eicar-Test-Signature"]}]}},
    )
    traffic_sign = TrafficSignRealFactory()
    data = _file_inline_post_data(traffic_sign, admin_client, SimpleUploadedFile("virus.txt", b"Does not matter"))

    response = admin_client.post(
        reverse("admin:traffic_control_trafficsignreal_change", args=[traffic_sign.pk]), data=data
    )

    assert response.status_code == 200
    assert "Virus scan failure: virus.txt is infected" in response.content.decode()
    assert not TrafficSignRealFile.objects.exists()
    entry = LogEntry.objects.get(changes="virusscan")
    assert entry.actor == admin_user
    assert entry.content_type == ContentType.objects.get_for_model(TrafficSignReal)
    assert entry.object_pk == str(traffic_sign.pk)
    assert entry.object_repr == str(traffic_sign)
    # Request id is added to the data by logger_extra
    assert (
        entry.additional_data.items()
        >= {
            **VIRUS_SCAN_ERROR,
            "source": "admin",
            "file_model": "traffic_control.trafficsignrealfile",
        }.items()
    )
