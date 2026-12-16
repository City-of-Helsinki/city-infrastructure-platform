import uuid
from typing import Any

from django.conf import settings
from django.contrib.gis.db import models
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from enumfields import EnumIntegerField

from admin_helper.decorators import requires_fields
from traffic_control.geometry_utils import get_3d_geometry
from traffic_control.mixins.models import (
    AbstractFileModel,
    BoundaryCheckedLocationMixin,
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
)
from traffic_control.models.common import OperationBase, OperationType, VERBOSE_NAME_NEW, VERBOSE_NAME_OLD
from traffic_control.models.plan import Plan
from traffic_control.models.utils import order_queryset_by_z_coord_desc

# The mount type code that marks a mount as a portal. Mount types are rows in the database,
# so this code is the only way to recognize the portal one.
PORTAL_MOUNT_TYPE_CODE = "PORTAL"

# The names that select the fields of the portal type rule in save(update_fields=...).
PORTAL_TYPE_RULE_FIELDS = frozenset({"mount_type", "mount_type_id", "portal_type", "portal_type_id"})


class LocationSpecifier(models.IntegerChoices):
    RIGHT = 1, _("Right side")
    LEFT = 2, _("Left side")
    ABOVE = 3, _("Above")
    MIDDLE = 4, _("Middle")
    # number 5 is intentionally skipped
    # so the actual numeric values match to additional and traffic signs
    OUTSIDE = 6, _("Outside")


class MountType(models.Model):
    id = models.UUIDField(primary_key=True, unique=True, editable=False, default=uuid.uuid4)
    code = models.CharField(
        verbose_name=_("Code"),
        max_length=128,
        blank=False,
        null=False,
    )
    description = models.CharField(
        verbose_name=_("Description"),
        max_length=256,
        blank=False,
        null=False,
    )
    description_fi = models.CharField(
        verbose_name=_("Description (fi)"),
        max_length=256,
        blank=True,
        null=False,
    )
    description_sv = models.CharField(
        verbose_name=_("Description (sv)"),
        max_length=256,
        blank=True,
        null=False,
    )
    digiroad_code = models.IntegerField(
        verbose_name=_("Digiroad code"),
        blank=True,
        null=True,
    )
    digiroad_description = models.CharField(
        verbose_name=_("Digiroad description"),
        max_length=256,
        blank=True,
        null=False,
    )

    class Meta:
        db_table = "mount_type"
        verbose_name = _("Mount type")
        verbose_name_plural = _("Mount types")

    @requires_fields("code", "description")
    def __str__(self):
        return f"{self.description} ({self.code})"


class PortalType(models.Model):
    id = models.UUIDField(primary_key=True, unique=True, editable=False, default=uuid.uuid4)
    structure = models.CharField(_("Portal structure"), max_length=64, blank=False, null=False)
    build_type = models.CharField(_("Portal build type"), max_length=64, blank=False, null=False)
    model = models.CharField(_("Portal model"), max_length=64, blank=False, null=False)

    class Meta:
        db_table = "portal_type"
        verbose_name = _("Portal type")
        verbose_name_plural = _("Portal types")
        constraints = [
            models.UniqueConstraint(
                fields=["structure", "build_type", "model"],
                name="%(app_label)s_%(class)s_unique_structure_build_type_model",
            ),
        ]

    @requires_fields("build_type", "model", "structure")
    def __str__(self):
        return "%s - %s - %s" % (self.structure, self.build_type, self.model)


