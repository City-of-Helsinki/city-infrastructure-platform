"""Audit log registration for the map app."""

from auditlog.registry import auditlog


def register_auditlog_signals() -> None:
    """Registers the map app models with auditlog.

    Called from the ready() method of the app config, after all models are loaded.
    """
    from map.models import FeatureTypeEditMapping, IconDrawingConfig, Layer

    auditlog.register(Layer)
    auditlog.register(FeatureTypeEditMapping)
    auditlog.register(IconDrawingConfig)
