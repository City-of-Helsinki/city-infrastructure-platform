from typing import Any

from django.contrib.admin import (
    ChoicesFieldListFilter,
    EmptyFieldListFilter,
    RelatedOnlyFieldListFilter,
    SimpleListFilter,
)
from django.contrib.gis import admin
from django.db import models
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from guardian.admin import GuardedModelAdmin
from rangefilter.filters import DateRangeFilterBuilder

from traffic_control.admin.admin_filters import as_dropdown, HeightFilter
from traffic_control.admin.audit_log import AuditLogHistoryAdmin
from traffic_control.admin.common import (
    PlanReplacementListFilterMixin,
    ReadOnlyDeviceInlineBase,
    ReplacedByInline,
    ReplacesInline,
    TrafficControlOperationInlineBase,
)
from traffic_control.admin.traffic_sign import OrderedTrafficSignRealInline
from traffic_control.admin.utils import (
    AdminFieldInitialValuesMixin,
    DeviceComparisonAdminMixin,
)
from traffic_control.enums import Condition, InstallationStatus
from traffic_control.forms import (
    AdminFileWidgetWithProxy,
    CityInfraFileUploadFormset,
    MountPlanModelForm,
    MountRealModelForm,
)
from traffic_control.mixins import (
    EnumChoiceValueDisplayAdminMixin,
    Geometry3DFieldAdminMixin,
    PreviewDeviceTypeRelationMixin,
    SoftDeleteAdminMixin,
    UpdatePlanLocationAdminMixin,
    UploadsFileProxyMixin,
    UserStampedAdminMixin,
    UserStampedInlineAdminMixin,
)
from traffic_control.models import (
    MountPlan,
    MountPlanFile,
    MountPlanReplacement,
    MountReal,
    MountRealFile,
    MountType,
    PortalType,
    TrafficSignPlan,
)
from traffic_control.resources.common import CustomImportExportActionModelAdmin
from traffic_control.resources.mount import MountPlanResource, MountPlanToRealTemplateResource, MountRealResource
from traffic_control.services.mount import mount_plan_signs_by_height, MountPlanSign

__all__ = (
    "MountPlanAdmin",
    "MountPlanFileInline",
    "MountRealAdmin",
    "MountRealFileInline",
    "PortalTypeAdmin",
)

from traffic_control.models.mount import MountRealOperation


@admin.register(MountPlanFile)
class MountPlanFileAdmin(GuardedModelAdmin, UploadsFileProxyMixin):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    list_display = ("id", "file_proxy", "is_public")
    raw_id_fields = ("mount_plan",)


@admin.register(MountRealFile)
class MountRealFileAdmin(GuardedModelAdmin, UploadsFileProxyMixin):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    list_display = ("id", "file_proxy", "is_public")
    raw_id_fields = ("mount_real",)


class MountPlanFileInline(admin.TabularInline):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    model = MountPlanFile
    formset = CityInfraFileUploadFormset


class MountRealInline(ReadOnlyDeviceInlineBase):
    model = MountReal
    verbose_name = _("Mount Real")
    verbose_name_plural = _("Mount Reals")
    identity_fields = ("mount_type",)
    related_fields = ("mount_type",)


class MountPlanReplacesInline(ReplacesInline):
    model = MountPlanReplacement


class MountPlanReplacedByInline(ReplacedByInline):
    model = MountPlanReplacement


class MountPlanReplacementListFilter(PlanReplacementListFilterMixin, SimpleListFilter):
    plan_model = MountPlan


SIGNS_BY_HEIGHT_TEMPLATE = "admin/traffic_control/mountplan/signs_by_height.html"


def _sign_headers() -> list[str]:
    """Returns the column headers of the mount plan's sign table.

    Returns:
        list[str]: The translated column headers.
    """
    field = TrafficSignPlan._meta.get_field
    return [
        _("UUID"),
        _("Type"),
        *(field(name).verbose_name for name in ("device_type", "height", "lifecycle", "is_active", "deleted_at")),
    ]


def _sign_row(sign: MountPlanSign) -> dict[str, Any]:
    """Builds one row of the mount plan's sign table.

    Args:
        sign (MountPlanSign): The traffic sign plan or additional sign plan.

    Returns:
        dict[str, Any]: The values shown in the row.
    """
    meta = sign._meta
    return {
        "id": sign.pk,
        "url": reverse(f"admin:{meta.app_label}_{meta.model_name}_change", args=[sign.pk]),
        "type": meta.verbose_name,
        "device_type_preview": PreviewDeviceTypeRelationMixin.device_type_preview(sign),
        "height": sign.height,
        "lifecycle": sign.lifecycle,
        "is_active": sign.is_active,
        "deleted_at": sign.deleted_at,
    }


