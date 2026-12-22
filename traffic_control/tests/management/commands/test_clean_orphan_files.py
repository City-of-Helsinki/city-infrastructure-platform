import os
import signal
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional
from unittest.mock import Mock

import pytest
from django.core.files.storage import storages
from django.core.management import call_command, CommandError
from django.db import OperationalError
from django.utils import timezone

from city_furniture.tests.factories import CityFurnitureDeviceTypeFactory
from traffic_control.management.commands import clean_orphan_files
from traffic_control.models import (
    AdditionalSignPlanFile,
    SearchOrphanFilesRunInfo,
    SignpostPlanFile,
    TrafficControlDeviceType,
    TrafficControlDeviceTypeIcon,
)
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    SignpostPlanFactory,
    TrafficControlDeviceTypeFactory,
    TrafficControlDeviceTypeIconFactory,
)


@pytest.fixture(autouse=True)
def settings(settings):
    """Use pytest-django's built-in settings fixture instead of override_settings."""
    settings.PNG_ICON_SIZES = [32, 64]
    return settings


IN_USE_ATTACHMENT = "planfiles/additional_sign/in_use.pdf"
IN_USE_ICON = "icons/traffic_control_device_type/svg/in_use.svg"
# The referenced files with the PNGs of the icon, by storage alias
IN_USE_FILES = {
    "default": [IN_USE_ATTACHMENT],
    "icons": [
        IN_USE_ICON,
        "icons/traffic_control_device_type/png/32/in_use.png",
        "icons/traffic_control_device_type/png/64/in_use.png",
    ],
}


@pytest.fixture(autouse=True)
def referenced_files(db) -> None:
    """Make the database refer to one attachment and one icon, which ``FakeStorageFiles`` puts in the storages.

    The command refuses to delete files of a kind when the database refers to none of the stored files of that kind.
    """
    AdditionalSignPlanFile.objects.create(additional_sign_plan=AdditionalSignPlanFactory(), file=IN_USE_ATTACHMENT)
    TrafficControlDeviceTypeIconFactory(file=IN_USE_ICON)


def _latest_log() -> str:
    return SearchOrphanFilesRunInfo.objects.last().execution_log


# The tests below override the storage's list_all method, which does not exist in
# django.core.files.storage.FileSystemStorage, but is treated by the command as if
# it exists


@pytest.mark.django_db
def test_no_problems_detected(monkeypatch):
    """Test standard perfect match behavior where storage contents match DB references exactly."""

    def default_files():
        return ["planfiles/additional_sign/file1.pdf"]

    def icon_files():
        return [
            "icons/traffic_control_device_type/svg/icon.svg",
            "icons/traffic_control_device_type/png/32/icon.png",
            "icons/traffic_control_device_type/png/64/icon.png",
        ]

    monkeypatch.setattr(storages["default"], "list_all", default_files, raising=False)
    monkeypatch.setattr(storages["icons"], "list_all", icon_files, raising=False)

    plan = AdditionalSignPlanFactory()
    AdditionalSignPlanFile.objects.create(additional_sign_plan=plan, file="planfiles/additional_sign/file1.pdf")
    TrafficControlDeviceTypeIcon.objects.create(file="icons/traffic_control_device_type/svg/icon.svg")

    call_command("clean_orphan_files", "--dry-run")

    assert SearchOrphanFilesRunInfo.objects.exists()
    log = _latest_log()

    assert "planfiles/additional_sign/file1.pdf" not in log
    assert "icons/traffic_control_device_type/svg/icon.svg" not in log
    assert "icons/traffic_control_device_type/png/32/icon.png" not in log
    assert "icons/traffic_control_device_type/png/64/icon.png" not in log


@pytest.mark.django_db
def test_orphan_and_dangling_attachments(monkeypatch):
    """
    Test detection of default storage files missing DB references (orphans) and DB entries missing files (dangling).
    """

    def default_files():
        return ["planfiles/additional_sign/orphan.pdf", "planfiles/additional_sign/valid.pdf"]

    monkeypatch.setattr(storages["default"], "list_all", default_files, raising=False)

    plan = AdditionalSignPlanFactory()
    dangling = AdditionalSignPlanFile.objects.create(
        additional_sign_plan=plan, file="planfiles/additional_sign/dangling.pdf"
    )
    AdditionalSignPlanFile.objects.create(additional_sign_plan=plan, file="planfiles/additional_sign/valid.pdf")

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()

    # Orphan attachments
    assert "Orphan attachments" in log
    assert "planfiles/additional_sign/orphan.pdf" in log

    # Dangling attachments
    assert "Dangling attachment references" in log
    assert "planfiles/additional_sign/dangling.pdf" in log
    assert f"AdditionalSignPlanFile.file (PK: {dangling.pk})" in log

    # Valid attachments
    assert "planfiles/additional_sign/valid.pdf" not in log


@pytest.mark.django_db
def test_orphan_and_dangling_icons(monkeypatch):
    """Test detection of unreferenced SVG icons (orphan) and missing storage files for DB entries (dangling)."""

    def icon_files():
        return ["icons/traffic_control_device_type/svg/orphan.svg"]

    # Without this the command would look at the files that happen to be in the local media folder
    monkeypatch.setattr(storages["default"], "list_all", lambda: [], raising=False)
    monkeypatch.setattr(storages["icons"], "list_all", icon_files, raising=False)

    dangling_icon = TrafficControlDeviceTypeIcon.objects.create(
        file="icons/traffic_control_device_type/svg/dangling.svg"
    )

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()

    assert "Orphan icons" in log
    assert "icons/traffic_control_device_type/svg/orphan.svg" in log

    assert "Dangling icon references" in log
    assert "icons/traffic_control_device_type/svg/dangling.svg" in log
    assert f"TrafficControlDeviceTypeIcon.file (PK: {dangling_icon.pk})" in log


@pytest.mark.django_db
def test_missing_and_orphan_pngs(monkeypatch):
    """Test that valid SVGs missing PNG renders are detected, and stranded PNGs missing SVGs are surfaced."""

    def icon_files():
        return [
            "icons/traffic_control_device_type/svg/valid.svg",
            "icons/traffic_control_device_type/png/32/valid.png",
            "icons/traffic_control_device_type/png/32/orphan.png",
        ]

    # Without this the command would look at the files that happen to be in the local media folder
    monkeypatch.setattr(storages["default"], "list_all", lambda: [], raising=False)
    monkeypatch.setattr(storages["icons"], "list_all", icon_files, raising=False)

    TrafficControlDeviceTypeIcon.objects.create(file="icons/traffic_control_device_type/svg/valid.svg")

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()

    assert "Missing PNGs" in log
    assert "icons/traffic_control_device_type/svg/valid.svg (missing sizes: 64)" in log

    assert "Orphan PNGs" in log
    assert (
        "icons/traffic_control_device_type/png/32/orphan.png "
        "(expected SVG: icons/traffic_control_device_type/svg/orphan.svg)"
    ) in log


