from typing import Any

from django.contrib.admin import AdminSite
from django.contrib.admin.exceptions import NotRegistered
from django.contrib.admin.utils import unquote
from django.db import models
from django.http import HttpRequest, HttpResponseRedirect
from django.urls import reverse


def admin_url(model: type[models.Model], view: str, *args: Any, query: dict[str, Any] | None = None) -> str:
    """Builds an admin URL of a model.

    Args:
        model (type[models.Model]): The model class.
        view (str): The admin view name suffix, e.g. ``change`` or ``changelist``.
        *args (Any): The URL arguments, e.g. the object id.
        query (dict[str, Any] | None): The query parameters, e.g. the filters of a changelist.

    Returns:
        str: The admin URL.
    """
    return reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_{view}", args=args, query=query)


def can_view_in_admin(admin_site: AdminSite, request: HttpRequest, model: type[models.Model]) -> bool:
    """Checks whether the user may view a model through its admin on the given admin site.

    Args:
        admin_site (AdminSite): The admin site where the model's admin is looked up.
        request (HttpRequest): The current request.
        model (type[models.Model]): The model.

    Returns:
        bool: True if the model is registered on the site and the user may view it.
    """
    try:
        model_admin = admin_site.get_model_admin(model)
    except NotRegistered:
        return False
    return model_admin.has_view_permission(request)


class ResponsibleEntityPermissionAdminMixin:
    def changelist_view(self, request, extra_context=None):
        """Use responsible_entity_permission=yes filter by default if user doesn't have access to all devices"""
        if not (request.user.bypass_responsible_entity or request.user.is_superuser) and (
            not request.META["QUERY_STRING"]  # No filters selected
            # Don't apply this filter if user modified filters (referer is from the same URL)
            and not request.META.get("HTTP_REFERER", "").startswith(request.build_absolute_uri())
        ):
            return HttpResponseRedirect(request.path + "?responsible_entity_permission=True")
        return super().changelist_view(request, extra_context=extra_context)

    def get_form(self, request, *args, **kwargs):
        form = super().get_form(request, *args, **kwargs)
        form.user = request.user
        return form

    def has_change_permission(self, request, obj=None):
        """User should be able to change devices that they have permission to"""
        if obj is not None and not request.user.has_responsible_entity_permission(obj.responsible_entity):
            return False
        return super().has_change_permission(request, obj=obj)

    def has_delete_permission(self, request, obj=None):
        """User should be able to delete devices that they have permission to"""
        if obj is not None and not request.user.has_responsible_entity_permission(obj.responsible_entity):
            return False
        return super().has_delete_permission(request, obj=obj)

    def has_add_permission(self, request):
        """User can't add new devices if they don't have any valid ResponsibleEntity targets"""
        if (
            not request.user.has_bypass_responsible_entity_permission()
            and not request.user.responsible_entities.count()
        ):
            return False
        return super().has_add_permission(request)

    def has_import_permission(self, request):
        """User can't import new devices if they don't have any valid ResponsibleEntity targets"""
        if (
            not request.user.has_bypass_responsible_entity_permission()
            and not request.user.responsible_entities.count()
        ):
            return False
        return super().has_import_permission(request)


class ResponsibleEntityPermissionAdminFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if (
            self.user is None
            or self.user.has_bypass_responsible_entity_permission()
            or "responsible_entity" not in self.fields  # Form is in read-only mode, so the field doesn't exist
        ):
            # Don't modify available choices, all ResponsibleEntities should be available
            return

        # Restrict available choices to ResponsibleEntities that are valid for logged in user
        responsible_entity_choices = []
        for i, entity in enumerate(self.user.responsible_entities.all().get_descendants(include_self=True)):
            responsible_entity_choices.append((str(i), entity))
        self.fields["responsible_entity"].choices = responsible_entity_choices


class DeviceComparisonAdminMixin:
    change_form_template = "admin/comparison/change_form.html"
    plan_model_field_name = None  # FK-Field to the Plan model which the Real object is compared against

    def get_real_and_plan_field_differences(self, real_object, plan_object) -> dict:
        def _should_ignore_field(f):
            ignored_fields = ["id", "parent", "created_at", "updated_at", "created_by", "updated_by"]
            return f.one_to_many or f.name in ignored_fields

        # Get common fields between Real and Plan object
        common_fields = set(f.name for f in real_object._meta.get_fields() if not _should_ignore_field(f)) & set(
            f.name for f in plan_object._meta.get_fields()
        )

        # Find fields that have different values between the Real and Plan
        differences = {}
        for field_name in common_fields:
            if getattr(real_object, field_name) != getattr(plan_object, field_name):
                differences[field_name] = getattr(plan_object, field_name)
        return differences

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Add a dict containing Reals and Plans differences to context"""
        real_object = self.get_object(request, unquote(object_id), "id")
        plan_object = getattr(real_object, self.plan_model_field_name) if real_object else None

        if plan_object is not None:
            extra_context = extra_context or {}
            extra_context.update(
                {"plan_differences": self.get_real_and_plan_field_differences(real_object, plan_object)}
            )
        return super().change_view(request, object_id, form_url, extra_context)


class AdminFieldInitialValuesMixin:
    initial_values = {}

    def get_changeform_initial_data(self, request):
        return self.initial_values


class PermissionInlineMixin:
    permissions = {"add": False, "change": False, "delete": False, "view": True}

    def has_add_permission(self, _request, _obj):
        return self.permissions.get("add")

    def has_change_permission(self, _request, _obj):
        return self.permissions.get("change")

    def has_delete_permission(self, _request, _obj):
        return self.permissions.get("delete")

    def has_view_permission(self, _request, _obj):
        return self.permissions.get("view")
