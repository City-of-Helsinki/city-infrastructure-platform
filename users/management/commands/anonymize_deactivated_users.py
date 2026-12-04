"""Django management command to anonymize users who have been deactivated for 10 years.

Suggested cron schedule: Daily at 4 AM via cron: 0 4 * * *
"""

from typing import Any

from auditlog.context import set_actor
from django.core.management.base import CommandError, CommandParser
from django.utils import timezone

from command_tracker.management.trackable_command import TrackableCommand
from users.enums import UserAnonymizationRunStatus, UserAnonymizationSource
from users.models import User, UserAnonymizationRun
from users.services.anonymization import ANONYMIZATION_AFTER_YEARS, get_users_to_anonymize, run_anonymization
from users.utils import get_system_user


class Command(TrackableCommand):
    """Anonymize users who have been deactivated for 10 years."""

    help = f"Anonymize users who have been deactivated for {ANONYMIZATION_AFTER_YEARS} years or more"

    def add_arguments(self, parser: CommandParser) -> None:
        """Adds command-line arguments.

        Args:
            parser (CommandParser): Argument parser to add arguments to.
        """
        parser.add_argument(
            "--dry-run",
            action="store_true",
            dest="dry_run",
            default=False,
            help="List the users that would be anonymized without changing them. The run is still logged.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Anonymizes the eligible users and prints a summary of the run.

        Args:
            *args (Any): Positional arguments.
            **options (Any): Command options including 'dry_run'.

        Raises:
            CommandError: If the anonymization run fails, or anonymizing some of the users fails.
        """
        dry_run = options["dry_run"]
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN MODE - No users will be changed"))

        system_user = get_system_user()
        try:
            with set_actor(system_user):
                run = run_anonymization(
                    get_users_to_anonymize(timezone.now()),
                    source=UserAnonymizationSource.COMMAND,
                    initiated_by=system_user,
                    dry_run=dry_run,
                )
        except Exception as error:
            # Raised without the original traceback, whose local variables hold users' personal data
            raise CommandError(f"Anonymization run failed ({type(error).__name__}), see the run log") from None
        self._print_summary(run)
        if run.failed_count:
            # A non-zero exit status, so that cron monitoring notices the failed users
            raise CommandError(f"Anonymization of {run.failed_count} user(s) failed, see run {run.pk} in the run log")

    def _print_summary(self, run: UserAnonymizationRun) -> None:
        """Prints the outcome of the run.

        A dry run lists the users that would be anonymized with their username and deactivation time, so they can be
        reviewed. A real run lists ids only, because the personal data no longer exists.

        Args:
            run (UserAnonymizationRun): The completed run.
        """
        self.stdout.write(f"Run {run.pk}: status {run.status}")
        if run.dry_run:
            self._print_users_to_anonymize(run.anonymized_users)
        else:
            self.stdout.write(f"Anonymized: {run.anonymized_count}")
            for user_id in run.anonymized_users:
                self.stdout.write(f"  {user_id}")
        self.stdout.write(f"Skipped: {run.skipped_count}")
        self.stdout.write(f"Failed: {run.failed_count}")
        for failure in run.failures:
            self.stderr.write(f"  {failure['user_id']}: step {failure['step']} ({failure['error_type']})")
        self._print_users_without_deactivation_time(run.users_without_deactivation_time)

        style = self.style.SUCCESS if run.status == UserAnonymizationRunStatus.SUCCESS else self.style.ERROR
        self.stdout.write(style(f"Anonymization run {run.pk} finished with status {run.get_status_display()}"))

    def _print_users_without_deactivation_time(self, user_ids: list[str]) -> None:
        """Warns about inactive users who have no deactivation time, so the command can never anonymize them.

        Written to the error output with ids only, so that cron output shows them without personal data.

        Args:
            user_ids (list[str]): Ids of the inactive users without a deactivation time.
        """
        if not user_ids:
            return
        self.stderr.write(
            self.style.WARNING(
                f"Inactive users without a deactivation time: {len(user_ids)}. They are never anonymized "
                "automatically; anonymize them from the shell if needed."
            )
        )
        for user_id in user_ids:
            self.stderr.write(f"  {user_id}")

    def _print_users_to_anonymize(self, user_ids: list[str]) -> None:
        """Prints the users that a dry run would anonymize, one per line.

        Args:
            user_ids (list[str]): Ids of the users that would be anonymized.
        """
        self.stdout.write(f"Would anonymize: {len(user_ids)}")
        users = User.objects.filter(pk__in=user_ids).select_related("deactivation_status").order_by("username")
        for user in users:
            status = getattr(user, "deactivation_status", None)
            deactivated_at = status.deactivated_at.date().isoformat() if status and status.deactivated_at else "-"
            self.stdout.write(f"  {user.pk}  {user.username}  deactivated {deactivated_at}")
