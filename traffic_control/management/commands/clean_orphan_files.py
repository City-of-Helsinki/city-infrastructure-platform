"""Management command for deleting the files that the database no longer refers to.

The command reports the discrepancies between the storages and the database, and removes the orphan attachments
from the storage. Orphan icons are removed only with ``--include-icons``, because an icon can be in use without a
database row. With ``--dry-run`` nothing is deleted, and the command tells what it would delete. The command is safe
to schedule: it exits with an error status when a delete fails, when the storage or the database can't be read as
expected, or when the run refuses to delete.

Suggested cron schedule, if the cleanup is automated: weekly, for example ``0 5 * * 1``.
"""

import posixpath
import re
import signal
from argparse import ArgumentTypeError
from collections import defaultdict
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from types import FrameType
from typing import Any, Callable, Iterable, Iterator, Optional

from django.apps import apps
from django.conf import settings
from django.core.files.storage import Storage, storages
from django.core.management.base import CommandError, CommandParser
from django.db import connection
from django.db.models import FileField, Model
from django.utils import timezone

from command_tracker.management.trackable_command import TrackableCommand
from traffic_control.models import SearchOrphanFilesRunInfo
from traffic_control.services.import_attachments import STAGING_ROOT

DEFAULT_MIN_AGE_HOURS = 24
DEFAULT_MAX_DELETIONS = 500
# Upper limit of the numeric options. As hours it is over a hundred years, which is still a date that exists.
MAX_OPTION_VALUE = 1_000_000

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
    # Number of attachment files in the storage that the database refers to
    referenced_file_count: int


@dataclass
class IconAnalysis:
    """Findings about the icon storage, which holds the SVG icons and the PNG icons generated from them."""

    storage: StorageAnalysis
    orphan_icons: set[str]
    dangling_icons: dict[str, list[FileReference]]
    # Number of SVG icons in the storage that the database refers to
    referenced_file_count: int
    # PNG file name -> the SVG it was generated from. The SVG is missing from the storage.
    orphan_pngs: dict[str, str]
    # SVG file name -> comma-separated PNG sizes that are missing for it.
    missing_pngs: dict[str, str]
    # PNG file name -> the SVG it was generated from. The SVG is in the storage, but is itself an orphan. A PNG
    # that more than one SVG in the storage generates is left out.
    orphan_icon_pngs: dict[str, str]


@dataclass(frozen=True)
class DeletionCandidate:
    """A file that the command may remove.

    Attributes:
        storage_alias (str): Alias of the storage that holds the file.
        name (str): Name of the file in the storage.
        guard_name (str): File name that must not be referenced by the database for the file to be deleted. This is
            the file itself, or for a PNG icon the SVG icon it was generated from.
    """

    storage_alias: str
    name: str
    guard_name: str


@dataclass
class DeletionResult:
    """Outcome of deleting the orphan files, or in a dry run of checking which of them would be deleted."""

    # The files that were deleted. In a dry run the files that would be.
    deleted: list[str]
    # File name -> error message
    failed: dict[str, str]
    skipped_referenced: set[str]
    skipped_too_new: set[str]
    skipped_unsafe_name: set[str]
    # File name -> error message, for the files whose modification time the storage failed to tell
    skipped_unknown_age: dict[str, str]
    # Set when the run refused to delete anything because it would have deleted too many files.
    limit_exceeded: bool = False


