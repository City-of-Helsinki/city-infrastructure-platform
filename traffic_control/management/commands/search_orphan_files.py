import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from django.apps import apps
from django.conf import settings
from django.core.files.storage import Storage, storages
from django.db.models import FileField, Model
from django.utils import timezone

from command_tracker.management.trackable_command import TrackableCommand
from traffic_control.models import SearchOrphanFilesRunInfo
from traffic_control.services.import_attachments import STAGING_ROOT

DEFAULT_STORAGE_ALIAS = "default"
ICON_STORAGE_ALIAS = "icons"

# Anchored with \Z, because $ would also accept a name that ends in a newline
SVG_PATTERN = re.compile(r"^icons/(?P<model>\w+)/svg/(?P<filename>[^/]+)\.svg\Z")
PNG_PATTERN = re.compile(r"^icons/(?P<model>\w+)/png/(?P<size>\d+)/(?P<filename>[^/]+)\.png\Z")


@dataclass
class StorageAnalysis:
    all_files: set[str]
    recognized_files: set[str]


@dataclass
class FileReference:
    model_name: str
    field_name: str
    entry_pk: Any


@dataclass
class AttachmentAnalysis:
    """Findings about the default storage, which holds the attachment files."""

    storage: StorageAnalysis
    orphan_attachments: set[str]
    dangling_attachments: dict[str, list[FileReference]]


@dataclass
class IconAnalysis:
    """Findings about the icon storage, which holds the SVG icons and the PNG icons generated from them."""

    storage: StorageAnalysis
    orphan_icons: set[str]
    dangling_icons: dict[str, list[FileReference]]
    # PNG file name -> the SVG it was generated from. The SVG is missing from the storage.
    orphan_pngs: dict[str, str]
    # SVG file name -> comma-separated PNG sizes that are missing for it.
    missing_pngs: dict[str, str]


