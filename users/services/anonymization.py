"""Anonymization of the personal data of users who have been deactivated for a long time.

A user who has been deactivated for ``ANONYMIZATION_AFTER_YEARS`` years is anonymized: personal data is removed
permanently, not pseudonymized. Anonymization can be started from three places, and every start is written to the
``UserAnonymizationRun`` run log:

- the ``anonymize_deactivated_users`` management command, run daily from cron;
- the superuser-only "Anonymize selected users" admin action;
- ``anonymize_users()`` called from ``manage.py shell`` for exceptional cases, which may skip the retention rule.
"""

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from auditlog.context import disable_auditlog
from auditlog.models import LogEntry
from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from dateutil.relativedelta import relativedelta
from django.contrib.admin.models import LogEntry as AdminLogEntry
from django.contrib.auth.hashers import make_password
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError, transaction
from django.db.models import Q, QuerySet, TextField
from django.db.models.functions import Cast
from django.utils import timezone
from guardian.models import UserObjectPermission
from helusers.models import OIDCBackChannelLogoutEvent
from rest_framework.authtoken.models import Token, TokenProxy
from social_django.models import Code, UserSocialAuth

from users.enums import UserAnonymizationRunStatus, UserAnonymizationSkipReason, UserAnonymizationSource
from users.models import (
    ANONYMIZED_USERNAME_PREFIX,
    User,
    UserAnonymizationRun,
    UserDeactivationStatus,
    UserSession,
)

logger = logging.getLogger(__name__)

ANONYMIZATION_AFTER_YEARS = 10
PROTECTED_USERNAMES = frozenset({"system", "AnonymousUser"})
USER_M2M_FIELDS = ("groups", "user_permissions", "ad_groups", "operational_areas", "responsible_entities")


class UserAnonymizationError(Exception):
    """Raised when one step of anonymizing a user fails.

    The message names only the failed step, so that no personal data ends up in logs or the run log. The original
    exception is available as ``__cause__``.
    """

    def __init__(self, step: str) -> None:
        """Initializes the error.

        Args:
            step (str): Name of the anonymization step that failed.
        """
        super().__init__(f"Anonymization step '{step}' failed")
        self.step = step


def get_retention_cutoff(now: datetime) -> datetime:
    """Returns the latest deactivation time that makes a user eligible for anonymization.

    Args:
        now (datetime): Current time.

    Returns:
        datetime: ``now`` minus ``ANONYMIZATION_AFTER_YEARS`` years.
    """
    return now - relativedelta(years=ANONYMIZATION_AFTER_YEARS)


def get_users_to_anonymize(now: datetime) -> QuerySet[User]:
    """Returns the users who have been deactivated long enough to be anonymized.

    Args:
        now (datetime): Current time.

    Returns:
        QuerySet[User]: Inactive, not yet anonymized users deactivated at least ``ANONYMIZATION_AFTER_YEARS`` years
            ago, excluding protected system users.
    """
    return (
        User.objects.filter(
            is_active=False,
            anonymized_at__isnull=True,
            deactivation_status__deactivated_at__lte=get_retention_cutoff(now),
        )
        .exclude(username__in=PROTECTED_USERNAMES)
        .select_related("deactivation_status")
        .order_by("pk")
    )


def get_inactive_users_without_deactivation_time() -> QuerySet[User]:
    """Returns the inactive users that the retention rule can never select, because they have no deactivation time.

    These are users deactivated before deactivation statuses existed, or whose status was deleted. They can only be
    anonymized from the shell with ``skip_retention_check=True``.

    Returns:
        QuerySet[User]: The inactive, not anonymized users without a deactivation time, ordered by id.
    """
    return (
        User.objects.filter(
            is_active=False, anonymized_at__isnull=True, deactivation_status__deactivated_at__isnull=True
        )
        .exclude(username__in=PROTECTED_USERNAMES)
        .order_by("pk")
    )


