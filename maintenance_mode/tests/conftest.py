import pytest
from pytest_django.fixtures import SettingsWrapper

from maintenance_mode.models import MaintenanceMode


@pytest.fixture(autouse=True)
def settings(settings: SettingsWrapper) -> SettingsWrapper:
    """Use plain static file storage so the maintenance page renders without a static files manifest.

    The maintenance page uses `{% static %}`, which fails with `ManifestStaticFilesStorage` when no manifest exists.

    Args:
        settings (SettingsWrapper): The pytest-django settings fixture.

    Returns:
        SettingsWrapper: The modified settings fixture.
    """
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "icons": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    return settings


@pytest.fixture
def maintenance_mode(db: None) -> MaintenanceMode:
    """Get or create the maintenance mode instance and reset it to inactive.

    Args:
        db (None): The pytest-django database fixture.

    Returns:
        MaintenanceMode: The inactive maintenance mode instance.
    """
    maintenance = MaintenanceMode.get_instance()
    maintenance.is_active = False
    maintenance.save()
    return maintenance