@admin.register(MountPlan)
class MountPlanAdmin(
    EnumChoiceValueDisplayAdminMixin,
    SoftDeleteAdminMixin,
    UserStampedAdminMixin,
    Geometry3DFieldAdminMixin,
    AdminFieldInitialValuesMixin,
    UpdatePlanLocationAdminMixin,
    admin.GISModelAdmin,
    AuditLogHistoryAdmin,
    CustomImportExportActionModelAdmin,
):
    resource_classes = (
        MountPlanResource,
        MountPlanToRealTemplateResource,
    )
    form = MountPlanModelForm
    fieldsets = (
        (
            _("General information"),
            {
                "fields": (
                    "owner",
                    "electric_accountable",
                    "txt",
                    "source_id",
                    "source_name",
                )
            },
        ),
        (
            _("Location information"),
            {"fields": ("location", "z_coord", "location_ewkt", "road_name", "location_specifier")},
        ),
        (
            _("Physical properties"),
            {
                "fields": (
                    "mount_type",
                    "portal_type",
                    "base",
                    "material",
                    "height",
                    "cross_bar_length",
                    "is_foldable",
                )
            },
        ),
        (_("Related models"), {"fields": ("plan",)}),
        (_("Traffic sign plans and additional sign plans"), {"fields": ("signs_by_height",)}),
        (
            _("Validity"),
            {"fields": ("lifecycle",)},
        ),
        (
            _("Metadata"),
            {"fields": ("created_at", "updated_at", "created_by", "updated_by", "is_active")},
        ),
    )
    list_display = (
        "id",
        "plan",
        "mount_type",
        "lifecycle",
        "txt",
        "location",
        "is_replaced_as_str",
    )
    list_filter = SoftDeleteAdminMixin.list_filter + [
        ("plan", as_dropdown(EmptyFieldListFilter)),
        ("mount_type", as_dropdown(RelatedOnlyFieldListFilter)),
        ("lifecycle", as_dropdown(ChoicesFieldListFilter)),
        ("owner", as_dropdown(RelatedOnlyFieldListFilter)),
        as_dropdown(MountPlanReplacementListFilter),
        ("mount_type", as_dropdown(RelatedOnlyFieldListFilter)),
        as_dropdown(HeightFilter),
        ("created_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("updated_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("created_at", DateRangeFilterBuilder()),
        ("updated_at", DateRangeFilterBuilder()),
    ]
    search_fields = (
        "id",
        "mount_type__code",
        "plan__id",
        "plan__name",
        "road_name",
        "source_name",
    )
    readonly_fields = (
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "is_active",
        "signs_by_height",
    )
    raw_id_fields = ("plan",)
    ordering = ("-created_at",)
    inlines = (
        MountRealInline,
        MountPlanFileInline,
        MountPlanReplacesInline,
        MountPlanReplacedByInline,
    )
    initial_values = {}

    @admin.display(description=_("Traffic sign plans and additional sign plans"))
    def signs_by_height(self, obj: MountPlan | None) -> str:
        """Renders the traffic sign plans and additional sign plans on the mount plan, top to bottom.

        Args:
            obj (MountPlan | None): The mount plan being edited, or None on the add page.

        Returns:
            str: The rendered table, or "-" for a mount plan that is not saved yet.
        """
        if obj is None or not obj.pk:
            return "-"
        rows = [_sign_row(sign) for sign in mount_plan_signs_by_height(obj)]
        return render_to_string(SIGNS_BY_HEIGHT_TEMPLATE, {"headers": _sign_headers(), "rows": rows})

    # Generated for MountPlanAdmin at 2026-02-19 14:44:10+00:00
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        resolver_match = getattr(request, "resolver_match", None)
        if not resolver_match or not resolver_match.url_name:
            return qs

        if resolver_match.url_name.endswith("_changelist"):
            return qs.select_related(
                "mount_type",  # n:1 relation in list_display, list_display (via MountType.__str__) # noqa: E501
                "plan",  # n:1 relation in list_display, list_display (via Plan.__str__) # noqa: E501
                "replacement_to_new",  # 1:1 relation in list_display (via is_replaced_as_str) # noqa: E501
            )
        elif resolver_match.url_name.endswith("_change"):
            return qs.select_related(
                "created_by",  # n:1 relation in fieldsets, readonly_fields, readonly_fields (via User.__str__) # noqa: E501
                "mount_type",  # n:1 relation in fieldsets, fieldsets (via MountType.__str__) # noqa: E501
                "owner",  # n:1 relation in fieldsets, fieldsets (via Owner.__str__) # noqa: E501
                "plan",  # n:1 relation in fieldsets, fieldsets (via Plan.__str__) # noqa: E501
                "portal_type",  # n:1 relation in fieldsets, fieldsets (via PortalType.__str__) # noqa: E501
                "updated_by",  # n:1 relation in fieldsets, readonly_fields # noqa: E501
            )

        return qs


class MountRealFileInline(admin.TabularInline):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    model = MountRealFile
    formset = CityInfraFileUploadFormset


class MountRealOperationInline(TrafficControlOperationInlineBase):
    model = MountRealOperation


@admin.register(MountReal)
class MountRealAdmin(
    DeviceComparisonAdminMixin,
    EnumChoiceValueDisplayAdminMixin,
    SoftDeleteAdminMixin,
    UserStampedAdminMixin,
    UserStampedInlineAdminMixin,
    Geometry3DFieldAdminMixin,
    AdminFieldInitialValuesMixin,
    admin.GISModelAdmin,
    AuditLogHistoryAdmin,
    CustomImportExportActionModelAdmin,
):
    plan_model_field_name = "mount_plan"
    resource_classes = (MountRealResource,)
    form = MountRealModelForm
    fieldsets = (
        (
            _("General information"),
            {
                "fields": (
                    "owner",
                    "electric_accountable",
                    "inspected_at",
                    "txt",
                    "source_id",
                    "source_name",
                    "attachment_url",
                )
            },
        ),
        (_("Location information"), {"fields": ("location", "z_coord", "location_ewkt", "location_specifier")}),
        (
            _("Physical properties"),
            {
                "fields": (
                    "mount_type",
                    "portal_type",
                    "base",
                    "material",
                    "height",
                    "cross_bar_length",
                    "diameter",
                    "is_foldable",
                    "condition",
                )
            },
        ),
        (_("Related models"), {"fields": ("mount_plan",)}),
        (
            _("Installation information"),
            {"fields": ("installation_date", "installation_status")},
        ),
        (
            _("Validity"),
            {"fields": ("lifecycle",)},
        ),
        (
            _("Metadata"),
            {"fields": ("created_at", "updated_at", "created_by", "updated_by", "is_active")},
        ),
    )
    list_display = (
        "id",
        "mount_type",
        "lifecycle",
        "location",
        "attachment_url",
    )
    list_filter = SoftDeleteAdminMixin.list_filter + [
        ("mount_plan", as_dropdown(EmptyFieldListFilter)),
        ("mount_type", as_dropdown(RelatedOnlyFieldListFilter)),
        ("lifecycle", as_dropdown(ChoicesFieldListFilter)),
        ("owner", as_dropdown(RelatedOnlyFieldListFilter)),
        ("mount_type", as_dropdown(RelatedOnlyFieldListFilter)),
        as_dropdown(HeightFilter),
        ("condition", as_dropdown(ChoicesFieldListFilter)),
        ("created_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("updated_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("created_at", DateRangeFilterBuilder()),
        ("updated_at", DateRangeFilterBuilder()),
    ]
    search_fields = ("id",)
    readonly_fields = (
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "is_active",
    )
    raw_id_fields = ("mount_plan",)
    ordering = ("-created_at",)
    inlines = (
        MountRealFileInline,
        OrderedTrafficSignRealInline,
        MountRealOperationInline,
    )
    initial_values = {
        "installation_status": InstallationStatus.IN_USE,
        "condition": Condition.VERY_GOOD,
    }

    # Generated for MountRealAdmin at 2026-02-18 11:57:40+00:00
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        resolver_match = getattr(request, "resolver_match", None)
        if not resolver_match or not resolver_match.url_name:
            return qs

        if resolver_match.url_name.endswith("_changelist"):
            return qs.select_related(
                "mount_type",  # n:1 relation in list_display, list_display (via MountType.__str__) # noqa: E501
            )
        elif resolver_match.url_name.endswith("_change"):
            return qs.select_related(
                "created_by",  # n:1 relation in fieldsets, readonly_fields, readonly_fields (via User.__str__) # noqa: E501
                "mount_plan",  # n:1 relation in fieldsets, fieldsets (via MountPlan.__str__) # noqa: E501
                "mount_plan__mount_type",  # n:1 relation chain in fieldsets (via MountPlan.__str__) # noqa: E501
                "mount_type",  # n:1 relation in fieldsets, fieldsets (via MountType.__str__) # noqa: E501
                "owner",  # n:1 relation in fieldsets, fieldsets (via Owner.__str__) # noqa: E501
                "portal_type",  # n:1 relation in fieldsets, fieldsets (via PortalType.__str__) # noqa: E501
                "updated_by",  # n:1 relation in fieldsets, readonly_fields # noqa: E501
            )

        return qs


@admin.register(MountType)
class MountTypeAdmin(AuditLogHistoryAdmin):
    list_display = (
        "code",
        "description",
        "description_fi",
        "description_sv",
        "digiroad_code",
        "digiroad_description",
    )
    ordering = ("code", "description")


@admin.register(PortalType)
class PortalTypeAdmin(AuditLogHistoryAdmin):
    list_display = (
        "structure",
        "build_type",
        "model",
    )
    ordering = ("structure", "build_type", "model")
    actions = None