@pytest.mark.django_db
def test_odd_files(monkeypatch):
    """Test that rogue files not fitting prefix rules or matching icon path layouts fall into the odd bucket."""

    def default_files():
        return ["weird_folder/odd_attachment.pdf"]

    def icon_files():
        return ["icons/garbage.txt", "icons/traffic_control_device_type/svg/not_svg.jpg"]

    monkeypatch.setattr(storages["default"], "list_all", default_files, raising=False)
    monkeypatch.setattr(storages["icons"], "list_all", icon_files, raising=False)

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()

    assert "Odd files" in log
    assert "weird_folder/odd_attachment.pdf" in log
    assert "icons/garbage.txt" in log
    assert "icons/traffic_control_device_type/svg/not_svg.jpg" in log


# Tests for telling which files are in use


def _patch_listings(monkeypatch: pytest.MonkeyPatch, *, default: Iterable[str] = (), icons: Iterable[str] = ()) -> None:
    """Make the storages list the given files.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture used for patching the storages.
        default (Iterable[str]): Names of the files in the default storage.
        icons (Iterable[str]): Names of the files in the icon storage.
    """
    monkeypatch.setattr(storages["default"], "list_all", lambda: list(default), raising=False)
    monkeypatch.setattr(storages["icons"], "list_all", lambda: list(icons), raising=False)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name_in_database",
    [
        "planfiles/additional_sign/report.",
        "./planfiles/additional_sign/report",
        "planfiles\\additional_sign\\report",
        "planfiles\\\\additional_sign\\.\\report",
        # The storage resolves the parent directory before it turns the backslash into a slash
        "planfiles/additional_sign/x\\y/../report",
    ],
)
def test_report_matches_names_the_way_the_storage_does(monkeypatch, name_in_database):
    """The Azure storage finds 'report' for a row that says 'report.', so the file is not an orphan."""
    _patch_listings(monkeypatch, default=["planfiles/additional_sign/report"])
    AdditionalSignPlanFile.objects.create(additional_sign_plan=AdditionalSignPlanFactory(), file=name_in_database)

    call_command("clean_orphan_files", "--dry-run")

    assert "Orphan attachments" not in _latest_log()


@pytest.mark.django_db
def test_report_icon_referenced_by_its_base_name_is_not_an_orphan(monkeypatch):
    """The map and the API find an icon by its base name, so a row with another path still keeps it in use."""
    _patch_listings(
        monkeypatch,
        icons=[
            "icons/traffic_control_device_type/svg/A1.svg",
            "icons/traffic_control_device_type/png/32/A1.png",
            "icons/traffic_control_device_type/png/64/A1.png",
        ],
    )
    TrafficControlDeviceTypeIconFactory(file="A1.svg")

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()
    assert "Orphan icons" not in log
    assert "Orphan PNGs" not in log


@pytest.mark.django_db
def test_report_follows_the_png_naming_of_the_generator(monkeypatch):
    """The generator replaces every '.svg' in an icon's name, so 'a.svg.svg' has its PNGs in 'a.png.png'."""
    _patch_listings(
        monkeypatch,
        icons=[
            "icons/traffic_control_device_type/svg/a.svg.svg",
            "icons/traffic_control_device_type/png/32/a.png.png",
            "icons/traffic_control_device_type/png/64/a.png.png",
        ],
    )
    TrafficControlDeviceTypeIconFactory(file="icons/traffic_control_device_type/svg/a.svg.svg")

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()
    assert "Missing PNGs" not in log
    assert "Orphan PNGs" not in log


@pytest.mark.django_db
@pytest.mark.parametrize(
    "icon_files",
    [
        # A directory that no icon model uploads to
        ["icons/legacy_signs/svg/foo.svg", "icons/legacy_signs/png/64/foo.png"],
        # A name that only looks like an icon's up to its last character
        ["icons/traffic_control_device_type/svg/a.svg\n", "icons/traffic_control_device_type/png/64/a.png\n"],
    ],
)
def test_report_icon_like_files_that_are_not_icons_are_odd_files(monkeypatch, icon_files):
    """A file is an icon only if it is in an icon model's directory and its whole name has the form of an icon."""
    _patch_listings(monkeypatch, icons=icon_files)

    call_command("clean_orphan_files", "--dry-run")

    log = _latest_log()
    assert "Odd files" in log
    assert "Orphan icons" not in log
    assert "Orphan PNGs" not in log


# Tests for deleting


def _empty_file_references() -> None:
    """Remove every file reference from the database, as if the command ran against an empty database."""
    AdditionalSignPlanFile.objects.all().delete()
    TrafficControlDeviceType.objects.update(icon_file=None)
    TrafficControlDeviceTypeIcon.objects.all().delete()


class FakeStorageFiles:
    """Replaces the listing, modification time and deletion of a storage with an in-memory set of files."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, alias: str, files: dict[str, Optional[datetime]]) -> None:
        """Patch the storage with the given files.

        Args:
            monkeypatch (pytest.MonkeyPatch): Fixture used for patching the storage.
            alias (str): Alias of the storage to patch.
            files (dict[str, Optional[datetime]]): File name -> modification time. ``None`` makes the storage fail
                to tell the modification time. The files that the ``referenced_files`` fixture refers to are added
                to these.
        """
        self.files = {**dict.fromkeys(IN_USE_FILES[alias], _old()), **files}
        self.deleted: list[str] = []
        self.fail_on: set[str] = set()
        storage = storages[alias]
        monkeypatch.setattr(storage, "list_all", lambda: list(self.files), raising=False)
        monkeypatch.setattr(storage, "get_modified_time", self._get_modified_time)
        monkeypatch.setattr(storage, "exists", lambda name: name in self.files)
        monkeypatch.setattr(storage, "delete", self._delete)

    def _get_modified_time(self, name: str) -> datetime:
        modified_at = self.files[name]
        if modified_at is None:
            raise OSError("no modification time")
        return modified_at

    def _delete(self, name: str) -> None:
        if name in self.fail_on:
            raise OSError("storage is unavailable")
        self.deleted.append(name)
        del self.files[name]


def _old() -> datetime:
    return timezone.now() - timedelta(days=30)


@pytest.mark.django_db
def test_dry_run_deletes_nothing_and_tells_what_would_be_deleted(monkeypatch):
    """A dry run puts the files through the same checks as a real run, but leaves them all in the storages."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {
            "planfiles/additional_sign/old.pdf": _old(),
            "planfiles/additional_sign/new.pdf": timezone.now() - timedelta(hours=1),
        },
    )
    icons = FakeStorageFiles(monkeypatch, "icons", {"icons/traffic_control_device_type/svg/orphan.svg": _old()})

    call_command("clean_orphan_files", "--dry-run")

    assert default.deleted == []
    assert icons.deleted == []
    log = _latest_log()
    assert "Mode: dry run for orphan attachments, nothing is deleted" in log
    assert "Checking which orphan files would be deleted (minimum age 24 h, at most 500 file(s))..." in log
    assert "    Would delete planfiles/additional_sign/old.pdf" in log
    assert "Would delete planfiles/additional_sign/new.pdf" not in log
    assert "Skipped files (modified too recently)" in log
    # Icons are left out of the preview too, unless they are asked for
    assert "Would delete icons/" not in log
    assert "Would delete 1 file(s), skipped 1." in log
    assert "Deleting" not in log
    assert "Deleted" not in log


