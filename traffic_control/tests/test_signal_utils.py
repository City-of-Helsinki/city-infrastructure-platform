# traffic_control/tests/test_signal_utils.py

from typing import Any, Callable, Optional

import factory
import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models, transaction

from city_furniture.tests.factories import (
    add_furniture_signpost_real_operation,
    FurnitureSignpostPlanFactory,
    FurnitureSignpostRealFactory,
)
from traffic_control.models import AdditionalSignReal, AdditionalSignRealFile, SignpostReal
from traffic_control.signal_utils import _fetch_stored_parent
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    AdditionalSignRealFileFactory,
    MountPlanFactory,
    MountRealFactory,
    SignpostPlanFactory,
    SignpostRealFactory,
    TrafficLightPlanFactory,
    TrafficLightRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
    UserFactory,
)

# NOTE:
# These tests exercise the generic parent relation audit logging signals
# using real, migrated models instead of ad-hoc dynamic test models. This
# avoids interfering with Django's test database setup.
#
# Signals are registered in the app's ready() method (traffic_control/apps.py)
# during Django initialization, ensuring all models are loaded before signal
# registration. If a signal registration changes, update expectations accordingly.


@pytest.mark.django_db
def test_additional_sign_real_file_creation_logs_parent_relation():
    parent = AdditionalSignRealFactory()
    # Clear possible previous relation logs from object creation
    LogEntry.objects.filter(object_pk=str(parent.pk)).delete()

    test_file = SimpleUploadedFile("test.txt", b"content", content_type="text/plain")
    AdditionalSignRealFile.objects.create(file=test_file, additional_sign_real=parent)

    # Fetch latest log entry for the parent
    le = (
        LogEntry.objects.filter(object_pk=str(parent.pk), content_type__model=parent._meta.model_name)
        .order_by("-id")
        .first()
    )
    assert le, "Expected a log entry for parent on file creation"
    assert le.action == LogEntry.Action.UPDATE
    relations = le.changes_dict.get("relations")
    assert relations and relations[0] is None and "was added" in relations[1]
    assert str(parent.pk) == le.object_pk


@pytest.mark.django_db
def test_additional_sign_real_file_move_logs_old_and_new_parents():
    old_parent = AdditionalSignRealFactory()
    new_parent = AdditionalSignRealFactory()
    LogEntry.objects.filter(object_pk__in=[str(old_parent.pk), str(new_parent.pk)]).delete()

    test_file = SimpleUploadedFile("move.txt", b"abc", content_type="text/plain")
    file_obj = AdditionalSignRealFile.objects.create(file=test_file, additional_sign_real=old_parent)
    # Clear creation relation log for isolation
    LogEntry.objects.filter(object_pk=str(old_parent.pk)).delete()

    file_obj.additional_sign_real = new_parent
    file_obj.save()

    old_log = (
        LogEntry.objects.filter(object_pk=str(old_parent.pk), content_type__model=old_parent._meta.model_name)
        .order_by("-id")
        .first()
    )
    new_log = (
        LogEntry.objects.filter(object_pk=str(new_parent.pk), content_type__model=new_parent._meta.model_name)
        .order_by("-id")
        .first()
    )

    assert old_log and new_log, "Expected logs for both old and new parents"

    old_rel = old_log.changes_dict.get("relations")
    new_rel = new_log.changes_dict.get("relations")

    assert old_rel[1] is None and "was removed" in old_rel[0]
    assert new_rel[0] is None and "was added" in new_rel[1]


