"""Custom DRF authentication classes that set the audit log actor and update last_api_use on authentication."""

from typing import Optional, Tuple

from auditlog.context import auditlog_value
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from helusers.oidc import ApiTokenAuthentication
from rest_framework.authentication import BasicAuthentication, TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request

from users.models import User


def _update_last_api_use(user: User) -> None:
    """
    Update the last_api_use field for a user if not already set today.

    Skips the DB write if last_api_use is already today's date to avoid
    unnecessary writes on every request. Uses queryset.update() to avoid
    triggering the post_save signal.

    Args:
        user (User): The authenticated user to update.
    """
    today = timezone.now().date()
    if user.last_api_use != today:
        User.objects.filter(pk=user.pk).update(last_api_use=today)
        user.last_api_use = today


def _set_audit_log_actor(user: User) -> None:
    """Sets the user as the actor of the audit log entries written during the current request.

    Does nothing if AuditlogMiddleware has not opened an audit log context in this thread yet. auditlog never closes
    the context, so outside a request this may write to the previous request's context, which is no longer used.

    This happens on every token and basic auth request: AuditlogMiddleware reads ``request.user`` to find the actor
    before it opens the new request's context, and DRFCustomAuthMiddleware's lazy user then authenticates with the
    classes in this module. The write is harmless, because auditlog has already disconnected the previous context's
    receivers. The actor is set again in the new context when DRF authenticates in the view.

    Args:
        user (User): The authenticated user.
    """
    audit_log_context = auditlog_value.get(None)
    if audit_log_context is not None:
        audit_log_context["actor"] = user


class AuditLogActorMixin:
    """Mixin that sets the authenticated user as the audit log actor on successful DRF authentication.

    AuditlogMiddleware reads the actor from ``request.user`` before the view runs, but DRF authenticates in the view.
    DRFCustomAuthMiddleware resolves users early to work around that, but it does not know OIDC users, and it prefers
    the session user when a request has both a session and a token. Setting the actor here makes it always the user
    that DRF authenticated.
    """

    def authenticate(self, request: Request) -> Optional[Tuple]:
        """Authenticates the request and calls ``on_authenticated`` on success.

        Args:
            request (Request): The incoming DRF request.

        Returns:
            Optional[Tuple]: Tuple of (user, auth) on success, or None if authentication was not attempted.
        """
        result = super().authenticate(request)
        if result is not None:
            self.on_authenticated(result[0])
        return result

    def on_authenticated(self, user: User) -> None:
        """Sets the audit log actor. Subclasses can extend this with other actions.

        Args:
            user (User): The authenticated user.
        """
        _set_audit_log_actor(user)


class LastApiUseMixin(AuditLogActorMixin):
    """Mixin that also updates last_api_use on successful DRF authentication."""

    def on_authenticated(self, user: User) -> None:
        """Sets the audit log actor and updates last_api_use.

        Args:
            user (User): The authenticated user.
        """
        super().on_authenticated(user)
        _update_last_api_use(user)


class LastApiUseBasicAuthentication(LastApiUseMixin, BasicAuthentication):
    """BasicAuthentication subclass that updates last_api_use on successful authentication."""


class LastApiUseTokenAuthentication(LastApiUseMixin, TokenAuthentication):
    """TokenAuthentication subclass that updates last_api_use on successful authentication."""


class ActiveUserApiTokenAuthentication(ApiTokenAuthentication):
    """OIDC ApiTokenAuthentication subclass that rejects inactive users.

    ApiTokenAuthentication does not check whether the user is active, unlike DRF's token and basic authentication.
    """

    def authenticate(self, request: Request) -> Optional[Tuple]:
        """Authenticates the request and rejects an inactive user.

        ApiTokenAuthentication updates the user from the token and saves last_api_use, which also deletes the user's
        deactivation status. The transaction rolls these changes back when the user is rejected, also in views that
        opt out of ATOMIC_REQUESTS.

        Args:
            request (Request): The incoming DRF request.

        Returns:
            Optional[Tuple]: Tuple of (user, auth) on success, or None if authentication was not attempted.

        Raises:
            AuthenticationFailed: If the user is inactive.
        """
        if self.get_jwt_value(request) is None:
            # Not an OIDC request, so do not create a needless savepoint
            return None
        with transaction.atomic():
            result = super().authenticate(request)
            if result is not None and not result[0].is_active:
                # The same message as in DRF's token and basic authentication, translated by DRF's own catalogs
                raise AuthenticationFailed(_("User inactive or deleted."))
        return result


class AuditLoggedApiTokenAuthentication(AuditLogActorMixin, ActiveUserApiTokenAuthentication):
    """OIDC authentication that rejects inactive users and sets the audit log actor for accepted users."""