@pytest.mark.django_db
def test_dry_run_with_include_icons_previews_the_icons_too(monkeypatch):
    """--include-icons widens a dry run in the same way as a real run."""
    FakeStorageFiles(monkeypatch, "default", {})
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/orphan.svg": _old(),
            "icons/traffic_control_device_type/png/32/orphan.png": _old(),
        },
    )

    call_command("clean_orphan_files", "--dry-run", "--include-icons")

    assert icons.deleted == []
    log = _latest_log()
    assert "Mode: dry run for orphan attachments and icons, nothing is deleted" in log
    assert "    Would delete icons/traffic_control_device_type/svg/orphan.svg" in log
    assert "    Would delete icons/traffic_control_device_type/png/32/orphan.png" in log
    assert "Would delete 2 file(s), skipped 0." in log


@pytest.mark.django_db
def test_dry_run_fails_when_the_real_run_would_refuse(monkeypatch):
    """A dry run exits with an error in the cases where the real run would delete nothing, so that it is noticed."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {f"planfiles/additional_sign/orphan{number}.pdf": _old() for number in range(3)},
    )
    FakeStorageFiles(monkeypatch, "icons", {})

    with pytest.raises(CommandError, match="Nothing is deleted: the run would delete more than 2 file"):
        call_command("clean_orphan_files", "--dry-run", "--max-deletions", "2")

    assert default.deleted == []
    log = _latest_log()
    assert "Would delete 3 file(s), which is more than the allowed 2." in log
    # The files are listed all the same, so that the limit can be judged
    assert "    Would delete planfiles/additional_sign/orphan0.pdf" in log
    assert "Would delete 3 file(s), skipped 0." in log


@pytest.mark.django_db
def test_delete_removes_orphan_files_only(monkeypatch):
    """With --include-icons the run removes orphan attachments, orphan icons with their PNGs and orphan PNGs."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {
            "planfiles/additional_sign/orphan.pdf": _old(),
            "planfiles/additional_sign/valid.pdf": _old(),
            "weird_folder/odd_attachment.pdf": _old(),
            "import_attachments/batch/staged.pdf": _old(),
        },
    )
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/valid.svg": _old(),
            "icons/traffic_control_device_type/png/32/valid.png": _old(),
            "icons/traffic_control_device_type/svg/orphan.svg": _old(),
            "icons/traffic_control_device_type/png/32/orphan.png": _old(),
            "icons/traffic_control_device_type/png/64/orphan.png": _old(),
            "icons/traffic_control_device_type/png/32/svgless.png": _old(),
            "icons/garbage.txt": _old(),
        },
    )
    plan = AdditionalSignPlanFactory()
    AdditionalSignPlanFile.objects.create(additional_sign_plan=plan, file="planfiles/additional_sign/valid.pdf")
    dangling = AdditionalSignPlanFile.objects.create(
        additional_sign_plan=plan, file="planfiles/additional_sign/dangling.pdf"
    )
    TrafficControlDeviceTypeIconFactory(file="icons/traffic_control_device_type/svg/valid.svg")
    dangling_icon = TrafficControlDeviceTypeIconFactory(file="icons/traffic_control_device_type/svg/dangling.svg")

    call_command("clean_orphan_files", "--include-icons")

    assert default.deleted == ["planfiles/additional_sign/orphan.pdf"]
    assert sorted(icons.deleted) == [
        "icons/traffic_control_device_type/png/32/orphan.png",
        "icons/traffic_control_device_type/png/32/svgless.png",
        "icons/traffic_control_device_type/png/64/orphan.png",
        "icons/traffic_control_device_type/svg/orphan.svg",
    ]
    # Dangling references are only reported
    assert AdditionalSignPlanFile.objects.filter(pk=dangling.pk).exists()
    assert TrafficControlDeviceTypeIcon.objects.filter(pk=dangling_icon.pk).exists()

    log = _latest_log()
    assert "Mode: delete orphan attachments and icons" in log
    assert "Deleting orphan files (minimum age 24 h, at most 500 file(s))..." in log
    assert "    Deleting planfiles/additional_sign/orphan.pdf" in log
    assert "Deleted 5 file(s), failed 0, skipped 0." in log


@pytest.mark.django_db
def test_delete_skips_recent_files(monkeypatch):
    """A file that may still be waiting for its database row is left alone."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {
            "planfiles/additional_sign/old.pdf": timezone.now() - timedelta(hours=25),
            "planfiles/additional_sign/new.pdf": timezone.now() - timedelta(hours=23),
        },
    )
    FakeStorageFiles(monkeypatch, "icons", {})

    call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/old.pdf"]
    log = _latest_log()
    assert "Skipped files (modified too recently)" in log
    assert "Deleted 1 file(s), failed 0, skipped 1." in log


@pytest.mark.django_db
@pytest.mark.parametrize("options", [[], ["--dry-run"]])
def test_delete_fails_when_the_age_of_a_file_cannot_be_read(monkeypatch, options):
    """A storage that fails to tell a file's age is an error, not a run with nothing to do."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {"planfiles/additional_sign/old.pdf": _old(), "planfiles/additional_sign/unknown.pdf": None},
    )
    FakeStorageFiles(monkeypatch, "icons", {})

    with pytest.raises(CommandError, match="The age of 1 orphan file"):
        call_command("clean_orphan_files", *options)

    # The other files are still handled
    assert default.deleted == ([] if options else ["planfiles/additional_sign/old.pdf"])
    log = _latest_log()
    assert "Skipped files (the storage failed to tell when they were modified)" in log
    assert "    planfiles/additional_sign/unknown.pdf (OSError: no modification time)" in log
    assert "skipped 1." in log


