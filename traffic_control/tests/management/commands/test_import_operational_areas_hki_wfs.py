from datetime import date
from io import StringIO
from typing import Any
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.contrib.gis.geos import MultiPolygon
from django.core.management import call_command

from traffic_control.management.commands.import_operational_areas_hki_wfs import IMPORTED_TASK, SOURCE_NAME
from traffic_control.models import OperationalArea
from traffic_control.tests.factories import OperationalAreaFactory
from traffic_control.tests.management.commands.utils import create_mock_data_source, MockAttribute, MockFeature
from traffic_control.tests.test_base_api import test_multi_polygon, test_multi_polygon_2

UNCHANGED_DATA_UPDATED_DATE = date(2026, 12, 14)
SOURCE_UPDATED_DATE = date(2026, 12, 15)
UNSET_OPTIONAL_ATTRIBUTES = {"nimi_lyhyt": None, "urakkamuoto": None, "urakoitsija": None, "status": None}


def _run_import(features: list[MockFeature]) -> str:
    """Runs the import command against mocked source features.

    Args:
        features (list[MockFeature]): The features the mocked WFS layer returns.

    Returns:
        str: The output of the command.
    """
    patch_url = patch(
        "traffic_control.management.commands.import_operational_areas_hki_wfs.urlretrieve",
        return_value=("dummy-file", {}),
    )
    patch_ds = patch(
        "traffic_control.management.commands.import_operational_areas_hki_wfs.DataSource",
        new=create_mock_data_source(features),
    )
    out = StringIO()
    with patch_url, patch_ds:
        call_command("import_operational_areas_hki_wfs", stdout=out)
    return out.getvalue()


def _source_feature(source_id: int = 4, geometry: MultiPolygon = test_multi_polygon, **attributes: Any) -> MockFeature:
    """Builds a street area source feature, updated in the source on SOURCE_UPDATED_DATE.

    Args:
        source_id (int): The source id of the feature, also used in the default names.
        geometry (MultiPolygon): The area of the feature.
        **attributes (Any): Source attribute values that replace the defaults, keyed by source attribute name.

    Returns:
        MockFeature: The source feature.
    """
    values = {
        "id": source_id,
        "nimi": f"feature {source_id}",
        "nimi_lyhyt": f"f{source_id}",
        "urakkamuoto": f"area type {source_id}",
        "urakoitsija": f"contractor {source_id}",
        "alku_pvm": "2023-01-01",
        "loppu_pvm": "2027-12-31",
        "paivitetty_tietopalveluun": SOURCE_UPDATED_DATE,
        "tehtavakokonaisuus": IMPORTED_TASK,
        "status": "voimassa",
    } | attributes
    return MockFeature({key: MockAttribute(value) for key, value in values.items()}, geometry.ogr)


def _get_area(source_id: str = "4") -> OperationalArea:
    """Returns the imported area of a source feature.

    Args:
        source_id (str): The source id of the feature.

    Returns:
        OperationalArea: The area.
    """
    return OperationalArea.objects.get(source_name=SOURCE_NAME, source_id=source_id)


@pytest.fixture
def stored_area() -> OperationalArea:
    """Imports _source_feature() and backdates its source update date to the day before.

    The update bypasses auditlog, so the area has no update entry.

    Returns:
        OperationalArea: The stored area, equal to the default feature except for updated_date.
    """
    _run_import([_source_feature()])
    OperationalArea.objects.filter(source_name=SOURCE_NAME).update(updated_date=UNCHANGED_DATA_UPDATED_DATE)
    return _get_area()


def _update_entries(area: OperationalArea) -> list[LogEntry]:
    """Returns the update audit log entries of an area.

    Args:
        area (OperationalArea): The area.

    Returns:
        list[LogEntry]: The update entries, oldest first.
    """
    return list(LogEntry.objects.get_for_object(area).filter(action=LogEntry.Action.UPDATE).order_by("id"))