class AbstractMount(
    BoundaryCheckedLocationMixin, SourceControlModel, SoftDeleteModel, UserControlModel, OwnedDeviceModel, UUIDModel
):
    location = models.GeometryField(_("Location (3D)"), dim=3, srid=settings.SRID)
    height = models.DecimalField(
        _("Height"),
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("The height of the mount from the ground, measured from the top in centimeters."),
    )
    mount_type = models.ForeignKey(
        MountType,
        verbose_name=_("Mount type"),
        blank=True,
        null=True,
        on_delete=models.PROTECT,
    )
    base = models.CharField(verbose_name=_("Base"), max_length=128, blank=True, null=False)
    portal_type = models.ForeignKey(
        PortalType,
        verbose_name=_("Portal type"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("Id number of the portal type in the portal_type table."),
    )
    material = models.CharField(
        _("Material"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Describes the material that the mount is made of."),
    )
    txt = models.CharField(
        _("Txt"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Text written on the mount."),
    )
    electric_accountable = models.CharField(
        _("Electric accountable"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("The entity responsible for the mount (if electric)."),
    )
    is_foldable = models.BooleanField(
        _("Is foldable"),
        blank=True,
        null=True,
    )
    cross_bar_length = models.DecimalField(
        _("Cross bar length"),
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("Length of the cross bar for this mount in centimeters."),
    )

    road_name = models.CharField(
        _("Road name"),
        max_length=254,
        blank=True,
        null=False,
        help_text=_("Name of the road this mount is installed at."),
    )

    location_specifier = EnumIntegerField(
        LocationSpecifier,
        verbose_name=_("Location specifier"),
        blank=True,
        null=True,
        help_text=_("Specifies where the mount is in relation to the road."),
    )

    class Meta:
        abstract = True

    @requires_fields("id", "mount_type")
    def __str__(self):
        return f"{self.id} {self.mount_type}"

    @property
    def centroid_location(self):
        """This always forces 3d geometry"""
        return get_3d_geometry(self.location.centroid, 0.0)

    def is_portal(self) -> bool:
        """Check whether the mount type of this mount is the portal one.

        Returns:
            bool: True when the mount has a mount type with the portal code.
        """
        return self.mount_type_id is not None and self.mount_type.code == PORTAL_MOUNT_TYPE_CODE

    def validate_portal_type(self) -> None:
        """Validate that only a portal mount has a portal type.

        The rule is enforced both in ``clean()``, so that the Django admin renders it as an
        inline field error, and in ``save()``, so that code paths which never call
        ``full_clean()`` (REST API serializers, the admin import, ``objects.create()``) keep the guard.
        Bulk writes such as ``bulk_update()`` and ``update()`` skip both, as in the StreetScan importers.

        Raises:
            ValidationError: If a portal type is set and the mount type is missing or not the
                portal one, keyed to the ``portal_type`` field so that it is rendered inline in forms.
        """
        if self.portal_type_id is not None and not self.is_portal():
            raise ValidationError(
                {
                    "portal_type": ValidationError(
                        _("Portal type can only be set when the mount type is Portal."),
                        code="portal_type_not_allowed",
                    )
                }
            )

    def clean(self) -> None:
        """Run model validation, including the portal type check."""
        super().clean()
        self.validate_portal_type()

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the instance after validating the portal type.

        A save that is limited with ``update_fields`` to other fields cannot change the outcome of the
        rule, so it is not validated. This keeps a mount that already breaks the rule soft deletable.

        Args:
            *args (Any): Positional arguments forwarded to the parent save().
            **kwargs (Any): Keyword arguments forwarded to the parent save().
        """
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            # Read the names once, as an iterator would be empty by the time Django reads it
            update_fields = kwargs["update_fields"] = frozenset(update_fields)
        if update_fields is None or PORTAL_TYPE_RULE_FIELDS.intersection(update_fields):
            self.validate_portal_type()
        super().save(*args, **kwargs)

    def soft_delete(self, user: object) -> None:
        """Soft delete the mount, also when it breaks the portal type rule.

        Only the soft delete fields and ``updated_at`` are saved, so the portal type is not validated.
        A mount that already breaks the rule could otherwise not be deleted without fixing it first.

        Args:
            user (object): The user who soft deletes the mount.
        """
        self.is_active = False
        self.deleted_at = timezone.now()
        self.deleted_by = user
        self.save(update_fields=["is_active", "deleted_at", "deleted_by", "updated_at"])


class MountPlan(UpdatePlanLocationMixin, ReplaceableDevicePlanMixin, AbstractMount):
    plan = models.ForeignKey(
        Plan,
        verbose_name=_("Plan"),
        on_delete=models.PROTECT,
        related_name="mount_plans",
        blank=True,
        null=True,
        help_text=_("Plan which this mount plan is a part of."),
    )

    class Meta:
        db_table = "mount_plan"
        verbose_name = _("Mount Plan")
        verbose_name_plural = _("Mount Plans")
        constraints = [
            models.UniqueConstraint(
                fields=["source_name", "source_id"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_source_name_id",
            ),
        ]


class MountPlanReplacement(models.Model):
    id = models.BigAutoField(primary_key=True)
    new = models.OneToOneField(
        MountPlan,
        verbose_name=VERBOSE_NAME_NEW,
        unique=True,
        on_delete=models.CASCADE,
        related_name=REPLACEMENT_TO_OLD,
    )
    old = models.OneToOneField(
        MountPlan,
        verbose_name=VERBOSE_NAME_OLD,
        unique=True,
        on_delete=models.CASCADE,
        related_name=REPLACEMENT_TO_NEW,
    )

    class Meta:
        db_table = "mount_plan_replacement"
        verbose_name = _("Mount Plan Replacement")
        verbose_name_plural = _("Mount Plan Replacements")


class MountReal(AbstractMount, InstalledDeviceModel):
    mount_plan = models.ForeignKey(
        MountPlan,
        verbose_name=_("Mount Plan"),
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        help_text=_("The plan for this mount."),
    )
    inspected_at = models.DateTimeField(
        _("Inspected at"),
        blank=True,
        null=True,
        help_text=_("Date and time on which this mount was last inspected at."),
    )
    diameter = models.DecimalField(
        _("Diameter"),
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("Diameter of the mount in centimeters."),
    )

    scanned_at = models.DateTimeField(
        _("Scanned at"),
        blank=True,
        null=True,
        help_text=_("Date and time on which this mount was last scanned at."),
    )

    attachment_url = models.URLField(
        _("Attachment url"),
        max_length=500,
        blank=True,
        null=False,
        help_text=_("URL to a file attachment related to this mount."),
    )

    class Meta:
        db_table = "mount_real"
        verbose_name = _("Mount Real")
        verbose_name_plural = _("Mount Reals")
        constraints = [
            models.UniqueConstraint(
                fields=["source_name", "source_id"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_source_name_id",
            ),
            models.UniqueConstraint(
                fields=["mount_plan"],
                condition=models.Q(is_active=True),
                name="%(app_label)s_%(class)s_unique_mount_plan_id",
            ),
        ]

    @property
    def ordered_traffic_signs(self):
        """traffic sign reals ordered by z coordinate from top down"""
        # NOTE (thiago) 2026-04-20
        # Check first for the presence of an annotated prefetched & ordered field to avoid hitting the filter + ordering
        # query repeatedly in our REST API endpoint
        if hasattr(self, "prefetched_active_trafficsignreal_set"):
            return self.prefetched_active_trafficsignreal_set
        qs = self.trafficsignreal_set.active()
        return order_queryset_by_z_coord_desc(qs)


class MountRealOperation(OperationBase):
    operation_type = models.ForeignKey(
        OperationType,
        limit_choices_to={"mount": True},
        verbose_name=_("operation type"),
        on_delete=models.PROTECT,
    )
    mount_real = models.ForeignKey(
        MountReal,
        verbose_name=_("mount real"),
        on_delete=models.PROTECT,
        related_name="operations",
    )

    class Meta:
        db_table = "mount_real_operation"
        ordering = ["operation_date"]
        verbose_name = _("Mount real operation")
        verbose_name_plural = _("Mount real operations")


class MountPlanFile(AbstractFileModel):
    file = models.FileField(_("File"), blank=False, null=False, upload_to="planfiles/mount/")
    mount_plan = models.ForeignKey(MountPlan, on_delete=models.CASCADE, related_name="files")

    class Meta:
        db_table = "mount_plan_file"
        verbose_name = _("Mount Plan File")
        verbose_name_plural = _("Mount Plan Files")


class MountRealFile(AbstractFileModel):
    file = models.FileField(_("File"), blank=False, null=False, upload_to="realfiles/mount/")
    mount_real = models.ForeignKey(MountReal, on_delete=models.CASCADE, related_name="files")

    class Meta:
        db_table = "mount_real_file"
        verbose_name = _("Mount Real File")
        verbose_name_plural = _("Mount Real Files")
