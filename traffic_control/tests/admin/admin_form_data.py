"""Builds admin change form POST data from a rendered change page, the way a browser would send it back."""

from typing import Any

from django import forms
from django.http import HttpResponse


def form_post_data(form: forms.BaseForm) -> dict[str, Any]:
    """Serializes a bound or initial admin form into POST data, as the browser would send it back.

    Args:
        form (forms.BaseForm): The form rendered on the change page.

    Returns:
        dict[str, Any]: The POST data of the form, keyed by prefixed field name.
    """
    data = {}
    for name, field in form.fields.items():
        value = form[name].value()
        if field.disabled or value is None or value is False:
            continue
        data[form.add_prefix(name)] = serialize_value(value)
    return data


def serialize_value(value: Any) -> Any:
    """Converts a form value into the representation a browser would post.

    Args:
        value (Any): The form field value.

    Returns:
        Any: The posted representation of the value.
    """
    if hasattr(value, "ewkt"):
        return value.ewkt
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return "on" if value is True else getattr(value, "value", value)


def change_page_post_data(response: HttpResponse) -> dict[str, Any]:
    """Builds the POST data of an admin change page from its main form and all inline formsets.

    Args:
        response (HttpResponse): The GET response of the change page.

    Returns:
        dict[str, Any]: The POST data that saves the page unchanged.
    """
    data = form_post_data(response.context["adminform"].form)
    for inline_admin_formset in response.context["inline_admin_formsets"]:
        formset = inline_admin_formset.formset
        data.update(form_post_data(formset.management_form))
        for form in formset.forms:
            data.update(form_post_data(form))
    return data
