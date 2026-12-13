"""Admin mixin that lists the devices using a device type on the device type's change page."""

from typing import Any

from django.core.paginator import Paginator
from django.db import models
from django.http import HttpRequest, HttpResponse

from traffic_control.admin.utils import admin_url, can_view_in_admin
from traffic_control.enums import Lifecycle
from traffic_control.services.device_type import (
    DEVICE_MODEL_NAME_KEY,
    device_type_device_counts,
    device_type_device_models,
    device_type_devices,
    DEVICE_TYPE_FIELD_NAME,
)

DEVICES_PER_PAGE = 50
DEVICES_PARAM = "devices"
CHANGE_FORM_TEMPLATE = "admin/traffic_control/device_type/change_form.html"


class DeviceTypeDevicesAdminMixin:
    """Lists the devices that use a device type below the fieldsets of the device type's change page.

    The list is shown only when the user asks for it with the ``devices`` query parameter, whose value is
    the page of the list, because a device type can have thousands of devices. Plans and reals of all
    device models are shown in one paged table, newest first, and only models the user may view are listed.
    The change form template builds the links that show, page and hide the list.
    """

    change_form_template = CHANGE_FORM_TEMPLATE

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: models.Model | None = None,
    ) -> HttpResponse:
        """Adds the device list of a saved device type to the change form context when it is asked for.

        Args:
            request (HttpRequest): The current request.
            context (dict[str, Any]): The change form context.
            add (bool): Whether this is the add page.
            change (bool): Whether this is the change page.
            form_url (str): The form action URL.
            obj (models.Model | None): The device type being viewed, or None on the add page.

        Returns:
            HttpResponse: The rendered change form.
        """
        if not add and obj is not None and DEVICES_PARAM in request.GET:
            context["device_list"] = self._device_list(request, obj)
        return super().render_change_form(request, context, add, change, form_url, obj)

    def _device_list(self, request: HttpRequest, device_type: models.Model) -> dict[str, Any]:
        """Builds the template context of the device list.

        Args:
            request (HttpRequest): The current request, whose ``devices`` parameter selects the page.
            device_type (models.Model): The device type being viewed.

        Returns:
            dict[str, Any]: The rows of the requested page, the page numbers of the pager and the links
                to the changelists of the device models.
        """
        device_models = device_type_device_models(self.model)
        counts = {
            model: device_type_device_counts(device_type, model)
            for model in device_models
            if can_view_in_admin(self.admin_site, request, model)
        }
        models_by_name = {model._meta.model_name: model for model, count in counts.items() if count["total"]}
        devices = device_type_devices(device_type, list(models_by_name.values())) if models_by_name else []
        page = Paginator(devices, DEVICES_PER_PAGE).get_page(request.GET.get(DEVICES_PARAM))
        changelist_query = {f"{DEVICE_TYPE_FIELD_NAME}__id__exact": device_type.pk}
        return {
            "page": page,
            "page_range": page.paginator.get_elided_page_range(page.number),
            "rows": [self._device_row(device, models_by_name[device[DEVICE_MODEL_NAME_KEY]]) for device in page],
            # True even when the hidden models have no devices of this type, so that the note does not
            # reveal whether devices the user may not view exist
            "has_hidden_models": len(counts) < len(device_models),
            # The changelists hide soft deleted devices, so a link shows the count of the others and a
            # model with only soft deleted devices gets no link
            "changelists": [
                {
                    "title": model._meta.verbose_name_plural,
                    "count": counts[model]["active"],
                    "url": admin_url(model, "changelist", query=changelist_query),
                }
                for model in models_by_name.values()
                if counts[model]["active"]
            ],
        }

    @staticmethod
    def _device_row(device: dict[str, Any], device_model: type[models.Model]) -> dict[str, Any]:
        """Builds one row of the device table.

        Args:
            device (dict[str, Any]): The field values of the device plan or real.
            device_model (type[models.Model]): The model of the device.

        Returns:
            dict[str, Any]: The device's field values with its change page ``url``, its ``type``, its
                lifecycle as a label and the time it was ``marked_as_deleted``, or None if it is not.
        """
        return {
            **device,
            "url": admin_url(device_model, "change", device["id"]),
            "type": device_model._meta.verbose_name,
            "lifecycle": Lifecycle(device["lifecycle"]).label,
            # A restored device is active again but keeps its old deletion time, so the flag decides.
            # "Active" is not used as the column name, because it is also a lifecycle value.
            "marked_as_deleted": None if device["is_active"] else device["deleted_at"],
        }