def get_skip_reason(
    user: User, now: datetime, skip_retention_check: bool = False
) -> Optional[UserAnonymizationSkipReason]:
    """Tells why a user may not be anonymized now.

    Args:
        user (User): The user to check.
        now (datetime): Current time.
        skip_retention_check (bool): If True, the user does not have to be deactivated for
            ``ANONYMIZATION_AFTER_YEARS`` years.

    Returns:
        Optional[UserAnonymizationSkipReason]: The reason, or None if the user may be anonymized.
    """
    checks = (
        (lambda: user.username in PROTECTED_USERNAMES, UserAnonymizationSkipReason.PROTECTED),
        (lambda: user.is_anonymized, UserAnonymizationSkipReason.ALREADY_ANONYMIZED),
        (lambda: user.is_active, UserAnonymizationSkipReason.ACTIVE),
        (
            lambda: not skip_retention_check and not _is_past_retention(user, now),
            UserAnonymizationSkipReason.NOT_ELIGIBLE,
        ),
    )
    return next((reason for is_blocked, reason in checks if is_blocked()), None)


def _is_past_retention(user: User, now: datetime) -> bool:
    """Tells whether the user was deactivated at least ``ANONYMIZATION_AFTER_YEARS`` years ago.

    Args:
        user (User): The user to check.
        now (datetime): Current time.

    Returns:
        bool: True if the user has a deactivation time that is old enough.
    """
    status = getattr(user, "deactivation_status", None)
    deactivated_at = status.deactivated_at if status else None
    return deactivated_at is not None and deactivated_at <= get_retention_cutoff(now)


def run_anonymization(
    users: Iterable[User],
    *,
    source: UserAnonymizationSource,
    initiated_by: Optional[User],
    dry_run: bool = False,
    skip_retention_check: bool = False,
) -> UserAnonymizationRun:
    """Anonymizes the given users and records the run in the run log.

    This is the single entry point of all anonymization sources. Each user is anonymized in its own transaction, so
    a failure rolls back only that user.

    Args:
        users (Iterable[User]): The users requested to be anonymized. Users that may not be anonymized are skipped.
        source (UserAnonymizationSource): Where the run was started from.
        initiated_by (Optional[User]): The user who started the run.
        dry_run (bool): If True, record which users would be anonymized without changing them.
        skip_retention_check (bool): If True, users do not have to be deactivated for
            ``ANONYMIZATION_AFTER_YEARS`` years. They must still be inactive.

    Returns:
        UserAnonymizationRun: The completed run log entry.

    Raises:
        Exception: Any unexpected error that stops the whole run, after it has been recorded as a failed run.
    """
    run = UserAnonymizationRun.objects.create(
        source=source,
        initiated_by=initiated_by,
        dry_run=dry_run,
        retention_check_skipped=skip_retention_check,
    )
    try:
        _process_users(run, list(users), dry_run, skip_retention_check)
    except Exception as error:
        _log_failure("User anonymization run %s failed: %s", run.pk, type(error).__name__)
        _save_run(run, UserAnonymizationRunStatus.FAILED, error_message=f"{type(error).__name__}, see application logs")
        raise
    return run


def _process_users(run: UserAnonymizationRun, users: list[User], dry_run: bool, skip_retention_check: bool) -> None:
    """Anonymizes or skips each user and saves the outcome to the run.

    Args:
        run (UserAnonymizationRun): The run being recorded.
        users (list[User]): The requested users.
        dry_run (bool): If True, users are not changed.
        skip_retention_check (bool): If True, the retention rule is not applied.
    """
    now = timezone.now()
    run.requested_count = len(users)
    for user in users:
        reason = get_skip_reason(user, now, skip_retention_check)
        if reason is not None:
            _record_skip(run, user, reason)
        elif dry_run:
            run.anonymized_users.append(str(user.pk))
        else:
            _anonymize_into_run(run, user, now, skip_retention_check)
        # Saved after the user's own commit, so a process killed between the two loses only that user from the list.
        # The user still has anonymized_at set.
        _save_progress(run)

    # Counted after processing, so that users anonymized in this run are not counted. Only the count is stored: the
    # same users would otherwise be listed again in every daily run, and the admin user list filter shows them.
    run.without_deactivation_time_count = get_inactive_users_without_deactivation_time().count()
    _save_run(run, _resolve_status(run))


