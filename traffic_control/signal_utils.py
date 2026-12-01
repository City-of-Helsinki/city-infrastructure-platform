import logging
import os
from typing import Any, Callable, Iterable, Optional

import cairosvg
from auditlog.models import LogEntry
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import models
from django.db.models.signals import post_delete, post_save, pre_save

logger = logging.getLogger(__name__)

# Sentinel used to distinguish "attribute not set" from an explicitly stored None.
_DB_VALUE_UNSET = object()
# Key for tracking which `_loaded_*_id` attributes have been patched onto a model's from_db.
_PATCHED_FROM_DB_ATTRS_KEY = "_signal_utils_patched_from_db_attrs"


def generate_pngs_on_svg_save(*, instance, png_folder):
    """
    Shared implementation of icon PNG file generation. Used by some custom post_save signal handlers in our code.
    """
    # This block ensures the signal only runs for objects that have an SVG file.
    if instance.file and instance.file.name.endswith(".svg"):
        try:
            with instance.file.open("rb") as svg_file:
                svg_bytestring = svg_file.read()
        except IOError as error:
            logger.exception("Unable to read %s: %s", instance.file.name, error)
            return

        for size in settings.PNG_ICON_SIZES:
            svg_file_name = os.path.basename(instance.file.name)
            png_file_name = svg_file_name.replace(".svg", ".png")
            png_file_path = os.path.join(png_folder, str(size), png_file_name)

            try:
                png_data = cairosvg.svg2png(bytestring=svg_bytestring, output_width=size, output_height=size)
            except Exception as error:
                logger.exception("Unable to convert %s to PNG: %s", png_file_name, error)
                return
            try:
                png_file_content = ContentFile(png_data)
                instance.file.storage.save(png_file_path, png_file_content)
            except Exception as error:
                logger.exception("Unable to store %s: %s", png_file_path, error)
                return

            logger.debug("PNG icon generated: %s", png_file_path)


def delete_icon_files_on_row_delete(*, instance, png_folder):
    """
    Deletes the SVG and associated PNG files from storage. Used by some custom post_save signal handlers in our code.
    """
    try:
        # Check if the file field is not empty before attempting to delete.
        if instance.file:
            # Delete all generated PNG files for different sizes
            svg_file_name = os.path.basename(instance.file.name)
            base_file_name = os.path.splitext(svg_file_name)[0]

            for size in settings.PNG_ICON_SIZES:
                png_file_path = os.path.join(png_folder, str(size), base_file_name + ".png")

                if instance.file.storage.exists(png_file_path):
                    try:
                        instance.file.storage.delete(png_file_path)
                        logger.debug("PNG file deleted: %s", png_file_path)
                    except Exception as error:
                        logger.exception("Unable to delete %s: %s", png_file_path, error)

            # Delete the main SVG file
            instance.file.storage.delete(instance.file.name)
            logger.debug("SVG file deleted: %s", instance.file.name)

    except Exception as error:
        logger.exception("Error deleting files for instance %s: %s", instance.pk, error)


RELATION_ADDED = "added"
RELATION_REMOVED = "removed"
RELATION_UPDATED = "updated"


def class_and_pk_label(instance: models.Model) -> str:
    """Returns a label of the class name and primary key of a model instance.

    Use it as the child label of parent relation log entries when the model's ``__str__`` contains
    free text or needs related objects that would cost extra queries.

    Args:
        instance (models.Model): The model instance to label.

    Returns:
        str: The label, e.g. ``"SignpostReal <pk>"``.
    """
    return f"{instance.__class__.__name__} {instance.pk}"


def _relation_changes(message: str, change: str) -> dict[str, list[Optional[str]]]:
    """Builds the "relations" changes of a parent log entry.

    Args:
        message (str): The relation message, e.g. "Signpost real 'X' was added.".
        change (str): The kind of change: RELATION_ADDED, RELATION_REMOVED or RELATION_UPDATED.

    Returns:
        dict[str, list[Optional[str]]]: The changes, in the [old, new] format of auditlog.
    """
    relation_values = {
        RELATION_ADDED: [None, message],
        RELATION_REMOVED: [message, None],
        RELATION_UPDATED: [message, message],
    }
    return {"relations": relation_values[change]}


