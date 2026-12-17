"""Helpers for the authentication tests."""

import base64

USER_PASSWORD = "testpass123"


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
