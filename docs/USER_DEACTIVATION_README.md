# User Deactivation and Email Notification System

## Overview

Automated system to deactivate inactive user accounts after 6 months and send progressive email warnings. The
system includes:

- **Progressive email warnings**: 30 days, 7 days, and 1 day before deactivation
- **Trilingual emails**: Finnish, Swedish, and English in all notifications
- **Manual reactivation**: Admin-only reactivation with permanent audit trail
- **Monthly reports**: Admin reports of all deactivated users
- **Failsafe notifications**: Emails to admins for users without email addresses

## Quick Start

### 1. Configure Environment

Add to your `.env` file:
```bash
DEACTIVATION_ADMIN_EMAILS=admin@example.com,other-admin@example.com
```

### 2. Run Management Commands

```bash
# Check for inactive users and send notifications (dry-run first!)
python manage.py notify_inactive_users --dry-run

# Generate monthly report of deactivated users (dry-run first!)
python manage.py report_deactivated_users --dry-run

# Remove --dry-run when ready for production
python manage.py notify_inactive_users
python manage.py report_deactivated_users
```

### 3. Set Up Cron Jobs (Optional)

```bash
# Add to crontab
0 2 * * * cd /path/to/project && /path/to/venv/bin/python manage.py notify_inactive_users
0 3 1 * * cd /path/to/project && /path/to/venv/bin/python manage.py report_deactivated_users
0 4 * * * cd /path/to/project && /path/to/venv/bin/python manage.py anonymize_deactivated_users
```

## How It Works

### Activity Tracking

The system tracks user activity from three sources:
1. **`last_login`**: Django's built-in last login timestamp
2. **`last_api_use`**: Custom field for API token usage
3. **`reactivated_at`**: Set by admins when manually reactivating users

Inactivity is calculated from the **most recent** of these three timestamps.

### Notification Schedule

| Days Inactive | Action |
|--------------|--------|
| 150 days | Send 30-day warning email |
| 173 days | Send 7-day warning email |
| 179 days | Send 1-day warning email |
| 180 days | Deactivate account + send deactivation notice |

### Users Without Email

If a user has no email address, notifications are sent to the configured admin emails (`DEACTIVATION_ADMIN_EMAILS`)
instead.

### Admin Reactivation

Admins can reactivate users through the Django admin:

1. Select users in the admin interface
2. Choose "Reactivate selected users" from the actions dropdown
3. Only superusers can perform this action
4. Sets `is_active=True` and `reactivated_at=<current time>`
5. Deletes any associated `UserDeactivationStatus` record

The `reactivated_at` timestamp prevents the user from being deactivated again until 180 days after reactivation.

## Database Schema

### UserDeactivationStatus Model

```python
class UserDeactivationStatus(models.Model):
    user = models.OneToOneField(User, primary_key=True)
    one_month_email_sent_at = models.DateTimeField(null=True)
    one_week_email_sent_at = models.DateTimeField(null=True)
    one_day_email_sent_at = models.DateTimeField(null=True)
    deactivated_at = models.DateTimeField(null=True)  # null = pending, non-null = deactivated
```

### User Model Additions

```python
class User(AbstractUser):
    # ... existing fields ...
    reactivated_at = models.DateTimeField(null=True)
    last_api_use = models.DateField(null=True)  # Already existed
    anonymized_at = models.DateTimeField(null=True)  # Set when the user is anonymized, see below
```

## Email Templates

All email templates are located in `users/templates/users/emails/`:

**User Notification Templates:**
- `inactive_warning_one_month.txt/html` - 30-day warning
- `inactive_warning_one_week.txt/html` - 7-day warning
- `inactive_warning_one_day.txt/html` - 1-day warning
- `deactivation_notice.txt/html` - Account deactivated notice

**Admin Templates:**
- `user_no_email_notification.txt/html` - Notification for users without email
- `admin_monthly_report.txt/html` - Monthly deactivation report

**Subject Templates:**
- `*_subject.txt` - English subject lines for each template

All templates include Finnish, Swedish, and English text in the same file.

## Management Commands

### notify_inactive_users

**Purpose:** Check for inactive users and send notifications or deactivate accounts.

**Options:**
- `--dry-run`: Preview actions without making changes or sending emails

**Features:**
- Excludes AnonymousUser
- Skips users with no activity timestamps
- Idempotent (checks existing email timestamps)
- Logs progress every 10 users
- Transaction-safe database operations

