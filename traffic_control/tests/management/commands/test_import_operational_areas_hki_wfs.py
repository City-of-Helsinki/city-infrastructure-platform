from datetime import date
from io import StringIO
from typing import Any
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.contrib.gis.geos import MultiPolygon
from django.core.management import call_command

from traffic_control.management.commands.import_operational_areas_hki_wfs import parse_date
from traffic_control.models import OperationalArea
from traffic_control.tests.factories import OperationalAreaFactory
from traffic_control.tests.management.commands.utils import create_mock_data_source, MockAttribute, MockFeature
from traffic_control.tests.test_base_api import test_multi_polygon, test_multi_polygon_2

MOCK_FEATURE_0 = MockFeature(
    {
        "id": MockAttribute(0),
        "nimi": MockAttribute("feature 0 (updated)"),
        "nimi_lyhyt": MockAttribute("f0"),
        "urakkamuoto": MockAttribute("area type 0"),
        "urakoitsija": MockAttribute("contractor 0"),
        "alku_pvm": MockAttribute("2019-01-01"),
        "loppu_pvm": MockAttribute("2019-12-31"),
        "paivitetty_tietopalveluun": MockAttribute(parse_date("2019-08-01")),
        "tehtavakokonaisuus": MockAttribute("KATU"),
        "status": MockAttribute("ready"),
    },
    test_multi_polygon.ogr,
)


MOCK_FEATURE_1 = MockFeature(
    {
        "id": MockAttribute(1),
        "nimi": MockAttribute("feature 1"),
        "nimi_lyhyt": MockAttribute("f1"),
        "urakkamuoto": MockAttribute("area type 1"),
        "urakoitsija": MockAttribute("contractor 1"),
        "alku_pvm": MockAttribute("2020-01-01"),
        "loppu_pvm": MockAttribute("2020-12-31"),
        "paivitetty_tietopalveluun": MockAttribute(parse_date("2020-08-01")),
        "tehtavakokonaisuus": MockAttribute("KATU"),
        "status": MockAttribute("ready"),
    },
    test_multi_polygon.ogr,
)

MOCK_FEATURE_2 = MockFeature(
    {
        "id": MockAttribute(2),
        "nimi": MockAttribute("feature 2"),
        "nimi_lyhyt": MockAttribute("f2"),
        "urakkamuoto": MockAttribute("area type 2"),
        "urakoitsija": MockAttribute("contractor 2"),
        "alku_pvm": MockAttribute("2020-02-01"),
        "loppu_pvm": MockAttribute("2020-11-31"),
        "paivitetty_tietopalveluun": MockAttribute(parse_date("2020-07-01")),
        "tehtavakokonaisuus": MockAttribute("OTHER-TASK"),
        "status": MockAttribute("not ready"),
    },
    test_multi_polygon.ogr,
)
UNCHANGED_DATA_UPDATED_DATE = date(2026, 12, 14)
SOURCE_UPDATED_DATE = date(2026, 12, 15)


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


def _katu_feature(geometry: MultiPolygon = test_multi_polygon, **attributes: Any) -> MockFeature:
    """Builds a street area source feature with source id 4, updated in the source on SOURCE_UPDATED_DATE.

    Args:
        geometry (MultiPolygon): The area of the feature.
        **attributes (Any): Source attribute values that replace the defaults, keyed by source attribute name.

    Returns:
        MockFeature: The source feature.
    """
    values = {
        "id": 4,
        "nimi": "feature 4",
        "nimi_lyhyt": "f4",
        "urakkamuoto": "area type 4",
        "urakoitsija": "contractor 4",
        "alku_pvm": "2023-01-01",
        "loppu_pvm": "2027-12-31",
        "paivitetty_tietopalveluun": SOURCE_UPDATED_DATE,
        "tehtavakokonaisuus": "KATU",
        "status": "voimassa",
    } | attributes
    return MockFeature({key: MockAttribute(value) for key, value in values.items()}, geometry.ogr)


@pytest.fixture
def stored_area() -> OperationalArea:
    """Creates the stored area of _katu_feature() with the source update date of the day before.

    Returns:
        OperationalArea: The stored area, equal to the default feature except for updated_date.
    """
    return OperationalAreaFactory(
        source_name="urakkarajat_katu",
        source_id="4",
        name="feature 4",
        name_short="f4",
        area_type="area type 4",
        contractor="contractor 4",
        start_date=date(2023, 1, 1),
        end_date=date(2027, 12, 31),
        updated_date=UNCHANGED_DATA_UPDATED_DATE,
        task="KATU",
        status="voimassa",
        location=test_multi_polygon,
    )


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
    oa_0 = OperationalAreaFactory(name="feature 0", source_id=0, source_name="urakkarajat_katu")

    out = _run_import([MOCK_FEATURE_0, MOCK_FEATURE_1, MOCK_FEATURE_2])

    assert OperationalArea.objects.count() == 2, "The command only imports OperationalAreas that fit its criteria"

    imported_feature = OperationalArea.objects.get(name="feature 1")
    assert imported_feature.source_id == "1"
    assert imported_feature.name == "feature 1"
    assert imported_feature.name_short == "f1"
    assert imported_feature.area_type == "area type 1"
    assert imported_feature.contractor == "contractor 1"
    assert imported_feature.start_date == date(2020, 1, 1)
    assert imported_feature.end_date == date(2020, 12, 31)
    assert imported_feature.updated_date == date(2020, 8, 1)
    assert imported_feature.task == "KATU"
    assert imported_feature.status == "ready"
    oa_0.refresh_from_db()
    assert oa_0.name == "feature 0 (updated)", "The command overwrites fields of existing feature with remote data"
    assert "3 features found" in out, "The command lists the total count of features returned by the request"
    assert "1 synced from source" in out, "The command indicates the total count of features affected"
    assert "1 newly created" in out, "The command indicates the total count of new features recorded"