def _anonymize_into_run(run: UserAnonymizationRun, user: User, now: datetime, skip_retention_check: bool) -> None:
    """Anonymizes one user and records the outcome in the run.

    Args:
        run (UserAnonymizationRun): The run being recorded.
        user (User): The user to anonymize.
        now (datetime): The anonymization time.
        skip_retention_check (bool): If True, the retention rule is not applied.
    """
    try:
        skip_reason = anonymize_user(user, now, skip_retention_check)
    except UserAnonymizationError as error:
        _record_failure(run, user, error.step, error.__cause__ or error)
        return
    except DatabaseError as error:
        # Raised outside the steps, e.g. a lock timeout or deadlock while locking the user, or an error at commit. The
        # user's transaction has been rolled back, so the run continues with the next user.
        _record_failure(run, user, "transaction", error)
        return

    if skip_reason is None:
        run.anonymized_users.append(str(user.pk))
    else:
        _record_skip(run, user, skip_reason)


def _record_failure(run: UserAnonymizationRun, user: User, step: str, error: BaseException) -> None:
    """Logs a failed user and records it in the run with the step and error type, without the error message.

    Args:
        run (UserAnonymizationRun): The run being recorded.
        user (User): The user whose anonymization failed.
        step (str): The step that failed.
        error (BaseException): The original error.
    """
    error_type = type(error).__name__
    _log_failure("Anonymization of user %s failed in step %s: %s", user.pk, step, error_type)
    run.failures.append({"user_id": str(user.pk), "step": step, "error_type": error_type})


def _log_failure(message: str, *args: object) -> None:
    """Logs a failure without the traceback at error level, and with the traceback at debug level.

    The error log goes to Sentry, which would attach the local variables of each frame to a traceback. They include the
    user being anonymized, so its personal data would end up in Sentry. Must be called inside an ``except`` block.

    Args:
        message (str): The log message.
        *args (object): The message arguments.
    """
    logger.error(message, *args)
    logger.debug(message, *args, exc_info=True)


def _record_skip(run: UserAnonymizationRun, user: User, reason: UserAnonymizationSkipReason) -> None:
    """Records a user that was not anonymized.

    Args:
        run (UserAnonymizationRun): The run being recorded.
        user (User): The skipped user.
        reason (UserAnonymizationSkipReason): Why the user was skipped.
    """
    run.skipped_users.append({"user_id": str(user.pk), "reason": reason.value})


def _resolve_status(run: UserAnonymizationRun) -> UserAnonymizationRunStatus:
    """Returns the final status of a run that completed.

    Args:
        run (UserAnonymizationRun): The run being recorded.

    Returns:
        UserAnonymizationRunStatus: Success without failures, partially failed when some users were anonymized,
            and failed otherwise.
    """
    if not run.failures:
        return UserAnonymizationRunStatus.SUCCESS
    if run.anonymized_users:
        return UserAnonymizationRunStatus.PARTIALLY_FAILED
    return UserAnonymizationRunStatus.FAILED


PROGRESS_FIELDS = (
    "requested_count",
    "anonymized_count",
    "skipped_count",
    "failed_count",
    "anonymized_users",
    "skipped_users",
    "failures",
)


def _update_counts(run: UserAnonymizationRun) -> None:
    """Sets the counts of a run from its user lists.

    Args:
        run (UserAnonymizationRun): The run being recorded.
    """
    run.anonymized_count = len(run.anonymized_users)
    run.skipped_count = len(run.skipped_users)
    run.failed_count = len(run.failures)


def _save_progress(run: UserAnonymizationRun) -> None:
    """Saves the users processed so far, so that a run that is killed still shows whom it anonymized.

    Each user is committed in its own transaction, so the run log must keep up with them.

    Args:
        run (UserAnonymizationRun): The run being recorded.
    """
    _update_counts(run)
    run.save(update_fields=PROGRESS_FIELDS)


def _save_run(run: UserAnonymizationRun, status: UserAnonymizationRunStatus, error_message: str = "") -> None:
    """Saves the counts, status and completion time of a run.

    Args:
        run (UserAnonymizationRun): The run being recorded.
        status (UserAnonymizationRunStatus): The final status.
        error_message (str): The error message of a run that crashed.
    """
    _update_counts(run)
    run.status = status
    run.error_message = error_message
    run.completed_at = timezone.now()
    run.save()