@pytest.mark.django_db
def test_delete_ignores_a_file_that_vanished_after_the_analysis(monkeypatch):
    """A file that someone else removed during the run has no age to read, and that is not an error."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/gone.pdf": None})
    FakeStorageFiles(monkeypatch, "icons", {})
    monkeypatch.setattr(storages["default"], "exists", lambda name: name != "planfiles/additional_sign/gone.pdf")

    call_command("clean_orphan_files")

    assert default.deleted == []
    assert "Deleted 0 file(s), failed 0, skipped 0." in _latest_log()


@pytest.mark.django_db
def test_run_error_is_not_hidden_when_the_log_cannot_be_stored(monkeypatch, capsys):
    """If the run fails and storing the log fails too, the command fails with the error of the run."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/orphan.pdf": _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    monkeypatch.setattr(storages["default"], "delete", Mock(side_effect=KeyboardInterrupt()))
    monkeypatch.setattr(SearchOrphanFilesRunInfo.objects, "create", Mock(side_effect=OperationalError("db is gone")))

    with pytest.raises(KeyboardInterrupt):
        call_command("clean_orphan_files")

    assert default.deleted == []
    captured = capsys.readouterr()
    assert "Storing the execution log failed (OperationalError: db is gone)." in captured.err
    # The standard output is then the only record of the run
    assert "    Deleting planfiles/additional_sign/orphan.pdf" in captured.out


class BrokenOutput:
    """An output that stops working when the first file is about to be deleted, and stays broken."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.is_broken = False

    def write(self, message: str) -> None:
        self.is_broken = self.is_broken or "Deleting planfiles" in message
        if self.is_broken:
            raise self.error


@pytest.mark.django_db
@pytest.mark.parametrize(
    "error",
    [BrokenPipeError("the reader is gone"), ValueError("I/O operation on closed file")],
    ids=["closed pipe", "closed stream"],
)
def test_log_is_stored_when_the_output_stops_working(monkeypatch, error):
    """A broken output stops the run, and what the run did until then is still stored."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/orphan.pdf": _old()})
    FakeStorageFiles(monkeypatch, "icons", {})

    with pytest.raises(type(error)):
        call_command("clean_orphan_files", stdout=BrokenOutput(error))

    assert default.deleted == []
    log = _latest_log()
    assert "    Deleting planfiles/additional_sign/orphan.pdf" in log
    assert f"Run aborted: {type(error).__name__}: {error}" in log


@pytest.mark.django_db
def test_delete_sees_a_row_saved_while_the_age_of_the_file_was_read(monkeypatch):
    """The database is asked after the storage, so that the answer is as fresh as it can be at the delete."""
    name = "planfiles/additional_sign/orphan.pdf"
    default = FakeStorageFiles(monkeypatch, "default", {name: _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    plan = AdditionalSignPlanFactory()
    read_age = storages["default"].get_modified_time
    reads = []

    def read_age_while_a_row_is_saved(file_name: str) -> datetime:
        reads.append(file_name)
        if len(reads) == 2:
            # The second read is the one right before the delete
            AdditionalSignPlanFile.objects.create(additional_sign_plan=plan, file=name)
        return read_age(file_name)

    monkeypatch.setattr(storages["default"], "get_modified_time", read_age_while_a_row_is_saved)

    call_command("clean_orphan_files")

    assert default.deleted == []
    assert "Deleted 0 file(s), failed 0, skipped 1." in _latest_log()


@pytest.mark.django_db
def test_command_fails_when_the_log_cannot_be_stored(monkeypatch):
    """A run whose log is lost exits with an error, so that someone looks at its output."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/orphan.pdf": _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    monkeypatch.setattr(SearchOrphanFilesRunInfo.objects, "create", Mock(side_effect=OperationalError("db is gone")))

    with pytest.raises(CommandError, match="Storing the execution log failed"):
        call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/orphan.pdf"]


@pytest.mark.django_db
def test_delete_min_age_can_be_changed(monkeypatch):
    """--min-age-hours 0 deletes also the files that were just modified."""
    default = FakeStorageFiles(
        monkeypatch, "default", {"planfiles/additional_sign/new.pdf": timezone.now() - timedelta(minutes=1)}
    )
    FakeStorageFiles(monkeypatch, "icons", {})

    call_command("clean_orphan_files", "--min-age-hours", "0")

    assert default.deleted == ["planfiles/additional_sign/new.pdf"]


@pytest.mark.django_db
def test_delete_skips_files_that_got_referenced_after_the_analysis(monkeypatch):
    """A file, or the SVG of a PNG, that the database refers to by the time of deleting is left alone."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/orphan.pdf": _old()})
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/orphan.svg": _old(),
            "icons/traffic_control_device_type/png/32/orphan.png": _old(),
        },
    )
    plan = AdditionalSignPlanFactory()
    original = clean_orphan_files.delete_orphan_files

    def refer_to_the_files_first(**kwargs: Any) -> clean_orphan_files.DeletionResult:
        AdditionalSignPlanFile.objects.create(additional_sign_plan=plan, file="planfiles/additional_sign/orphan.pdf")
        # bulk_create, so that saving the row doesn't generate the PNG icons
        TrafficControlDeviceTypeIcon.objects.bulk_create(
            [TrafficControlDeviceTypeIconFactory.build(file="icons/traffic_control_device_type/svg/orphan.svg")]
        )
        return original(**kwargs)

    monkeypatch.setattr(clean_orphan_files, "delete_orphan_files", refer_to_the_files_first)

    call_command("clean_orphan_files", "--include-icons")

    assert default.deleted == []
    assert icons.deleted == []
    log = _latest_log()
    assert "Skipped files (the database refers to them, or to their name as a device type code, again)" in log
    assert "Deleted 0 file(s), failed 0, skipped 3." in log