@pytest.mark.django_db
def test_importer_stores_unset_optional_attributes_as_empty_strings() -> None:
    feature = MockFeature(
        {
            "id": MockAttribute(3),
            "nimi": MockAttribute("feature 3"),
            "nimi_lyhyt": MockAttribute(None),
            "urakkamuoto": MockAttribute(None),
            "urakoitsija": MockAttribute(None),
            "alku_pvm": MockAttribute("2020-01-01"),
            "loppu_pvm": MockAttribute("2020-12-31"),
            "paivitetty_tietopalveluun": MockAttribute(parse_date("2020-08-01")),
            "tehtavakokonaisuus": MockAttribute("KATU"),
            "status": MockAttribute(None),
        },
        test_multi_polygon.ogr,
    )

    _run_import([feature])

    area = OperationalArea.objects.get(source_id=3)
    assert (area.name_short, area.area_type, area.contractor, area.status) == ("", "", "", "")


@pytest.mark.django_db
def test_importer_does_not_update_area_when_only_updated_date_changed(stored_area: OperationalArea) -> None:
    """Checks that a new source update date alone neither saves the area nor writes an audit log entry."""
    out = _run_import([_katu_feature()])

    stored_area.refresh_from_db()
    assert stored_area.updated_date == UNCHANGED_DATA_UPDATED_DATE
    assert _update_entries(stored_area) == []
    assert "1 unchanged" in out


@pytest.mark.django_db
def test_importer_updates_area_and_updated_date_when_other_field_changed(stored_area: OperationalArea) -> None:
    """Checks that a real change saves all fields, the new source update date included, in one audit log entry."""
    out = _run_import([_katu_feature(nimi="feature 4 (renamed)")])

    stored_area.refresh_from_db()
    assert (stored_area.name, stored_area.updated_date) == ("feature 4 (renamed)", SOURCE_UPDATED_DATE)
    entries = _update_entries(stored_area)
    assert len(entries) == 1
    assert set(entries[0].changes_dict) == {"name", "updated_date"}
    assert "0 unchanged" in out


@pytest.mark.django_db
def test_importer_updates_area_when_geometry_changed(stored_area: OperationalArea) -> None:
    """Checks that a changed geometry alone is a real change."""
    _run_import([_katu_feature(geometry=test_multi_polygon_2)])

    stored_area.refresh_from_db()
    assert stored_area.location == test_multi_polygon_2
    assert stored_area.updated_date == SOURCE_UPDATED_DATE
    entries = _update_entries(stored_area)
    assert len(entries) == 1
    assert set(entries[0].changes_dict) == {"location", "updated_date"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("attribute", "value", "field", "expected"),
    [
        ("alku_pvm", "2023-02-01", "start_date", date(2023, 2, 1)),
        ("loppu_pvm", "2028-12-31", "end_date", date(2028, 12, 31)),
        ("status", None, "status", ""),
    ],
)
def test_importer_updates_area_when_field_changed(
    stored_area: OperationalArea, attribute: str, value: str | None, field: str, expected: date | str
) -> None:
    """Checks that a change in a date or an optional text field is a real change.

    Args:
        stored_area (OperationalArea): The stored area of the default feature.
        attribute (str): The changed source attribute.
        value (str | None): The new source value.
        field (str): The OperationalArea field of the attribute.
        expected (date | str): The value the field gets.
    """
    _run_import([_katu_feature(**{attribute: value})])

    stored_area.refresh_from_db()
    assert (getattr(stored_area, field), stored_area.updated_date) == (expected, SOURCE_UPDATED_DATE)
    entries = _update_entries(stored_area)
    assert len(entries) == 1
    assert set(entries[0].changes_dict) == {field, "updated_date"}


@pytest.mark.django_db
def test_importer_does_not_update_area_with_unset_optional_attributes_on_repeated_import() -> None:
    """Checks that unset optional attributes, stored as empty strings, are not seen as changed on the next import."""
    feature = _katu_feature(nimi_lyhyt=None, urakkamuoto=None, urakoitsija=None, status=None)
    _run_import([feature])
    area = OperationalArea.objects.get(source_name="urakkarajat_katu", source_id="4")

    out = _run_import([feature])

    assert _update_entries(area) == []
    assert "1 unchanged" in out


@pytest.mark.django_db
def test_importer_writes_no_audit_log_entry_on_repeated_import() -> None:
    """Checks that importing the same source data twice writes no update entry on the second run."""
    _run_import([_katu_feature()])
    area = OperationalArea.objects.get(source_name="urakkarajat_katu", source_id="4")

    out = _run_import([_katu_feature()])

    assert _update_entries(area) == []
    assert "1 unchanged" in out