def anonymize_users(
    user_ids: Iterable[UUID | str],
    initiated_by: User,
    *,
    skip_retention_check: bool = False,
    dry_run: bool = False,
) -> UserAnonymizationRun:
    """Anonymizes the given users from ``manage.py shell``, for exceptional cases.

    Example::

        from users.models import User
        from users.services.anonymization import anonymize_users

        me = User.objects.get(username="<your username>")
        run = anonymize_users(["<user id>"], initiated_by=me, skip_retention_check=True)
        print(run.status, run.anonymized_users, run.skipped_users, run.failures)

    Args:
        user_ids (Iterable[UUID | str]): ``User.id`` values of the users to anonymize.
        initiated_by (User): The person running the anonymization. Recorded in the run log.
        skip_retention_check (bool): If True, anonymize inactive users even if they were deactivated less than
            ``ANONYMIZATION_AFTER_YEARS`` years ago.
        dry_run (bool): If True, record which users would be anonymized without changing them.

    Returns:
        UserAnonymizationRun: The completed run log entry.

    Raises:
        ValueError: If ``initiated_by`` is not a saved user, or some of the ids are not valid or do not match a user.
    """
    if not isinstance(initiated_by, User) or initiated_by.pk is None:
        raise ValueError("initiated_by must be the saved User who runs the anonymization.")

    # Parsed as UUIDs, so ids written in upper case or without dashes match too. An invalid id raises ValueError.
    requested_ids = {UUID(str(user_id)) for user_id in user_ids}
    users = list(User.objects.filter(pk__in=requested_ids).select_related("deactivation_status").order_by("pk"))
    missing_ids = requested_ids - {user.pk for user in users}
    if missing_ids:
        raise ValueError(f"No users found with ids: {', '.join(sorted(str(user_id) for user_id in missing_ids))}")

    return run_anonymization(
        users,
        source=UserAnonymizationSource.SHELL,
        initiated_by=initiated_by,
        dry_run=dry_run,
        skip_retention_check=skip_retention_check,
    )


def anonymize_user(
    user: User, now: Optional[datetime] = None, skip_retention_check: bool = False
) -> Optional[UserAnonymizationSkipReason]:
    """Anonymizes one user permanently, in a single transaction, if the user may still be anonymized.

    The user row is locked and read again, and the eligibility is checked on that row. So a user who was reactivated
    or anonymized after the caller's own check is skipped, and a reactivation that starts during the anonymization
    waits for it to finish. Auditlog is disabled, so the anonymization writes no new log entries about the user.

    Args:
        user (User): The user to anonymize.
        now (Optional[datetime]): The anonymization time. Defaults to the current time.
        skip_retention_check (bool): If True, the user does not have to be deactivated for
            ``ANONYMIZATION_AFTER_YEARS`` years.

    Returns:
        Optional[UserAnonymizationSkipReason]: None if the user was anonymized, otherwise why the user was skipped.

    Raises:
        UserAnonymizationError: If the user no longer exists or a step fails. All changes to the user are rolled back.
        DatabaseError: If locking the user or the commit fails, for example on a lock timeout or a deadlock. All
            changes to the user are rolled back.
    """
    now = now or timezone.now()
    with transaction.atomic(), disable_auditlog():
        locked_user = _lock_user(user)
        skip_reason = get_skip_reason(locked_user, now, skip_retention_check)
        if skip_reason is None:
            for step in ANONYMIZATION_STEPS:
                _run_step(step, locked_user, now)
    return skip_reason


def _lock_user(user: User) -> User:
    """Locks the user row until the end of the transaction and returns it read again.

    Args:
        user (User): The user to lock.

    Returns:
        User: The current user row, with its deactivation status.

    Raises:
        UserAnonymizationError: If the user no longer exists.
    """
    try:
        return User.objects.select_for_update(of=("self",)).select_related("deactivation_status").get(pk=user.pk)
    except User.DoesNotExist as error:
        raise UserAnonymizationError("_lock_user") from error


def _run_step(step: Callable[[User, datetime], None], user: User, now: datetime) -> None:
    """Runs one anonymization step and names the step if it fails.

    Args:
        step (Callable[[User, datetime], None]): The step to run.
        user (User): The user being anonymized.
        now (datetime): The anonymization time.

    Raises:
        UserAnonymizationError: If the step raises an exception.
    """
    try:
        step(user, now)
    except Exception as error:
        raise UserAnonymizationError(step.__name__) from error


