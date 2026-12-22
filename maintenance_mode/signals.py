"""Audit log registration for the maintenance mode app."""

from auditlog.registry import auditlog


def register_auditlog_signals() -> None:
    """Registers the maintenance mode app models with auditlog.

    Called from the ready() method of the app config, after all models are loaded.
    """
    from maintenance_mode.models import MaintenanceMode

    # auditlog compares the values before auto_now sets updated_at, so a new instance saved over the existing row
    # would log it as changed to "None". The log entry has its own timestamp.
    auditlog.register(MaintenanceMode, exclude_fields=["updated_at"])