class Command(TrackableCommand):
    help = (
        "Compares files in the storages with file references in the database and produces lists of discrepancies. "
        "Separates reports into attachments (AbstractFileModel), misc (other FileFields), and icons (SVG/PNG pairs). "
        "Deletes the orphan attachments from the storage, and with --include-icons the orphan icons and orphan PNGs "
        "as well. Use --dry-run to see what would be deleted without deleting anything."
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.execution_log: list[str] = []

    def add_arguments(self, parser: CommandParser) -> None:
        """Register the command's arguments.

        Args:
            parser (CommandParser): Parser to register the arguments on.

        Returns:
            None
        """
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help=(
                "Delete nothing. Report the discrepancies as usual and tell which files would be deleted and which "
                "would be skipped."
            ),
        )
        parser.add_argument(
            "--include-icons",
            action="store_true",
            help=(
                "Also delete the orphan icons and orphan PNGs. Off by default, because an icon can be in use without "
                "a database row: for example an SVG placed in the storage ahead of an icon import. Check a dry run "
                "before using this option. Dangling references, missing PNGs and odd files are never deleted."
            ),
        )
        parser.add_argument(
            "--min-age-hours",
            type=_non_negative_int,
            default=DEFAULT_MIN_AGE_HOURS,
            help=(
                "Leave alone files modified within this many hours, because their database row may "
                f"not be saved yet. Defaults to {DEFAULT_MIN_AGE_HOURS}."
            ),
        )
        parser.add_argument(
            "--max-deletions",
            type=_non_negative_int,
            default=DEFAULT_MAX_DELETIONS,
            help=(
                "Delete nothing and fail if more than this many files would be deleted. Guards "
                f"against a misconfigured environment. Defaults to {DEFAULT_MAX_DELETIONS}. Nothing is deleted "
                "either when the database refers to none of the stored files of the kind."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Report the discrepancies between the storages and the database, and delete the orphan files.

        The execution log is stored even when the run fails, is interrupted or is terminated, so that a partial run
        can be seen. Every file is logged right before it is deleted. The log is also written to the standard output
        as the run goes, which is the record that remains if the database can't be reached at the end.

        Args:
            *args (Any): Positional arguments.
            **options (Any): Parsed command options.

        Returns:
            None

        Raises:
            CommandError: If deleting a file failed, the age of a file could not be read, the run would delete
                more files than allowed, the database refers to none of the stored files of a kind to delete, or the
                execution log could not be stored. A dry run fails in the same cases as the real run would. The
                non-zero exit status lets cron monitoring notice the run.
        """
        start_timestamp = timezone.now()
        error_message = ""
        try:
            with _sigterm_as_exception():
                error_message = self._run(options)
        except BaseException as error:
            # The output may be the very thing that failed: a closed pipe raises OSError, a closed stream ValueError
            with suppress(OSError, ValueError):
                self._log(f"\nRun aborted: {type(error).__name__}: {error}")
            # Whether storing succeeds or not, the error that aborted the run is the one to fail with
            self._store_execution_log(start_timestamp)
            raise

        if not self._store_execution_log(start_timestamp):
            error_message = error_message or "Storing the execution log failed, see the output of the command."
        if error_message:
            raise CommandError(error_message)

    def _store_execution_log(self, started_at: datetime) -> bool:
        """Store the execution log in the database, without raising if that fails.

        Args:
            started_at (datetime): When the run started.

        Returns:
            bool: ``True`` if the log was stored.
        """
        try:
            if not connection.in_atomic_block:
                # A connection that broke during the run stays broken. Dropping it makes Django open a new one.
                connection.close_if_unusable_or_obsolete()
            SearchOrphanFilesRunInfo.objects.create(
                started_at=started_at,
                completed_at=timezone.now(),
                execution_log="\n".join(self.execution_log),
            )
        except Exception as error:
            with suppress(OSError, ValueError):
                self.stderr.write(f"Storing the execution log failed ({type(error).__name__}: {error}).")
            return False
        return True

    def _run(self, options: dict[str, Any]) -> str:
        """Analyze the storages, report the findings and delete the orphan files, unless the run is a dry run.

        Args:
            options (dict[str, Any]): Parsed command options.

        Returns:
            str: Error message for the caller to fail with, or an empty string when the run succeeded.
        """
        dry_run, include_icons = options["dry_run"], options["include_icons"]
        self._log(_get_mode_description(dry_run, include_icons))
        self._log("Analyzing storages...")

        attachment_analysis = analyze_default_storage_utilization(log_function=self._log)
        icon_analysis = analyze_icon_storage_utilization(log_function=self._log)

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

        candidates = get_attachment_deletion_candidates(attachment_analysis)
        unreferenced_kinds = ["attachment"] if candidates and not attachment_analysis.referenced_file_count else []
        if include_icons:
            icon_candidates = self._get_icon_deletion_candidates(icon_analysis)
            if icon_candidates and not icon_analysis.referenced_file_count:
                unreferenced_kinds.append("icon")
            candidates += icon_candidates

        if unreferenced_kinds:
            error_message = _get_empty_database_error(unreferenced_kinds)
            self._log(f"\n{error_message}")
            return error_message

        result = delete_orphan_files(
            candidates=sorted(candidates, key=lambda candidate: candidate.name),
            min_age=timedelta(hours=options["min_age_hours"]),
            max_deletions=options["max_deletions"],
            dry_run=dry_run,
            log_function=self._log,
        )
        return _get_error_message(result, options["max_deletions"])

    def _get_icon_deletion_candidates(self, icon_analysis: IconAnalysis) -> list[DeletionCandidate]:
        """Pick the icon files to delete, and report the orphan icons that are kept for being named after a code.

        Args:
            icon_analysis (IconAnalysis): Findings about the icon storage.

        Returns:
            list[DeletionCandidate]: The candidates.
        """
        code_named_icons = get_code_named_icons()
        _report_flat_list(
            log_function=self._log,
            title=(
                "Kept orphan icons (named after a device type code, so the map may show them for a device type "
                "that has no icon of its own)"
            ),
            items=icon_analysis.orphan_icons & code_named_icons,
        )
        return get_icon_deletion_candidates(icon_analysis, code_named_icons)

    def _log(self, message: str, style=None) -> None:
        """Add message to execution log and output to STDOUT, potentially styled."""
        # The log first, so that the message is on record even if the output has stopped working
        self.execution_log.append(message)
        self.stdout.write(message, style_func=style)


@contextmanager
def _sigterm_as_exception() -> Iterator[None]:
    """Turn a termination signal into an exception for the duration of the block.

    By default SIGTERM kills the process on the spot. Raising an exception instead lets the command store its
    execution log before exiting, for example when a cron pod is stopped in the middle of a run.

    Yields:
        None

    Raises:
        SystemExit: Inside the block, when the process receives SIGTERM.
    """

    def _terminate(signum: int, _frame: Optional[FrameType]) -> None:
        raise SystemExit(128 + signum)

    try:
        previous_handler = signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        # Signal handlers can only be set in the main thread. Elsewhere the command runs without this protection.
        yield
        return
    try:
        yield
    finally:
        # None means that the earlier handler was not set from Python, and it can't be given back as such
        signal.signal(signal.SIGTERM, signal.SIG_DFL if previous_handler is None else previous_handler)


def _non_negative_int(value: str) -> int:
    """Parse a command line value as an integer between zero and ``MAX_OPTION_VALUE``.

    Args:
        value (str): Raw command line value.

    Returns:
        int: The parsed value.

    Raises:
        ArgumentTypeError: If the value is not an integer in the range. argparse turns this into a usage error.
    """
    try:
        number = int(value)
    except ValueError:
        number = -1
    if not 0 <= number <= MAX_OPTION_VALUE:
        raise ArgumentTypeError(f"{value!r} is not a whole number between 0 and {MAX_OPTION_VALUE}")
    return number


def _get_mode_description(dry_run: bool, include_icons: bool) -> str:
    """Describe what the run does, for the first line of the execution log.

    Args:
        dry_run (bool): Whether the run only tells what it would delete.
        include_icons (bool): Whether the run covers also the orphan icons.

    Returns:
        str: The description.
    """
    kinds = "attachments and icons" if include_icons else "attachments"
    if dry_run:
        return f"Mode: dry run for orphan {kinds}, nothing is deleted"
    return f"Mode: delete orphan {kinds}"


def _get_empty_database_error(kinds: list[str]) -> str:
    """Compose the error for a run where the database refers to none of the stored files of a kind to delete.

    Every file of that kind then looks like an orphan. That is what a run connected to an empty or a wrong database
    sees, and ``--max-deletions`` alone would not stop it from emptying a small storage.

    Args:
        kinds (list[str]): The kinds of files without any referenced file: "attachment", "icon" or both.

    Returns:
        str: The error message.
    """
    return (
        f"Nothing is deleted: the database refers to none of the {' or '.join(kinds)} files in the storage, so "
        "every such file looks like an orphan. Check that the command is connected to the right database."
    )


def _get_error_message(result: DeletionResult, max_deletions: int) -> str:
    """Resolve the error that the run should fail with.

    Args:
        result (DeletionResult): Outcome of the run.
        max_deletions (int): The largest number of files the run was allowed to delete.

    Returns:
        str: Error message, or an empty string when the run succeeded.
    """
    if result.limit_exceeded:
        return (
            f"Nothing is deleted: the run would delete more than {max_deletions} file(s). Check the report, and "
            "rerun with a higher --max-deletions if the files really should be deleted."
        )
    errors = []
    if result.failed:
        errors.append(f"Deleting {len(result.failed)} orphan file(s) failed, see the execution log.")
    if result.skipped_unknown_age:
        errors.append(
            f"The age of {len(result.skipped_unknown_age)} orphan file(s) could not be read from the storage, so "
            "they were left alone, see the execution log."
        )
    return " ".join(errors)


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
        for db_entry in model._base_manager.only(field.name):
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


@lru_cache(maxsize=None)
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
    # The same steps in the same order as in the Azure storage: the path is normalized, backslashes become
    # slashes, and the path is normalized again, because the new slashes can form doubled slashes and dot segments
    return posixpath.normpath(posixpath.normpath(name).replace("\\", "/")).strip("./")


def _get_base_names(references: Iterable[str]) -> set[str]:
    """Return the base names by which the icons that icon rows refer to are found.

    The map and the API take the base name of the value as it is in the row, and the storage looks the file up
    under the normalized name. The two differ for a name that starts with a dot, so both are returned.

    Args:
        references (Iterable[str]): File names as stored in the database.

    Returns:
        set[str]: The base names.
    """
    return {posixpath.basename(reference) for reference in references} | {
        posixpath.basename(_normalize_name(reference)) for reference in references
    }


def is_file_referenced(name: str) -> bool:
    """Tell whether the database refers to a file right now.

    Every file field is queried, and not only the fields that upload to the file's directory. A row can refer to a
    file in the directory of another model: moving traffic signs to signposts, for example, leaves signpost file
    rows that point to the traffic sign directories. Where the storages share a directory, as they do locally, an
    icon row can likewise point to an attachment directory and an attachment row to an icon directory.

    The names are compared the way the storage looks files up, see ``_normalize_name``. An icon, SVG or PNG, counts
    as referenced also when an icon row refers to its base name under another path, because the map and the API
    find an icon by the base name in the row.

    Args:
        name (str): Name of the file in its storage.

    Returns:
        bool: ``True`` if a database row refers to the file.
    """
    basename = posixpath.basename(name)
    icon_destinations = _get_svg_icon_destinations()
    is_icon = _is_icon(SVG_PATTERN, name) or _is_icon(PNG_PATTERN, name)

    for model, field in _get_file_fields():
        # Fetch the rows that may refer to the file, then compare the names the way the storage does
        rows = model._base_manager.filter(**{f"{field.name}__contains": basename})
        references = set(rows.values_list(field.name, flat=True))
        if name in {_normalize_name(reference) for reference in references}:
            return True
        if is_icon and field.upload_to in icon_destinations and basename in _get_base_names(references):
            return True
    return False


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
    # An icon row can refer to a file in an attachment directory too, which matters where the storages share a
    # directory. Such a file is in use, even though no attachment row refers to it.
    references = db_attachment_references | set(_get_db_svg_reference_map())
    # A reference is compared also in the form the storage looks it up in, so that a file whose row spells its
    # name differently is not taken for an orphan
    normalized_references = {_normalize_name(reference) for reference in references}
    orphan_attachments = expected_attachments - references - normalized_references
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
        # Only the attachment rows count here. An icon row keeps a file from being an orphan, but it says nothing
        # about whether this is the database that the attachments belong to.
        referenced_file_count=len(
            expected_attachments
            & (db_attachment_references | {_normalize_name(reference) for reference in db_attachment_references})
        ),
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
    # Scan storage for files. Where the storages share a directory, as they do locally, this listing has the
    # attachment files that are staged for an import too. They are left out here as in the attachment analysis.
    icon_storage_files: set[str] = {
        f for f in _list_all_storage_files(storages[ICON_STORAGE_ALIAS]) if not f.startswith(f"{STAGING_ROOT}/")
    }

    # Retrieve model icon references
    db_svg_reference_map = _get_db_svg_reference_map()
    db_svg_references = set(db_svg_reference_map.keys())

    # Categorize storage files into SVG and PNGs
    storage_svgs = {filename for filename in icon_storage_files if _is_icon(SVG_PATTERN, filename)}
    storage_pngs = {filename for filename in icon_storage_files if _is_icon(PNG_PATTERN, filename)}

    # Evaluate orphan, dangling, valid status of SVG references
    # An icon row may refer to an icon under another path. The map and the API find icons by their base name, so
    # an SVG whose base name is referenced is in use.
    referenced_basenames = _get_base_names(db_svg_references)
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

    # Find PNGs without matching SVG, and PNGs whose SVG is an orphan
    dangling_png_map: dict[str, str] = {}
    orphan_icon_png_map: dict[str, str] = {}
    png_sizes = {PNG_PATTERN.match(png_filename)["size"] for png_filename in storage_pngs}
    # More than one SVG name can generate the same PNG name, so a PNG may have several SVGs
    svgs_by_png: dict[str, set[str]] = defaultdict(set)
    for svg_filename in storage_svgs:
        for size in png_sizes:
            svgs_by_png[_get_png_name(svg_filename, size)].add(svg_filename)
    # Nothing stops an icon row from referring to a PNG, by its path or only by its base name. The map and the API
    # then show the PNGs of that base name, so such a PNG is in use, whatever its SVG is like.
    directly_referenced = {
        png_filename for png_filename in storage_pngs if posixpath.basename(png_filename) in referenced_basenames
    }
    for png_filename in storage_pngs - directly_referenced:
        svg_filenames = svgs_by_png.get(png_filename, set())
        if not svg_filenames:
            dangling_png_map[png_filename] = _get_expected_svg(png_filename)
        elif len(svg_filenames) == 1 and svg_filenames <= orphan_icons:
            orphan_icon_png_map[png_filename] = next(iter(svg_filenames))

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
        referenced_file_count=len(storage_svgs - orphan_icons),
        orphan_pngs=dangling_png_map,
        missing_pngs=missing_pngs_by_svg,
        orphan_icon_pngs=orphan_icon_png_map,
    )


# Deleting orphan files


def get_code_named_icons() -> set[str]:
    """Return the SVG icon names that are in use by naming convention, without a database reference.

    For a device type that has no icon of its own, the map requests the icon named after the device type's code,
    for example ``A1.svg``. Such an icon is in use even though no icon row refers to it. The map looks for the icons
    of every kind of device type in the same directory, so each code is paired with every icon directory.

    Returns:
        set[str]: Names of the SVG icons in the icon storage that a device type's code points to.
    """
    codes: set[str] = set()
    for model in _get_device_type_models():
        codes.update(model._base_manager.values_list("code", flat=True))
    return {f"{destination}{code}.svg" for destination in _get_svg_icon_destinations() for code in codes}


def _get_device_type_models() -> list[type[Model]]:
    """List the device type models, whose codes the map turns into icon names.

    Returns:
        list[type[Model]]: The models that have icons.
    """
    return [model for model in apps.get_models() if getattr(model, "SVG_ICON_DESTINATION", None)]


def is_icon_code_named(svg_name: str) -> bool:
    """Tell whether an SVG icon is named after a device type code right now.

    This is the check of ``get_code_named_icons`` for a single icon, cheap enough to repeat right before the icon
    is deleted. A device type may have been created while the earlier files were being deleted.

    Args:
        svg_name (str): Name of an SVG icon in the icon storage.

    Returns:
        bool: ``True`` if a device type has the icon's base name, without the extension, as its code.
    """
    code = posixpath.basename(svg_name).removesuffix(".svg")
    return any(model._base_manager.filter(code=code).exists() for model in _get_device_type_models())


def get_attachment_deletion_candidates(attachment_analysis: AttachmentAnalysis) -> list[DeletionCandidate]:
    """Pick the attachment files that the command may remove: the orphan attachments.

    Dangling references and odd files are left for a person to resolve.

    Args:
        attachment_analysis (AttachmentAnalysis): Findings about the default storage.

    Returns:
        list[DeletionCandidate]: The candidates.
    """
    return [
        DeletionCandidate(storage_alias=DEFAULT_STORAGE_ALIAS, name=name, guard_name=name)
        for name in attachment_analysis.orphan_attachments
    ]


def get_icon_deletion_candidates(icon_analysis: IconAnalysis, code_named_icons: set[str]) -> list[DeletionCandidate]:
    """Pick the icon files that the command may remove with ``--include-icons``.

    These are the orphan SVG icons with the PNG icons generated from them, and the PNG icons whose SVG icon no longer
    exists. Dangling references, missing PNGs and odd files are left for a person to resolve.

    Two kinds of icons are left out. A PNG icon whose name has ``.png`` also before the extension can come from more
    than one SVG name, so it can't be tied reliably to one SVG icon. An icon named after a device type code may be
    shown by the map without a database reference, and so are the PNG icons generated from it.

    Args:
        icon_analysis (IconAnalysis): Findings about the icon storage.
        code_named_icons (set[str]): Names of the SVG icons that a device type's code points to.

    Returns:
        list[DeletionCandidate]: The candidates.
    """
    candidates = [
        DeletionCandidate(storage_alias=ICON_STORAGE_ALIAS, name=name, guard_name=name)
        for name in icon_analysis.orphan_icons - code_named_icons
    ]
    pngs = {**icon_analysis.orphan_icon_pngs, **icon_analysis.orphan_pngs}
    candidates += [
        DeletionCandidate(storage_alias=ICON_STORAGE_ALIAS, name=name, guard_name=svg_name)
        for name, svg_name in pngs.items()
        if svg_name not in code_named_icons and ".png" not in PNG_PATTERN.match(name)["filename"]
    ]
    return candidates


def delete_orphan_files(
    *,
    candidates: list[DeletionCandidate],
    min_age: timedelta,
    max_deletions: int,
    dry_run: bool = False,
    log_function: Callable = print,
) -> DeletionResult:
    """Delete the given orphan files from their storages.

    A file is left alone if the database refers to it again, or if it was modified within ``min_age``. Both guard
    against deleting a file that is being uploaded while the command runs. A file is also left alone if the storage
    fails to tell when it was modified, or would look it up under another name than its own, because deleting it
    would then delete another file.

    If more than ``max_deletions`` files remain after that, nothing is deleted. Failing to delete one file does not
    stop the others from being deleted.

    Args:
        candidates (list[DeletionCandidate]): Files that were found to be orphans.
        min_age (timedelta): Files modified more recently than this are skipped.
        max_deletions (int): The largest number of files the run may delete.
        dry_run (bool): When ``True``, nothing is deleted. The files go through the same checks, and the ones that
            would be deleted are logged and returned as if they had been.
        log_function (Callable): Function that receives the log lines.

    Returns:
        DeletionResult: What was deleted, skipped and failed.
    """
    min_age_hours = int(min_age.total_seconds() // 3600)
    action = "Checking which orphan files would be deleted" if dry_run else "Deleting orphan files"
    log_function(f"\n{action} (minimum age {min_age_hours} h, at most {max_deletions} file(s))...")
    result = DeletionResult(
        deleted=[],
        failed={},
        skipped_referenced=set(),
        skipped_too_new=set(),
        skipped_unsafe_name=set(),
        skipped_unknown_age={},
    )

    # The analysis may be minutes old by now, so every candidate is checked again against the database
    cutoff = timezone.now() - min_age
    to_delete = [candidate for candidate in candidates if _is_deletable(candidate, cutoff, result)]

    if len(to_delete) > max_deletions:
        result.limit_exceeded = True
        log_function(f"Would delete {len(to_delete)} file(s), which is more than the allowed {max_deletions}.")
    if dry_run:
        # A dry run lists the files also when they are too many, because the list is what the limit is judged by
        result.deleted = [candidate.name for candidate in to_delete]
        for name in result.deleted:
            log_function(f"    Would delete {name}")
    elif not result.limit_exceeded:
        _delete_files(to_delete, cutoff, result, log_function)

    _report_deletion_result(log_function=log_function, result=result, dry_run=dry_run)
    return result


def _is_deletable(candidate: DeletionCandidate, cutoff: datetime, result: DeletionResult) -> bool:
    """Tell whether a file may be deleted right now, recording the reason on the result if it may not.

    Args:
        candidate (DeletionCandidate): File to check.
        cutoff (datetime): Timezone-aware moment the file must be older than.
        result (DeletionResult): Result to record a skipped file on, updated in place.

    Returns:
        bool: ``True`` if the storage can address the file by its name, the database doesn't refer to the file and
            the file is known to be old enough.
    """
    if candidate.name != _normalize_name(candidate.name):
        # The storage would read and delete the file under its normalized name, which is another file
        result.skipped_unsafe_name.add(candidate.name)
        return False
    try:
        is_old_enough = _is_older_than(candidate, cutoff)
    except Exception as error:
        # Storage backends raise their own error types. A file that has vanished in the meantime needs no attention,
        # but any other failure does, or a storage that fails every time would look like a run with nothing to do.
        if _exists(storages[candidate.storage_alias], candidate.name):
            result.skipped_unknown_age[candidate.name] = f"{type(error).__name__}: {error}"
        return False
    if not is_old_enough:
        result.skipped_too_new.add(candidate.name)
        return False
    # The database is asked last, so that as little time as possible passes between the answer and the delete. A
    # row saved while the storage was telling the file's age is then still seen.
    if _is_in_use(candidate):
        result.skipped_referenced.add(candidate.name)
        return False
    return True


def _is_in_use(candidate: DeletionCandidate) -> bool:
    """Tell whether the database refers to a file right now, in any of the ways that keep it from being deleted.

    Args:
        candidate (DeletionCandidate): File to check.

    Returns:
        bool: ``True`` if a row refers to the file itself or to the file that guards it, which for a PNG icon is its
            SVG icon, or if the file is an icon named after a device type code.
    """
    if any(is_file_referenced(name) for name in {candidate.name, candidate.guard_name}):
        return True
    return candidate.storage_alias == ICON_STORAGE_ALIAS and is_icon_code_named(candidate.guard_name)


def _delete_files(
    candidates: list[DeletionCandidate], cutoff: datetime, result: DeletionResult, log_function: Callable
) -> None:
    """Delete the files one at a time, logging and recording each outcome as it happens.

    Each file is checked once more immediately before it is deleted, because deleting the files before it may have
    taken minutes and the file may have been uploaded again in the meantime. Each file is deleted with its own
    storage request and outside of any database transaction, so an interrupted run leaves nothing half-done: the
    next run finds the remaining files again.

    Args:
        candidates (list[DeletionCandidate]): Files to delete.
        cutoff (datetime): Timezone-aware moment the files must be older than.
        result (DeletionResult): Result to record the deleted, failed and skipped files on, updated in place.
        log_function (Callable): Function that receives the log lines.

    Returns:
        None
    """
    for candidate in candidates:
        if not _is_deletable(candidate, cutoff, result):
            continue
        # Logged before deleting, so that the file is on record even if the run is stopped during the delete
        log_function(f"    Deleting {candidate.name}")
        try:
            storages[candidate.storage_alias].delete(candidate.name)
        except Exception as error:
            result.failed[candidate.name] = f"{type(error).__name__}: {error}"
            log_function(f"    Failed to delete {candidate.name} ({result.failed[candidate.name]})")
        else:
            result.deleted.append(candidate.name)


def _is_older_than(candidate: DeletionCandidate, cutoff: datetime) -> bool:
    """Tell whether a file was last modified before the cutoff.

    For a PNG icon the SVG icon it was generated from must be that old too, if it exists. A freshly uploaded SVG
    means that its PNG icons are being generated again, even while a PNG still carries its old modification time.

    Args:
        candidate (DeletionCandidate): File to check.
        cutoff (datetime): Timezone-aware moment the file must be older than.

    Returns:
        bool: ``True`` if the file is older than the cutoff.

    Raises:
        Exception: Whatever the storage raises when it fails to tell a modification time.
    """
    storage = storages[candidate.storage_alias]
    names = [candidate.name]
    if candidate.guard_name != candidate.name and _exists(storage, candidate.guard_name):
        names.append(candidate.guard_name)
    modified_times = [_get_modified_time(storage, name) for name in names]
    return all(modified_at <= cutoff for modified_at in modified_times)


def _exists(storage: Storage, name: str) -> bool:
    """Tell whether a file exists in a storage.

    Args:
        storage (Storage): Storage to look in.
        name (str): Name of the file.

    Returns:
        bool: ``True`` if the file exists, or if the storage can't tell, which is the safe assumption here.
    """
    try:
        return storage.exists(name)
    except Exception:
        return True


def _get_modified_time(storage: Storage, name: str) -> datetime:
    """Return the last modification time of a file in a storage.

    Args:
        storage (Storage): Storage that holds the file.
        name (str): Name of the file.

    Returns:
        datetime: Timezone-aware modification time.

    Raises:
        Exception: Whatever the storage raises when it fails to tell the modification time.
    """
    modified_at = storage.get_modified_time(name)
    if timezone.is_naive(modified_at):
        modified_at = timezone.make_aware(modified_at)
    return modified_at


# Logging


def _report_deletion_result(*, log_function: Callable, result: DeletionResult, dry_run: bool) -> None:
    """Output what the run skipped, and how many files it deleted and failed to delete.

    The deleted and failed files themselves are logged while deleting, so that they are on record even if the run
    is stopped midway.

    Args:
        log_function (Callable): Function that receives the log lines.
        result (DeletionResult): Outcome of the run.
        dry_run (bool): Whether the run was a dry run, which deletes nothing.

    Returns:
        None
    """
    _report_flat_list(
        log_function=log_function,
        title="Skipped files (the database refers to them, or to their name as a device type code, again)",
        items=result.skipped_referenced,
    )
    _report_flat_list(
        log_function=log_function,
        title="Skipped files (modified too recently)",
        items=result.skipped_too_new,
    )
    _report_flat_list(
        log_function=log_function,
        title="Skipped files (the storage failed to tell when they were modified)",
        items=[f"{name} ({error})" for name, error in sorted(result.skipped_unknown_age.items())],
    )
    _report_flat_list(
        log_function=log_function,
        title=(
            "Skipped files (the storage finds another file under such a name, so the file has to be removed by hand)"
        ),
        items=result.skipped_unsafe_name,
    )
    skipped_count = (
        len(result.skipped_referenced)
        + len(result.skipped_too_new)
        + len(result.skipped_unknown_age)
        + len(result.skipped_unsafe_name)
    )
    if dry_run:
        log_function(f"\nWould delete {len(result.deleted)} file(s), skipped {skipped_count}.")
    else:
        log_function(f"\nDeleted {len(result.deleted)} file(s), failed {len(result.failed)}, skipped {skipped_count}.")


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
        except (NotImplementedError, FileNotFoundError):
            # Handle empty/missing directories or unsupported operations gracefully. Any other failure, such as a
            # directory that can't be read, is left to stop the run: a directory that only looks empty would make
            # the report wrong without anyone noticing.
            return []

        # Add files in the current directory
        for file in files:
            found_files.append(posixpath.join(path, file))

        # Recurse into subdirectories
        for directory in directories:
            found_files.extend(_walk(posixpath.join(path, directory)))

        return found_files

    return _walk("")
