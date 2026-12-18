import uuid
from typing import Optional, Tuple, TYPE_CHECKING

from django.contrib.auth.models import Group
from django.contrib.sessions.base_session import AbstractBaseSession
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from helusers.models import AbstractUser

from admin_helper.decorators import requires_fields
from users.enums import UserAnonymizationRunStatus, UserAnonymizationSource

if TYPE_CHECKING:
    from traffic_control.models import ResponsibleEntity
    from users.session_store import SessionStore

# Prefix of the username an anonymized user gets. Other users can't have a username that starts with it, in any case.
ANONYMIZED_USERNAME_PREFIX = "anonymized-"


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bypass_operational_area = models.BooleanField(
        verbose_name=_("Bypass operational area"),
        default=False,
        help_text=_("Disable operational area permission checks for this user."),
    )
    operational_areas = models.ManyToManyField(
        "traffic_control.OperationalArea",
        related_name="users",
        verbose_name=_("Operational areas"),
        blank=True,
        help_text=_("Operational areas, on which this user has permission to modify devices in."),
    )
    bypass_responsible_entity = models.BooleanField(
        verbose_name=_("Bypass responsible entity"),
        default=False,
        help_text=_("Disable responsible entity permission checks for this user."),
    )
    responsible_entities = models.ManyToManyField(
        "traffic_control.ResponsibleEntity",
        related_name="users",
        verbose_name=_("Responsible entities"),
        blank=True,
        help_text=_(
            "Responsible entities that this user is belongs to. "
            "This gives the users write permission to devices that belong to the Responsible Entities "
            "or any Responsible Entity that's hierarchically under the selected ones."
        ),
    )
    additional_information = models.TextField(
        _("Additional information"),
        blank=True,
        null=False,
        default="",
        help_text=_("Additional information related to this user."),
    )
    reactivated_at = models.DateTimeField(
        verbose_name=_("Reactivated at"),
        null=True,
        blank=True,
        help_text=_("Timestamp when admin manually reactivated this user account. Prevents automatic deactivation."),
    )
    receives_admin_notification_emails = models.BooleanField(
        verbose_name=_("Receives admin notification emails"),
        default=False,
        help_text=_(
            "If enabled, this user will receive admin notification emails about user deactivations "
            "and system events. Only users with valid email addresses will receive notifications."
        ),
    )
    anonymized_at = models.DateTimeField(
        verbose_name=_("Anonymized at"),
        null=True,
        blank=True,
        help_text=_("Timestamp when the personal data of this user was anonymized. Anonymization can't be undone."),
    )

    @property
    def is_anonymized(self) -> bool:
        """Tells whether the personal data of this user has been anonymized.

        Returns:
            bool: True if the user has been anonymized.
        """
        return self.anonymized_at is not None

    @classmethod
    def from_db(cls, db: str, field_names: list[str], values: list[object]) -> "User":
        """Creates a user from a database row and remembers its username, so ``clean`` can tell if it changes.

        Args:
            db (str): The database alias.
            field_names (list[str]): The names of the loaded fields.
            values (list[object]): The loaded values.

        Returns:
            User: The user.
        """
        instance = super().from_db(db, field_names, values)
        instance._loaded_username = instance.__dict__.get("username")
        return instance

    def clean(self) -> None:
        """Validates the user, refusing to give a user a username that is reserved for anonymized users.

        helusers calls ``clean`` on every save, so only a new user or a changed username is checked. A user who
        already has such a username can still be saved, for example on login.

        Raises:
            ValidationError: If a user who isn't anonymized gets a new username that starts with the anonymized
                prefix, in any case.
        """
        super().clean()
        if (
            not self.is_anonymized
            and self._username_is_new()
            and self.username.lower().startswith(ANONYMIZED_USERNAME_PREFIX)
        ):
            raise ValidationError(
                {
                    "username": _("Usernames starting with '%(prefix)s' are reserved for anonymized users.")
                    % {"prefix": ANONYMIZED_USERNAME_PREFIX}
                }
            )

    def _username_is_new(self) -> bool:
        """Tells whether the user is new or its username differs from the one loaded from the database.

        Returns:
            bool: True for a new user or a changed username.
        """
        return self._state.adding or self.username != getattr(self, "_loaded_username", None)

    def save(self, *args: object, **kwargs: object) -> None:
        """Saves the user, refusing to write a stale copy over an anonymized user.

        A copy read before the user was anonymized would otherwise restore the personal data, for example when an AD
        login and the anonymization run at the same time. The row is locked first, so a save that waits for a running
        anonymization sees its result.

        Args:
            *args (object): Positional arguments for ``Model.save``.
            **kwargs (object): Keyword arguments for ``Model.save``.
        """
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            self._refuse_stale_copy_of_anonymized_user(using)
            super().save(*args, **kwargs)

    def update_ad_groups(self, ad_group_names: list[str]) -> None:
        """Updates the user's AD groups from a login, unless the user has been anonymized.

        Args:
            ad_group_names (list[str]): Names of the AD groups the login claims the user belongs to.
        """
        with transaction.atomic():
            self._refuse_stale_copy_of_anonymized_user()
            super().update_ad_groups(ad_group_names)

    def _refuse_stale_copy_of_anonymized_user(self, using: Optional[str] = None) -> None:
        """Locks the user row and refuses changes through a copy read before the user was anonymized.

        Must be called inside a transaction on the same database. The row is locked without a condition and the
        anonymization time is checked afterwards. A locking query that filtered on it would be checked against the
        last committed row, so while an anonymization is still running the row would not match, would not be locked
        and the check would not wait.

        Args:
            using (Optional[str]): The database alias of the transaction. None uses the default routing.

        Raises:
            PermissionDenied: If the user has been anonymized but this copy isn't.
        """
        if self._state.adding or self.is_anonymized:
            return
        anonymized_at = (
            User.objects.db_manager(using)
            .select_for_update()
            .filter(pk=self.pk)
            .values_list("anonymized_at", flat=True)
            .first()
        )
        if anonymized_at is not None:
            raise PermissionDenied("An anonymized user can't be changed.")

    def location_is_in_operational_area(self, location):
        """
        Check if given location is within the operational area defined for user
        """
        if self.is_superuser or self.bypass_operational_area:
            return True

        groups = Group.objects.filter(user=self).prefetch_related("operational_area", "operational_area__areas")
        return (
            self.operational_areas.filter(location__contains=location).exists()
            or groups.filter(operational_area__areas__location__contains=location).exists()
        )

    def has_bypass_responsible_entity_permission(self):
        return self.is_superuser or self.bypass_responsible_entity

    def has_activation_status_change_permission(self):
        return self.is_superuser

    def can_create_responsible_entity_devices(self):
        from traffic_control.models import GroupResponsibleEntity

        return (
            self.has_bypass_responsible_entity_permission()
            or self.responsible_entities.exists()
            or GroupResponsibleEntity.objects.filter(group__in=self.groups.all())
            .values("responsible_entities")
            .exists()
        )

    def has_responsible_entity_permission(self, responsible_entity: Optional["ResponsibleEntity"]) -> bool:
        """
        Check if user has permissions to edit given device based on ResponsibleEntity
        """
        if self.has_bypass_responsible_entity_permission() or responsible_entity is None:
            return True

        return (
            responsible_entity.get_ancestors(include_self=True)
            .filter(Q(users=self) | Q(groups__group__in=self.groups.all()))
            .exists()
        )

    def is_oidc_user(self) -> bool:
        """
        Check if user can authenticate via Azure AD (OIDC through Tunnistamo).

        Returns:
            bool: True if user has a social auth association with Tunnistamo provider.
        """
        return self.social_auth.filter(provider="tunnistamo").exists()

    def is_local_user(self) -> bool:
        """
        Check if user can authenticate via local password.

        Returns:
            bool: True if user has a usable password set.
        """
        return self.has_usable_password()

    def get_auth_type(self) -> Tuple[str, Optional[str]]:
        """
        Get user's authentication type with display color.

        Returns:
            Tuple[str, Optional[str]]: Display text and color code.
                - ("Local", "red") for password-only authentication
                - ("Azure AD", "green") for OIDC-only authentication
                - ("Both", "chocolate") for both authentication methods
                - ("None", None) for no authentication method
        """
        has_local = self.is_local_user()
        has_oidc = self.is_oidc_user()

        if has_local and has_oidc:
            return ("Both", "chocolate")
        if has_local:
            return ("Local", "red")
        if has_oidc:
            return ("Azure AD", "green")
        return ("None", None)

    class Meta:
        verbose_name = _("User")
        verbose_name_plural = _("Users")

    # NOTE (2026-02-17 thiago) declare field dependencies so suggest_queryset_optimizations can introspect this
    @requires_fields("username", "email", "first_name", "last_name", "anonymized_at")
    def __str__(self) -> str:
        """Returns the user's name and email, or the username if that is empty or the user is anonymized.

        An anonymized user and the system user have no name or email, so without the username they would show as an
        empty string, for example as the creator of a traffic sign or the actor of an audit log entry.

        Returns:
            str: Description of the user.
        """
        if self.is_anonymized:
            return self.username
        return super().__str__() or self.username


