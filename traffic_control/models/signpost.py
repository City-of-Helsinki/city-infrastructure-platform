from django.conf import settings
from django.contrib.gis.db import models
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from enumfields import EnumField, EnumIntegerField

from admin_helper.decorators import requires_fields
from traffic_control.common_strings import direction_field_verbose_name, direction_help_text
from traffic_control.enums import DeviceTypeTargetModel, LaneNumber, LaneType, Reflection, Size
from traffic_control.mixins.models import (
    AbstractFileModel,
    BoundaryCheckedLocationMixin,
    DecimalValueFromDeviceTypeMixin,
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
from traffic_control.models.mount import MountPlan, MountReal
from traffic_control.models.plan import Plan
from traffic_control.models.traffic_sign import LocationSpecifier
from traffic_control.models.utils import SoftDeleteQuerySet


class SignpostPlanQuerySet(SoftDeleteQuerySet):
    """QuerySet for SignpostPlan that cascades soft-delete to additional signs."""

    save_select_related = ("device_type", "plan", "parent__device_type", "mount_plan__mount_type")

    def soft_delete(self, user: object) -> None:
        """Soft-delete signpost plans and cascade to linked additional sign plans.

        Args:
            user: The user performing the soft-delete.
        """
        from traffic_control.models.additional_sign import AdditionalSignPlan

        # Read the ids now. Callers such as the admin changelist pass a queryset filtered on is_active=True,
        # which stops matching these rows once they are soft deleted.
        additional_sign_ids = list(
            AdditionalSignPlan.objects.filter(signpost_plan__in=self).active().values_list("pk", flat=True)
        )
        super().soft_delete(user)
        AdditionalSignPlan.objects.filter(pk__in=additional_sign_ids).soft_delete(user)


class SignpostRealQuerySet(SoftDeleteQuerySet):
    """QuerySet for SignpostReal that cascades soft-delete to additional signs."""

    save_select_related = ("device_type", "parent__device_type", "mount_real__mount_type")

    def soft_delete(self, user: object) -> None:
        """Soft-delete signpost reals and cascade to linked additional sign reals.

        Args:
            user: The user performing the soft-delete.
        """
        from traffic_control.models.additional_sign import AdditionalSignReal

        # Read the ids now. Callers such as the admin changelist pass a queryset filtered on is_active=True,
        # which stops matching these rows once they are soft deleted.
        additional_sign_ids = list(
            AdditionalSignReal.objects.filter(signpost_real__in=self).active().values_list("pk", flat=True)
        )
        super().soft_delete(user)
        AdditionalSignReal.objects.filter(pk__in=additional_sign_ids).soft_delete(user)


class AbstractSignpost(
    DeviceTypeRelationValidationMixin,
    BoundaryCheckedLocationMixin,
    SourceControlModel,
    SoftDeleteModel,
    UserControlModel,
    OwnedDeviceModel,
    UUIDModel,
    ValidityPeriodModel,
):
    DEVICE_TYPE_TARGET_MODEL = DeviceTypeTargetModel.SIGNPOST
    DEVICE_TYPE_ERROR_TARGET = "signposts"

    location = models.PointField(_("Location (3D)"), dim=3, srid=settings.SRID)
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
    direction = models.IntegerField(
        direction_field_verbose_name,
        blank=True,
        null=True,
        help_text=direction_help_text,
    )
    height = models.DecimalField(
        _("Height"),
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("The height of the sign from the ground, measured from the bottom in centimeters."),
    )
    mount_type = models.ForeignKey(
        "MountType",
        verbose_name=_("Mount type"),
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        help_text=_("Type of the mount this sign is attached to."),
    )
    device_type = models.ForeignKey(
        TrafficControlDeviceType,
        verbose_name=_("Device type"),
        null=False,
        blank=False,
        on_delete=models.PROTECT,
        limit_choices_to=Q(Q(target_model=None) | Q(target_model=DeviceTypeTargetModel.SIGNPOST)),
        help_text=_("Type of the device from Helsinki Design Manual."),
    )
    value = models.DecimalField(
        _("Signpost value"),
        max_digits=10,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("Numeric value on the sign."),
    )
    txt = models.CharField(
        _("Signpost txt"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Text written on the device."),
    )
    size = EnumField(
        Size,
        verbose_name=_("Size"),
        max_length=1,
        blank=True,
        null=True,
    )
    reflection_class = EnumField(
        Reflection,
        verbose_name=_("Reflection"),
        max_length=2,
        blank=True,
        null=True,
    )
    attachment_class = models.CharField(
        _("Attachment class"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_(
            "The attachment class of the sign according to the standard SFS-EN 12899-1."
            "The possible values are P1, P2 and P3."
        ),
    )
    target_id = models.CharField(
        _("Target ID"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("The id number of the target the sign is guiding to (if available)."),
    )
    target_txt = models.CharField(
        _("Target txt"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Free-form text description of the target the sign is guiding to, if the target has no id number."),
    )
    electric_maintainer = models.CharField(
        _("Electric maintainer"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Organization in charge of electric maintenance of the device."),
    )
    location_specifier = EnumIntegerField(
        LocationSpecifier,
        verbose_name=_("Location specifier"),
        blank=True,
        null=True,
        help_text=_("Specifies where the sign is in relation to the road."),
    )
    double_sided = models.BooleanField(
        _("Double sided"),
        default=False,
        help_text=_("Indicates if this object is double sided"),
    )

    class Meta:
        abstract = True

    @requires_fields("device_type", "id", "txt")
    def __str__(self):
        return f"{self.id} {self.device_type} {self.txt}"


class SignpostPlan(
    DecimalValueFromDeviceTypeMixin,
    UpdatePlanLocationMixin,
    ReplaceableDevicePlanMixin,
    AbstractSignpost,
):
    objects = SignpostPlanQuerySet.as_manager()

    mount_plan = models.ForeignKey(
        MountPlan,
        verbose_name=_("Mount Plan"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Mount that this sign is mounted on."),
    )
    parent = models.ForeignKey(
        "self",
        verbose_name=_("Parent Signpost Plan"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Signpost inside which this device is located."),
    )
    plan = models.ForeignKey(
        Plan,
        verbose_name=_("Plan"),
        on_delete=models.PROTECT,
        related_name="signpost_plans",
        blank=True,
        null=True,
        help_text=_("Plan which this signpost plan is a part of."),
    )

    class Meta:
        db_table = "signpost_plan"
        verbose_name = _("Signpost Plan")
        verbose_name_plural = _("Signpost Plans")
        constraints = [
            models.UniqueConstraint(
                fields=["source_name", "source_id"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_source_name_id",
            ),
        ]

    @transaction.atomic
    def soft_delete(self, user: object) -> None:
        """Soft-delete this signpost plan and cascade to linked additional sign plans.

        Args:
            user: The user performing the soft-delete.
        """
        super().soft_delete(user)
        self.additional_signs.active().soft_delete(user)


class SignpostPlanReplacement(models.Model):
    id = models.BigAutoField(primary_key=True)
    new = models.OneToOneField(
        SignpostPlan,
        verbose_name=VERBOSE_NAME_NEW,
        unique=True,
        on_delete=models.CASCADE,
        related_name=REPLACEMENT_TO_OLD,
    )
    old = models.OneToOneField(
        SignpostPlan,
        verbose_name=VERBOSE_NAME_OLD,
        unique=True,
        on_delete=models.CASCADE,
        related_name=REPLACEMENT_TO_NEW,
    )

    class Meta:
        db_table = "signpost_plan_replacement"
        verbose_name = _("Signpost Plan Replacement")
        verbose_name_plural = _("Signpost Plan Replacements")


class SignpostReal(DecimalValueFromDeviceTypeMixin, AbstractSignpost, InstalledDeviceModel):
    objects = SignpostRealQuerySet.as_manager()

    signpost_plan = models.ForeignKey(
        SignpostPlan,
        verbose_name=_("Signpost Plan"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("The plan for this signpost."),
    )
    parent = models.ForeignKey(
        "self",
        verbose_name=_("Parent Signpost Real"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Signpost inside which this device is located."),
    )
    mount_real = models.ForeignKey(
        MountReal,
        verbose_name=_("Mount Real"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Mount that this sign is mounted on."),
    )
    material = models.CharField(
        _("Material"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Describes the material that the device is made of."),
    )
    organization = models.CharField(
        _("Organization"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("The organization that installed the signpost."),
    )
    manufacturer = models.CharField(
        _("Manufacturer"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Name of the organization that manufactured this device."),
    )

    scanned_at = models.DateTimeField(
        _("Scanned at"),
        blank=True,
        null=True,
        help_text=_("Date and time on which this signpost was last scanned at."),
    )
    attachment_url = models.CharField(
        _("Attachment URL"),
        max_length=500,
        blank=True,
        null=False,
        help_text=_("URL of the attachment associated with this signpost."),
    )

    class Meta:
        db_table = "signpost_real"
        verbose_name = _("Signpost Real")
        verbose_name_plural = _("Signpost Reals")
        constraints = [
            models.UniqueConstraint(
                fields=["source_name", "source_id"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_source_name_id",
            ),
            models.UniqueConstraint(
                fields=["signpost_plan"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_signpost_plan_id",
            ),
        ]

    @transaction.atomic
    def soft_delete(self, user: object) -> None:
        """Soft-delete this signpost real and cascade to linked additional sign reals.

        Args:
            user: The user performing the soft-delete.
        """
        super().soft_delete(user)
        self.additional_signs.active().soft_delete(user)


class SignpostRealOperation(OperationBase):
    operation_type = models.ForeignKey(
        OperationType,
        limit_choices_to={"signpost": True},
        verbose_name=_("operation type"),
        on_delete=models.PROTECT,
    )
    signpost_real = models.ForeignKey(
        SignpostReal,
        verbose_name=_("signpost real"),
        on_delete=models.PROTECT,
        related_name="operations",
    )

    class Meta:
        db_table = "signpost_real_operation"
        ordering = ["operation_date"]
        verbose_name = _("Signpost real operation")
        verbose_name_plural = _("Signpost real operations")


class SignpostPlanFile(AbstractFileModel):
    file = models.FileField(_("File"), blank=False, null=False, upload_to="planfiles/signpost/")
    signpost_plan = models.ForeignKey(SignpostPlan, on_delete=models.CASCADE, related_name="files")

    class Meta:
        db_table = "signpost_plan_file"
        verbose_name = _("Signpost Plan File")
        verbose_name_plural = _("Signpost Plan Files")


class SignpostRealFile(AbstractFileModel):
    file = models.FileField(_("File"), blank=False, null=False, upload_to="realfiles/signpost/")
    signpost_real = models.ForeignKey(SignpostReal, on_delete=models.CASCADE, related_name="files")

    class Meta:
        db_table = "signpost_real_file"
        verbose_name = _("Signpost Real File")
        verbose_name_plural = _("Signpost Real Files")