def _purge_login_traces(user: User, now: datetime) -> None:
    """Deletes login attempt records, which hold IP addresses and user agents, and other login traces.

    Must run before the username and email are changed, because axes records are matched by the login names in
    ``_login_names``. The match is exact, so failure log rows with a mistyped username are not found, and rows written
    under an email the user had earlier are not found either. This is safe only while
    ``AXES_ENABLE_ACCESS_FAILURE_LOG`` is off, see the axes settings.

    Email is not unique. Records matched by an email that another user also has can't be told apart by owner, so
    they are kept rather than deleting the other user's records.

    Args:
        user (User): The user being anonymized.
        now (datetime): The anonymization time.
    """
    login_names = _login_names(user)
    for axes_model in (AccessAttempt, AccessLog, AccessFailureLog):
        axes_model.objects.filter(username__in=login_names).delete()
    OIDCBackChannelLogoutEvent.objects.filter(sub=str(user.uuid)).delete()
    if user.email and not _email_is_shared(user):
        Code.objects.filter(email__iexact=user.email).delete()


def _login_names(user: User) -> list[str]:
    """Returns the names that axes may have stored the user's login records under.

    axes stores ``user.get_username()``, which helusers returns as the email for users whose username was generated
    from the AD uuid (``u-…``), and the username for others. The username is included in both cases. The email is
    included only when it is the user's login name and no other user has it, because another user's login records
    can be stored under the same email.

    Args:
        user (User): The user being anonymized, with its personal data still in place.

    Returns:
        list[str]: The distinct, non-empty login names, sorted.
    """
    login_names = {name for name in (user.username, user.get_username()) if name}
    if user.email in login_names and _email_is_shared(user):
        login_names.discard(user.email)
    return sorted(login_names)


def _email_is_shared(user: User) -> bool:
    """Returns whether another user has the same email, ignoring case.

    Anonymized users have no email, so they never share one.

    Args:
        user (User): The user being anonymized, with its personal data still in place.

    Returns:
        bool: True if the user has an email and another user has the same one.
    """
    return bool(user.email) and User.objects.exclude(pk=user.pk).filter(email__iexact=user.email).exists()


def _scrub_audit_logs(user: User, now: datetime) -> None:
    """Removes the user's personal data from audit logs.

    Entries where the user is the actor are kept and still point to the anonymized user row, so the change history
    of other objects stays. The actor email and IP data stored in auditlog entries are removed. Entries about the user
    record itself hold its personal data and are deleted, and so are the Django admin log entries about the user and
    its related objects, whose descriptions can hold the user's name or email. The Django admin log entries the user
    made about other objects are kept.

    Must run before the related objects are deleted, because their ids are needed to find the entries.

    Args:
        user (User): The user being anonymized.
        now (datetime): The anonymization time.
    """
    LogEntry.objects.filter(actor=user).update(actor_email=None, remote_addr=None, remote_port=None)

    user_content_type = ContentType.objects.get_for_model(User)
    LogEntry.objects.filter(content_type=user_content_type, object_pk=str(user.pk)).delete()
    AdminLogEntry.objects.filter(_admin_log_entries_about(user) | _admin_log_entries_naming(user)).delete()


def _admin_log_entries_about(user: User) -> Q:
    """Returns a filter that matches the Django admin log entries about the user and its related objects.

    Args:
        user (User): The user being anonymized.

    Returns:
        Q: The filter for ``django.contrib.admin`` log entries.
    """
    object_ids_by_model = (
        (User, [user.pk]),
        (TokenProxy, [user.pk]),  # The DRF token admin uses the user id as the object id
        (Token, Token.objects.filter(user=user).values_list("pk", flat=True)),
        # The status uses the user as its primary key. Its log entries are found even after the status was deleted.
        (UserDeactivationStatus, [user.pk]),
        (UserSocialAuth, UserSocialAuth.objects.filter(user=user).values_list("pk", flat=True)),
        (UserObjectPermission, UserObjectPermission.objects.filter(user=user).values_list("pk", flat=True)),
        (UserSession, UserSession.objects.filter(user=user).values_list("pk", flat=True)),
    )
    content_types = ContentType.objects.get_for_models(
        *(model for model, _object_ids in object_ids_by_model), for_concrete_models=False
    )
    condition = Q()
    for model, object_ids in object_ids_by_model:
        condition |= Q(content_type=content_types[model], object_id__in=[str(object_id) for object_id in object_ids])
    return condition