class UserDeactivationStatus(models.Model):
    """
    Tracks the deactivation status and email notification history for inactive users.

    This model maintains the state of the user deactivation workflow, including
    timestamps for when warning emails were sent and when the user was deactivated.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="deactivation_status",
        verbose_name=_("User"),
    )
    one_month_email_sent_at = models.DateTimeField(
        verbose_name=_("One month warning email sent at"),
        null=True,
        blank=True,
        help_text=_("Timestamp when the 30-day warning email was sent."),
    )
    one_week_email_sent_at = models.DateTimeField(
        verbose_name=_("One week warning email sent at"),
        null=True,
        blank=True,
        help_text=_("Timestamp when the 7-day warning email was sent."),
    )
    one_day_email_sent_at = models.DateTimeField(
        verbose_name=_("One day warning email sent at"),
        null=True,
        blank=True,
        help_text=_("Timestamp when the 1-day warning email was sent."),
    )
    deactivated_at = models.DateTimeField(
        verbose_name=_("Deactivated at"),
        null=True,
        blank=True,
        help_text=_("Timestamp when the user was deactivated."),
    )

    class Meta:
        verbose_name = _("User Deactivation Status")
        verbose_name_plural = _("User Deactivation Statuses")
        db_table = "user_deactivation_status"

    def __str__(self) -> str:
        """
        String representation of the deactivation status.

        Returns:
            str: User's username with deactivation status.
        """
        status = "deactivated" if self.deactivated_at else "pending"
        return f"{self.user.username} - {status}"


class UserSession(AbstractBaseSession):
    """Database-backed session that records which user it belongs to.

    Replaces the default ``django.contrib.sessions`` model so that a user's sessions can be listed and
    terminated without decoding every session in the database. The extra columns are copied from the
    session data on every save by ``users.session_store.SessionStore``.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sessions",
        verbose_name=_("User"),
    )
    user_agent = models.CharField(_("User agent"), max_length=512, blank=True)
    logged_in_at = models.DateTimeField(_("Logged in at"), null=True, blank=True)

    class Meta(AbstractBaseSession.Meta):
        verbose_name = _("User session")
        verbose_name_plural = _("User sessions")

    def __str__(self) -> str:
        """Returns a description that does not reveal the session key.

        The inherited ``__str__`` returns the session key, which is a credential. It would be shown, for
        example, on the admin's delete confirmation page of a user, which lists the objects to be deleted.

        Returns:
            str: The session's public identifier, shortened.
        """
        from users.sessions import session_public_id

        return session_public_id(self.session_key)[:8]

    @classmethod
    def get_session_store_class(cls) -> type["SessionStore"]:
        """Returns the session store class that uses this model.

        Returns:
            type: The ``users.session_store.SessionStore`` class.
        """
        from users.session_store import SessionStore

        return SessionStore