def _create_parent_log_entry(parent: models.Model, message: str, change: str) -> None:
    """Creates an update log entry on the parent about a change in one of its children.

    Args:
        parent (models.Model): The parent object to log the change on.
        message (str): The relation message shown in the parent's history.
        change (str): The kind of change: RELATION_ADDED, RELATION_REMOVED or RELATION_UPDATED.
    """
    try:
        LogEntry.objects.log_create(
            instance=parent,
            action=LogEntry.Action.UPDATE,
            changes=_relation_changes(message, change),
        )
        logger.debug("Successfully created log entry for %s: %s", parent, message)
    except Exception as error:
        logger.exception("Failed to create log entry for %s: %s", parent, error)


def _cache_loaded_parent_id(instance: models.Model, loaded_attr: str, source_id_attr: str) -> None:
    """Caches the parent FK id that was just read from the database.

    Clears the cache when the FK column was not loaded, e.g. with ``only()``, so that the next save reads
    the parent id from the database instead of trusting a missing value.

    Args:
        instance (models.Model): The child instance that was loaded or refreshed.
        loaded_attr (str): Attribute name of the cached id, e.g. ``_loaded_parent_id``.
        source_id_attr (str): FK id attribute name, e.g. ``parent_id``.
    """
    if source_id_attr in instance.__dict__:
        setattr(instance, loaded_attr, instance.__dict__[source_id_attr])
    else:
        instance.__dict__.pop(loaded_attr, None)


def _extend_model_from_db(model: type[models.Model], loaded_attr: str, parent_field_name: str) -> None:
    """Patches model.from_db and model.refresh_from_db to cache the parent FK id read from the database.

    This allows signal handlers to read the pre-modification FK id without issuing an extra database
    query in pre_save. Calling this function more than once for the same (model, loaded_attr) pair is
    safe and a no-op.

    Args:
        model (type[models.Model]): The Django model class to patch.
        loaded_attr (str): Attribute name to store the cached id, e.g. ``_loaded_parent_id``.
        parent_field_name (str): The FK field name, e.g. ``parent``.
    """
    already_patched: frozenset[str] = getattr(model, _PATCHED_FROM_DB_ATTRS_KEY, frozenset())
    if loaded_attr in already_patched:
        return

    source_id_attr = f"{parent_field_name}_id"
    original_from_db = model.from_db
    original_refresh_from_db = model.refresh_from_db

    @classmethod  # type: ignore[misc]
    def patched_from_db(cls: type[models.Model], db: str, field_names: list, values: list) -> models.Model:
        """Creates an instance from database values and caches its loaded parent id.

        Args:
            cls (type[models.Model]): The model class the instance is created for.
            db (str): Database alias the values were read from.
            field_names (list): Names of the loaded fields.
            values (list): Values of the loaded fields.

        Returns:
            models.Model: The created instance.
        """
        instance = original_from_db.__func__(cls, db, field_names, values)
        _cache_loaded_parent_id(instance, loaded_attr, source_id_attr)
        return instance

    def patched_refresh_from_db(
        self: models.Model,
        using: Optional[str] = None,
        fields: Optional[Iterable[str]] = None,
        from_queryset: Optional[models.QuerySet] = None,
    ) -> None:
        """Reloads fields from the database and updates the cached parent id when the parent FK was reloaded.

        Args:
            self (models.Model): The instance to refresh.
            using (Optional[str]): Database alias to read from, None for the default.
            fields (Optional[Iterable[str]]): Field names to reload, None for all non-deferred fields.
            from_queryset (Optional[models.QuerySet]): Queryset to read the instance from, None for the
                base manager.
        """
        # Django consumes a one-shot iterable such as a generator, so keep a copy for the checks below
        fields = list(fields) if fields is not None else None
        original_refresh_from_db(self, using=using, fields=fields, from_queryset=from_queryset)
        if fields is not None:
            # Django reloads exactly the given fields, also when from_queryset is given
            if parent_field_name in fields or source_id_attr in fields:
                _cache_loaded_parent_id(self, loaded_attr, source_id_attr)
        elif from_queryset is None:
            _cache_loaded_parent_id(self, loaded_attr, source_id_attr)
        else:
            # The queryset may leave out the FK, e.g. with only(), and then the unsaved in-memory id stays.
            # It is not known whether the FK was reloaded, so the next save reads the stored parent instead.
            self.__dict__.pop(loaded_attr, None)

    model.from_db = patched_from_db
    model.refresh_from_db = patched_refresh_from_db
    setattr(model, _PATCHED_FROM_DB_ATTRS_KEY, already_patched | {loaded_attr})