**Example Output:**
```
DRY RUN MODE - No emails will be sent, no changes will be made
Processed 10 users...
Processed 20 users...
[DRY RUN] Would send 'inactive_warning_one_month' to user: john@example.com for user john_doe

[DRY RUN] Summary:
Total users processed: 25
Notifications sent: 3
Users deactivated: 0
```

### report_deactivated_users

**Purpose:** Generate and send monthly reports of deactivated users to admins.

**Options:**
- `--dry-run`: Preview the report without sending

**Features:**
- Calculates previous calendar month boundaries
- Sends to all configured admin emails
- Includes user details in table format
- Handles empty reports gracefully

**Example Output:**
```
DRY RUN MODE - No emails will be sent
Found 5 deactivated users in January 2026
[DRY RUN] Would send monthly report to 2 admin(s): admin@example.com, admin2@example.com
[DRY RUN] Report would include 5 deactivated users
```

## Admin Interface

### User List Filters

**Authentication type:** local, Azure AD, both or none.

**Reactivated Filter:**
- Last 30 days
- Last 90 days
- Last 180 days

**Deactivation stage:** 30-day, 7-day or 1-day warning sent, or deactivated.

**Deactivation time:** "Inactive without deactivation time" shows the inactive users that anonymization never
selects, because they have no deactivation time. See [When cron starts anonymizing](#when-cron-starts-anonymizing).

**Anonymized at:** filters by the anonymization time.

The user list search also finds users by id, so an id from the run log or the command output can be pasted into it.

### User List Display

New column: `reactivated_at` (shows when user was last reactivated)

### User Fieldsets

New readonly sections:
- **Reactivation:** shows the `reactivated_at` timestamp
- **Anonymization:** shows the `anonymized_at` timestamp. An anonymized user is shown read-only.

### Admin Actions

**Reactivate selected users:**
- Superuser-only
- Sets `is_active=True`
- Sets `reactivated_at=<current time>`
- Deletes `UserDeactivationStatus` record
- Skips anonymized users
- Shows success message with count

**Anonymize selected users:**
- Superuser-only
- Shows a confirmation page first, then anonymizes the selected users that meet the 10-year rule
- Records the run in the anonymization run log; see [Anonymization](#anonymization)

## Anonymization

A user who has been deactivated for 10 years (`UserDeactivationStatus.deactivated_at`) is **anonymized**: the
personal data is removed permanently. It is not pseudonymized. The logic is in `users/services/anonymization.py`.

### What anonymization does

- **Username and AD identity:** every username becomes `anonymized-<user id without dashes>`, for example
  `anonymized-63c67fa1a5814170b047b1e8d1b33786`. This includes AD usernames
  (`u-…`), because they are generated from the AD object id and can be decoded back to it. `User.uuid`, which is
  the AD object id, is replaced with a random uuid. Anonymized users are shown by this username, for example as
  the creator of a traffic sign, because they have no name or email left.
- **User fields:** the following are cleared:
  - name, email, department and additional information;
  - last login and last API use;
  - the reactivation time.
- **Password and rights:** the password is made unusable, and the staff, superuser, bypass and admin email flags are
  turned off. `User.anonymized_at` is set.
- **Relations:** the user's groups, permissions, AD groups, operational areas, responsible entities, object
  permissions, API token and sessions are removed.
- **AD login data:** the `UserSocialAuth` rows are deleted, because their `uid` is the AD object id. If the same
  person logs in through AD later, a new user with no rights is created, and the anonymized row is not touched.
- **Login traces:** these are deleted:
  - axes login attempt records (`AccessAttempt`, `AccessLog`, `AccessFailureLog`), which hold IP addresses and user
    agents. They are matched by the exact username, and by the email when it is the user's login name: axes stores
    `get_username()`, which is the email for AD users (username `u-…`). Records stored under an email the user had
    earlier are not found. Email is not unique, so records under an email that another user also has are kept,
    because they can't be told apart by owner. `AccessFailureLog` stays empty because
    `AXES_ENABLE_ACCESS_FAILURE_LOG` is off. Don't turn it on without a cleanup for failure log rows with a
    misspelled or miscapitalized username, because anonymization doesn't find them;
  - OIDC back-channel logout events;
  - social auth email codes, unless another user has the same email.
- **Log entries where the user is the actor:** auditlog entries and Django admin log entries the user made about
  other objects are kept, and still point to the anonymized user row, so the change history of other objects stays.
  Like every other reference to the user (`created_by`, `updated_by` and so on), they now lead to a user with no
  personal data. The auditlog actor email, IP address and port are removed.
- **Other log entries:** these are deleted:
  - auditlog entries about the user record itself, which hold its earlier field values;
  - Django admin log entries about the user and its related objects (deactivation status, social auth rows, API
    token, object permissions and sessions), whose descriptions can contain the user's name or email.
- **Deactivation status:** the `UserDeactivationStatus` row keeps `deactivated_at`, as proof that the 10-year rule
  was met. Its warning email times are cleared.
- **No new audit entries:** auditlog is disabled during anonymization, so it writes no new entries about the user.

Each user is anonymized in its own transaction. If a step fails, or a database error such as a lock timeout occurs
while locking or committing the user, that user's changes are rolled back, the failure is recorded, and the run
continues with the next user. The user is retried on the next run.

The user row is locked during the anonymization, and the eligibility is checked again on the locked row. A user who
was reactivated after the run read its user list is skipped. A reactivation or an admin save that starts during the
anonymization waits for it to finish, and then leaves the anonymized user alone. The same holds for an AD login:
`User.save()` and `User.update_ad_groups()` lock the row and refuse to write a copy of the user that was read before
it was anonymized, so a login that runs at the same time can't restore the personal data or AD groups.

A username that starts with `anonymized-`, in any case, is reserved for anonymized users: a new user can't get one,
and an existing user can't be renamed to one. A user who already had such a username before can still be saved.

An anonymized user can't be reactivated or changed: the admin shows the user read-only.

### When cron starts anonymizing

The 10-year rule is counted from `UserDeactivationStatus.deactivated_at`, which is set when a user is deactivated.
Deactivation times have only been recorded since release v1.36.0 (March 2026), which introduced the automatic
deactivation. So the cron command finds nobody to anonymize until the first of them is 10 years old, around March
2036. Until then a run with zero anonymized users is normal.

Some inactive users have no deactivation time:
- users deactivated before release v1.36.0;
- users whose deactivation status was deleted;
- users deactivated by unticking "active" on the admin's change form before release v1.46.0 (September 2026), which
  created no deactivation status;
- users deactivated that way from release v1.46.0 until anonymization was added, if they already had a deactivation
  status from the warning emails. The admin kept that status and left its deactivation time empty. For example, a
  user got the one-month warning, and a superuser then deactivated them before the automatic deactivation did;
- users deactivated outside the admin and the deactivation command, for example by setting `is_active=False` in the
  shell.

Each run records how many of them there are, and the command prints the number as a warning. Only the number is
stored and printed, because the same users would otherwise be repeated in every daily run for years. The admin user
list shows the current ones with the "deactivation time" filter ("Inactive without deactivation time"), and the run
page links to it. The 10-year rule never selects them, so they can only be anonymized from the shell with
`skip_retention_check=True`.

### Three ways to start anonymization

1. **Cron:** `python manage.py anonymize_deactivated_users [--dry-run]` anonymizes every user who has been
   deactivated for 10 years. It runs as the `system` user.
2. **Admin:** the superuser-only "Anonymize selected users" action on the user list. It shows a confirmation page
   listing the users that will be anonymized and the skipped ones, with their name, email and deactivation date. It
   applies the same 10-year rule. After the run it shows the anonymized, skipped and failed counts with a link to the
   run. The confirmation posts back all selected users, so the run log records the ones listed as skipped on the
   confirmation page with their reason, as well as the ones reactivated or anonymized after it was shown. The message
   is a warning if users were skipped, and an error if some failed.
3. **Shell, for exceptional cases:** for example, to anonymize a user before 10 years have passed, or a user
   without a deactivation status. The user must still be inactive.

   ```python
   from users.models import User
   from users.services.anonymization import anonymize_users

   me = User.objects.get(username="<your username>")
   run = anonymize_users(["<user id>"], initiated_by=me, skip_retention_check=True)
   print(run.status, run.anonymized_users, run.skipped_users, run.failures)
   ```

   Pass `dry_run=True` to see first which users would be anonymized.

### Run log

Every run, including dry runs, is recorded as a `UserAnonymizationRun`. The run log is read-only in the admin under
"User Anonymization Runs".

A run records:
- the source (`command`, `admin` or `shell`) and the user who started it;
- the status (`in_progress`, `success`, `partially_failed` or `failed`);
- the counts;
- the anonymized users, the skipped users with the reason, and the failed users with the failed step and error type;
- the number of inactive users who still have no deactivation time when the run ends. The 10-year rule can never
  select them, because it is counted from the deactivation time. See
  [When cron starts anonymizing](#when-cron-starts-anonymizing) for how they come about. The run page links to the
  user list filtered to the current ones. Anonymize them from the shell with `skip_retention_check=True` if needed.
  The command also prints the number as a warning.

The users are saved to the run after each user, because each user is committed on its own. If the process is
killed in the middle of a run, the run stays `in_progress`, and it still lists the users anonymized so far. The run
is saved just after each user is committed, so a user committed right before the process was killed can be missing
from the list. Such a user still has `anonymized_at` set. All users of one run get the same `anonymized_at`, so to
find them all, take the `anonymized_at` of a user in the run's list and query the users with exactly that value.
Querying by the run's start time is not enough, because a shell or admin run at the same time could anonymize users
too. If the list is empty, the users anonymized shortly after the run's start time are the candidates.

Users are listed by `User.id` only. `User.uuid` is the AD object id, so it is never stored. Exception messages are
not stored either, because they can contain personal data.

### Failures

- **Application log:** a failure is logged at error level with the user id, the failed step and the error type
  only, without a traceback. Error logs go to Sentry, which would attach the local variables of the traceback, and
  they include the user's personal data.
- **Full traceback:** it is logged at debug level by the `users.services.anonymization` logger. The default
  logging configuration does not output it anywhere. To see it, retry the failed user from `manage.py shell` with
  debug logging turned on. The traceback goes only to the console:

  ```python
  import logging

  logging.basicConfig()
  logging.getLogger("users.services.anonymization").setLevel(logging.DEBUG)

  from users.models import User
  from users.services.anonymization import anonymize_users

  me = User.objects.get(username="<your username>")
  anonymize_users(["<failed user id>"], initiated_by=me)
  ```

- **Command:** the command exits with an error status if anonymizing any user fails, so cron monitoring notices it.
  If the whole run fails, the error names only the error type.
- **Admin:** if the whole run fails, the admin shows an error message with a link to the run log. The anonymize
  action runs outside the request transaction, so the failed run is still recorded. Every other request of the user
  list still runs in one transaction.

### Not covered

Audit log entries that resilient_logger has already sent to Elasticsearch are not changed. They are cleaned up
separately, outside this application.

Sessions that were stored in the old `django_session` table before sessions moved to `users.UserSession` (1.52.0)
can hold the OIDC id token with the user's name and email. Anonymization doesn't look at that table. Nothing uses
it any more, and migration `users.0015_clear_legacy_django_sessions` deletes its expired rows, as `clearsessions`
did before. Sessions expire 2 weeks after they were created, so if the migration ran within 2 weeks of the 1.52.0
deploy, rows that were still valid then stay behind. Remove them later from `manage.py shell`:

```python
from django.contrib.sessions.models import Session
from django.utils import timezone

Session.objects.filter(expire_date__lt=timezone.now()).delete()
```

Known gap: if a superuser deleted a user's AD login row ("User social auths" in the admin) and the user's name or
email changed afterwards, the admin log entries about that row keep the old name and email. They are matched by the
current name and email, and the old values are not stored anywhere to search for. If the row still exists when the
user is anonymized, its entries are found by the row's id and deleted.

## Signal Handlers

The system includes an automatic cleanup signal that deletes `UserDeactivationStatus` records when:

1. User logs in (`last_login` updated)
2. User uses API (`last_api_use` updated)
3. Admin reactivates user (`reactivated_at` updated)

This ensures users don't receive duplicate notifications if they become active again.

## Testing

### Run All Tests

```bash
pytest users/tests --reuse-db -v
```

### Run Model Tests Only

```bash
pytest users/tests/test_deactivation_model.py --reuse-db -v
```

### Test Coverage

- ✅ UserDeactivationStatus model creation
- ✅ Signal-based cleanup on activity
- ✅ Signal handles missing deactivation status
- ✅ String representation tests
- ✅ Deactivation admin tests (`users/tests/admin/test_user_admin.py`)
- ✅ Anonymization service, race and model tests (`users/tests/test_anonymization.py`)
- ✅ Anonymization admin action and run log tests (`users/tests/admin/test_user_anonymization_admin.py`)
- ✅ Anonymization command tests (`users/tests/management/commands/test_anonymize_deactivated_users.py`)

## Security Considerations

1. **Superuser-only reactivation**: Only superusers can reactivate accounts
2. **Email validation**: All emails validated via `send_email` service
3. **Transaction safety**: All database operations use transactions
4. **Personal data in output**: anonymization logs failures and prints its results with user ids only. The
   `notify_inactive_users` dry run does print usernames and recipient emails, so keep its output private
5. **Permission checks**: Admin actions check `request.user.is_superuser`

## Troubleshooting

### No emails being sent

1. Check `DEACTIVATION_ADMIN_EMAILS` is configured in `.env`
2. Verify email backend settings in `cityinfra/settings.py`
3. Check email server connectivity
4. Review command output for error messages

### Users not being deactivated

1. Verify `reactivated_at` timestamp (prevents deactivation if recent)
2. Check activity timestamps (`last_login`, `last_api_use`)
3. Ensure 180+ days have passed since last activity
4. Run with `--dry-run` to see what would happen

### Signal not deleting deactivation status

1. Ensure `update_fields` is used when saving
2. Check field name is one of: `last_login`, `last_api_use`, `reactivated_at`
3. Verify signal is registered (check `users/signals.py`)

### ImproperlyConfigured error

1. Add `DEACTIVATION_ADMIN_EMAILS` to `.env` file
2. Ensure at least one email is configured
3. Restart Django server after changes

## Performance Considerations

### Large User Bases

For installations with thousands of users:

1. **Add rate limiting**: Insert `time.sleep(0.1)` between emails
2. **Batch processing**: Modify command to process users in batches
3. **Optimize queries**: Use `select_related` and `prefetch_related`
4. **Monitor SMTP**: Watch for throttling from email server

### Database Indexing

The `UserDeactivationStatus` model uses `user` as primary key, which is indexed. `deactivated_at` and
`reactivated_at` have no indexes of their own. Add them if the daily deactivation or anonymization queries become
slow.

## Configuration Reference

### Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DEACTIVATION_ADMIN_EMAILS` | Yes* | `[]` | Comma-separated list of admin emails |

*Required in production (when `DEBUG=False`)

### Django Settings

```python
# cityinfra/settings.py
DEACTIVATION_ADMIN_EMAILS = env("DEACTIVATION_ADMIN_EMAILS")

# Validation (raises ImproperlyConfigured if empty in production)
if not DEBUG and not DEACTIVATION_ADMIN_EMAILS:
    raise ImproperlyConfigured("User deactivation admin emails not configured")
```

## Files Reference

### Core Implementation

- `users/models.py` - User and UserDeactivationStatus models + signal
- `users/admin.py` - Admin customizations, reactivation and anonymization actions, anonymization run log
- `users/services/anonymization.py` - Anonymization logic and the `anonymize_users` shell helper
- `users/enums.py` - Anonymization run statuses, sources and skip reasons
- `users/templates/admin/users/user/anonymize_confirmation.html` - Confirmation page of the anonymize action
- `users/templates/admin/users/user/anonymize_confirmation_user.html` - One user on the confirmation page
- `users/migrations/0011_*.py` - Database migration
- `users/migrations/0014_user_anonymization.py` - `User.anonymized_at` and the anonymization run log
- `users/migrations/0015_clear_legacy_django_sessions.py` - Deletes the expired rows of the unused `django_session`
  table

### Management Commands

- `users/management/commands/notify_inactive_users.py`
- `users/management/commands/report_deactivated_users.py`
- `users/management/commands/anonymize_deactivated_users.py`

### Email Templates

- `users/templates/users/emails/*.txt` - Plain text templates
- `users/templates/users/emails/*.html` - HTML templates
- `users/templates/users/emails/*_subject.txt` - Subject lines

### Tests

- `users/tests/test_deactivation_model.py` - Model and signal tests
- `users/tests/test_anonymization.py` - Anonymization service tests
- `users/tests/management/commands/test_anonymize_deactivated_users.py` - Anonymization command tests
- `users/tests/admin/test_user_anonymization_admin.py` - Anonymization admin tests

### Local Demo Data

- `development_helper_scripts/anonymization_demo_users.py` - Creates inactive demo users that the anonymization
  selects, skips or counts as without a deactivation time, so a local run really anonymizes someone. `--delete`
  removes them. It runs only with `DEBUG` on.

## Support

For issues or questions:

1. Check the logs for error messages
2. Run commands with `--dry-run` to preview
3. Review test coverage in `users/tests/`

## Future Enhancements

Potential improvements (not implemented):

1. Configurable thresholds (currently hardcoded at 150/173/179/180 days)
2. In-app notifications in addition to emails
3. Automatic reactivation after X days
4. SMS/Slack notification support
5. Admin dashboard with deactivation statistics
6. Per-user timezone support
7. Batch processing for large user bases
8. Export deactivation reports to CSV

---

**Last Updated:** December 9, 2026
