"""Choice enums of the users app."""

from django.db import models
from django.utils.translation import gettext_lazy as _


class UserAnonymizationRunStatus(models.TextChoices):
    """Outcome of a user anonymization run."""

    IN_PROGRESS = "in_progress", _("In progress")
    SUCCESS = "success", _("Success")
    PARTIALLY_FAILED = "partially_failed", _("Partially failed")
    FAILED = "failed", _("Failed")


class UserAnonymizationSource(models.TextChoices):
    """Where a user anonymization run was started from."""

    COMMAND = "command", _("Management command")
    ADMIN = "admin", _("Admin action")
    SHELL = "shell", _("Manage.py shell")


class UserAnonymizationSkipReason(models.TextChoices):
    """Why a requested user was not anonymized in a run."""

    ACTIVE = "active", _("User is active")
    ALREADY_ANONYMIZED = "already_anonymized", _("User is already anonymized")
    NOT_ELIGIBLE = "not_eligible", _("User has not been deactivated long enough")
    PROTECTED = "protected", _("User is a protected system user")
