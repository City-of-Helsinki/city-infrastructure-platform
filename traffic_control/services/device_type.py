"""Finds the devices (plans and reals) that use a device type."""

from collections.abc import Sequence

from django.db.models import CharField, Count, Model, Q, QuerySet, Value

DEVICE_TYPE_FIELD_NAME = "device_type"
DEVICE_LIST_FIELDS = ("id", "lifecycle", "is_active", "deleted_at", "created_at")
DEVICE_MODEL_NAME_KEY = "device_model_name"


def device_type_device_models(device_type_model: type[Model]) -> list[type[Model]]:
    """Lists the device models that refer to a device type model with their ``device_type`` field.

    Works for both ``TrafficControlDeviceType`` and ``CityFurnitureDeviceType``.

    Args:
        device_type_model (type[Model]): The device type model class.

    Returns:
        list[type[Model]]: The device models, e.g. ``TrafficSignPlan`` and ``TrafficSignReal``, ordered by name.
    """
    models = [
        relation.related_model
        for relation in device_type_model._meta.related_objects
        if relation.field.name == DEVICE_TYPE_FIELD_NAME
    ]
    return sorted(models, key=lambda model: model._meta.model_name)


def device_type_device_counts(device_type: Model, device_model: type[Model]) -> dict[str, int]:
    """Counts the devices of one model that use the given device type.

    Args:
        device_type (Model): The device type instance.
        device_model (type[Model]): A device model from ``device_type_device_models``.

    Returns:
        dict[str, int]: The number of devices in ``total``, soft deleted ones included, and the number of
            devices that are not soft deleted in ``active``.
    """
    return device_model._default_manager.filter(**{DEVICE_TYPE_FIELD_NAME: device_type}).aggregate(
        total=Count("pk"), active=Count("pk", filter=Q(is_active=True))
    )


def device_type_devices(device_type: Model, device_models: Sequence[type[Model]]) -> QuerySet:
    """Returns the devices of the given models that use the device type as one list, newest first.

    Plans and reals of every given model are combined with a database ``UNION ALL``, so the list can be
    ordered and paged as a whole. Soft deleted devices are included, because they still refer to the
    device type.

    Args:
        device_type (Model): The device type instance.
        device_models (Sequence[type[Model]]): Device models from ``device_type_device_models``. Must not be empty.

    Returns:
        QuerySet: Dicts with the ``DEVICE_LIST_FIELDS`` of each device and the model name of the device
            in ``DEVICE_MODEL_NAME_KEY``, ordered by creation time (newest first) and id.

    Raises:
        ValueError: If ``device_models`` is empty.
    """
    if not device_models:
        raise ValueError("At least one device model is required")
    first, *rest = [
        device_model._default_manager.filter(**{DEVICE_TYPE_FIELD_NAME: device_type})
        .annotate(**{DEVICE_MODEL_NAME_KEY: Value(device_model._meta.model_name, output_field=CharField())})
        .values(*DEVICE_LIST_FIELDS, DEVICE_MODEL_NAME_KEY)
        for device_model in device_models
    ]
    return first.union(*rest, all=True).order_by("-created_at", "id")