class Command(TrackableCommand):
    help = (
        "Compares files in the storages with file references in the database and produces lists of discrepancies. "
        "Separates reports into attachments (AbstractFileModel), misc (other FileFields), and icons (SVG/PNG pairs)."
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.execution_log: list[str] = []

    def handle(self, *args, **options):
        start_timestamp = timezone.now()
        self._log("Analyzing storages...")

        # Complex analysis steps
        attachment_analysis = analyze_default_storage_utilization(log_function=self._log)
        icon_analysis = analyze_icon_storage_utilization(log_function=self._log)

        # Simple analysis step
        odd_files = (attachment_analysis.storage.all_files | icon_analysis.storage.all_files) - (
            attachment_analysis.storage.recognized_files | icon_analysis.storage.recognized_files
        )
        _report_flat_list(
            log_function=self._log,
            title=(
                "Odd files (location doesn't match any expected file path, may occur if a model's file field is "
                "removed or has its upload_to path altered, for example)."
            ),
            items=odd_files,
        )

        SearchOrphanFilesRunInfo.objects.create(
            started_at=start_timestamp,
            completed_at=timezone.now(),
            execution_log="\n".join(self.execution_log),
        )

    def _log(self, message: str, style=None) -> None:
        """Add message to execution log and output to STDOUT, potentially styled."""
        self.stdout.write(message, style_func=style)
        self.execution_log.append(message)


# Storage analysis


def _get_db_file_reference_map(*, icons: bool) -> tuple[dict[str, list[FileReference]], set[str]]:
    """Scan the models for file references.

    Args:
        icons (bool): When ``True`` only the icon file fields are scanned, otherwise only the other file fields.

    Returns:
        tuple[dict[str, list[FileReference]], set[str]]: Mapping of file name to the database rows that refer to it,
            and the upload paths of the scanned file fields.
    """
    icon_destinations = _get_svg_icon_destinations()
    reference_map: dict[str, list[FileReference]] = defaultdict(list)
    prefixes: set[str] = set()

    for model, field in _get_file_fields():
        if (field.upload_to in icon_destinations) != icons:
            continue

        prefixes.add(_get_file_field_prefix(field))
        for db_entry in model.objects.all().only(field.name):
            file_val = getattr(db_entry, field.name)
            if file_val and file_val.name:
                reference_map[file_val.name].append(
                    FileReference(model_name=model.__name__, field_name=field.name, entry_pk=db_entry.pk)
                )

    return reference_map, prefixes


def _get_svg_icon_destinations() -> list[str]:
    """Return the upload paths of the SVG icons.

    Returns:
        list[str]: The upload paths, each with a trailing slash.
    """
    return [
        settings.TRAFFIC_CONTROL_DEVICE_TYPE_SVG_ICON_DESTINATION,
        settings.CITY_FURNITURE_DEVICE_TYPE_SVG_ICON_DESTINATION,
    ]


def _get_file_fields() -> list[tuple[type[Model], FileField]]:
    """List every file field of every model.

    Returns:
        list[tuple[type[Model], FileField]]: The models paired with each of their file fields.
    """
    return [
        (model, field)
        for model in apps.get_models()
        for field in model._meta.get_fields()
        if isinstance(field, FileField)
    ]


def _get_db_svg_reference_map() -> dict[str, list[FileReference]]:
    """Scans models and returns a mapping of icon SVG filenames to their database references."""
    reference_map, _ = _get_db_file_reference_map(icons=True)
    return reference_map


def _normalize_name(name: str) -> str:
    """Return the name under which a storage looks up a file that a database row refers to.

    The Azure storage normalizes the path and strips dots and slashes from both ends of a name before it reads or
    writes a blob, so a row whose file is ``folder/report.`` uses the blob ``folder/report``. Comparing the names
    as they are would call that blob an orphan.

    Args:
        name (str): File name as stored in the database.

    Returns:
        str: The normalized name.
    """
    # Backslashes first: turning them into slashes can create doubled slashes and dot segments to clean up
    return posixpath.normpath(name.replace("\\", "/")).strip("./")


def analyze_default_storage_utilization(log_function: Callable = print) -> AttachmentAnalysis:
    # Scan storage for files. Attachment files that are staged for an ongoing admin import are
    # transient and intentionally not referenced by the database, so they are left out entirely.
    default_storage_files: set[str] = {
        f for f in _list_all_storage_files(storages[DEFAULT_STORAGE_ALIAS]) if not f.startswith(f"{STAGING_ROOT}/")
    }

    # Scan models for attachment references
    db_attachment_reference_map, attachment_expected_prefixes = _get_db_file_reference_map(icons=False)
    db_attachment_references = set(db_attachment_reference_map.keys())

    # Evaluate the relevant sets of expected, orphan, dangling attachments
    expected_attachments = {f for f in default_storage_files if _get_file_prefix(f) in attachment_expected_prefixes}
    # A reference is compared also in the form the storage looks it up in, so that a file whose row spells its
    # name differently is not taken for an orphan
    normalized_references = {_normalize_name(reference) for reference in db_attachment_references}
    orphan_attachments = expected_attachments - db_attachment_references - normalized_references
    dangling_attachments = db_attachment_references - default_storage_files

    # Map dangling references to their specific database locations
    dangling_attachment_map = {filename: db_attachment_reference_map[filename] for filename in dangling_attachments}

    # Report default storage situation
    _report_flat_list(
        log_function=log_function,
        title="Orphan attachments (exist in storage, but aren't referenced by database)",
        items=orphan_attachments,
    )
    _report_dangling_references(
        log_function=log_function,
        title="Dangling attachment references (referenced by database, missing from storage)",
        mapping=dangling_attachment_map,
    )

    return AttachmentAnalysis(
        storage=StorageAnalysis(all_files=default_storage_files, recognized_files=expected_attachments),
        orphan_attachments=orphan_attachments,
        dangling_attachments=dangling_attachment_map,
    )


def _get_expected_svg(png_filename: str) -> str:
    """Return the name of the SVG icon that a PNG icon was generated from.

    Args:
        png_filename (str): Name of a PNG icon in the icon storage.

    Returns:
        str: Name of the corresponding SVG icon.
    """
    groups = PNG_PATTERN.match(png_filename).groupdict()
    return f"icons/{groups['model']}/svg/{groups['filename']}.svg"


def _get_png_name(svg_filename: str, size: int | str) -> str:
    """Return the name of the PNG icon that is generated from an SVG icon.

    Follows the naming of ``generate_pngs_on_svg_save``, which replaces every ``.svg`` in the file name and not only
    the extension.

    Args:
        svg_filename (str): Name of an SVG icon in the icon storage.
        size (int | str): Size of the PNG icon.

    Returns:
        str: Name of the PNG icon in the icon storage.
    """
    groups = SVG_PATTERN.match(svg_filename).groupdict()
    png_file_name = f"{groups['filename']}.svg".replace(".svg", ".png")
    return f"icons/{groups['model']}/png/{size}/{png_file_name}"


def _get_missing_png_sizes(svg_filename: str, storage_pngs: set[str]) -> list[str]:
    """Return the PNG sizes that have not been generated for an SVG icon.

    Args:
        svg_filename (str): Name of an SVG icon in the icon storage.
        storage_pngs (set[str]): Names of the PNG icons in the icon storage.

    Returns:
        list[str]: The missing sizes.
    """
    return [str(size) for size in settings.PNG_ICON_SIZES if _get_png_name(svg_filename, size) not in storage_pngs]


def _is_icon(pattern: re.Pattern, filename: str) -> bool:
    """Tell whether a file is an icon in a directory that one of the icon models uploads to.

    Icon-like files elsewhere in the storage don't belong to any model, so they are treated as odd files.

    Args:
        pattern (re.Pattern): ``SVG_PATTERN`` or ``PNG_PATTERN``.
        filename (str): Name of a file in the icon storage.

    Returns:
        bool: ``True`` if the file is an icon of a known icon model.
    """
    match = pattern.match(filename)
    return match is not None and f"icons/{match['model']}/svg/" in _get_svg_icon_destinations()


def analyze_icon_storage_utilization(log_function: Callable = print) -> IconAnalysis:
    # Scan storage for files
    icon_storage_files: set[str] = set(_list_all_storage_files(storages[ICON_STORAGE_ALIAS]))

    # Retrieve model icon references
    db_svg_reference_map = _get_db_svg_reference_map()
    db_svg_references = set(db_svg_reference_map.keys())

    # Categorize storage files into SVG and PNGs
    storage_svgs = {filename for filename in icon_storage_files if _is_icon(SVG_PATTERN, filename)}
    storage_pngs = {filename for filename in icon_storage_files if _is_icon(PNG_PATTERN, filename)}

    # Evaluate orphan, dangling, valid status of SVG references
    # An icon row may refer to an icon under another path. The map and the API find icons by their base name, so
    # an SVG whose base name is referenced is in use.
    referenced_basenames = {posixpath.basename(_normalize_name(reference)) for reference in db_svg_references}
    orphan_icons = {
        filename
        for filename in storage_svgs - db_svg_references
        if posixpath.basename(filename) not in referenced_basenames
    }
    dangling_icons = db_svg_references - storage_svgs
    valid_svgs = storage_svgs & db_svg_references

    # Map dangling icon references to their specific database locations
    dangling_icon_map = {filename: db_svg_reference_map[filename] for filename in dangling_icons}

    # Evaluate missing PNG sizes for valid SVGs. The lists are collapsed into comma-separated strings.
    missing_pngs_by_svg: dict[str, str] = {}
    for svg_filename in valid_svgs:
        missing_sizes = _get_missing_png_sizes(svg_filename, storage_pngs)
        if missing_sizes:
            missing_pngs_by_svg[svg_filename] = ", ".join(missing_sizes)

    # Find PNGs without matching SVG
    png_sizes = {PNG_PATTERN.match(png_filename)["size"] for png_filename in storage_pngs}
    generated_pngs = {_get_png_name(svg_filename, size) for svg_filename in storage_svgs for size in png_sizes}
    dangling_png_map: dict[str, str] = {
        png_filename: _get_expected_svg(png_filename)
        for png_filename in storage_pngs
        if png_filename not in generated_pngs
    }

    # Report icon storage situation
    _report_flat_list(
        log_function=log_function,
        title="Orphan icons (icon SVG exists in storage, but isn't referenced by database)",
        items=orphan_icons,
    )
    _report_dangling_references(
        log_function=log_function,
        title="Dangling icon references (SVG icon referenced by database, missing from storage)",
        mapping=dangling_icon_map,
    )
    _report_mapping_to_string(
        log_function=log_function,
        title="Orphan PNGs (PNG icon exists in storage without a corresponding SVG file)",
        value_label="expected SVG",
        mapping=dangling_png_map,
    )
    _report_mapping_to_string(
        log_function=log_function,
        title="Missing PNGs (Valid SVG icon exists in storage but missing these PNG sizes)",
        value_label="missing sizes",
        mapping=missing_pngs_by_svg,
    )

    # We've already reported any details about SVG and PNG files in storage, so only files that aren't SVGs or PNGs
    # are treated as "unrecognized".
    return IconAnalysis(
        storage=StorageAnalysis(all_files=icon_storage_files, recognized_files=storage_svgs | storage_pngs),
        orphan_icons=orphan_icons,
        dangling_icons=dangling_icon_map,
        orphan_pngs=dangling_png_map,
        missing_pngs=missing_pngs_by_svg,
    )


# Logging


def _report_flat_list(*, log_function: Callable, title: str, items: list[str] | set[str]) -> None:
    """Outputs a flat list of strings."""
    if len(items) == 0:
        return

    log_function(f"\n{title}")
    for item in sorted(items):
        log_function(f"    {item}")


def _report_mapping_to_string(*, log_function: Callable, title: str, mapping: dict[str, str], value_label: str) -> None:
    """Outputs a list of strings, each appended with inline labeled metadata (a string)."""
    if len(mapping) == 0:
        return

    log_function(f"\n{title}")
    for key, value in sorted(mapping.items()):
        log_function(f"    {key} ({value_label}: {value})")


def _report_dangling_references(*, log_function: Callable, title: str, mapping: dict[str, list[FileReference]]) -> None:
    """
    Outputs a list of missing filenames, detailing the DB models/fields/PKs that point to them.

    Dangling database references are exceptionally reported as a nested list because it is technically possible for
    multiple database rows to point to the same non-existent file, though most often we should expect to see a
    single dangling reference per file.
    """
    if len(mapping) == 0:
        return

    log_function(f"\n{title}")
    for filename, references in sorted(mapping.items()):
        log_function(f"    {filename}")
        for ref in references:
            log_function(f"        {ref.model_name}.{ref.field_name} (PK: {ref.entry_pk})")


# Path transformations


def _get_file_field_prefix(field: FileField) -> str:
    """Return a FileField.upload_to field without trailing slash. e.g. 'path/to/upload/' -> 'path/to/upload'"""
    return field.upload_to.rstrip("/")


def _get_file_prefix(file: str) -> str:
    """Return the directory of a file without trailing slash. e.g. 'path/to/upload/file.ext" -> 'path/to/upload'"""
    return file.rsplit("/", 1)[0]


# Listing all files in a storage


def _list_all_storage_files(storage: Storage) -> Iterable[str]:
    """
    Returns an iterable of all file paths in a Django storage.
    Uses native `.list_all()` if available (which is the case with our cloud storages), otherwise falls back to
    recursively walking the storage using Django's standard `.listdir()`.
    """
    # 1. Fast path: Use the list_all method if the storage provides it - provided by our cloud storages
    if hasattr(storage, "list_all") and callable(storage.list_all):
        return storage.list_all()

    # 2. Fallback: Recursively walk standard Django storages
    def _walk(path: str) -> list[str]:
        found_files = []
        try:
            directories, files = storage.listdir(path)
        except (NotImplementedError, FileNotFoundError, OSError):
            # Handle empty/missing directories or unsupported operations gracefully
            return []

        # Add files in the current directory
        for file in files:
            found_files.append(posixpath.join(path, file))

        # Recurse into subdirectories
        for directory in directories:
            found_files.extend(_walk(posixpath.join(path, directory)))

        return found_files

    return _walk("")
