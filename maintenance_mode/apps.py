from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MaintenanceModeConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "maintenance_mode"
    verbose_name = _("Maintenance Mode")

    def ready(self) -> None:
        """Registers the maintenance mode model with auditlog after all models are loaded."""
        from maintenance_mode.signals import register_auditlog_signals

        register_auditlog_signals()
