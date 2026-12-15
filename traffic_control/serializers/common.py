from typing import Optional, OrderedDict
from uuid import UUID

from django.contrib.gis.geos import GEOSException, GEOSGeometry
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.functional import lazy
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from enumfields.drf import EnumSupportSerializerMixin
from rest_framework import serializers
from rest_framework_gis.fields import GeometryField

from traffic_control.constants import TICKET_MACHINE_CODES
from traffic_control.enums import DeviceTypeTargetModel
from traffic_control.geometry_utils import geometry_is_legit
from traffic_control.models import OperationalArea, Owner, TrafficControlDeviceType
from traffic_control.models.common import TrafficControlDeviceTypeTag
from traffic_control.schema import IconsType, TrafficSignType
from traffic_control.validators import validate_structured_content


def get_unique_error_message(model: type[models.Model], field_name: str) -> str:
    """Build Django's standard "already exists" message for a model field.

    This reproduces the message that Django uses for uniqueness violations and that
    `rest_framework` attaches to auto-generated `UniqueValidator` instances, so an
    explicitly declared validator stays consistent with the implicit ones.

    Args:
        model (type[models.Model]): Model owning the field.
        field_name (str): Name of the field the message is built for.

    Returns:
        str: Localized message, for example "Plan with this Diary number already exists.".
    """
    model_field = model._meta.get_field(field_name)
    return model_field.error_messages["unique"] % {
        "model_name": model._meta.verbose_name,
        "field_label": model_field.verbose_name,
    }


# Lazy variant, so the message is rendered in the language active during the request
# instead of the one active when the serializer class is imported.
lazy_unique_error_message = lazy(get_unique_error_message, str)


def validate_geometry_field(data: GEOSGeometry, geometry_types: list[str]):
    if geometry_types and data.geom_type not in geometry_types:
        raise serializers.ValidationError(f"Expected a one of {geometry_types} geometry, got {data.geom_type}.")
    if not geometry_is_legit(data):
        raise serializers.ValidationError("The location falls outside the city's boundaries.")
    return data


def parse_and_validate_geometry_field(data: str, geometry_types: list[str]):
    try:
        geom = GEOSGeometry(data)
    except GEOSException as error:
        raise serializers.ValidationError(str(error))
    return validate_geometry_field(geom, geometry_types)


@extend_schema_field(
    {
        "type": "string",
        "format": "EWKT",
        "example": "SRID=3879;POINT Z (25496751.5 6673129.5 1.5)",
    }
)
class EwktPointField(serializers.CharField):
    def to_internal_value(self, data):
        internal_data = super().to_internal_value(data)
        return parse_and_validate_geometry_field(internal_data, ["Point"])


@extend_schema_field(
    {
        "type": "string",
        "format": "EWKT",
        "example": "SRID=3879;POLYGON Z (("
        + ", ".join(
            [
                "25497733.5 6672927.5 0",
                "25497946.5 6673032.5 0",
                "25498653.5 6673034.5 0",
                "25498987.5 6672708.5 0",
                "25498314.5 6672170.5 0",
                "25497651.5 6672629.5 0",
                "25497646.5 6672775.5 0",
                "25497733.5 6672927.5 0",
            ]
        )
        + "))",
    }
)
class EwktPolygonField(serializers.CharField):
    def to_internal_value(self, data):
        internal_data = super().to_internal_value(data)
        return parse_and_validate_geometry_field(internal_data, ["Polygon"])


@extend_schema_field(
    {
        "type": "string",
        "format": "EWKT",
        "example": "SRID=3879;MULTIPOLYGON Z ((("
        + ", ".join(
            [
                "25497733.5 6672927.5 0",
                "25497946.5 6673032.5 0",
                "25498653.5 6673034.5 0",
                "25498987.5 6672708.5 0",
                "25498314.5 6672170.5 0",
                "25497651.5 6672629.5 0",
                "25497646.5 6672775.5 0",
                "25497733.5 6672927.5 0",
            ]
        )
        + ")))",
    }
)
class EwktGeometryField(serializers.CharField):
    def to_internal_value(self, data):
        internal_data = super().to_internal_value(data)
        return parse_and_validate_geometry_field(internal_data, [])