@pytest.mark.django_db
def test_additional_sign_real_parent_change_logs_on_traffic_sign_real():
    tsr_old = TrafficSignRealFactory()
    tsr_new = TrafficSignRealFactory()
    asr = AdditionalSignRealFactory(parent=tsr_old)

    # Remove initial addition relation log
    LogEntry.objects.filter(object_pk__in=[str(tsr_old.pk), str(tsr_new.pk)]).delete()

    asr.parent = tsr_new
    asr.save()

    old_log = (
        LogEntry.objects.filter(object_pk=str(tsr_old.pk), content_type__model=tsr_old._meta.model_name)
        .order_by("-id")
        .first()
    )
    new_log = (
        LogEntry.objects.filter(object_pk=str(tsr_new.pk), content_type__model=tsr_new._meta.model_name)
        .order_by("-id")
        .first()
    )

    assert old_log and new_log, "Expected logs for both old and new traffic sign reals"

    old_rel = old_log.changes_dict.get("relations")
    new_rel = new_log.changes_dict.get("relations")

    assert old_rel[1] is None and "was removed" in old_rel[0]
    assert new_rel[0] is None and "was added" in new_rel[1]


@pytest.mark.django_db
def test_additional_sign_real_update_without_parent_change_logs_update_on_parent():
    parent = TrafficSignRealFactory()
    asr = AdditionalSignRealFactory(parent=parent)
    LogEntry.objects.filter(object_pk=str(parent.pk)).delete()  # clear initial addition log

    # Change a field on AdditionalSignReal that does not alter parent relation
    asr.additional_information = "Updated info"
    asr.save()

    log = (
        LogEntry.objects.filter(object_pk=str(parent.pk), content_type__model=parent._meta.model_name)
        .order_by("-id")
        .first()
    )
    assert log, "Expected an update log entry on parent after child update"
    rel = log.changes_dict.get("relations")
    assert rel and rel[0] == rel[1] and "was updated" in rel[0]


@pytest.mark.django_db
@pytest.mark.parametrize("from_queryset", [False, True], ids=["instance", "queryset"])
def test_soft_delete_of_child_logs_update_on_parents(from_queryset: bool) -> None:
    """Checks that a soft-deleted child is logged as updated, not removed, on its parents.

    Args:
        from_queryset (bool): True to soft delete through the queryset, False through the instance.
    """
    traffic_sign = TrafficSignRealFactory()
    signpost = SignpostRealFactory()
    child = AdditionalSignRealFactory(parent=traffic_sign, signpost_real=signpost)
    user = UserFactory()
    _clear_logs(traffic_sign, signpost)

    if from_queryset:
        AdditionalSignReal.objects.filter(pk=child.pk).soft_delete(user)
    else:
        child.soft_delete(user)

    for parent in (traffic_sign, signpost):
        relations = _latest_relation_change(parent)
        assert relations and relations[0] == relations[1] and "was updated" in relations[0]


@pytest.mark.django_db
def test_additional_sign_real_file_deletion_logs_removal_on_parent():
    parent = AdditionalSignRealFactory()
    LogEntry.objects.filter(object_pk=str(parent.pk)).delete()

    test_file = SimpleUploadedFile("delete_test.txt", b"content", content_type="text/plain")
    file_obj = AdditionalSignRealFile.objects.create(file=test_file, additional_sign_real=parent)

    # Clear creation log for isolation
    LogEntry.objects.filter(object_pk=str(parent.pk)).delete()

    # Delete the file object
    file_obj.delete()

    # Fetch the deletion log entry for the parent
    log = (
        LogEntry.objects.filter(object_pk=str(parent.pk), content_type__model=parent._meta.model_name)
        .order_by("-id")
        .first()
    )

    assert log, "Expected a log entry for parent on file deletion"
    assert log.action == LogEntry.Action.UPDATE
    relations = log.changes_dict.get("relations")
    assert relations and "was removed" in relations[0] and relations[1] is None
    assert str(parent.pk) == log.object_pk