@pytest.mark.django_db
def test_file_referenced_from_the_directory_of_another_model_is_kept(monkeypatch):
    """A row may point to a file in another model's directory, as signpost rows do after a traffic sign migration."""
    migrated = "planfiles/traffic_sign/migrated.pdf"
    default = FakeStorageFiles(monkeypatch, "default", {migrated: _old(), "planfiles/traffic_sign/orphan.pdf": _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    SignpostPlanFile.objects.create(signpost_plan=SignpostPlanFactory(), file=migrated)

    assert clean_orphan_files.is_file_referenced(migrated)
    assert not clean_orphan_files.is_file_referenced("planfiles/traffic_sign/orphan.pdf")

    call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/traffic_sign/orphan.pdf"]


@pytest.mark.django_db
def test_delete_skips_a_file_that_got_referenced_from_the_directory_of_another_model(monkeypatch):
    """The check right before deleting looks at every attachment model, not only the one that owns the directory."""
    migrated = "planfiles/traffic_sign/migrated.pdf"
    default = FakeStorageFiles(monkeypatch, "default", {migrated: _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    signpost_plan = SignpostPlanFactory()
    original = clean_orphan_files.delete_orphan_files

    def refer_to_the_file_first(**kwargs: Any) -> clean_orphan_files.DeletionResult:
        SignpostPlanFile.objects.create(signpost_plan=signpost_plan, file=migrated)
        return original(**kwargs)

    monkeypatch.setattr(clean_orphan_files, "delete_orphan_files", refer_to_the_file_first)

    call_command("clean_orphan_files")

    assert default.deleted == []
    assert "Deleted 0 file(s), failed 0, skipped 1." in _latest_log()


@pytest.mark.django_db
def test_file_in_an_attachment_directory_that_an_icon_row_refers_to_is_kept(monkeypatch):
    """An imported icon row can hold any path, and locally the storages share a directory."""
    icon_file = "planfiles/additional_sign/A1.svg"
    default = FakeStorageFiles(
        monkeypatch, "default", {icon_file: _old(), "planfiles/additional_sign/orphan.pdf": _old()}
    )
    FakeStorageFiles(monkeypatch, "icons", {})
    # bulk_create, so that saving the row doesn't generate the PNG icons
    TrafficControlDeviceTypeIcon.objects.bulk_create([TrafficControlDeviceTypeIconFactory.build(file=icon_file)])

    assert clean_orphan_files.is_file_referenced(icon_file)

    call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/orphan.pdf"]
    orphan_section = _latest_log().split("Orphan attachments")[1].split("\n\n")[0]
    assert icon_file not in orphan_section


@pytest.mark.django_db
def test_icon_row_does_not_vouch_for_the_attachments(monkeypatch):
    """A file that only an icon row refers to is kept, but it doesn't show that the attachments have their database."""
    icon_file = "planfiles/additional_sign/A1.svg"
    default = FakeStorageFiles(monkeypatch, "default", {icon_file: _old(), "planfiles/additional_sign/a.pdf": _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    AdditionalSignPlanFile.objects.all().delete()
    TrafficControlDeviceTypeIcon.objects.bulk_create([TrafficControlDeviceTypeIconFactory.build(file=icon_file)])

    with pytest.raises(CommandError, match="the database refers to none of the attachment files"):
        call_command("clean_orphan_files")

    assert default.deleted == []


@pytest.mark.django_db
def test_png_that_an_icon_row_refers_to_directly_is_kept(monkeypatch):
    """Nothing stops an icon row from pointing to a PNG, and such a PNG is in use even without an SVG."""
    referenced_png = "icons/traffic_control_device_type/png/32/direct.png"
    orphan_png = "icons/traffic_control_device_type/png/32/orphan.png"
    FakeStorageFiles(monkeypatch, "default", {})
    icons = FakeStorageFiles(monkeypatch, "icons", {referenced_png: _old(), orphan_png: _old()})
    TrafficControlDeviceTypeIcon.objects.bulk_create([TrafficControlDeviceTypeIconFactory.build(file=referenced_png)])

    assert clean_orphan_files.is_file_referenced(referenced_png)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == [orphan_png]
    orphan_section = _latest_log().split("Orphan PNGs")[1].split("\n\n")[0]
    assert referenced_png not in orphan_section


@pytest.mark.django_db
def test_delete_skips_a_png_that_got_referenced_directly_after_the_analysis(monkeypatch):
    """The check right before deleting looks at the PNG's own name too, not only at its SVG."""
    png = "icons/traffic_control_device_type/png/32/direct.png"
    FakeStorageFiles(monkeypatch, "default", {})
    icons = FakeStorageFiles(monkeypatch, "icons", {png: _old()})
    original = clean_orphan_files.delete_orphan_files

    def refer_to_the_png_first(**kwargs: Any) -> clean_orphan_files.DeletionResult:
        TrafficControlDeviceTypeIcon.objects.bulk_create([TrafficControlDeviceTypeIconFactory.build(file=png)])
        return original(**kwargs)

    monkeypatch.setattr(clean_orphan_files, "delete_orphan_files", refer_to_the_png_first)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    assert "Deleted 0 file(s), failed 0, skipped 1." in _latest_log()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name_in_database",
    [
        "foo.png",
        "icons/traffic_control_device_type/svg/foo.png",
        "icons/traffic_control_device_type/png/32/foo.png",
        "planfiles/signpost/foo.png",
    ],
)
def test_pngs_whose_base_name_an_icon_row_refers_to_are_kept(monkeypatch, name_in_database):
    """The map and the API show the PNGs of the base name in the row, in every size."""
    pngs = [f"icons/traffic_control_device_type/png/{size}/foo.png" for size in (32, 64)]
    orphan_png = "icons/traffic_control_device_type/png/32/orphan.png"
    FakeStorageFiles(monkeypatch, "default", {})
    icons = FakeStorageFiles(monkeypatch, "icons", {**dict.fromkeys(pngs, _old()), orphan_png: _old()})
    TrafficControlDeviceTypeIcon.objects.bulk_create([TrafficControlDeviceTypeIconFactory.build(file=name_in_database)])

    assert all(clean_orphan_files.is_file_referenced(png) for png in pngs)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == [orphan_png]


@pytest.mark.django_db
def test_icon_whose_name_starts_with_a_dot_is_kept(monkeypatch):
    """The map and the API use the base name as it is in the row, which the storage's normalizing would change."""
    icon = "icons/traffic_control_device_type/svg/.foo.svg"
    FakeStorageFiles(monkeypatch, "default", {})
    icons = FakeStorageFiles(monkeypatch, "icons", {icon: _old()})
    TrafficControlDeviceTypeIcon.objects.bulk_create([TrafficControlDeviceTypeIconFactory.build(file=".foo.svg")])

    assert clean_orphan_files.is_file_referenced(icon)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []


@pytest.mark.django_db
def test_icon_that_an_attachment_row_refers_to_is_not_deleted(monkeypatch):
    """Where the storages share a directory, an attachment row can point to a file in an icon directory."""
    icon = "icons/traffic_control_device_type/svg/shared.svg"
    FakeStorageFiles(monkeypatch, "default", {})
    icons = FakeStorageFiles(monkeypatch, "icons", {icon: _old()})
    SignpostPlanFile.objects.create(signpost_plan=SignpostPlanFactory(), file=icon)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    assert "Deleted 0 file(s), failed 0, skipped 1." in _latest_log()


@pytest.mark.django_db
def test_staged_import_files_in_a_shared_directory_are_not_odd_files(monkeypatch):
    """Locally the icon storage lists the files that are staged for an attachment import too."""
    staged = "import_attachments/1/report.pdf"
    FakeStorageFiles(monkeypatch, "default", {staged: _old()})
    FakeStorageFiles(monkeypatch, "icons", {staged: _old()})

    call_command("clean_orphan_files", "--dry-run")

    assert staged not in _latest_log()


@pytest.mark.django_db
def test_delete_refuses_to_delete_more_than_the_limit(monkeypatch):
    """Nothing is deleted and the command fails when too many files would be deleted."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {f"planfiles/additional_sign/orphan{number}.pdf": _old() for number in range(3)},
    )
    FakeStorageFiles(monkeypatch, "icons", {})

    with pytest.raises(CommandError, match="Nothing is deleted"):
        call_command("clean_orphan_files", "--max-deletions", "2")

    assert default.deleted == []
    log = _latest_log()
    assert "Would delete 3 file(s), which is more than the allowed 2." in log
    assert "    Deleting planfiles" not in log

    call_command("clean_orphan_files", "--max-deletions", "3")

    assert len(default.deleted) == 3


@pytest.mark.django_db
def test_delete_continues_after_a_failure_and_exits_with_an_error(monkeypatch):
    """One file failing to delete doesn't stop the others, but the command still fails."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {"planfiles/additional_sign/a.pdf": _old(), "planfiles/additional_sign/b.pdf": _old()},
    )
    default.fail_on = {"planfiles/additional_sign/a.pdf"}
    FakeStorageFiles(monkeypatch, "icons", {})

    with pytest.raises(CommandError, match="Deleting 1 orphan file"):
        call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/b.pdf"]
    log = _latest_log()
    assert "Failed to delete planfiles/additional_sign/a.pdf (OSError: storage is unavailable)" in log
    assert "Deleted 1 file(s), failed 1, skipped 0." in log


@pytest.mark.django_db
def test_execution_log_is_stored_when_the_run_crashes(monkeypatch):
    """A run that dies midway still leaves its log behind."""

    def broken_listing():
        raise OSError("storage is unavailable")

    monkeypatch.setattr(storages["default"], "list_all", broken_listing, raising=False)

    with pytest.raises(OSError):
        call_command("clean_orphan_files")

    assert "Run aborted: OSError: storage is unavailable" in _latest_log()


@pytest.mark.django_db
def test_run_fails_when_a_storage_directory_cannot_be_listed(settings, tmp_path: Path, monkeypatch):
    """A directory that can't be read is an error, not an empty directory."""
    settings.MEDIA_ROOT = str(tmp_path)
    monkeypatch.setattr(storages["default"], "listdir", Mock(side_effect=PermissionError("no access")))

    with pytest.raises(PermissionError):
        call_command("clean_orphan_files", "--dry-run")

    assert "Run aborted: PermissionError: no access" in _latest_log()


@pytest.mark.django_db
def test_run_treats_a_missing_storage_directory_as_empty(settings, tmp_path: Path):
    """A storage whose directory doesn't exist yet simply has no files."""
    settings.MEDIA_ROOT = str(tmp_path / "missing")

    call_command("clean_orphan_files", "--dry-run")

    assert "Would delete 0 file(s), skipped 0." in _latest_log()


@pytest.mark.django_db
def test_run_survives_a_termination_handler_that_was_not_set_from_python(monkeypatch):
    """signal.signal() returns None for such a handler, and None can't be given back to it."""
    FakeStorageFiles(monkeypatch, "default", {})
    FakeStorageFiles(monkeypatch, "icons", {})
    restored = []

    def signal_with_a_foreign_handler(_signum: int, handler: Any) -> None:
        """Stand in for signal.signal() without touching the handlers of the test process."""
        if handler is None:
            # What the real function does when it is given None
            raise TypeError("signal handler must be signal.SIG_IGN, signal.SIG_DFL, or a callable object")
        restored.append(handler)

    monkeypatch.setattr(clean_orphan_files.signal, "signal", signal_with_a_foreign_handler)

    call_command("clean_orphan_files")

    assert restored[-1] is signal.SIG_DFL


@pytest.mark.parametrize("option", ["--min-age-hours", "--max-deletions"])
@pytest.mark.parametrize("value", ["-1", "1000001", "99999999", "abc"])
def test_option_values_out_of_range_are_rejected(option, value):
    """The numeric options accept only whole numbers in a range, and say so instead of crashing later."""
    with pytest.raises(CommandError, match="is not a whole number between 0 and 1000000"):
        call_command("clean_orphan_files", option, value)


@pytest.mark.django_db
def test_delete_on_a_real_file_system_storage(settings, tmp_path: Path):
    """The whole flow works on an unpatched storage: listing, reading the modification time and deleting."""
    settings.MEDIA_ROOT = str(tmp_path)
    folder = tmp_path / "planfiles" / "additional_sign"
    folder.mkdir(parents=True)
    old_orphan, new_orphan, valid = folder / "old.pdf", folder / "new.pdf", folder / "valid.pdf"
    for path in (old_orphan, new_orphan, valid):
        path.write_bytes(b"content")
    month_ago = (timezone.now() - timedelta(days=30)).timestamp()
    os.utime(old_orphan, (month_ago, month_ago))
    os.utime(valid, (month_ago, month_ago))
    AdditionalSignPlanFile.objects.create(
        additional_sign_plan=AdditionalSignPlanFactory(), file="planfiles/additional_sign/valid.pdf"
    )

    call_command("clean_orphan_files")

    assert not old_orphan.exists()
    assert new_orphan.exists()
    assert valid.exists()
    assert "Deleted 1 file(s), failed 0, skipped 1." in _latest_log()


@pytest.mark.django_db
def test_delete_rechecks_each_file_right_before_deleting_it(monkeypatch):
    """A file that is uploaded again while the earlier files are being deleted is left alone."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {"planfiles/additional_sign/a.pdf": _old(), "planfiles/additional_sign/b.pdf": _old()},
    )
    FakeStorageFiles(monkeypatch, "icons", {})
    plan = AdditionalSignPlanFactory()
    original_delete = storages["default"].delete

    def delete_and_refer_to_next(name: str) -> None:
        original_delete(name)
        # The modification time stays old, so only the database check can save the file
        AdditionalSignPlanFile.objects.create(additional_sign_plan=plan, file="planfiles/additional_sign/b.pdf")

    monkeypatch.setattr(storages["default"], "delete", delete_and_refer_to_next)

    call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/a.pdf"]
    log = _latest_log()
    assert "Skipped files (the database refers to them" in log
    assert "Deleted 1 file(s), failed 0, skipped 1." in log


@pytest.mark.django_db
def test_delete_rechecks_the_age_of_each_file_right_before_deleting_it(monkeypatch):
    """A file that is written again while the earlier files are being deleted is left alone, row or no row."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {"planfiles/additional_sign/a.pdf": _old(), "planfiles/additional_sign/b.pdf": _old()},
    )
    FakeStorageFiles(monkeypatch, "icons", {})
    original_delete = storages["default"].delete

    def delete_and_rewrite_next(name: str) -> None:
        original_delete(name)
        # No database row yet, so only the age check can save the file
        default.files["planfiles/additional_sign/b.pdf"] = timezone.now()

    monkeypatch.setattr(storages["default"], "delete", delete_and_rewrite_next)

    call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/a.pdf"]
    log = _latest_log()
    assert "Skipped files (modified too recently)" in log
    assert "Deleted 1 file(s), failed 0, skipped 1." in log


@pytest.mark.django_db
def test_deleted_files_are_logged_when_the_run_is_terminated(monkeypatch):
    """A run that is killed while deleting still records the files it had deleted by then."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {"planfiles/additional_sign/a.pdf": _old(), "planfiles/additional_sign/b.pdf": _old()},
    )
    FakeStorageFiles(monkeypatch, "icons", {})
    original_delete = storages["default"].delete

    def delete_then_get_terminated(name: str) -> None:
        original_delete(name)
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(storages["default"], "delete", delete_then_get_terminated)

    with pytest.raises(SystemExit):
        call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/a.pdf"]
    log = _latest_log()
    assert "    Deleting planfiles/additional_sign/a.pdf" in log
    assert "Run aborted: SystemExit" in log


@pytest.mark.django_db
def test_delete_keeps_pngs_of_a_valid_icon_with_svg_inside_its_name(monkeypatch):
    """PNG names follow the generator, which replaces every '.svg' in the name, so such PNGs are not orphans."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/a.svg.svg": _old(),
            "icons/traffic_control_device_type/png/32/a.png.png": _old(),
            "icons/traffic_control_device_type/png/64/a.png.png": _old(),
            # No SVG generates this one, but its name is ambiguous, so it is only reported
            "icons/traffic_control_device_type/png/32/b.png.png": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    TrafficControlDeviceTypeIconFactory(file="icons/traffic_control_device_type/svg/a.svg.svg")

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    log = _latest_log()
    assert "a.png.png" not in log
    assert "Missing PNGs" not in log
    assert "icons/traffic_control_device_type/png/32/b.png.png" in log


@pytest.mark.django_db
def test_delete_leaves_icons_of_unknown_directories_alone(monkeypatch):
    """Icon-like files in a directory that no icon model uploads to are odd files, which are never deleted."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {"icons/legacy_signs/svg/foo.svg": _old(), "icons/legacy_signs/png/64/foo.png": _old()},
    )
    FakeStorageFiles(monkeypatch, "default", {})

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    log = _latest_log()
    assert "Odd files" in log
    assert "icons/legacy_signs/svg/foo.svg" in log
    assert "Orphan icons" not in log


@pytest.mark.django_db
def test_delete_keeps_pngs_shared_by_a_valid_and_an_orphan_svg(monkeypatch):
    """'a.svg.svg' and 'a.png.svg' generate the same PNG names, so the orphan one must not take the PNGs with it."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/a.svg.svg": _old(),
            "icons/traffic_control_device_type/svg/a.png.svg": _old(),
            "icons/traffic_control_device_type/png/32/a.png.png": _old(),
            "icons/traffic_control_device_type/png/64/a.png.png": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    TrafficControlDeviceTypeIconFactory(file="icons/traffic_control_device_type/svg/a.svg.svg")

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == ["icons/traffic_control_device_type/svg/a.png.svg"]


@pytest.mark.django_db
def test_delete_keeps_icons_named_after_a_device_type_code(monkeypatch):
    """The map shows '<code>.svg' for a device type without an icon, so such an icon is in use without a row."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/A1.svg": _old(),
            "icons/traffic_control_device_type/png/32/A1.png": _old(),
            "icons/traffic_control_device_type/png/64/A1.png": _old(),
            "icons/traffic_control_device_type/png/32/B2.png": _old(),
            "icons/traffic_control_device_type/svg/orphan.svg": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    TrafficControlDeviceTypeFactory(code="A1", icon_file=None)
    TrafficControlDeviceTypeFactory(code="B2", icon_file=None)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == ["icons/traffic_control_device_type/svg/orphan.svg"]
    log = _latest_log()
    assert "Kept orphan icons (named after a device type code" in log
    assert "Deleted 1 file(s), failed 0, skipped 0." in log


@pytest.mark.django_db
def test_delete_leaves_icons_alone_without_include_icons(monkeypatch):
    """A plain run only removes attachments, because an icon can be in use without a database row."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/orphan.pdf": _old()})
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/orphan.svg": _old(),
            "icons/traffic_control_device_type/png/32/orphan.png": _old(),
            "icons/traffic_control_device_type/png/32/svgless.png": _old(),
        },
    )

    call_command("clean_orphan_files")

    assert default.deleted == ["planfiles/additional_sign/orphan.pdf"]
    assert icons.deleted == []
    log = _latest_log()
    assert "Mode: delete orphan attachments" in log
    assert "icons/traffic_control_device_type/svg/orphan.svg" in log