class CachedRelatedField(serializers.PrimaryKeyRelatedField):
    """A PrimaryKeyRelatedField that returns a pre-fetched instance instead of querying the DB.

    Avoids N+1 database queries when the same related object would otherwise be
    re-fetched via ``Model.objects.get(pk=…)`` on every validation call.
    When the incoming PK matches the cached instance, the instance is returned
    directly; otherwise it falls back to the normal queryset lookup.

    Args:
        cached_instance: The already-fetched model instance to return on a PK match.
        **kwargs: Additional keyword arguments forwarded to ``PrimaryKeyRelatedField``.
    """

    def __init__(self, cached_instance: object, **kwargs) -> None:
        self._cached_instance = cached_instance
        super().__init__(**kwargs)

    def to_internal_value(self, data: object) -> object:
        """Return the cached instance when the PK matches; fall back otherwise.

        Args:
            data: The raw PK value from the incoming request data.

        Returns:
            The cached model instance when the PK matches, or the result of the
            normal queryset lookup otherwise.
        """
        if str(data) == str(self._cached_instance.pk):
            return self._cached_instance
        return super().to_internal_value(data)


@extend_schema_serializer(description="")
class FileProxySerializerMixin:
    """Mixin for file serializers that rewrites the ``file`` URL and caches the parent FK.

    When ``file_parent_instance`` and ``file_relation_key`` are present in the
    serializer context (injected by :class:`~traffic_control.views._common.FileUploadViews`
    during bulk file uploads), the FK field for the parent object is replaced with a
    :class:`CachedRelatedField` so that the parent is **not** re-fetched from
    the database for every uploaded file, preventing N+1 queries.
    """

    def get_fields(self) -> dict:
        """Return serializer fields, replacing the parent FK with a cached variant when possible.

        Returns:
            dict: The field mapping, with the parent FK field swapped out when
            context carries a pre-fetched parent instance.
        """
        fields = super().get_fields()
        parent_instance = self.context.get("file_parent_instance")
        relation_key = self.context.get("file_relation_key")

        if (
            parent_instance is not None
            and relation_key
            and relation_key in fields
            and isinstance(fields[relation_key], serializers.PrimaryKeyRelatedField)
            and fields[relation_key].queryset is not None
        ):
            original_field = fields[relation_key]
            fields[relation_key] = CachedRelatedField(
                cached_instance=parent_instance,
                queryset=original_field.queryset,
            )

        return fields

    def to_representation(self, instance: object) -> dict:
        """Serialize the instance, rewriting the file URL to use the proxy path.

        Args:
            instance: The model instance being serialized.

        Returns:
            dict: The serialized representation with an absolute proxy URL for
            the ``file`` field.
        """
        representation = super().to_representation(instance)
        if "file" in representation:
            request = self.context.get("request")
            representation["file"] = f"{request.scheme}://{request.get_host()}/uploads/{instance.file.name}"
        return representation


# Don't include object's user information to unauthenticated requests
class HideFromAnonUserSerializerMixin:
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        user = self.context["request"].user

        if not user.is_authenticated:
            representation.pop("created_by", None)
            representation.pop("updated_by", None)
            representation.pop("deleted_by", None)

        return representation


class NullToEmptyStringFieldMixin:
    """Serializer field mixin that accepts ``null`` input and turns it into ``""``."""

    def validate_empty_values(self, data: object) -> tuple[bool, object]:
        """Treat ``None`` as an empty string, defer everything else to the field.

        Args:
            data (object): Raw input value for the field.

        Returns:
            tuple[bool, object]: ``(True, "")`` for ``None`` input on a writable field,
            otherwise the result of the wrapped field's own validation.
        """
        if data is None and not self.read_only:
            return True, ""
        return super().validate_empty_values(data)


class NullToEmptyCharField(NullToEmptyStringFieldMixin, serializers.CharField):
    """CharField that accepts ``null`` input and turns it into ``""``."""


class NullToEmptyURLField(NullToEmptyStringFieldMixin, serializers.URLField):
    """URLField that accepts ``null`` input and turns it into ``""``."""


# Serializer field classes DRF builds for optional string model fields, and their null-tolerant replacements.
NULL_TO_EMPTY_FIELD_CLASSES: dict[type[serializers.Field], type[serializers.Field]] = {
    serializers.CharField: NullToEmptyCharField,
    serializers.URLField: NullToEmptyURLField,
}


def accepts_null_as_empty_string(model_field: models.Field) -> bool:
    """Check whether a model field's "no value" state is ``""`` (optional, non-nullable string field).

    Args:
        model_field (models.Field): Model field to check.

    Returns:
        bool: True for CharField/TextField subclasses with ``null=False``, ``blank=True`` and no choices.
    """
    return (
        isinstance(model_field, (models.CharField, models.TextField))
        and not model_field.null
        and model_field.blank
        and not model_field.choices
    )