PARENT_RELATION_CASES = [
    pytest.param(AdditionalSignPlanFactory, "signpost_plan", SignpostPlanFactory, {"parent": None}, id="asp-signpost"),
    pytest.param(AdditionalSignRealFactory, "signpost_real", SignpostRealFactory, {"parent": None}, id="asr-signpost"),
    pytest.param(SignpostPlanFactory, "parent", SignpostPlanFactory, {}, id="signpost-plan-parent"),
    pytest.param(SignpostRealFactory, "parent", SignpostRealFactory, {}, id="signpost-real-parent"),
    pytest.param(
        FurnitureSignpostPlanFactory, "parent", FurnitureSignpostPlanFactory, {}, id="furniture-signpost-plan-parent"
    ),
    pytest.param(
        FurnitureSignpostRealFactory, "parent", FurnitureSignpostRealFactory, {}, id="furniture-signpost-real-parent"
    ),
    pytest.param(TrafficSignPlanFactory, "mount_plan", MountPlanFactory, {}, id="tsp-mount"),
    pytest.param(TrafficSignRealFactory, "mount_real", MountRealFactory, {}, id="tsr-mount"),
    pytest.param(AdditionalSignPlanFactory, "mount_plan", MountPlanFactory, {"parent": None}, id="asp-mount"),
    pytest.param(AdditionalSignRealFactory, "mount_real", MountRealFactory, {"parent": None}, id="asr-mount"),
    pytest.param(SignpostPlanFactory, "mount_plan", MountPlanFactory, {}, id="signpost-plan-mount"),
    pytest.param(SignpostRealFactory, "mount_real", MountRealFactory, {}, id="signpost-real-mount"),
    pytest.param(TrafficLightPlanFactory, "mount_plan", MountPlanFactory, {}, id="traffic-light-plan-mount"),
    pytest.param(TrafficLightRealFactory, "mount_real", MountRealFactory, {}, id="traffic-light-real-mount"),
    pytest.param(FurnitureSignpostPlanFactory, "mount_plan", MountPlanFactory, {}, id="furniture-signpost-plan-mount"),
    pytest.param(FurnitureSignpostRealFactory, "mount_real", MountRealFactory, {}, id="furniture-signpost-real-mount"),
]


def _latest_relation_change(parent: models.Model) -> Optional[list[Any]]:
    """Returns the "relations" change of the newest log entry of the given parent.

    Args:
        parent (models.Model): The parent object whose audit log is read.

    Returns:
        Optional[list[Any]]: The [old, new] relation messages, or None if no log entry exists.
    """
    log = (
        LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(parent), object_pk=str(parent.pk))
        .order_by("-id")
        .first()
    )
    return log.changes_dict.get("relations") if log else None


def _clear_logs(*objs: models.Model) -> None:
    """Deletes all audit log entries of the given objects.

    Args:
        *objs (models.Model): The objects whose log entries are deleted.
    """
    for obj in objs:
        LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(obj), object_pk=str(obj.pk)).delete()


@pytest.mark.django_db
@pytest.mark.parametrize("child_factory, fk_name, parent_factory, extra", PARENT_RELATION_CASES)
def test_child_creation_logs_addition_on_parent(
    child_factory: type[factory.django.DjangoModelFactory],
    fk_name: str,
    parent_factory: type[factory.django.DjangoModelFactory],
    extra: dict[str, Any],
) -> None:
    """Checks that creating a child logs an addition on its parent.

    Args:
        child_factory (type[factory.django.DjangoModelFactory]): Factory of the child model.
        fk_name (str): The child's foreign key to the parent.
        parent_factory (type[factory.django.DjangoModelFactory]): Factory of the parent model.
        extra (dict[str, Any]): Extra field values for the child.
    """
    parent = parent_factory()
    _clear_logs(parent)

    child_factory(**{fk_name: parent}, **extra)

    relations = _latest_relation_change(parent)
    assert relations and relations[0] is None and "was added" in relations[1]


