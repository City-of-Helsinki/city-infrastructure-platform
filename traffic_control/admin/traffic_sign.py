from django.contrib.admin import (
    ChoicesFieldListFilter,
    EmptyFieldListFilter,
    RelatedOnlyFieldListFilter,
    SimpleListFilter,
)
from django.contrib.gis import admin
from django.db import models
from django.db.models import Count, Exists, OuterRef, QuerySet
from django.http import HttpRequest
from django.urls import path
from django.utils.translation import gettext_lazy as _
from guardian.admin import GuardedModelAdmin
from rangefilter.filters import DateRangeFilterBuilder

from admin_helper.decorators import requires_annotation
from traffic_control.admin.additional_sign import AdditionalSignPlanInline, AdditionalSignRealInline
from traffic_control.admin.admin_filters import as_dropdown, DeviceTypeTagFilter, HeightFilter
from traffic_control.admin.audit_log import AuditLogHistoryAdmin
from traffic_control.admin.common import (
    DeviceTypeSignTypeListFilter,
    DeviceTypeTargetModelFilter,
    OperationalAreaListFilter,
    PlanReplacementListFilterMixin,
    ReadOnlyDeviceTypeInlineBase,
    ReplacedByInline,
    ReplacesInline,
    TrafficControlOperationInlineBase,
    TrafficSignTypeCodeFilter,
)
from traffic_control.admin.device_type_devices import DeviceTypeDevicesAdminMixin
from traffic_control.admin.utils import (
    AdminFieldInitialValuesMixin,
    DeviceComparisonAdminMixin,
)
from traffic_control.admin.views import DeviceTypeAutocompleteJsonView
from traffic_control.enums import (
    Condition,
    InstallationStatus,
    LaneNumber,
    LaneType,
    Reflection,
    Size,
    Surface,
)
from traffic_control.forms import (
    AdminFileWidgetWithProxy,
    CityInfraFileUploadFormset,
    TrafficControlDeviceTypeForm,
    TrafficControlDeviceTypeIconForm,
    TrafficControlDeviceTypeTagForm,
    TrafficSignPlanModelForm,
    TrafficSignRealModelForm,
)
from traffic_control.mixins import (
    DeviceTypeSearchAdminMixin,
    EnumChoiceValueDisplayAdminMixin,
    Geometry3DFieldAdminMixin,
    PreviewDeviceTypeRelationMixin,
    PreviewIconFileRelationMixin,
    PreviewImageFileFieldMixin,
    SoftDeleteAdminMixin,
    UpdatePlanLocationAdminMixin,
    UploadsFileProxyMixin,
    UserStampedAdminMixin,
    UserStampedInlineAdminMixin,
)
from traffic_control.models import (
    AdditionalSignReal,
    TrafficControlDeviceType,
    TrafficSignPlan,
    TrafficSignPlanFile,
    TrafficSignPlanReplacement,
    TrafficSignReal,
    TrafficSignRealFile,
)
from traffic_control.models.common import TrafficControlDeviceTypeIcon, TrafficControlDeviceTypeTag
from traffic_control.models.traffic_sign import LocationSpecifier, TrafficSignRealOperation
from traffic_control.resources.common import CustomImportExportActionModelAdmin
from traffic_control.resources.device_type import TrafficControlDeviceTypeResource
from traffic_control.resources.device_type_icon import (
    TrafficControlDeviceTypeIconResource,
)
from traffic_control.resources.traffic_sign import (
    TrafficSignPlanResource,
    TrafficSignPlanToRealTemplateResource,
    TrafficSignRealResource,
)

__all__ = (
    "TrafficControlDeviceTypeAdmin",
    "TrafficControlDeviceTypeTagAdmin",
    "TrafficSignPlanAdmin",
    "TrafficSignPlanFileInline",
    "TrafficSignRealAdmin",
    "TrafficSignRealFileInline",
)

shared_initial_values = {
    "lane_number": LaneNumber.MAIN_1,
    "lane_type": LaneType.MAIN,
    "size": Size.MEDIUM,
    "reflection_class": Reflection.R1,
    "surface_class": Surface.FLAT,
    "location_specifier": LocationSpecifier.RIGHT,
}


