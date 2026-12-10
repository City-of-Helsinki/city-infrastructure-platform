from .models import User


def get_system_user() -> User:
    user, _ = User.objects.get_or_create(
        username="system",
        is_active=False,
        is_staff=False,
    )
    return user


def get_admin_notification_recipients() -> list[str]:
    """
    Get list of email addresses for users who receive admin notifications.

    Returns:
        list[str]: List of email addresses for admin notification recipients.
                  Returns empty list if no admins are configured.
    """
    admin_users = User.objects.filter(
        receives_admin_notification_emails=True, email__isnull=False, is_active=True
    ).exclude(email="")

    return list(admin_users.values_list("email", flat=True))


#: Placeholder that replaces a masked value in the audit log.
REDACTED_AUDIT_VALUE = "********"

#: Text that auditlog stores for the missing side of a create or delete, as it stores values as text.
AUDITLOG_MISSING_VALUE = str(None)

#: Values that are kept when masking, as they only show that a value was set or removed.
UNMASKED_AUDIT_VALUES = ("", AUDITLOG_MISSING_VALUE)


def redact_audit_value(value: str) -> str:
    """Hide a masked audit log value completely.

    auditlog's default mask hides only the first half, which can leave e.g. an email address readable. Empty values
    and "None", which auditlog writes for the missing side of a create or delete, are kept, so that the history still
    shows when a value was set or removed. A stored value that is literally the text "None" is kept as well, as it
    cannot be told apart from a missing one.

    Args:
        value (str): The value to mask.

    Returns:
        str: A fixed placeholder, or the value unchanged if it is empty or "None".
    """
    return value if value in UNMASKED_AUDIT_VALUES else REDACTED_AUDIT_VALUE
