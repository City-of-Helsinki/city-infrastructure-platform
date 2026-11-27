import pytest
import requests_mock
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings

from traffic_control.models import TrafficSignReal, TrafficSignRealFile
from traffic_control.services.virus_scan import (
    add_virus_scan_errors_to_auditlog,
    clam_av_scan,
    get_clam_av_scan_url,
    VirusScanSource,
)
from traffic_control.tests.factories import get_user, TrafficSignRealFactory

DUMMY_CLAMAV_URL = "https://test"


@pytest.fixture
def mock_api():
    with requests_mock.Mocker() as m:
        yield m


@override_settings(CLAMAV_BASE_URL=DUMMY_CLAMAV_URL)
def test_virus_scan_not_200(mock_api):
    mock_api.post(get_clam_av_scan_url("v1"), status_code=404, json={})

    ret = clam_av_scan([])
    assert ret["status_code"] == 404
    assert ret["errors"] == [{"detail": "Status code not 200", "viruses": ["ClamAV response not OK"]}]


@override_settings(CLAMAV_URL=DUMMY_CLAMAV_URL)
@pytest.mark.parametrize(
    "fake_response",
    [
        {
            "data": {
                "result": [
                    {"is_infected": True, "name": "Infected1", "viruses": ["streptokokki", "pneumokokki"]},
                    {"is_infected": False, "name": "Ok", "viruses": []},
                    {"is_infected": True, "name": "Infected2", "viruses": ["koli", "korona"]},
                ]
            }
        }
    ],
)
def test_virus_scan(mock_api, fake_response):
    mock_api.post(get_clam_av_scan_url("v1"), status_code=200, json=fake_response)

    ret = clam_av_scan([])
    assert ret["status_code"] == 200
    assert ret["errors"] == [
        {"detail": "Infected1 is infected", "viruses": ["streptokokki", "pneumokokki"], "file_name": "Infected1"},
        {"detail": "Infected2 is infected", "viruses": ["koli", "korona"], "file_name": "Infected2"},
    ]


VIRUS_SCAN_ERRORS = [
    {"detail": "a.txt is infected", "viruses": ["koli"], "file_name": "a.txt"},
    {"detail": "b.txt is infected", "viruses": ["korona"], "file_name": "b.txt"},
]


@pytest.mark.django_db
def test_add_virus_scan_errors_to_auditlog__saved_object() -> None:
    user = get_user()
    traffic_sign = TrafficSignRealFactory()

    add_virus_scan_errors_to_auditlog(
        VIRUS_SCAN_ERRORS, user, traffic_sign, source=VirusScanSource.API, file_model=TrafficSignRealFile
    )

    entries = LogEntry.objects.filter(changes="virusscan").order_by("id")
    assert entries.count() == 2
    for entry, error in zip(entries, VIRUS_SCAN_ERRORS):
        assert entry.actor == user
        assert entry.action == LogEntry.Action.ACCESS
        assert entry.content_type == ContentType.objects.get_for_model(TrafficSignReal)
        assert entry.object_pk == str(traffic_sign.pk)
        assert entry.object_repr == str(traffic_sign)
        assert entry.additional_data == {
            **error,
            "source": "api",
            "file_model": "traffic_control.trafficsignrealfile",
        }
    assert set(LogEntry.objects.get_for_object(traffic_sign).filter(changes="virusscan")) == set(entries)


@pytest.mark.django_db
@pytest.mark.parametrize("target", [TrafficSignReal, TrafficSignReal()], ids=["model", "unsaved_object"])
def test_add_virus_scan_errors_to_auditlog__no_saved_object(target: type[TrafficSignReal] | TrafficSignReal) -> None:
    add_virus_scan_errors_to_auditlog(VIRUS_SCAN_ERRORS[:1], None, target)

    entry = LogEntry.objects.get(changes="virusscan")
    assert entry.actor is None
    assert entry.content_type == ContentType.objects.get_for_model(TrafficSignReal)
    assert entry.object_pk == ""
    assert entry.object_repr == ""
    assert entry.additional_data == VIRUS_SCAN_ERRORS[0]
