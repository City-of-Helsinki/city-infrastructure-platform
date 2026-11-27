from typing import List, NotRequired, TypedDict

import requests
from auditlog.models import LogEntry
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.translation import gettext_lazy as _

from users.models import User

#: Value of ``LogEntry.changes`` in virus scan log entries. The entries are found with this search term in admin.
VIRUS_SCAN_LOG_ENTRY_CHANGES = "virusscan"


class VirusScanSource(models.TextChoices):
    """Where the scanned file was uploaded from. Saved to the audit log entry of a virus scan failure."""

    API = "api", _("REST API")
    ADMIN = "admin", _("Admin")
    IMPORT = "import", _("Admin import")


class VirusScanError(TypedDict):
    detail: str
    viruses: List[str]
    file_name: NotRequired[str]


class VirusScanResponse(TypedDict):
    status_code: int
    errors: List[VirusScanError]


def clam_av_scan(files, api_version="v1") -> VirusScanResponse:
    response = requests.post(get_clam_av_scan_url(api_version), files=files)
    return _handle_clam_av_response(response)


def get_clam_av_scan_url(api_version: str) -> str:
    return f"{settings.CLAMAV_BASE_URL}/api/{api_version}/scan"


def add_virus_scan_errors_to_auditlog(
    errors: list[VirusScanError],
    user: User | None,
    target: models.Model | type[models.Model],
    source: VirusScanSource | None = None,
    file_model: type[models.Model] | None = None,
) -> None:
    """Write virus scan errors to the audit log, one log entry per error.

    The log entry points to the object the file was uploaded to, so that the entry is shown with the
    object's content type and name, and is found in the object's history.

    Args:
        errors: Errors returned by ``clam_av_scan``.
        user: User who uploaded the files. When ``None``, auditlog sets the user of the current request.
        target: Object the files were uploaded to, e.g. the device of an attachment file.
            A model class when there is no such object, or when the object is not saved yet.
        source: Where the files were uploaded from.
        file_model: Model the uploaded files would have been saved to.
    """
    if isinstance(target, models.Model) and not target._state.adding:
        pk = target.pk
        object_kwargs: dict[str, str | int | None] = {
            "object_pk": str(pk),
            "object_id": pk if isinstance(pk, int) else None,
            "object_repr": str(target),
        }
    else:
        object_kwargs = {}

    context: dict[str, str] = {}
    if source:
        context["source"] = str(source)
    if file_model:
        context["file_model"] = file_model._meta.label_lower

    for error_d in errors:
        LogEntry.objects.create(
            actor=user,
            content_type=ContentType.objects.get_for_model(target),
            changes=VIRUS_SCAN_LOG_ENTRY_CHANGES,
            action=LogEntry.Action.ACCESS,
            additional_data={**error_d, **context},
            **object_kwargs,
        )


def _handle_clam_av_response(response) -> VirusScanResponse:
    status_code = response.status_code
    if status_code != 200:
        return VirusScanResponse(
            status_code=status_code,
            errors=[VirusScanError(detail="Status code not 200", viruses=["ClamAV response not OK"])],
        )

    errors = _get_errors_from_response_json(response.json())
    return VirusScanResponse(status_code=status_code, errors=errors)


def _get_errors_from_response_json(json_response) -> List[VirusScanError]:
    errors = []
    for result_d in json_response["data"]["result"]:
        if result_d["is_infected"]:
            errors.append(
                VirusScanError(
                    detail=f"{result_d['name']} is infected",
                    viruses=result_d["viruses"],
                    file_name=result_d["name"],
                )
            )
    return errors


def get_error_details_message(errors):
    return ", ".join(map(lambda x: x["detail"], errors))