# The empty description keeps drf-spectacular from publishing the docstring of this mixin (or of
# another mixin further down the MRO) as the description of every serializer that uses it.
@extend_schema_serializer(description="")
class NullToEmptyStringSerializerMixin:
    """ModelSerializer mixin that accepts ``null`` for optional string fields and saves it as ``""``.

    Optional string model fields use ``null=False, blank=True``, so ``""`` is their only "no value"
    state. API clients that still send ``null`` for them keep working: the value is stored as ``""``
    instead of being rejected. The OpenAPI schema keeps documenting these fields as non-nullable,
    because responses always contain a string.
    """

    def build_standard_field(self, field_name: str, model_field: models.Field) -> tuple[type, dict]:
        """Build the serializer field and swap in a null-tolerant class for optional string fields.

        Args:
            field_name (str): Name of the field on the serializer.
            model_field (models.Field): Model field the serializer field is built from.

        Returns:
            tuple[type, dict]: Serializer field class and its keyword arguments.
        """
        field_class, field_kwargs = super().build_standard_field(field_name, model_field)
        if accepts_null_as_empty_string(model_field):
            field_class = NULL_TO_EMPTY_FIELD_CLASSES.get(field_class, field_class)
        return field_class, field_kwargs


class AdditionalSignParentValidationMixin:
    """
    Mixin that validates parent field is provided for non-ticket-machine additional signs.

    This mixin should be used with AdditionalSign serializers to enforce the business rule
    that only ticket machine device types can have a null parent.
    """

    def _is_update(self) -> bool:
        """Check whether the current serializer operation is an update.

        Returns:
            bool: True if the serializer has an existing instance (update), False otherwise.
        """
        return hasattr(self, "instance") and self.instance is not None

    def _resolve_effective_parents(self, data: dict, is_update: bool) -> tuple:
        """Resolve the effective parent, signpost_plan, and signpost_real values.

        For updates, falls back to existing instance values when not explicitly provided.

        Args:
            data (dict): The validated data dictionary.
            is_update (bool): Whether the current operation is an update.

        Returns:
            tuple: A tuple of (parent, signpost_plan, signpost_real).
        """
        parent = data.get("parent") if not is_update or "parent" in data else self.instance.parent
        signpost_plan = (
            data.get("signpost_plan")
            if not is_update or "signpost_plan" in data
            else getattr(self.instance, "signpost_plan", None)
        )
        signpost_real = (
            data.get("signpost_real")
            if not is_update or "signpost_real" in data
            else getattr(self.instance, "signpost_real", None)
        )
        return parent, signpost_plan, signpost_real

    def _resolve_effective_device_type(self, data: dict, is_update: bool):
        """Resolve the effective device type, falling back to the instance value on updates.

        Args:
            data (dict): The validated data dictionary.
            is_update (bool): Whether the current operation is an update.

        Returns:
            The device type to use for validation.
        """
        device_type = data.get("device_type")
        if is_update and not device_type:
            return self.instance.device_type
        return device_type

    @staticmethod
    def _raise_parent_required_error() -> None:
        """Raise a ValidationError indicating that a parent is required.

        Raises:
            serializers.ValidationError: Always raised with a descriptive message.
        """
        raise serializers.ValidationError(
            {
                "parent": _(
                    "Parent is required for additional signs that are not ticket machines. "
                    "Set either parent (TrafficSign), signpost_plan, or signpost_real."
                )
            }
        )

    def validate(self, data: dict) -> dict:
        """Validate that parent is provided for non-ticket-machine device types.

        Args:
            data (dict): The validated data dictionary.

        Returns:
            dict: The validated data.

        Raises:
            serializers.ValidationError: If parent is missing for non-ticket-machine device types.
        """
        is_update = self._is_update()
        parent_in_data = "parent" in data
        signpost_parent_in_data = "signpost_plan" in data or "signpost_real" in data

        if is_update and not parent_in_data and not signpost_parent_in_data:
            return data

        parent, signpost_plan, signpost_real = self._resolve_effective_parents(data, is_update)
        device_type = self._resolve_effective_device_type(data, is_update)

        has_any_parent = bool(parent or signpost_plan or signpost_real)
        if not has_any_parent and device_type and device_type.code not in TICKET_MACHINE_CODES:
            self._raise_parent_required_error()

        return data


class ReplaceableDeviceInputSerializerMixin(metaclass=serializers.SerializerMetaclass):
    replaces = serializers.UUIDField(
        required=False,
        allow_null=True,
        help_text="ID to the device plan that this device is replacing",
    )


