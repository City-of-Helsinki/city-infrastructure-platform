import pytest

from drf_custom_auth.tests.utils import USER_PASSWORD
from traffic_control.tests.factories import UserFactory
from users.models import User


@pytest.fixture
def user(db: None) -> User:
    """Creates a user that can authenticate with USER_PASSWORD.

    Args:
        db (None): pytest-django database access.

    Returns:
        User: The created user.
    """
    auth_user = UserFactory(username="authtest_user", email="authtest@example.com")
    auth_user.set_password(USER_PASSWORD)
    auth_user.save()
    return auth_user
