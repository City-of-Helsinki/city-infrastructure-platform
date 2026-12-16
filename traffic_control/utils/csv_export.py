"""Helpers for writing result CSV files that open in QGIS."""

import csv
from pathlib import Path
from typing import Any

from django.contrib.gis.geos import GEOSGeometry


def metres(value: float | None) -> str:
    """Format a coordinate or distance in metres for the CSV files.

    Args:
        value: The value, or None.

    Returns:
        The value with two decimals, or an empty string for None.
    """
    return f"{value:.2f}" if value is not None else ""


def line_wkt(start: GEOSGeometry | None, end: GEOSGeometry | None) -> str:
    """Return a two-dimensional WKT line from one location to another, for opening the CSV files in QGIS.

    Locations that are not points, e.g. some mount plans, are represented by their centroid. Typically the line
    runs from a plan to a real.

    Args:
        start: Start location, or None.
        end: End location, or None.

    Returns:
        The line, or an empty string if either location is missing.
    """
    if not start or not end:
        return ""
    first, second = start.centroid, end.centroid
    return f"LINESTRING ({first.x:.2f} {first.y:.2f}, {second.x:.2f} {second.y:.2f})"


def write_csv(output: Path, rows: list[dict[str, Any]]) -> None:
    """Write rows to a CSV file, creating its directory.

    The header lists every key in the order they first appear. Rows missing a key get an empty value there.

    Args:
        output: CSV file to write.
        rows: The rows.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(dict.fromkeys(key for row in rows for key in row)), restval="")
        writer.writeheader()
        writer.writerows(rows)