class ReplaceableDeviceOutputSerializerMixin(metaclass=serializers.SerializerMetaclass):
    replaces = serializers.SerializerMethodField()
    replaced_by = serializers.SerializerMethodField()
    is_replaced = serializers.SerializerMethodField()

    def get_replaces(self, obj) -> Optional[UUID]:
        """ID of the device plan that this device plan has replaced"""
        replaces = obj.replaces
        return replaces.id if replaces else None

    def get_replaced_by(self, obj) -> Optional[UUID]:
        """ID of the device plan that has replaced this device plan"""
        replaced_by = obj.replaced_by
        return replaced_by.id if replaced_by else None

    def get_is_replaced(self, obj) -> bool:
        """Whether this device plan has been replaced by another device plan"""
        return obj.is_replaced


class StructuredContentValidator:
    """
    Validate structured content field against device type's content schema.
    Raises `ValidationError` if content is invalid.
    """

    requires_context = True

    def __call__(self, data: OrderedDict, serializer: serializers.Serializer):
        method = serializer.context["request"].method
        if method == "POST":
            content, device_type, missing_content = self.get_post_data(data)
        elif method in ("PUT", "PATCH"):
            content, device_type, missing_content = self.get_put_patch_data(data, serializer)

        self.validate_content(content, missing_content, device_type)

    def get_post_data(self, data: OrderedDict):
        content = data.get("content_s")
        device_type = data.get("device_type")
        missing_content = data.get("missing_content")
        return content, device_type, missing_content

    def get_put_patch_data(self, data: OrderedDict, serializer: serializers.Serializer):
        id = serializer.instance.id
        current_device = serializer.Meta.model.objects.get(id=id)
        content = data.get("content_s", current_device.content_s)
        device_type = data.get("device_type", current_device.device_type)
        missing_content = data.get("missing_content", current_device.missing_content)
        return content, device_type, missing_content

    def validate_content(self, content, missing_content, device_type):
        # Ignore missing content if `missing_content` is set.
        if content is None and missing_content:
            return

        if content is not None and missing_content:
            raise serializers.ValidationError(
                {
                    "missing_content": _(
                        "'Missing content' cannot be enabled when the content field (content_s) is not empty."
                    )
                }
            )

        validation_errors = validate_structured_content(content, device_type)

        if validation_errors:
            raised_errors = [message for e in validation_errors for message in e.messages]
            raise serializers.ValidationError({"content_s": raised_errors})


class TrafficControlDeviceTypeTagSerializer(serializers.ModelSerializer):
    class Meta:
        model = TrafficControlDeviceTypeTag
        fields = ("id", "name", "description")
        # Tags are managed in the admin only, the API exposes them read-only.
        read_only_fields = fields


class TrafficControlDeviceTypeSerializer(
    EnumSupportSerializerMixin, NullToEmptyStringSerializerMixin, serializers.ModelSerializer
):
    traffic_sign_type = serializers.SerializerMethodField(
        method_name="get_traffic_sign_type",
    )

    icons = serializers.SerializerMethodField(
        method_name="get_icon_urls",
        read_only=True,
        required=False,
    )

    tags = TrafficControlDeviceTypeTagSerializer(many=True, read_only=True)

    tag_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        source="tags",
        queryset=TrafficControlDeviceTypeTag.objects.all(),
        required=False,
        write_only=True,
    )

    class Meta:
        model = TrafficControlDeviceType
        fields = (
            "id",
            "traffic_sign_type",
            "icons",
            "tags",
            "tag_ids",
            "code",
            "description",
            "value",
            "unit",
            "size",
            "legacy_code",
            "legacy_description",
            "target_model",
            "type",
            "content_schema",
            "icon_file",
        )

    @extend_schema_field(field=IconsType)
    def get_icon_urls(self, obj: TrafficControlDeviceType):
        icons = obj.get_icons()
        if not icons:
            return None
        return icons

    @extend_schema_field(field=TrafficSignType)
    def get_traffic_sign_type(self, obj):
        value = obj.traffic_sign_type
        if value:
            return {"code": obj.code[0], "type": value}
        return None

    def validate_target_model(self, value: Optional[DeviceTypeTargetModel]) -> Optional[DeviceTypeTargetModel]:
        if self.instance and self.instance.target_model != value:
            try:
                self.instance.validate_change_target_model(value, raise_exception=True)
            except ValidationError as error:
                raise serializers.ValidationError(error.message)

        return value


class OperationalAreaSerializer(NullToEmptyStringSerializerMixin, serializers.ModelSerializer):
    location = GeometryField()

    def validate_location(self, value):
        return validate_geometry_field(value, ["MultiPolygon"])

    class Meta:
        model = OperationalArea
        fields = (
            "id",
            "location",
            "source_id",
            "source_name",
            "name",
            "name_short",
            "area_type",
            "contractor",
            "start_date",
            "end_date",
            "updated_date",
            "task",
            "status",
        )


class OwnerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Owner
        fields = (
            "id",
            "name_fi",
            "name_en",
        )