@admin.register(TrafficSignPlanFile)
class TrafficSignPlanFileAdmin(GuardedModelAdmin, UploadsFileProxyMixin):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    list_display = ("id", "file_proxy", "is_public")
    raw_id_fields = ("traffic_sign_plan",)


@admin.register(TrafficSignRealFile)
class TrafficSignRealFileAdmin(GuardedModelAdmin, UploadsFileProxyMixin):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    list_display = ("id", "file_proxy", "is_public")
    raw_id_fields = ("traffic_sign_real",)


@admin.register(TrafficControlDeviceTypeIcon)
class TrafficControlDeviceTypeIconAdmin(CustomImportExportActionModelAdmin, PreviewImageFileFieldMixin):
    resource_classes = (TrafficControlDeviceTypeIconResource,)
    form = TrafficControlDeviceTypeIconForm
    list_display = ("id", "image_file_preview", "file")
    readonly_fields = ("image_file_preview",)
    search_fields = ("id", "file")


@admin.register(TrafficControlDeviceTypeTag)
class TrafficControlDeviceTypeTagAdmin(AuditLogHistoryAdmin):
    form = TrafficControlDeviceTypeTagForm
    list_display = ("id", "name", "description", "device_type_count")
    list_display_links = ("id", "name")
    search_fields = ("name", "description")
    ordering = ("name",)

    def get_urls(self) -> list:
        """Add an autocomplete endpoint for selecting device types on the tag change page.

        Returns:
            list: Admin urls of this model admin.
        """
        custom_urls = [
            path(
                "device-type-autocomplete/",
                self.admin_site.admin_view(
                    DeviceTypeAutocompleteJsonView.as_view(admin_site=self.admin_site),
                ),
                name="traffic_control_trafficcontroldevicetypetag_devicetype_autocomplete",
            ),
        ]

        return custom_urls + super().get_urls()

    def get_queryset(self, request) -> QuerySet:
        return self.annotate_device_type_count(super().get_queryset(request))

    def annotate_device_type_count(self, qs: QuerySet) -> QuerySet:
        return qs.annotate(_device_type_count=Count("device_types"))

    @admin.display(description=_("Device types"), ordering="_device_type_count")
    @requires_annotation(annotate_device_type_count)
    def device_type_count(self, obj: TrafficControlDeviceTypeTag) -> int:
        return getattr(obj, "_device_type_count", 0)


@admin.register(TrafficControlDeviceType)
class TrafficControlDeviceTypeAdmin(
    DeviceTypeDevicesAdminMixin,
    EnumChoiceValueDisplayAdminMixin,
    AuditLogHistoryAdmin,
    CustomImportExportActionModelAdmin,
    PreviewIconFileRelationMixin,
):
    form = TrafficControlDeviceTypeForm
    resource_classes = (TrafficControlDeviceTypeResource,)
    list_display = (
        "code",
        "icon_preview",
        "icon_file",
        "description",
        "value",
        "unit",
        "size",
        "legacy_code",
        "legacy_description",
        "target_model",
        "tag_list",
    )
    list_select_related = ("icon_file",)
    list_filter = (
        TrafficSignTypeCodeFilter,
        DeviceTypeTargetModelFilter,
        DeviceTypeTagFilter,
    )
    filter_horizontal = ("tags",)
    search_fields = (
        "code",
        "legacy_code",
        "id",
        "description",
        "legacy_description",
        "tags__name",
    )
    search_help_text = "Searches from code, legacy_code and tag name fields"
    ordering = ("code",)
    actions = None

    def get_queryset(self, request) -> QuerySet:
        return super().get_queryset(request).prefetch_related("tags")

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest | None = None) -> bool:
        """Allow the tag filter's many-to-many lookup.

        Django only trusts the parameter names of ``SimpleListFilter`` subclasses in ``list_filter``.
        ``DeviceTypeTagFilter`` is a plain ``ListFilter`` so it can read repeated values, so its
        parameter has to be allowed here.

        Args:
            lookup (str): The query string lookup being checked.
            value (str): The lookup value.
            request (HttpRequest | None): The current admin request.

        Returns:
            bool: True if filtering by the lookup is allowed.
        """
        if lookup == DeviceTypeTagFilter.parameter_name:
            return True
        return super().lookup_allowed(lookup, value, request)

    @admin.display(description=_("Tags"))
    def tag_list(self, obj: TrafficControlDeviceType) -> str:
        return ", ".join(tag.name for tag in obj.tags.all())


