import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import SettingsWrapper
from requests_mock import Mocker

from traffic_control.models import TrafficSignReal, TrafficSignRealFile
from traffic_control.services.virus_scan import (
    add_virus_scan_errors_to_auditlog,
    get_clam_av_scan_url,
    VirusScanSource,
)
from traffic_control.tests.factories import get_user, TrafficSignRealFactory
from users.models import User

VIRUS_SCAN_ERROR = {"detail": "virus.txt is infected", "viruses": ["Eicar-Test-Signature"], "file_name": "virus.txt"}


@pytest.fixture(autouse=True)
def english(settings: SettingsWrapper) -> SettingsWrapper:
    settings.LANGUAGE_CODE = "en"
    return settings


def _changelist_url() -> str:
    return reverse("admin:auditlog_logentry_changelist")


def _create_old_virus_scan_entry() -> LogEntry:
    """Creates a virus scan log entry as they were written before the upload target was logged.

    Returns:
        The created log entry.
    """
    return LogEntry.objects.create(
        actor=None,
        content_type=ContentType.objects.get_for_model(TrafficSignRealFile),
        object_id=None,
        changes="virusscan",
        action=LogEntry.Action.ACCESS,
        additional_data={"detail": "old.txt is infected", "viruses": ["koli", "korona"]},
    )


@pytest.mark.django_db
def test__log_entry_changelist__shows_virus_scan_entry(admin_client: Client) -> None:
    traffic_sign = TrafficSignRealFactory()
    add_virus_scan_errors_to_auditlog(
        [VIRUS_SCAN_ERROR], get_user(), traffic_sign, source=VirusScanSource.API, file_model=TrafficSignRealFile
    )

    response = admin_client.get(_changelist_url(), {"virus_scan": "failure"})

    content = response.content.decode()
    assert response.status_code == 200
    assert response.context["cl"].result_count == 1
    assert "Virus scan failure: virus.txt is infected (Eicar-Test-Signature)" in content
    traffic_sign_url = reverse("admin:traffic_control_trafficsignreal_change", args=[traffic_sign.pk])
    assert f'<a href="{traffic_sign_url}">' in content


@pytest.mark.django_db
def test__log_entry_changelist__shows_virus_scan_entry_without_object(admin_client: Client) -> None:
    add_virus_scan_errors_to_auditlog([VIRUS_SCAN_ERROR], get_user(), TrafficSignReal)
    _create_old_virus_scan_entry()

    response = admin_client.get(_changelist_url(), {"q": "virusscan"})

    content = response.content.decode()
    assert response.status_code == 200
    assert response.context["cl"].result_count == 2
    model_url = reverse("admin:traffic_control_trafficsignreal_changelist")
    assert f'<a href="{model_url}">Traffic control | Traffic Sign Real</a>' in content
    assert "Virus scan failure: virus.txt is infected (Eicar-Test-Signature)" in content
    # Model of the old entry has no admin view to link to
    assert "Traffic control | Traffic Sign Real File" in content
    assert "Virus scan failure: old.txt is infected (koli, korona)" in content


@pytest.mark.django_db
def test__log_entry_changelist__virus_scan_filter_excludes_other_entries(admin_client: Client) -> None:
    traffic_sign = TrafficSignRealFactory()
    assert LogEntry.objects.get_for_object(traffic_sign).exists()
    add_virus_scan_errors_to_auditlog([VIRUS_SCAN_ERROR], get_user(), traffic_sign)

    all_response = admin_client.get(_changelist_url())
    filtered_response = admin_client.get(_changelist_url(), {"virus_scan": "failure"})

    assert all_response.context["cl"].result_count > 1
    assert filtered_response.context["cl"].result_count == 1


@pytest.mark.django_db
def test__log_entry_changelist__other_entries_are_shown_as_before(admin_client: Client) -> None:
    traffic_sign = TrafficSignRealFactory()

    response = admin_client.get(_changelist_url())

    content = response.content.decode()
    assert response.status_code == 200
    assert "Virus scan failure:" not in content
    assert f'<a href="{reverse("admin:traffic_control_trafficsignreal_change", args=[traffic_sign.pk])}">' in content


@pytest.mark.django_db
def test__log_entry_detail__shows_virus_scan_details(admin_client: Client) -> None:
    traffic_sign = TrafficSignRealFactory()
    add_virus_scan_errors_to_auditlog(
        [VIRUS_SCAN_ERROR], get_user(), traffic_sign, source=VirusScanSource.API, file_model=TrafficSignRealFile
    )
    entry = LogEntry.objects.get(changes="virusscan")

    response = admin_client.get(reverse("admin:auditlog_logentry_change", args=[entry.pk]))

    content = response.content.decode()
    assert response.status_code == 200
    for label, value in (
        ("File", "virus.txt"),
        ("Virus scan result", "virus.txt is infected"),
        ("Viruses", "Eicar-Test-Signature"),
        ("Uploaded from", "REST API"),
        ("Model", "Traffic Sign Real File"),
    ):
        assert f"<tr><td>{label}</td><td>{value}</td></tr>" in content


@pytest.mark.django_db
def test__log_entry_detail__shows_old_virus_scan_entry(admin_client: Client) -> None:
    entry = _create_old_virus_scan_entry()

    response = admin_client.get(reverse("admin:auditlog_logentry_change", args=[entry.pk]))

    content = response.content.decode()
    assert response.status_code == 200
    assert "<tr><td>Virus scan result</td><td>old.txt is infected</td></tr>" in content
    assert "<tr><td>Viruses</td><td>koli, korona</td></tr>" in content
    assert "Uploaded from" not in content


@pytest.mark.django_db
def test__log_entry_detail__escapes_virus_scan_data(admin_client: Client) -> None:
    add_virus_scan_errors_to_auditlog(
        [{"detail": "<script>x</script> is infected", "viruses": ["<b>"], "file_name": "<script>x</script>"}],
        get_user(),
        TrafficSignReal,
    )
    entry = LogEntry.objects.get(changes="virusscan")

    detail_response = admin_client.get(reverse("admin:auditlog_logentry_change", args=[entry.pk]))
    list_response = admin_client.get(_changelist_url())

    assert "<script>x</script>" not in detail_response.content.decode()
    assert "&lt;script&gt;x&lt;/script&gt;" in detail_response.content.decode()
    assert "<script>x</script>" not in list_response.content.decode()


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
