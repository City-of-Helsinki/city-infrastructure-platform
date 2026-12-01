from django.conf import settings
from django.contrib.gis.db import models
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import get_language, gettext_lazy as _
from enumfields import EnumField, EnumIntegerField

from admin_helper.decorators import requires_fields
from traffic_control.common_strings import direction_field_verbose_name, direction_help_text
from traffic_control.constants import TICKET_MACHINE_CODES
from traffic_control.enums import DeviceTypeTargetModel, LaneNumber, LaneType, Reflection, Size, Surface
from traffic_control.mixins.models import (
    AbstractFileModel,
    BoundaryCheckedLocationMixin,
    DeviceTypeRelationValidationMixin,
    InstalledDeviceModel,
    OwnedDeviceModel,
    ReplaceableDevicePlanMixin,
    REPLACEMENT_TO_NEW,
    REPLACEMENT_TO_OLD,
    SoftDeleteModel,
    SourceControlModel,
    UpdatePlanLocationMixin,
    UserControlModel,
    UUIDModel,
    ValidityPeriodModel,
)
from traffic_control.models.common import (
    OperationBase,
    OperationType,
    TrafficControlDeviceType,
    VERBOSE_NAME_NEW,
    VERBOSE_NAME_OLD,
)
from traffic_control.models.mount import MountPlan, MountReal, MountType
from traffic_control.models.plan import Plan
from traffic_control.models.signpost import SignpostPlan, SignpostReal
from traffic_control.models.traffic_sign import LocationSpecifier, TrafficSignPlan, TrafficSignReal
from traffic_control.models.utils import SoftDeleteQuerySet
from traffic_control.validators import get_structured_content_errors


class AdditionalSignPlanQuerySet(SoftDeleteQuerySet):
    """QuerySet for AdditionalSignPlan that loads the relations its saves read when soft deleting."""

    save_select_related = (
        "device_type",
        "plan",
        "parent__device_type",
        "signpost_plan__device_type",
        "mount_plan__mount_type",
    )


class AdditionalSignRealQuerySet(SoftDeleteQuerySet):
    """QuerySet for AdditionalSignReal that loads the relations its saves read when soft deleting."""

    save_select_related = (
        "device_type",
        "parent__device_type",
        "signpost_real__device_type",
        "mount_real__mount_type",
    )


class Color(models.IntegerChoices):
    BLUE = 1, _("Blue")
    YELLOW = 2, _("Yellow")


