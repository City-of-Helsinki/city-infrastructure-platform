from collections import Counter
from datetime import date, datetime
from enum import StrEnum
from typing import Any
from urllib.request import urlretrieve

from auditlog.context import set_actor
from django.contrib.gis.gdal import DataSource
from django.contrib.gis.gdal.feature import Feature

from command_tracker.management.trackable_command import TrackableCommand
from traffic_control.models import OperationalArea
from users.utils import get_system_user

SOURCE_NAME = "urakkarajat_katu"
WFS_SOURCE_URL = "https://kartta.hel.fi/ws/geoserver/avoindata/wfs"
SOURCE_LAYER = "Vastuualue_rya_urakkarajat"
DATE_FORMAT = "%Y-%m-%d"
IMPORTED_TASK = "KATU"

#: Fields whose change alone does not update an area. The source sets ``paivitetty_tietopalveluun`` on every feature
#: to the day of its latest publication (every weekday), so saving because of it would only write an audit log entry
#: for each area on each run.
IGNORED_CHANGE_FIELDS = frozenset({"updated_date"})


class SyncResult(StrEnum):
    """The outcome of syncing one source feature."""

    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"


def parse_date(date_str: str) -> date:
    """Parses a date in the source's format.

    Args:
        date_str (str): The date as text, e.g. "2026-12-31".

    Returns:
        date: The parsed date.
    """
    return datetime.strptime(date_str, DATE_FORMAT).date()


def _feature_values(feature: Feature) -> dict[str, Any]:
    """Reads the operational area field values from a source feature.

    Args:
        feature (Feature): The source feature.

    Returns:
        dict[str, Any]: The values to store, keyed by OperationalArea field name.
    """
    gdal_geometry = feature.geom
    gdal_geometry.set_3d(True)
    return {
        "name": feature["nimi"].value,
        "name_short": feature["nimi_lyhyt"].value or "",
        "area_type": feature["urakkamuoto"].value or "",
        "contractor": feature["urakoitsija"].value or "",
        "start_date": parse_date(feature["alku_pvm"].value),
        "end_date": parse_date(feature["loppu_pvm"].value),
        "updated_date": feature["paivitetty_tietopalveluun"].value,
        "task": feature["tehtavakokonaisuus"].value,
        "status": feature["status"].value or "",
        "location": gdal_geometry.geos,
    }


def _has_relevant_changes(area: OperationalArea, values: dict[str, Any]) -> bool:
    """Checks whether the source values change any field of the area that is not ignored.

    Geometries are compared with GEOS equality, which requires the same SRID and exactly the same X and Y
    coordinates. Z is not compared, which is fine as the source is 2D and the import sets Z to 0.

    Args:
        area (OperationalArea): The stored area.
        values (dict[str, Any]): The values read from the source.

    Returns:
        bool: True when a field outside IGNORED_CHANGE_FIELDS differs.
    """
    return any(getattr(area, name) != value for name, value in values.items() if name not in IGNORED_CHANGE_FIELDS)


def _sync_feature(feature: Feature) -> SyncResult:
    """Creates or updates the operational area of a source feature.

    An existing area is saved only when a field outside IGNORED_CHANGE_FIELDS has changed. Then all source fields
    are updated, including the ignored ones, and no other column is written.

    Args:
        feature (Feature): The source feature.

    Returns:
        SyncResult: What was done to the area.
    """
    source_id = str(feature["id"].value)
    values = _feature_values(feature)
    area = OperationalArea.objects.filter(source_name=SOURCE_NAME, source_id=source_id).first()
    result = SyncResult.UNCHANGED
    if area is None:
        OperationalArea.objects.create(source_name=SOURCE_NAME, source_id=source_id, **values)
        result = SyncResult.CREATED
    elif _has_relevant_changes(area, values):
        for name, value in values.items():
            setattr(area, name, value)
        area.save(update_fields=list(values))
        result = SyncResult.UPDATED
    return result


class Command(TrackableCommand):
    help = "Import operational areas from Helsinki WFS"

    def handle(self, *args: Any, **options: Any) -> None:
        """Imports the street maintenance operational areas from the Helsinki WFS.

        Args:
            *args (Any): Positional arguments of the command, not used.
            **options (Any): Options of the command, not used.
        """
        with set_actor(get_system_user()):
            self.stdout.write("Importing operational areas from Helsinki WFS ...")
            url = f"{WFS_SOURCE_URL}?service=wfs&version=2.0.0&request=GetFeature&typeNames={SOURCE_LAYER}"
            filename, _ = urlretrieve(url)
            layer = DataSource(filename)[0]
            results = Counter(
                _sync_feature(feature) for feature in layer if feature["tehtavakokonaisuus"].value == IMPORTED_TASK
            )
            self.stdout.write(
                f"{len(layer)} features found: {results[SyncResult.CREATED]} newly created, "
                f"{results[SyncResult.UPDATED]} updated, {results[SyncResult.UNCHANGED]} unchanged."
            )