@pytest.mark.django_db
@pytest.mark.parametrize("child_factory, fk_name, parent_factory, extra", PARENT_RELATION_CASES)
def test_child_reparenting_logs_removal_and_addition(
    child_factory: type[factory.django.DjangoModelFactory],
    fk_name: str,
    parent_factory: type[factory.django.DjangoModelFactory],
    extra: dict[str, Any],
) -> None:
    """Checks that moving a child to another parent logs a removal on the old and an addition on the new parent.

    Args:
        child_factory (type[factory.django.DjangoModelFactory]): Factory of the child model.
        fk_name (str): The child's foreign key to the parent.
        parent_factory (type[factory.django.DjangoModelFactory]): Factory of the parent model.
        extra (dict[str, Any]): Extra field values for the child.
    """
    old_parent = parent_factory()
    new_parent = parent_factory()
    child = child_factory(**{fk_name: old_parent}, **extra)
    _clear_logs(old_parent, new_parent)

    setattr(child, fk_name, new_parent)
    child.save()

    old_relations = _latest_relation_change(old_parent)
    new_relations = _latest_relation_change(new_parent)
    assert old_relations and "was removed" in old_relations[0] and old_relations[1] is None
    assert new_relations and new_relations[0] is None and "was added" in new_relations[1]


@pytest.mark.django_db
def test_additional_sign_real_logs_on_both_traffic_sign_and_signpost() -> None:
    """Checks that an additional sign under both a traffic sign and a signpost is logged on both."""
    traffic_sign = TrafficSignRealFactory()
    signpost = SignpostRealFactory()
    _clear_logs(traffic_sign, signpost)

    AdditionalSignRealFactory(parent=traffic_sign, signpost_real=signpost)

    for parent in (traffic_sign, signpost):
        relations = _latest_relation_change(parent)
        assert relations and "was added" in relations[1]


@pytest.mark.django_db
def test_furniture_signpost_real_operation_logs_addition_on_furniture_signpost() -> None:
    """Checks that adding an operation to a furniture signpost real is logged on the furniture signpost."""
    furniture_signpost = FurnitureSignpostRealFactory()
    _clear_logs(furniture_signpost)

    add_furniture_signpost_real_operation(furniture_signpost)

    relations = _latest_relation_change(furniture_signpost)
    assert relations and relations[0] is None and "was added" in relations[1]


@pytest.mark.django_db
def test_signpost_child_is_labelled_by_class_and_pk() -> None:
    """Checks that a child signpost is shown by class name and pk, not by its free text."""
    parent = SignpostRealFactory()
    _clear_logs(parent)

    child = SignpostRealFactory(parent=parent, txt="Route removed")

    relations = _latest_relation_change(parent)
    assert relations and relations[0] is None
    assert relations[1].endswith(f"'SignpostReal {child.pk}' was added.")


@pytest.mark.django_db
def test_mounted_traffic_sign_is_labelled_by_class_and_pk() -> None:
    """Checks that a traffic sign on a mount is shown by class name and pk, not by its device type."""
    mount = MountRealFactory()
    _clear_logs(mount)

    sign = TrafficSignRealFactory(mount_real=mount)

    relations = _latest_relation_change(mount)
    assert relations and relations[0] is None
    assert relations[1].endswith(f"'TrafficSignReal {sign.pk}' was added.")


@pytest.mark.django_db
@pytest.mark.parametrize("file_name", ["removed_sign.txt", "updated_sign.txt"])
def test_child_name_does_not_change_kind_of_relation_change(file_name: str) -> None:
    """Checks that the words "removed" or "updated" in the child's name do not change an addition into another kind.

    Args:
        file_name (str): Name of the uploaded file, which is part of the child's name.
    """
    parent = AdditionalSignRealFactory()
    _clear_logs(parent)

    AdditionalSignRealFileFactory(file__filename=file_name, additional_sign_real=parent)

    relations = _latest_relation_change(parent)
    assert relations and relations[0] is None and "was added" in relations[1]