@pytest.mark.django_db
def test_delete_keeps_icons_named_after_a_city_furniture_device_type_code(monkeypatch):
    """The map looks for every device type's icon in the traffic control icon directory."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/CF1.svg": _old(),
            "icons/traffic_control_device_type/png/32/CF1.png": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    CityFurnitureDeviceTypeFactory(code="CF1")

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []


@pytest.mark.django_db
def test_icon_referenced_by_its_base_name_is_not_an_orphan(monkeypatch):
    """An icon row that refers to the icon under another path still keeps the icon in use."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/A1.svg": _old(),
            "icons/traffic_control_device_type/png/32/A1.png": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    TrafficControlDeviceTypeIconFactory(file="A1.svg")

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    assert "Orphan icons" not in _latest_log()


@pytest.mark.django_db
def test_delete_rechecks_an_icon_by_its_base_name_right_before_deleting_it(monkeypatch):
    """The check right before deleting also finds a row that refers to the icon by its base name."""
    assert not clean_orphan_files.is_file_referenced("icons/traffic_control_device_type/svg/A1.svg")

    TrafficControlDeviceTypeIconFactory(file="elsewhere/A1.svg")

    assert clean_orphan_files.is_file_referenced("icons/traffic_control_device_type/svg/A1.svg")
    assert not clean_orphan_files.is_file_referenced("icons/traffic_control_device_type/svg/AA1.svg")