def _remove_credentials_and_relations(user: User, now: datetime) -> None:
    """Deletes credentials and sessions and removes the user's group, permission and area relations.

    The social auth rows are deleted, because their ``uid`` is the AD object id. A later AD login of the same person
    creates a new user with no rights.

    Args:
        user (User): The user being anonymized.
        now (datetime): The anonymization time.
    """
    Token.objects.filter(user=user).delete()
    UserSession.objects.filter(user=user).delete()
    UserObjectPermission.objects.filter(user=user).delete()
    for field_name in USER_M2M_FIELDS:
        getattr(user, field_name).clear()
    UserSocialAuth.objects.filter(user=user).delete()


def _scrub_deactivation_status(user: User, now: datetime) -> None:
    """Clears the warning email times of the deactivation status, keeping the deactivation time.

    Args:
        user (User): The user being anonymized.
        now (datetime): The anonymization time.
    """
    UserDeactivationStatus.objects.filter(user=user).update(
        one_month_email_sent_at=None,
        one_week_email_sent_at=None,
        one_day_email_sent_at=None,
    )


def _anonymize_user_fields(user: User, now: datetime) -> None:
    """Removes the personal data and rights from the user row and sets the anonymization time.

    Uses ``QuerySet.update()``, so no ``post_save`` signal deletes the deactivation status and auditlog writes no
    entry. ``uuid`` is the AD object id, so it is replaced with a random one.

    Args:
        user (User): The user being anonymized.
        now (datetime): The anonymization time.
    """
    User.objects.filter(pk=user.pk).update(
        username=get_anonymized_username(user),
        uuid=uuid4(),
        first_name="",
        last_name="",
        email="",
        department_name=None,
        additional_information="",
        password=make_password(None),
        last_login=None,
        last_api_use=None,
        reactivated_at=None,
        is_staff=False,
        is_superuser=False,
        bypass_operational_area=False,
        bypass_responsible_entity=False,
        receives_admin_notification_emails=False,
        anonymized_at=now,
    )


def get_anonymized_username(user: User) -> str:
    """Returns the username of the user after anonymization.

    Every username is replaced. A username that helusers generated from the AD uuid (``u-…``) is not kept either,
    because it encodes the AD object id and can be decoded back to it.

    Args:
        user (User): The user being anonymized.

    Returns:
        str: ``anonymized-<user id hex>``.
    """
    return f"{ANONYMIZED_USERNAME_PREFIX}{user.pk.hex}"


def _admin_log_entries_naming(user: User) -> Q:
    """Returns a filter that matches the Django admin log entries whose description names the user.

    Covers login trace and social auth rows that were deleted earlier through the admin, so their ids are no longer
    known. axes describes its rows with the login name (see ``_login_names``) and IP address, and social auth with
    the user's name and email. The descriptions are matched exactly by their format. Email is not unique, so another
    user can have the same social auth description: entries about other users' existing social auth rows are excluded
    by id. Entries about social auth rows that were already deleted can't be told apart by owner, so they are matched
    by description only.

    Args:
        user (User): The user being anonymized, with its personal data still in place.

    Returns:
        Q: The filter for ``django.contrib.admin`` log entries.
    """
    content_types = ContentType.objects.get_for_models(AccessFailureLog, AccessLog, UserSocialAuth)
    condition = Q()
    for login_name in _login_names(user):
        condition |= Q(
            content_type=content_types[AccessFailureLog], object_repr__startswith=f"Failed access: user {login_name} "
        ) | Q(content_type=content_types[AccessLog], object_repr__startswith=f"Access Log for {login_name} @ ")
    if str(user):
        other_users_social_auth_ids = (
            UserSocialAuth.objects.exclude(user=user)
            .annotate(pk_text=Cast("pk", output_field=TextField()))
            .values("pk_text")
        )
        condition |= Q(content_type=content_types[UserSocialAuth], object_repr=str(user)) & ~Q(
            object_id__in=other_users_social_auth_ids
        )
    return condition


ANONYMIZATION_STEPS: tuple[Callable[[User, datetime], None], ...] = (
    _purge_login_traces,
    _scrub_audit_logs,
    _remove_credentials_and_relations,
    _scrub_deactivation_status,
    _anonymize_user_fields,
)