def _get_old_parent(
    sender: type[models.Model],
    instance: models.Model,
    parent_field_name: str,
    loaded_parent_id_attr: str,
    using: str,
) -> Optional[models.Model]:
    """Returns the parent the child had before the pending save, without a query when the parent has not changed.

    The parent id cached when the instance was loaded, or refreshed with its parent FK, is trusted when it
    equals the in-memory parent id, and the in-memory parent is returned. Otherwise the stored parent is
    read from the database.

    Note:
        A stale copy is not detected. If another copy or process moved the child after this instance was
        loaded, or the instance was refreshed with ``fields`` that leave out the parent FK, the cached id
        still equals the in-memory id. A save that writes the parent FK then writes the old parent back,
        but it is logged as an update on that parent, not as a move. A save whose ``update_fields`` leave
        out the parent FK writes nothing back, but its update entry goes on the stale in-memory parent, not
        on the stored one. Reading the parent from the database on every save would detect this, at the
        cost of one query per saved child.

    Args:
        sender (type[models.Model]): The child model class.
        instance (models.Model): The child model instance about to be saved.
        parent_field_name (str): The FK field name pointing to the parent.
        loaded_parent_id_attr (str): Instance attribute holding the cached parent id.
        using (str): Database alias.

    Returns:
        Optional[models.Model]: The parent model instance before the pending save, or None.
    """
    loaded_parent_id = getattr(instance, loaded_parent_id_attr, _DB_VALUE_UNSET)
    if loaded_parent_id is not _DB_VALUE_UNSET and loaded_parent_id == getattr(
        instance, f"{parent_field_name}_id", None
    ):
        return getattr(instance, parent_field_name, None)
    return _fetch_stored_parent(sender, instance, parent_field_name, using)


def _fetch_stored_parent(
    sender: type[models.Model], instance: models.Model, parent_field_name: str, using: str
) -> Optional[models.Model]:
    """Fetches the parent stored in the database for the child instance with one query.

    Args:
        sender (type[models.Model]): The child model class.
        instance (models.Model): The child model instance about to be saved.
        parent_field_name (str): The FK field name pointing to the parent.
        using (str): Database alias.

    Returns:
        Optional[models.Model]: The stored parent model instance, or None if the child has no parent or is
            not in the database.
    """
    stored = (
        sender._default_manager.using(using)
        .select_related(parent_field_name)
        .only("pk", parent_field_name)
        .filter(pk=instance.pk)
        .first()
    )
    if stored is None:
        logger.warning("Could not find %s pk=%s in database during pre_save", sender.__name__, instance.pk)
        return None
    return getattr(stored, parent_field_name)


def _parent_field_saved(update_fields: Optional[frozenset[str]], parent_field_name: str) -> bool:
    """Tells whether a save writes the parent FK to the database.

    Args:
        update_fields (Optional[frozenset[str]]): The ``update_fields`` of the save, None for a full save.
        parent_field_name (str): The FK field name pointing to the parent.

    Returns:
        bool: True if the FK is written.
    """
    return update_fields is None or bool({parent_field_name, f"{parent_field_name}_id"} & set(update_fields))