@pytest.mark.django_db
def test_importer_created_operational_areas() -> None:
    oa_0 = OperationalAreaFactory(name="feature 0", source_id=0, source_name=SOURCE_NAME)

    out = _run_import(
        [
            _source_feature(0, nimi="feature 0 (updated)"),
            _source_feature(1),
            _source_feature(2, tehtavakokonaisuus="OTHER-TASK"),
        ]
    )

    assert OperationalArea.objects.count() == 2, "The command only imports OperationalAreas that fit its criteria"

    imported_feature = _get_area("1")
    assert imported_feature.name == "feature 1"
    assert imported_feature.name_short == "f1"
    assert imported_feature.area_type == "area type 1"
    assert imported_feature.contractor == "contractor 1"
    assert imported_feature.start_date == date(2023, 1, 1)
    assert imported_feature.end_date == date(2027, 12, 31)
    assert imported_feature.updated_date == SOURCE_UPDATED_DATE
    assert imported_feature.task == IMPORTED_TASK
    assert imported_feature.status == "voimassa"
    assert imported_feature.location == test_multi_polygon
    oa_0.refresh_from_db()
    assert oa_0.name == "feature 0 (updated)", "The command overwrites fields of existing feature with remote data"
    assert "3 features found" in out, "The command lists the total count of features returned by the request"
    assert "1 newly created" in out, "The command indicates the total count of new features recorded"
    assert "1 updated" in out, "The command indicates the total count of existing features changed"


@pytest.mark.django_db
def test_importer_stores_unset_optional_attributes_as_empty_strings() -> None:
    _run_import([_source_feature(**UNSET_OPTIONAL_ATTRIBUTES)])

    area = _get_area()
    assert (area.name_short, area.area_type, area.contractor, area.status) == ("", "", "", "")


@pytest.mark.django_db
def test_importer_does_not_update_area_when_only_updated_date_changed(stored_area: OperationalArea) -> None:
    """Checks that a new source update date alone neither saves the area nor writes an audit log entry."""
    out = _run_import([_source_feature()])

    stored_area.refresh_from_db()
    assert stored_area.updated_date == UNCHANGED_DATA_UPDATED_DATE
    assert _update_entries(stored_area) == []
    assert "0 updated, 1 unchanged" in out


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("overrides", "field", "expected"),
    [
        ({"nimi": "feature 4 (renamed)"}, "name", "feature 4 (renamed)"),
        ({"geometry": test_multi_polygon_2}, "location", test_multi_polygon_2),
        ({"alku_pvm": "2023-02-01"}, "start_date", date(2023, 2, 1)),
        ({"loppu_pvm": "2028-12-31"}, "end_date", date(2028, 12, 31)),
        ({"status": None}, "status", ""),
    ],
    ids=["name", "geometry", "start_date", "end_date", "unset_status"],
)
def test_importer_updates_area_when_field_changed(
    stored_area: OperationalArea, overrides: dict[str, Any], field: str, expected: Any
) -> None:
    """Checks that a real change saves all fields, the new source update date included, in one audit log entry.

    Args:
        stored_area (OperationalArea): The stored area of the default feature.
        overrides (dict[str, Any]): The changed source attributes, or the changed geometry.
        field (str): The OperationalArea field that changes.
        expected (Any): The value the field gets.
    """
    out = _run_import([_source_feature(**overrides)])

    stored_area.refresh_from_db()
    assert (getattr(stored_area, field), stored_area.updated_date) == (expected, SOURCE_UPDATED_DATE)
    entries = _update_entries(stored_area)
    assert len(entries) == 1
    assert set(entries[0].changes_dict) == {field, "updated_date"}
    assert "1 updated, 0 unchanged" in out


@pytest.mark.django_db
@pytest.mark.parametrize(
    "attributes",
    [{}, UNSET_OPTIONAL_ATTRIBUTES],
    ids=["same_data", "unset_optional_attributes"],
)
def test_importer_writes_no_audit_log_entry_on_repeated_import(attributes: dict[str, Any]) -> None:
    """Checks that importing the same source data twice writes no update entry on the second run.

    Unset optional attributes are stored as empty strings, which must not be seen as changed on the next import.

    Args:
        attributes (dict[str, Any]): Source attribute values that replace the defaults of the feature.
    """
    _run_import([_source_feature(**attributes)])
    area = _get_area()

    out = _run_import([_source_feature(**attributes)])

    assert _update_entries(area) == []
    assert "0 updated, 1 unchanged" in out