@pytest.mark.django_db
def test_second_save_of_loaded_reparented_child_does_not_log_move_again() -> None:
    """Checks that saving a loaded child again after moving it logs an update, not the move again."""
    old_parent = SignpostRealFactory()
    new_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=old_parent).pk)
    child.parent = new_parent
    child.save()
    _clear_logs(old_parent, new_parent)

    child.save()

    new_relations = _latest_relation_change(new_parent)
    assert _latest_relation_change(old_parent) is None
    assert new_relations and new_relations[0] == new_relations[1] and "was updated" in new_relations[0]


@pytest.mark.django_db
def test_save_after_rolled_back_move_logs_move() -> None:
    """Checks that saving a child again after its move was rolled back logs the move on both parents."""
    old_parent = SignpostRealFactory()
    new_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=old_parent).pk)
    child.parent = new_parent
    with pytest.raises(RuntimeError), transaction.atomic():
        child.save()
        raise RuntimeError("Roll back the move")
    _clear_logs(old_parent, new_parent)

    child.save()

    old_relations = _latest_relation_change(old_parent)
    new_relations = _latest_relation_change(new_parent)
    assert old_relations and "was removed" in old_relations[0] and old_relations[1] is None
    assert new_relations and new_relations[0] is None and "was added" in new_relations[1]


@pytest.mark.django_db
def test_moving_child_back_in_same_transaction_logs_move() -> None:
    """Checks that a child moved away and back in one transaction logs the second move on both parents."""
    loaded_parent = SignpostRealFactory()
    other_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=loaded_parent).pk)
    with transaction.atomic():
        child.parent = other_parent
        child.save()
        _clear_logs(loaded_parent, other_parent)

        child.parent = loaded_parent
        child.save()

    other_relations = _latest_relation_change(other_parent)
    loaded_relations = _latest_relation_change(loaded_parent)
    assert other_relations and "was removed" in other_relations[0] and other_relations[1] is None
    assert loaded_relations and loaded_relations[0] is None and "was added" in loaded_relations[1]


@pytest.mark.django_db
def test_save_after_refresh_of_child_moved_elsewhere_does_not_log_removal_on_old_parent() -> None:
    """Checks that a child moved by another update and then refreshed is not logged as moved again."""
    old_parent = SignpostRealFactory()
    other_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=old_parent).pk)
    SignpostReal.objects.filter(pk=child.pk).update(parent=other_parent)
    child.refresh_from_db()
    _clear_logs(old_parent, other_parent)

    child.save()

    other_relations = _latest_relation_change(other_parent)
    assert _latest_relation_change(old_parent) is None
    assert other_relations and "was updated" in other_relations[0]


@pytest.mark.django_db
def test_save_after_refresh_with_fields_generator_and_setting_back_loaded_parent_logs_move() -> None:
    """Checks that a refresh given its fields as a generator updates the cached parent id."""
    loaded_parent = SignpostRealFactory()
    other_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=loaded_parent).pk)
    SignpostReal.objects.filter(pk=child.pk).update(parent=other_parent)
    child.refresh_from_db(fields=(name for name in ["parent"]))
    _clear_logs(loaded_parent, other_parent)

    child.parent = loaded_parent
    child.save()

    other_relations = _latest_relation_change(other_parent)
    loaded_relations = _latest_relation_change(loaded_parent)
    assert other_relations and "was removed" in other_relations[0] and other_relations[1] is None
    assert loaded_relations and loaded_relations[0] is None and "was added" in loaded_relations[1]


@pytest.mark.django_db
def test_save_after_refresh_and_setting_back_loaded_parent_logs_move() -> None:
    """Checks that a refreshed child moved back to the parent it was loaded with is logged as moved."""
    loaded_parent = SignpostRealFactory()
    other_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=loaded_parent).pk)
    SignpostReal.objects.filter(pk=child.pk).update(parent=other_parent)
    child.refresh_from_db()
    _clear_logs(loaded_parent, other_parent)

    child.parent = loaded_parent
    child.save()

    other_relations = _latest_relation_change(other_parent)
    loaded_relations = _latest_relation_change(loaded_parent)
    assert other_relations and "was removed" in other_relations[0] and other_relations[1] is None
    assert loaded_relations and loaded_relations[0] is None and "was added" in loaded_relations[1]