def create_auditlog_signals_for_parent_model(
    child_model: type[models.Model],
    parent_field_name: str,
    child_label: Callable[[models.Model], str] = str,
) -> None:
    """Connects signal handlers that log changes of a child model on its parent model.

    The parent gets a "relations" log entry when a child is added to it, updated, moved away from it
    or deleted.

    Each save of a child reads its parent, and ``str()`` of the parent, for the log entry. Code that saves
    many children in a loop should ``select_related`` the parent FK and the relations the parent's
    ``__str__`` uses, to avoid one query per child.

    Limitations:
        A save of a stale copy of the child, whose parent was changed elsewhere after the copy was loaded,
        is not logged as a move: the parent it writes back gets an update entry, and the parent it moves
        away from gets none. If the save leaves out the parent FK, the update entry goes on the stale
        in-memory parent. See ``_get_old_parent``.

    Args:
        child_model (type[models.Model]): The child model class, e.g. AdditionalSignReal.
        parent_field_name (str): The name of the ForeignKey field on the child model that points to
            the parent model, e.g. "parent".
        child_label (Callable[[models.Model], str]): Returns the label of the child shown in the
            parent's log entries. Defaults to ``str``.
    """
    cache_attr = f"_old_{parent_field_name}"
    loaded_parent_id_attr = f"_loaded_{parent_field_name}_id"
    child_model_name = child_model._meta.verbose_name.capitalize()

    # Patch from_db and refresh_from_db to cache the parent FK id read from the database, eliminating
    # the N+1 query in cache_old_parent when the parent has not changed.
    _extend_model_from_db(child_model, loaded_parent_id_attr, parent_field_name)

    def log_relation(parent: Optional[models.Model], instance: models.Model, change: str) -> None:
        """Logs a change of the child on the parent, if there is a parent.

        Args:
            parent (Optional[models.Model]): The parent to log the change on.
            instance (models.Model): The child instance.
            change (str): The kind of change: RELATION_ADDED, RELATION_REMOVED or RELATION_UPDATED.
        """
        if parent is None:
            return
        message = f"{child_model_name} '{child_label(instance)}' was {change}."
        logger.debug("Creating %s log entry for parent %s: %s", change, parent, message)
        _create_parent_log_entry(parent, message, change)

    def cache_old_parent(sender: type[models.Model], instance: models.Model, using: str, **kwargs: Any) -> None:
        """Stores the parent of the child before the save, None for a new child.

        Args:
            sender (type[models.Model]): The child model class.
            instance (models.Model): The child instance about to be saved.
            using (str): Database alias of the save.
            **kwargs (Any): Other pre_save signal arguments.
        """
        old_parent = None
        if instance.pk and not instance._state.adding:
            old_parent = _get_old_parent(sender, instance, parent_field_name, loaded_parent_id_attr, using)
        setattr(instance, cache_attr, old_parent)

    def log_parent_change(
        sender: type[models.Model],
        instance: models.Model,
        created: bool,
        update_fields: Optional[frozenset[str]] = None,
        **kwargs: Any,
    ) -> None:
        """Logs the addition, update or move of the child on its old and new parent.

        Args:
            sender (type[models.Model]): The child model class.
            instance (models.Model): The saved child instance.
            created (bool): True if the child was created.
            update_fields (Optional[frozenset[str]]): The ``update_fields`` of the save, None for a full save.
            **kwargs (Any): Other post_save signal arguments.
        """
        # A soft delete (is_active set to False) is a save of the child, so it is deliberately logged as "updated" on
        # the parent. The deletion itself is in the child's own log entry (is_active, deleted_at, deleted_by).
        # "removed" is only logged when the child moves to another parent or is deleted from the database.
        old_parent = getattr(instance, cache_attr, None)
        if not _parent_field_saved(update_fields, parent_field_name):
            # The parent FK was not written, so the child stays under its stored parent
            log_relation(old_parent, instance, RELATION_UPDATED)
            return

        # Forget the loaded parent id, so a later save of this instance reads the stored parent from the database.
        # Caching the saved id here would be wrong if the transaction rolls back, and an on_commit callback would
        # leave the old id in place for later saves in the same transaction.
        instance.__dict__.pop(loaded_parent_id_attr, None)
        new_parent = getattr(instance, parent_field_name)
        moved = old_parent != new_parent
        if not created and moved:
            log_relation(old_parent, instance, RELATION_REMOVED)
        log_relation(new_parent, instance, RELATION_ADDED if created or moved else RELATION_UPDATED)

    def log_parent_deletion(sender: type[models.Model], instance: models.Model, **kwargs: Any) -> None:
        """Logs the removal of a deleted child on its parent.

        Args:
            sender (type[models.Model]): The child model class.
            instance (models.Model): The deleted child instance.
            **kwargs (Any): Other post_delete signal arguments.
        """
        log_relation(getattr(instance, parent_field_name, None), instance, RELATION_REMOVED)

    pre_save.connect(
        cache_old_parent,
        sender=child_model,
        dispatch_uid=f"cache_old_parent_{child_model.__name__}_{parent_field_name}",
        weak=False,  # Don't use weak references for local functions
    )
    post_save.connect(
        log_parent_change,
        sender=child_model,
        dispatch_uid=f"log_parent_change_{child_model.__name__}_{parent_field_name}",
        weak=False,  # Don't use weak references for local functions
    )
    post_delete.connect(
        log_parent_deletion,
        sender=child_model,
        dispatch_uid=f"log_parent_deletion_{child_model.__name__}_{parent_field_name}",
        weak=False,  # Don't use weak references for local functions
    )
