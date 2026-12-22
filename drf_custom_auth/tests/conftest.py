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


@pytest.fixture
def superuser(user: User) -> User:
    """Makes the shared user a superuser, so that permissions do not limit its requests.

    Args:
        user (User): The user from the user fixture.

    Returns:
        User: The same user as a superuser.
    """
    user.is_staff = True
    user.is_superuser = True
    user.save()
    return user