class UserAnonymizationRun(models.Model):
    """Run log of one user anonymization run, started by the command, the admin or the shell.

    Users are listed only by ``User.id``. ``User.uuid`` is never stored, because it is the AD object id and can be
    linked back to the person. Failures store no exception text, because database errors can quote column values.
    """

    id = models.BigAutoField(primary_key=True)
    started_at = models.DateTimeField(_("Started at"), auto_now_add=True)
    completed_at = models.DateTimeField(_("Completed at"), null=True, blank=True)
    status = models.CharField(
        _("Status"),
        max_length=20,
        choices=UserAnonymizationRunStatus.choices,
        default=UserAnonymizationRunStatus.IN_PROGRESS,
    )
    source = models.CharField(
        _("Source"),
        max_length=20,
        choices=UserAnonymizationSource.choices,
        help_text=_("Where the anonymization run was started from."),
    )
    initiated_by = models.ForeignKey(
        User,
        verbose_name=_("Initiated by"),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text=_("User who started the run. The system user for the management command."),
    )
    dry_run = models.BooleanField(_("Dry run"), default=False, help_text=_("Whether no users were changed."))
    retention_check_skipped = models.BooleanField(
        _("Retention check skipped"),
        default=False,
        help_text=_("Whether users were anonymized without requiring 10 years since deactivation."),
    )
    requested_count = models.IntegerField(_("Requested users"), default=0)
    anonymized_count = models.IntegerField(_("Anonymized users"), default=0)
    skipped_count = models.IntegerField(_("Skipped users"), default=0)
    failed_count = models.IntegerField(_("Failed users"), default=0)
    without_deactivation_time_count = models.IntegerField(
        _("Inactive users without deactivation time"),
        default=0,
        help_text=_(
            "Number of inactive users who had no deactivation time when the run ended. They are never anonymized "
            "automatically. The user list's deactivation time filter shows the current ones."
        ),
    )
    anonymized_users = models.JSONField(
        _("Anonymized users"),
        default=list,
        blank=True,
        help_text=_("Ids of the anonymized users. On a dry run, the users that would be anonymized."),
    )
    skipped_users = models.JSONField(
        _("Skipped users"),
        default=list,
        blank=True,
        help_text=_("Ids of the requested users that were not anonymized, with the reason."),
    )
    failures = models.JSONField(
        _("Failures"),
        default=list,
        blank=True,
        help_text=_("Ids of the users whose anonymization failed, with the failed step and error type."),
    )
    error_message = models.TextField(
        _("Error message"),
        blank=True,
        default="",
        help_text=_("Error message if the whole run failed."),
    )

    class Meta:
        db_table = "user_anonymization_run"
        verbose_name = _("User Anonymization Run")
        verbose_name_plural = _("User Anonymization Runs")
        ordering = ["-started_at"]

    def __str__(self) -> str:
        """Returns the start time, source, status and mode of the run.

        Returns:
            str: Description of the run.
        """
        mode = "DRY RUN" if self.dry_run else "ANONYMIZE"
        started = self.started_at.strftime("%Y-%m-%d %H:%M:%S") if self.started_at else "-"
        return f"{started} - {self.get_source_display()} - {self.get_status_display()} ({mode})"