@pytest.mark.django_db
def test_removing_parent_of_child_loaded_without_parent_field_logs_removal() -> None:
    """Checks that a child loaded with only() without its parent FK is logged as removed from its parent."""
    parent = SignpostRealFactory()
    child = SignpostReal.objects.only("id", "txt").get(pk=SignpostRealFactory(parent=parent).pk)
    _clear_logs(parent)

    child.parent = None
    child.save()

    relations = _latest_relation_change(parent)
    assert relations and "was removed" in relations[0] and relations[1] is None


@pytest.mark.django_db
def test_save_after_refresh_from_queryset_without_parent_field_logs_move() -> None:
    """Checks that a refresh from a queryset that leaves out the parent FK does not hide a pending move."""
    old_parent = SignpostRealFactory()
    new_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=old_parent).pk)
    child.parent = new_parent
    child.refresh_from_db(from_queryset=SignpostReal.objects.only("id", "txt"))
    _clear_logs(old_parent, new_parent)

    child.save()

    old_relations = _latest_relation_change(old_parent)
    new_relations = _latest_relation_change(new_parent)
    assert old_relations and "was removed" in old_relations[0] and old_relations[1] is None
    assert new_relations and new_relations[0] is None and "was added" in new_relations[1]


@pytest.mark.django_db
def test_refresh_from_db_accepts_positional_from_queryset() -> None:
    """Checks that from_queryset can be passed positionally and reloads the stored parent."""
    old_parent = SignpostRealFactory()
    new_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=old_parent).pk)
    child.parent = new_parent
    child.refresh_from_db(None, None, SignpostReal.objects.all())
    _clear_logs(old_parent, new_parent)

    child.save()

    old_relations = _latest_relation_change(old_parent)
    assert child.parent == old_parent
    assert old_relations and old_relations[0] == old_relations[1] and "was updated" in old_relations[0]
    assert _latest_relation_change(new_parent) is None


@pytest.mark.django_db
def test_save_without_parent_field_does_not_log_move() -> None:
    """Checks that a save whose update_fields leave out the parent FK is logged as an update of the stored parent.

    The later full save, which writes the new parent, is logged as the move.
    """
    old_parent = SignpostRealFactory()
    new_parent = SignpostRealFactory()
    child = SignpostReal.objects.get(pk=SignpostRealFactory(parent=old_parent).pk)
    _clear_logs(old_parent, new_parent)

    child.parent = new_parent
    child.txt = "Changed text"
    child.save(update_fields=["txt"])

    old_relations = _latest_relation_change(old_parent)
    assert old_relations and old_relations[0] == old_relations[1] and "was updated" in old_relations[0]
    assert _latest_relation_change(new_parent) is None

    child.save()

    old_relations = _latest_relation_change(old_parent)
    new_relations = _latest_relation_change(new_parent)
    assert old_relations and "was removed" in old_relations[0] and old_relations[1] is None
    assert new_relations and new_relations[0] is None and "was added" in new_relations[1]


@pytest.mark.django_db
def test_fetch_stored_parent_uses_one_query(django_assert_num_queries: Callable[..., Any]) -> None:
    """Checks that the stored parent of a child is read with a single query.

    Args:
        django_assert_num_queries (Callable[..., Any]): pytest-django fixture that counts queries.
    """
    parent = SignpostRealFactory()
    child = SignpostRealFactory(parent=parent)

    with django_assert_num_queries(1):
        stored_parent = _fetch_stored_parent(SignpostReal, child, "parent", "default")

    assert stored_parent == parent
