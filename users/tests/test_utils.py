import pytest
from auditlog.diff import get_mask_function

from users.utils import (
    AUDITLOG_MISSING_VALUE,
    get_system_user,
    redact_audit_value,
    REDACTED_AUDIT_VALUE,
    UNMASKED_AUDIT_VALUES,
)


@pytest.mark.django_db
def test_get_system_user_is_not_activated_and_not_staff():
    user = get_system_user()
    assert user.is_active is False
    assert user.is_staff is False


@pytest.mark.django_db
def test_system_user_is_shown_by_username():
    assert str(get_system_user()) == "system"


@pytest.mark.parametrize(
    "value, expected",
    [
        ("erkki.esimerkki@example.com", REDACTED_AUDIT_VALUE),
        ("x", REDACTED_AUDIT_VALUE),
        ("", ""),
        (AUDITLOG_MISSING_VALUE, AUDITLOG_MISSING_VALUE),
    ],
    ids=["email", "single_character", "empty", "missing_value"],
)
def test_redact_audit_value(value: str, expected: str) -> None:
    """Checks that a value is hidden completely, but an empty value and auditlog's "None" for a missing one are kept.

    Args:
        value (str): The value to mask.
        expected (str): The masked value.
    """
    assert redact_audit_value(value) == expected


def test_redact_audit_value_placeholder_is_not_a_kept_value() -> None:
    """Checks that the placeholder can't be mistaken for an empty value or auditlog's "None" for a missing one.

    Otherwise a redacted change would read as a value that was empty or not set. The other tests read the placeholder
    from the constant, so they would not notice.
    """
    assert REDACTED_AUDIT_VALUE not in UNMASKED_AUDIT_VALUES


def test_redact_audit_value_is_the_default_audit_log_mask() -> None:
    """Checks that auditlog hides the masked fields of every model completely, not only those of the user."""
    assert get_mask_function() is redact_audit_value
