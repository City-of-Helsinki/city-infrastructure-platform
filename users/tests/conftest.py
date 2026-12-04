from collections.abc import Callable
from typing import Any, Optional

import pytest
from dateutil.relativedelta import relativedelta
from django.utils import timezone

from traffic_control.tests.factories import UserDeactivationStatusFactory, UserFactory
from users.models import User

# Deactivated long enough ago to be anonymized
ELIGIBLE_DEACTIVATION_AGE = relativedelta(years=10, days=1)


@pytest.fixture(autouse=True)
def settings(settings):
    settings.LANGUAGE_CODE = "en"
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "icons": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    return settings


@pytest.fixture
def make_deactivated_user(db: None) -> Callable[..., User]:
    """Returns a function that creates a deactivated user with personal data and a deactivation status.

    Args:
        db (None): pytest-django database access.

    Returns:
        Callable[..., User]: Takes the username, the age of the deactivation (None for no deactivation status) and
            extra user fields, and returns the created user.
    """

    def _make(
        username: str,
        deactivated_ago: Optional[relativedelta] = ELIGIBLE_DEACTIVATION_AGE,
        **user_fields: Any,
    ) -> User:
        fields = {
            "email": f"{username}@example.com",
            "first_name": "Matti",
            "last_name": "Meikäläinen",
            "is_active": False,
            **user_fields,
        }
        user = UserFactory(username=username, **fields)
        if deactivated_ago is not None:
            now = timezone.now()
            UserDeactivationStatusFactory(
                user=user,
                deactivated_at=now - deactivated_ago,
                one_month_email_sent_at=now - deactivated_ago,
                one_week_email_sent_at=now - deactivated_ago,
                one_day_email_sent_at=now - deactivated_ago,
            )
        return user

    return _make
