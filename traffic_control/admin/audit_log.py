from auditlog.admin import LogEntryAdmin
from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import admin
from django.contrib.admin import RelatedOnlyFieldListFilter
from django.contrib.admin.utils import unquote
from django.contrib.contenttypes.models import ContentType
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponseRedirect
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join
from django.utils.text import capfirst
from django.utils.translation import gettext, gettext_lazy as _

from traffic_control.admin.admin_filters import CustomDateFieldListFilter
from traffic_control.services.virus_scan import VIRUS_SCAN_LOG_ENTRY_CHANGES, VirusScanSource

__all__ = ("AuditLogHistoryAdmin",)


class AuditLogHistoryAdmin(admin.ModelAdmin):
    def history_view(self, request, object_id, extra_context=None):
        return HttpResponseRedirect(
            "{url}?object_repr={object_repr}".format(
                url=reverse("admin:auditlog_logentry_changelist", args=()),
                object_repr=self.get_object(request, unquote(object_id)),
            )
        )


class VirusScanListFilter(admin.SimpleListFilter):
    title = _("Virus scan")
    parameter_name = "virus_scan"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> list[tuple[str, str]]:
        return [("failure", _("Virus scan failures"))]

    def queryset(self, request: HttpRequest, queryset: QuerySet[LogEntry]) -> QuerySet[LogEntry]:
        if self.value() == "failure":
            return queryset.filter(changes=VIRUS_SCAN_LOG_ENTRY_CHANGES)
        return queryset


def _is_virus_scan_entry(log_entry: LogEntry) -> bool:
    return log_entry.changes == VIRUS_SCAN_LOG_ENTRY_CHANGES


def _get_virus_scan_data(log_entry: LogEntry) -> dict[str, str]:
    """Return the virus scan details of a log entry in displayable form.

    Args:
        log_entry: A virus scan log entry. Entries written before the file name, upload source
            and file model were logged have only ``detail`` and ``viruses``.

    Returns:
        Values of ``detail``, ``viruses``, ``file_name``, ``source`` and ``file_model``,
            an empty string for the ones that were not logged.
    """
    data = log_entry.additional_data if isinstance(log_entry.additional_data, dict) else {}

    viruses = data.get("viruses") or []
    if not isinstance(viruses, list):
        viruses = [viruses]

    source = data.get("source") or ""
    if source in VirusScanSource.values:
        source = VirusScanSource(source).label

    file_model = data.get("file_model") or ""
    if file_model:
        try:
            model_class = ContentType.objects.get_by_natural_key(*file_model.split(".")).model_class()
        except (ContentType.DoesNotExist, TypeError):
            model_class = None
        if model_class:
            file_model = capfirst(model_class._meta.verbose_name)

    return {
        "detail": data.get("detail") or "",
        "viruses": ", ".join(str(virus) for virus in viruses),
        "file_name": data.get("file_name") or "",
        "source": source,
        "file_model": file_model,
    }


class CustomLogEntryAdmin(LogEntryAdmin):
    list_filter = [
        *LogEntryAdmin.list_filter,
        VirusScanListFilter,
        ("timestamp", CustomDateFieldListFilter),
        ("actor", RelatedOnlyFieldListFilter),
        "actor__groups",
    ]

    @admin.display(description=_("User"))
    def user_url(self, obj):
        if obj.actor:
            app_label, model = settings.AUTH_USER_MODEL.split(".")
            try:
                link = reverse(f"admin:{app_label}_{model.lower()}_change", args=[obj.actor.pk])
            except NoReverseMatch:
                return str(obj.actor)
            return format_html('<a href="{}">{}</a>', link, obj.actor)

        return "None (deleted or old management command)"

    @admin.display(description=LogEntryAdmin.resource_url.short_description)
    def resource_url(self, obj: LogEntry) -> str:
        if obj.object_pk:
            return super().resource_url(obj)

        # Entry of a model instead of an object, e.g. virus scan of a file uploaded to an unsaved object
        app_label, model = obj.content_type.app_label, obj.content_type.model
        name = capfirst(str(obj.content_type))
        try:
            link = reverse(f"admin:{app_label}_{model}_changelist")
        except NoReverseMatch:
            return name
        return format_html('<a href="{}">{}</a>', link, name)

    @admin.display(description=LogEntryAdmin.msg_short.short_description)
    def msg_short(self, obj: LogEntry) -> str:
        if not _is_virus_scan_entry(obj):
            return super().msg_short(obj)

        data = _get_virus_scan_data(obj)
        if data["viruses"]:
            return gettext("Virus scan failure: %(detail)s (%(viruses)s)") % data
        return gettext("Virus scan failure: %(details)s") % {"details": data["detail"]}

    @admin.display(description=LogEntryAdmin.msg.short_description)
    def msg(self, obj: LogEntry) -> str:
        if not _is_virus_scan_entry(obj):
            return super().msg(obj)

        data = _get_virus_scan_data(obj)
        rows = [
            (_("File"), data["file_name"]),
            (_("Virus scan result"), data["detail"]),
            (_("Viruses"), data["viruses"]),
            (_("Uploaded from"), data["source"]),
            (_("Model"), data["file_model"]),
        ]
        return format_html(
            "<table><tr><th>{}</th><th>{}</th></tr>{}</table>",
            _("Virus scan"),
            _("Value"),
            format_html_join("", "<tr><td>{}</td><td>{}</td></tr>", ((label, value) for label, value in rows if value)),
        )


admin.site.unregister(LogEntry)
admin.site.register(LogEntry, CustomLogEntryAdmin)
