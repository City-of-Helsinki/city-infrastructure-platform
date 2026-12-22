"""Helpers for the authentication tests."""

import base64
from contextlib import AbstractContextManager
from unittest.mock import patch

from helusers.oidc import ApiTokenAuthentication

from users.models import User

USER_PASSWORD = "testpass123"
OWNER_DATA = {"name_fi": "Omistaja", "name_en": "Owner"}


def basic_auth_header(username: str, password: str) -> str:
    """Builds a Basic auth Authorization header value.

    Args:
        username (str): The username to encode.
        password (str): The password to encode.

    Returns:
        str: A Basic auth header value, e.g. 'Basic dXNlcjpwYXNz'.
    """
    credentials = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {credentials}"


def patch_oidc_claims(user: User, **claims: str) -> AbstractContextManager:
    """Replaces the OIDC token verification, so that any Bearer token is valid and belongs to the user.

    helusers still finds the user, updates it from the claims and saves last_api_use.

    Args:
        user (User): The user that the token belongs to.
        **claims (str): Additional token claims.

    Returns:
        AbstractContextManager: Context manager that keeps the replacement active.
    """
    return patch.object(ApiTokenAuthentication, "decode_jwt", return_value={"sub": str(user.uuid), **claims})