@pytest.mark.django_db
def test_delete_keeps_an_old_png_whose_svg_was_just_uploaded(monkeypatch):
    """A fresh SVG means its PNGs are being generated again, so a PNG with an old modification time is kept."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/foo.svg": timezone.now(),
            "icons/traffic_control_device_type/png/32/foo.png": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    assert "Deleted 0 file(s), failed 0, skipped 2." in _latest_log()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("options", "expected_kinds"),
    [([], "attachment"), (["--include-icons"], "attachment or icon")],
)
def test_delete_refuses_when_the_database_refers_to_no_files(monkeypatch, options, expected_kinds):
    """An empty database makes every file look like an orphan, so nothing is deleted and the command fails."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/a.pdf": _old()})
    icons = FakeStorageFiles(monkeypatch, "icons", {"icons/traffic_control_device_type/svg/a.svg": _old()})
    _empty_file_references()

    with pytest.raises(CommandError, match=f"the database refers to none of the {expected_kinds} files"):
        call_command("clean_orphan_files", *options)

    assert default.deleted == []
    assert icons.deleted == []
    assert "Nothing is deleted" in _latest_log()


@pytest.mark.django_db
def test_delete_with_an_empty_database_and_nothing_to_delete_succeeds(monkeypatch):
    """The empty database check only matters when there is something to delete."""
    FakeStorageFiles(monkeypatch, "default", {}).files.clear()
    FakeStorageFiles(monkeypatch, "icons", {}).files.clear()
    _empty_file_references()

    call_command("clean_orphan_files", "--include-icons")

    assert "Deleted 0 file(s), failed 0, skipped 0." in _latest_log()