class TrafficSignPlanFileInline(admin.TabularInline):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    model = TrafficSignPlanFile
    formset = CityInfraFileUploadFormset


class TrafficSignRealInline(ReadOnlyDeviceTypeInlineBase):
    model = TrafficSignReal
    verbose_name = _("Traffic Sign Real")
    verbose_name_plural = _("Traffic Sign Reals")


class TrafficSignPlanReplacesInline(ReplacesInline):
    model = TrafficSignPlanReplacement


class TrafficSignPlanReplacedByInline(ReplacedByInline):
    model = TrafficSignPlanReplacement


class TrafficSignPlanReplacementListFilter(PlanReplacementListFilterMixin, SimpleListFilter):
    plan_model = TrafficSignPlan


@admin.register(TrafficSignPlan)
class TrafficSignPlanAdmin(
    DeviceTypeSearchAdminMixin,
    EnumChoiceValueDisplayAdminMixin,
    SoftDeleteAdminMixin,
    UserStampedAdminMixin,
    Geometry3DFieldAdminMixin,
    AdminFieldInitialValuesMixin,
    UpdatePlanLocationAdminMixin,
    admin.GISModelAdmin,
    AuditLogHistoryAdmin,
    CustomImportExportActionModelAdmin,
    PreviewDeviceTypeRelationMixin,
):
    resource_classes = (TrafficSignPlanResource, TrafficSignPlanToRealTemplateResource)
    form = TrafficSignPlanModelForm
    fieldsets = (
        (
            _("General information"),
            {
                "fields": (
                    "owner",
                    "device_type",
                    "device_type_preview",
                    "mount_type",
                    "value",
                    "txt",
                    "source_id",
                    "source_name",
                )
            },
        ),
        (
            _("Location information"),
            {
                "fields": (
                    "location",
                    "z_coord",
                    "location_ewkt",
                    "direction",
                    "road_name",
                    "lane_number",
                    "lane_type",
                    "location_specifier",
                )
            },
        ),
        (
            _("Physical properties"),
            {
                "fields": (
                    "size",
                    "height",
                    "reflection_class",
                    "surface_class",
                    "double_sided",
                    "peak_fastened",
                )
            },
        ),
        (_("Related models"), {"fields": ("plan", "mount_plan")}),
        (
            _("Validity"),
            {
                "fields": (
                    ("validity_period_start", "validity_period_end"),
                    "seasonal_validity_period_information",
                    "lifecycle",
                )
            },
        ),
        (
            _("Metadata"),
            {"fields": ("created_at", "updated_at", "created_by", "updated_by", "is_active")},
        ),
    )
    list_display = (
        "id",
        "plan",
        "device_type_preview",
        "value",
        "txt",
        "lifecycle",
        "location",
        "height",
        "has_additional_signs",
        "is_replaced_as_str",
    )
    list_filter = SoftDeleteAdminMixin.list_filter + [
        ("plan", as_dropdown(EmptyFieldListFilter)),
        ("mount_plan", as_dropdown(EmptyFieldListFilter)),
        ("mount_type", as_dropdown(RelatedOnlyFieldListFilter)),
        ("lifecycle", as_dropdown(ChoicesFieldListFilter)),
        ("owner", as_dropdown(RelatedOnlyFieldListFilter)),
        as_dropdown(TrafficSignPlanReplacementListFilter),
        as_dropdown(DeviceTypeSignTypeListFilter),
        as_dropdown(HeightFilter),
        ("size", as_dropdown(ChoicesFieldListFilter)),
        ("direction", as_dropdown(EmptyFieldListFilter)),
        ("seasonal_validity_period_information", as_dropdown(EmptyFieldListFilter)),
        ("created_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("updated_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("created_at", DateRangeFilterBuilder()),
        ("updated_at", DateRangeFilterBuilder()),
        ("validity_period_start", DateRangeFilterBuilder()),
        ("validity_period_end", DateRangeFilterBuilder()),
    ]
    search_fields = (
        "device_type__code",
        "id",
        "mount_plan__id",
        "mount_type__code",
        "plan__id",
        "plan__name",
        "road_name",
        "source_name",
    )
    readonly_fields = (
        "device_type_preview",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "is_active",
    )
    raw_id_fields = ("plan", "mount_plan")
    ordering = ("-created_at",)
    inlines = (
        TrafficSignPlanFileInline,
        AdditionalSignPlanInline,
        TrafficSignRealInline,
        TrafficSignPlanReplacesInline,
        TrafficSignPlanReplacedByInline,
    )
    initial_values = shared_initial_values

    # Generated for TrafficSignPlanAdmin at 2026-02-19 11:32:18+00:00
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        resolver_match = getattr(request, "resolver_match", None)
        if not resolver_match or not resolver_match.url_name:
            return qs

        if resolver_match.url_name.endswith("_changelist"):
            qs = self.annotate_has_additional_signs(qs)  # from list_display (via has_additional_signs)
            return qs.select_related(
                "device_type",  # n:1 relation in list_display (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "device_type__icon_file",  # n:1 relation chain in list_display (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "plan",  # n:1 relation in list_display, list_display (via Plan.__str__) # noqa: E501
                "replacement_to_new",  # 1:1 relation in list_display (via is_replaced_as_str) # noqa: E501
            )
        elif resolver_match.url_name.endswith("_change"):
            return qs.select_related(
                "created_by",  # n:1 relation in fieldsets, readonly_fields, readonly_fields (via User.__str__) # noqa: E501
                "device_type",  # n:1 relation in fieldsets, readonly_fields (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "device_type__icon_file",  # n:1 relation chain in readonly_fields (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "mount_plan",  # n:1 relation in fieldsets, fieldsets (via MountPlan.__str__) # noqa: E501
                "mount_plan__mount_type",  # n:1 relation chain in fieldsets (via MountPlan.__str__) # noqa: E501
                "mount_type",  # n:1 relation in fieldsets, fieldsets (via MountType.__str__) # noqa: E501
                "owner",  # n:1 relation in fieldsets, fieldsets (via Owner.__str__) # noqa: E501
                "plan",  # n:1 relation in fieldsets, fieldsets (via Plan.__str__) # noqa: E501
                "updated_by",  # n:1 relation in fieldsets, readonly_fields # noqa: E501
            )

        return qs

    def annotate_has_additional_signs(self, qs):
        return qs.annotate(
            _has_additional_signs=Exists(AdditionalSignReal.objects.filter(parent=OuterRef("pk"), is_active=True))
        )

    @requires_annotation(annotate_has_additional_signs)
    def has_additional_signs(self, obj):
        # Don't call obj.has_additional_signs() directly, because it will cause an explosion in query count
        # and lag the list view.
        is_active = getattr(obj, "_has_additional_signs", False)
        return _("Yes") if is_active else _("No")

    has_additional_signs.short_description = _("has additional signs")


class TrafficSignRealFileInline(admin.TabularInline):
    formfield_overrides = {
        models.FileField: {"widget": AdminFileWidgetWithProxy},
    }
    model = TrafficSignRealFile
    formset = CityInfraFileUploadFormset


class TrafficSignRealOperationInline(TrafficControlOperationInlineBase):
    model = TrafficSignRealOperation


@admin.register(TrafficSignReal)
class TrafficSignRealAdmin(
    DeviceTypeSearchAdminMixin,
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
    PreviewDeviceTypeRelationMixin,
):
    plan_model_field_name = "traffic_sign_plan"
    resource_classes = (TrafficSignRealResource,)
    form = TrafficSignRealModelForm
    fieldsets = (
        (
            _("General information"),
            {
                "fields": (
                    "owner",
                    "device_type",
                    "device_type_preview",
                    "mount_type",
                    "permit_decision_id",
                    "attachment_url",
                    "scanned_at",
                    "operation",
                    "manufacturer",
                    "rfid",
                    "value",
                    "txt",
                    "legacy_code",
                    "source_id",
                    "source_name",
                )
            },
        ),
        (
            _("Location information"),
            {
                "fields": (
                    "location",
                    "z_coord",
                    "location_ewkt",
                    "direction",
                    "road_name",
                    "lane_number",
                    "lane_type",
                    "location_specifier",
                )
            },
        ),
        (
            _("Physical properties"),
            {
                "fields": (
                    "size",
                    "height",
                    "reflection_class",
                    "surface_class",
                    "condition",
                    "double_sided",
                    "peak_fastened",
                )
            },
        ),
        (_("Related models"), {"fields": ("traffic_sign_plan", "mount_real")}),
        (
            _("Installation information"),
            {
                "fields": (
                    "installation_date",
                    "installation_status",
                    "installation_id",
                    "installation_details",
                ),
            },
        ),
        (
            _("Validity"),
            {
                "fields": (
                    ("validity_period_start", "validity_period_end"),
                    "seasonal_validity_period_information",
                    "lifecycle",
                )
            },
        ),
        (
            _("Metadata"),
            {"fields": ("created_at", "updated_at", "created_by", "updated_by", "is_active")},
        ),
    )
    list_display = (
        "id",
        "traffic_sign_plan",
        "device_type_preview",
        "legacy_code",
        "value",
        "installation_id",
        "installation_details",
        "installation_date",
        "size",
        "mount_real",
        "mount_type",
        "height",
        "installation_status",
        "validity_period_start",
        "validity_period_end",
        "condition",
        "reflection_class",
        "surface_class",
        "seasonal_validity_period_information",
        "owner",
        "lifecycle",
        "road_name",
        "lane_number",
        "lane_type",
        "location_specifier",
        "rfid",
        "direction",
        "operation",
        "manufacturer",
        "permit_decision_id",
        "txt",
        "has_additional_signs",
        "attachment_url",
        "scanned_at",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
        "source_id",
        "source_name",
    )
    readonly_fields = (
        "device_type_preview",
        "has_additional_signs",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "source_name",
        "source_id",
        "is_active",
    )
    raw_id_fields = ("traffic_sign_plan", "mount_real")
    ordering = ("-created_at",)
    list_filter = SoftDeleteAdminMixin.list_filter + [
        ("traffic_sign_plan", as_dropdown(EmptyFieldListFilter)),
        ("mount_real", as_dropdown(EmptyFieldListFilter)),
        ("mount_type", as_dropdown(RelatedOnlyFieldListFilter)),
        ("lifecycle", as_dropdown(ChoicesFieldListFilter)),
        ("installation_status", as_dropdown(ChoicesFieldListFilter)),
        ("reflection_class", as_dropdown(ChoicesFieldListFilter)),
        ("surface_class", as_dropdown(ChoicesFieldListFilter)),
        ("location_specifier", as_dropdown(ChoicesFieldListFilter)),
        ("owner", as_dropdown(RelatedOnlyFieldListFilter)),
        as_dropdown(OperationalAreaListFilter),
        as_dropdown(DeviceTypeSignTypeListFilter),
        as_dropdown(HeightFilter),
        ("size", as_dropdown(ChoicesFieldListFilter)),
        ("condition", as_dropdown(ChoicesFieldListFilter)),
        ("direction", as_dropdown(EmptyFieldListFilter)),
        ("seasonal_validity_period_information", as_dropdown(EmptyFieldListFilter)),
        ("created_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("updated_by", as_dropdown(RelatedOnlyFieldListFilter)),
        ("created_at", DateRangeFilterBuilder()),
        ("updated_at", DateRangeFilterBuilder()),
        ("validity_period_start", DateRangeFilterBuilder()),
        ("validity_period_end", DateRangeFilterBuilder()),
    ]
    search_fields = (
        "value",
        "size",
        "height",
        "reflection_class",
        "surface_class",
        "road_name",
        "lane_number",
        "lane_type",
        "source_id",
        "source_name",
        "id",
    )
    inlines = (
        TrafficSignRealFileInline,
        TrafficSignRealOperationInline,
        AdditionalSignRealInline,
    )
    initial_values = {
        **shared_initial_values,
        "condition": Condition.VERY_GOOD,
        "installation_status": InstallationStatus.IN_USE,
    }

    # Generated for TrafficSignRealAdmin at 2026-02-18T11:28:04+00:00
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        resolver_match = getattr(request, "resolver_match", None)
        if not resolver_match or not resolver_match.url_name:
            return qs

        if resolver_match.url_name.endswith("_changelist"):
            qs = self.annotate_has_additional_signs(qs)  # from list_display (via has_additional_signs)
            return qs.select_related(
                "created_by",  # n:1 relation in list_display, list_display (via User.__str__) # noqa: E501
                "device_type",  # n:1 relation in list_display (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "device_type__icon_file",  # n:1 relation chain in list_display (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "mount_real",  # n:1 relation in list_display, list_display (via MountReal.__str__ -> MountType.__str__) # noqa: E501
                "mount_real__mount_type",  # n:1 relation chain in list_display (via MountReal.__str__ -> MountType.__str__) # noqa: E501
                "mount_type",  # n:1 relation in list_display # noqa: E501
                "owner",  # n:1 relation in list_display, list_display (via Owner.__str__) # noqa: E501
                "traffic_sign_plan",  # n:1 relation in list_display, list_display (via TrafficSignPlan.__str__ -> TrafficControlDeviceType.__str__) # noqa: E501
                "traffic_sign_plan__device_type",  # n:1 relation chain in list_display (via TrafficSignPlan.__str__ -> TrafficControlDeviceType.__str__) # noqa: E501
                "updated_by",  # n:1 relation in list_display # noqa: E501
            )
        elif resolver_match.url_name.endswith("_change"):
            qs = self.annotate_has_additional_signs(qs)  # from readonly_fields (via has_additional_signs)
            return qs.select_related(
                "created_by",  # n:1 relation in fieldsets, readonly_fields, readonly_fields (via User.__str__) # noqa: E501
                "device_type",  # n:1 relation in fieldsets, readonly_fields (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "device_type__icon_file",  # n:1 relation chain in readonly_fields (via device_type_preview -> TrafficControlDeviceTypeIcon.__str__) # noqa: E501
                "mount_real",  # n:1 relation in fieldsets, fieldsets (via MountReal.__str__) # noqa: E501
                "mount_real__mount_type",  # n:1 relation chain in fieldsets (via MountReal.__str__) # noqa: E501
                "mount_type",  # n:1 relation in fieldsets, fieldsets (via MountType.__str__) # noqa: E501
                "owner",  # n:1 relation in fieldsets, fieldsets (via Owner.__str__) # noqa: E501
                "traffic_sign_plan",  # n:1 relation in fieldsets, fieldsets (via TrafficSignPlan.__str__) # noqa: E501
                "traffic_sign_plan__device_type",  # n:1 relation chain in fieldsets (via TrafficSignPlan.__str__) # noqa: E501
                "updated_by",  # n:1 relation in fieldsets, readonly_fields # noqa: E501
            )

        return qs

    def annotate_has_additional_signs(self, qs: QuerySet) -> QuerySet:
        return qs.annotate(
            _has_additional_signs=Exists(AdditionalSignReal.objects.filter(parent=OuterRef("pk"), is_active=True))
        )

    @requires_annotation(annotate_has_additional_signs)
    def has_additional_signs(self, obj):
        # Don't call obj.has_additional_signs() directly, because it will cause an explosion in query count
        # and lag the list view.
        is_active = getattr(obj, "_has_additional_signs", False)
        return _("Yes") if is_active else _("No")

    has_additional_signs.short_description = _("has additional signs")