class AbstractAdditionalSign(
    DeviceTypeRelationValidationMixin,
    BoundaryCheckedLocationMixin,
    SourceControlModel,
    SoftDeleteModel,
    UserControlModel,
    OwnedDeviceModel,
    ValidityPeriodModel,
    UUIDModel,
):
    DEVICE_TYPE_TARGET_MODEL = DeviceTypeTargetModel.ADDITIONAL_SIGN
    DEVICE_TYPE_ERROR_TARGET = "additional signs"

    device_type = models.ForeignKey(
        TrafficControlDeviceType,
        verbose_name=_("Device type"),
        null=False,
        blank=False,
        on_delete=models.PROTECT,
        limit_choices_to=Q(Q(target_model=None) | Q(target_model=DeviceTypeTargetModel.ADDITIONAL_SIGN)),
    )
    content_s = models.JSONField(
        verbose_name=_("Content"),
        blank=True,
        null=True,
        help_text=_("Additional sign content as JSON document"),
    )
    missing_content = models.BooleanField(
        _("Missing content"),
        default=False,
        help_text=_("Content (content_s) is not available although the device type content schema requires it."),
    )
    additional_information = models.TextField(
        _("Additional information"),
        blank=True,
        null=False,
        default="",
        help_text=_("Additional information related to this device."),
    )
    location = models.PointField(_("Location (3D)"), dim=3, srid=settings.SRID)
    height = models.IntegerField(
        _("Height"),
        blank=True,
        null=True,
        help_text=_("The height of the sign from the ground, measured from the bottom in centimeters."),
    )
    size = EnumField(
        Size,
        verbose_name=_("Size"),
        max_length=1,
        blank=True,
        null=True,
    )
    direction = models.IntegerField(
        direction_field_verbose_name,
        blank=True,
        null=True,
        help_text=direction_help_text,
    )
    reflection_class = EnumField(
        Reflection,
        verbose_name=_("Reflection"),
        max_length=2,
        blank=True,
        null=True,
    )
    surface_class = EnumField(
        Surface,
        verbose_name=_("Surface"),
        max_length=6,
        blank=True,
        null=True,
    )
    color = EnumIntegerField(
        Color,
        verbose_name=_("Color"),
        blank=True,
        null=True,
    )
    mount_type = models.ForeignKey(
        MountType,
        verbose_name=_("Mount type"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        help_text=_("Type of the mount this sign is attached to."),
    )
    road_name = models.CharField(
        _("Road name"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Name of the road this sign is installed at."),
    )
    lane_number = EnumField(
        LaneNumber,
        verbose_name=_("Lane number"),
        null=True,
        blank=True,
        help_text=_("Describes which lane of the road this sign affects."),
    )
    lane_type = EnumField(
        LaneType,
        verbose_name=_("Lane type"),
        null=True,
        blank=True,
        help_text=_("The type of lane which this sign affects."),
    )
    location_specifier = EnumIntegerField(
        LocationSpecifier,
        verbose_name=_("Location specifier"),
        blank=True,
        null=True,
        help_text=_("Specifies where the sign is in relation to the road."),
    )

    class Meta:
        abstract = True

    @requires_fields("content_s", "device_type", "device_type__content_schema")
    def get_content_s_rows(self):
        """Returns the content_s as a list of tuples ordered by propertyOrder in schema.
        Each tuple contains (title, value) where titles are localized according to the current active language.

        Defaults to an empty list if content_s is empty.
        """
        dt_schema = self.device_type.content_schema
        if not self.content_s or not dt_schema:
            return []

        lang = get_language()
        schema_properties = dt_schema.get("properties", {})

        # Build list of (propertyOrder, prop_name, value) for sorting
        rows_to_sort = []

        for prop, value in self.content_s.items():
            # Get property order from schema, default to a high number if not found
            property_order = schema_properties.get(prop, {}).get("propertyOrder", 999)
            rows_to_sort.append((property_order, prop, value))

        # Sort by propertyOrder (first element of tuple)
        rows_to_sort.sort(key=lambda x: x[0])

        # Build final list of (title, value) tuples
        content_s_rows = []
        unit = self.content_s.get("unit", None)

        for property_order_value, prop, value in rows_to_sort:
            # Skip unit property as it's combined with limit/distance
            if prop == "unit":
                continue

            # Get localized title, fallback to property name
            title = dt_schema.get("propertiesTitles", {}).get(lang, {}).get(prop, prop)

            # Special handling for limit/distance fields with units
            display_value = value
            if prop == "limit" and unit is not None:
                display_value = f"{value} {unit}"
            elif prop == "distance" and unit is not None:
                display_value = f"{value} {unit}"

            content_s_rows.append((title, display_value))

        return content_s_rows

    def _get_parent_validation_errors(self) -> dict:
        """Validate that a parent is set unless the device type is a ticket machine.

        A valid parent is the TrafficSign FK (``parent``), the SignpostPlan FK
        (``signpost_plan``) or the SignpostReal FK (``signpost_real``).

        Returns:
            dict: A ``{"parent": ValidationError}`` mapping, or an empty dict when valid.
        """
        device_type = self.get_device_type_or_none()
        if not device_type or device_type.code in TICKET_MACHINE_CODES:
            return {}

        has_parent = any(
            (
                hasattr(self, "parent") and bool(self.parent),
                hasattr(self, "signpost_plan") and bool(self.signpost_plan),
                hasattr(self, "signpost_real") and bool(self.signpost_real),
            )
        )
        if has_parent:
            return {}

        return {
            "parent": ValidationError(
                _(
                    "Parent is required for additional signs that are not ticket machines. "
                    "Set either parent (TrafficSign), signpost_plan, or signpost_real."
                ),
                code="parent_required",
            )
        }

    def clean(self) -> None:
        """Run model validation for structured content and parent requirements.

        Raises:
            ValidationError: If the structured content or the parent is invalid.
        """
        super().clean()

        validation_errors = get_structured_content_errors(
            self.content_s, self.get_device_type_or_none(), self.missing_content
        )
        validation_errors.update(self._get_parent_validation_errors())

        if validation_errors:
            raise ValidationError(validation_errors)

    @requires_fields("id")
    def __str__(self):
        return f"{self.__class__.__name__} {self.id}"


class AdditionalSignPlan(
    UpdatePlanLocationMixin,
    ReplaceableDevicePlanMixin,
    AbstractAdditionalSign,
):
    objects = AdditionalSignPlanQuerySet.as_manager()

    parent = models.ForeignKey(
        TrafficSignPlan,
        verbose_name=_("Parent Traffic Sign Plan"),
        on_delete=models.PROTECT,
        related_name="additional_signs",
        blank=True,
        null=True,
        help_text=_("The traffic sign to which this additional sign is associated."),
    )
    signpost_plan = models.ForeignKey(
        SignpostPlan,
        verbose_name=_("Parent Signpost Plan"),
        on_delete=models.PROTECT,
        related_name="additional_signs",
        blank=True,
        null=True,
        help_text=_("The signpost plan to which this additional sign is associated (set after signpost migration)."),
    )
    mount_plan = models.ForeignKey(
        MountPlan,
        verbose_name=_("Mount Plan"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Mount that this sign is mounted on."),
    )
    plan = models.ForeignKey(
        Plan,
        verbose_name=_("Plan"),
        on_delete=models.PROTECT,
        related_name="additional_sign_plans",
        blank=True,
        null=True,
        help_text=_("Plan which this Additional Sign Plan is a part of."),
    )

    class Meta:
        db_table = "additional_sign_plan"
        verbose_name = _("Additional Sign Plan")
        verbose_name_plural = _("Additional Sign Plans")
        constraints = [
            models.UniqueConstraint(
                fields=["source_name", "source_id"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_source_name_id",
            ),
        ]


class AdditionalSignPlanReplacement(models.Model):
    id = models.BigAutoField(primary_key=True)
    new = models.OneToOneField(
        AdditionalSignPlan,
        verbose_name=VERBOSE_NAME_NEW,
        unique=True,
        on_delete=models.CASCADE,
        related_name=REPLACEMENT_TO_OLD,
    )
    old = models.OneToOneField(
        AdditionalSignPlan,
        verbose_name=VERBOSE_NAME_OLD,
        unique=True,
        on_delete=models.CASCADE,
        related_name=REPLACEMENT_TO_NEW,
    )

    class Meta:
        db_table = "additional_sign_plan_replacement"
        verbose_name = _("Additional Sign Plan Replacement")
        verbose_name_plural = _("Additional Sign Plan Replacements")


class AdditionalSignReal(AbstractAdditionalSign, InstalledDeviceModel):
    objects = AdditionalSignRealQuerySet.as_manager()

    parent = models.ForeignKey(
        TrafficSignReal,
        verbose_name=_("Parent Traffic Sign Real"),
        on_delete=models.PROTECT,
        related_name="additional_signs",
        blank=True,
        null=True,
        help_text=_("The traffic sign to which this additional sign is associated."),
    )
    signpost_real = models.ForeignKey(
        SignpostReal,
        verbose_name=_("Parent Signpost Real"),
        on_delete=models.PROTECT,
        related_name="additional_signs",
        blank=True,
        null=True,
        help_text=_("The signpost real to which this additional sign is associated (set after signpost migration)."),
    )
    additional_sign_plan = models.ForeignKey(
        AdditionalSignPlan,
        verbose_name=_("Additional Sign Plan"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("The plan for this Additional Sign."),
    )
    mount_real = models.ForeignKey(
        MountReal,
        verbose_name=_("Mount Real"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Mount that this sign is mounted on."),
    )
    installation_id = models.CharField(
        _("Installation id"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("The id number of the installation record."),
    )
    installation_details = models.CharField(
        _("Installation details"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Additional details about the installation."),
    )
    installed_by = models.CharField(
        _("Installed by"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Name of the organization who installed this sign."),
    )
    manufacturer = models.CharField(
        _("Manufacturer"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Name of the organization that manufactured this sign."),
    )
    rfid = models.CharField(
        _("RFID"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("RFID tag of the sign (if any)."),
    )
    legacy_code = models.CharField(
        _("Legacy Traffic Sign Code"),
        max_length=32,
        blank=True,
        null=False,
        help_text=_("The sign type code of the sign in the old Finnish road traffic law."),
    )
    permit_decision_id = models.CharField(
        _("Permit decision id"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("The id number of the installation permit."),
    )
    operation = models.CharField(
        _("Operation"),
        max_length=64,
        blank=True,
        null=False,
        help_text=_("Maintenance operations done to the sign, e.g. washing, straightening or painting."),
    )
    scanned_at = models.DateTimeField(
        _("Scanned at"),
        blank=True,
        null=True,
        help_text=_("Date and time on which this sign was last scanned at."),
    )
    attachment_url = models.URLField(
        _("Attachment url"),
        max_length=500,
        blank=True,
        null=False,
        help_text=_("URL to a file attachment related to this sign."),
    )

    class Meta:
        db_table = "additional_sign_real"
        verbose_name = _("Additional Sign Real")
        verbose_name_plural = _("Additional Sign Reals")
        constraints = [
            models.UniqueConstraint(
                fields=["source_name", "source_id"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_source_name_id",
            ),
            models.UniqueConstraint(
                fields=["additional_sign_plan"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_additional_sign_plan_id",
            ),
        ]


class AdditionalSignRealOperation(OperationBase):
    operation_type = models.ForeignKey(
        OperationType,
        limit_choices_to={"additional_sign": True},
        verbose_name=_("operation type"),
        on_delete=models.PROTECT,
    )
    additional_sign_real = models.ForeignKey(
        AdditionalSignReal,
        verbose_name=_("additional sign real"),
        on_delete=models.PROTECT,
        related_name="operations",
    )

    class Meta:
        db_table = "additional_sign_real_operation"
        ordering = ["operation_date"]
        verbose_name = _("Additional sign real operation")
        verbose_name_plural = _("Additional sign real operations")


class AdditionalSignPlanFile(AbstractFileModel):
    file = models.FileField(_("File"), blank=False, null=False, upload_to="planfiles/additional_sign/")
    additional_sign_plan = models.ForeignKey(AdditionalSignPlan, on_delete=models.CASCADE, related_name="files")

    class Meta:
        db_table = "additional_sign_plan_file"
        verbose_name = _("Additional Sign Plan File")
        verbose_name_plural = _("Additional Sign Plan Files")


class AdditionalSignRealFile(AbstractFileModel):
    file = models.FileField(_("File"), blank=False, null=False, upload_to="realfiles/additional_sign/")
    additional_sign_real = models.ForeignKey(AdditionalSignReal, on_delete=models.CASCADE, related_name="files")

    class Meta:
        db_table = "additional_sign_real_file"
        verbose_name = _("Additional Sign Real File")
        verbose_name_plural = _("Additional Sign Real Files")
