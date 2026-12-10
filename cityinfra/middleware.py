"""Middleware for the cityinfra project."""

import logging
from http import HTTPStatus

from django.http import HttpRequest, HttpResponse
from social_core.exceptions import AuthAssociationError
from social_core.utils import social_logger
from social_django.middleware import SocialAuthExceptionMiddleware as BaseSocialAuthExceptionMiddleware


class SocialAuthExceptionMiddleware(BaseSocialAuthExceptionMiddleware):
    """Shows AD/Tunnistamo login errors on the login page and logs every one of them.

    The base middleware only logs errors that it maps to HTTP 5xx. It reports the others only at INFO level,
    so they would not show up in the logs or in Sentry. This middleware logs them at WARNING level, and
    association errors at ERROR level, so that Sentry records them. An association error can mean that a
    user's stored login association needs fixing, for example an old one whose id_key was not backfilled.
    """

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        """Handles a social-auth error like the base middleware and logs it if the base middleware does not.

        Args:
            request (HttpRequest): The request that raised the error.
            exception (Exception): The raised error.

        Returns:
            HttpResponse | None: The base middleware's response, or None if it lets the error through.
        """
        response = super().process_exception(request, exception)
        if response is not None and self.get_error_status(request, exception) < HTTPStatus.INTERNAL_SERVER_ERROR:
            _log_handled_error(exception)
        return response


def _log_handled_error(exception: Exception) -> None:
    """Logs a social-auth error that the base middleware does not log.

    Args:
        exception (Exception): The social-auth error.

    Returns:
        None
    """
    is_association_error = isinstance(exception, AuthAssociationError)
    social_logger.log(
        logging.ERROR if is_association_error else logging.WARNING,
        "Social authentication failure: code=%s source=%s stage=%s error=%s",
        exception.code,
        exception.source,
        exception.stage,
        type(exception).__name__,
        exc_info=exception if is_association_error else None,
    )