@pytest.mark.django_db
def test_delete_refuses_when_no_stored_file_is_referenced(monkeypatch):
    """A wrong database has references too, but they match nothing in the storage, so nothing is deleted."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/a.pdf": _old()})
    del default.files[IN_USE_ATTACHMENT]
    FakeStorageFiles(monkeypatch, "icons", {})

    with pytest.raises(CommandError, match="the database refers to none of the attachment files"):
        call_command("clean_orphan_files")

    assert default.deleted == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stored_name",
    [
        "planfiles/additional_sign/report.",
        "./planfiles/additional_sign/report",
        "planfiles\\additional_sign\\report",
        "planfiles\\\\additional_sign\\.\\report",
    ],
)
def test_file_whose_row_spells_its_name_differently_is_not_an_orphan(monkeypatch, stored_name):
    """The Azure storage finds 'report' for a row that says 'report.', so the file is in use."""
    default = FakeStorageFiles(monkeypatch, "default", {"planfiles/additional_sign/report": _old()})
    FakeStorageFiles(monkeypatch, "icons", {})
    AdditionalSignPlanFile.objects.create(additional_sign_plan=AdditionalSignPlanFactory(), file=stored_name)

    assert clean_orphan_files.is_file_referenced("planfiles/additional_sign/report")
    assert not clean_orphan_files.is_file_referenced("planfiles/additional_sign/report2")

    call_command("clean_orphan_files")

    assert default.deleted == []
    assert "Orphan attachments" not in _latest_log()


@pytest.mark.django_db
def test_delete_skips_a_file_that_the_storage_would_find_under_another_name(monkeypatch):
    """The Azure storage would delete 'keep.pdf' when asked to delete 'keep.pdf.', so such a file is left alone."""
    default = FakeStorageFiles(
        monkeypatch,
        "default",
        {"planfiles/additional_sign/keep.pdf": _old(), "planfiles/additional_sign/keep.pdf.": _old()},
    )
    FakeStorageFiles(monkeypatch, "icons", {})
    AdditionalSignPlanFile.objects.create(
        additional_sign_plan=AdditionalSignPlanFactory(), file="planfiles/additional_sign/keep.pdf"
    )

    call_command("clean_orphan_files")

    assert default.deleted == []
    log = _latest_log()
    assert "Skipped files (the storage finds another file under such a name" in log
    assert "Deleted 0 file(s), failed 0, skipped 1." in log


@pytest.mark.django_db
def test_delete_keeps_an_icon_whose_device_type_is_created_during_the_run(monkeypatch):
    """A device type created while the earlier files are being deleted makes the map use the icon named after it."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            # Sorts first, so it is the file whose deleting creates the device type
            "icons/traffic_control_device_type/png/32/A1.png": _old(),
            "icons/traffic_control_device_type/png/32/Z99.png": _old(),
            "icons/traffic_control_device_type/svg/Z99.svg": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    original_delete = storages["icons"].delete

    def delete_and_create_device_type(name: str) -> None:
        original_delete(name)
        TrafficControlDeviceTypeFactory(code="Z99", icon_file=None)

    monkeypatch.setattr(storages["icons"], "delete", delete_and_create_device_type)

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == ["icons/traffic_control_device_type/png/32/A1.png"]
    assert "Deleted 1 file(s), failed 0, skipped 2." in _latest_log()


@pytest.mark.django_db
def test_file_name_ending_in_a_newline_is_not_an_icon(monkeypatch):
    """'a.svg' followed by a newline must not be taken for the icon 'a.svg' and claim its PNGs."""
    icons = FakeStorageFiles(
        monkeypatch,
        "icons",
        {
            "icons/traffic_control_device_type/svg/a.svg": _old(),
            "icons/traffic_control_device_type/svg/a.svg\n": _old(),
            "icons/traffic_control_device_type/png/32/a.png": _old(),
            "icons/traffic_control_device_type/png/64/a.png": _old(),
        },
    )
    FakeStorageFiles(monkeypatch, "default", {})
    TrafficControlDeviceTypeIconFactory(file="icons/traffic_control_device_type/svg/a.svg")

    call_command("clean_orphan_files", "--include-icons")

    assert icons.deleted == []
    assert "Odd files" in _latest_log()
