from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MapConfig(AppConfig):
    name = "map"
    verbose_name = _("Map")

    def ready(self) -> None:
        """Registers the map models with auditlog after all models are loaded."""
        from map.signals import register_auditlog_signals

        register_auditlog_signals()
