"""Audit log settings of the users app that are applied on startup."""

from auditlog import get_logentry_model
from auditlog.models import LogEntry


def drop_audit_log_actor_email() -> None:
    """Keeps the actor's email out of the audit log.

    This is not a signal handler: it replaces the ``pre_save`` method of auditlog's ``actor_email`` field. The
    actor email tests in cityinfra/tests/test_auditlog_gdpr_compliance.py fail if a Django or auditlog upgrade
    breaks it.

    auditlog stores the email of the actor in each log entry. Django asks each field for the value to save
    with ``Field.pre_save``, after the ``pre_save`` signals, so the email is dropped whenever a log entry is
    written with ``save()`` or ``bulk_create()``, as auditlog and our code do.

    Writes that name the field explicitly skip ``Field.pre_save``: ``QuerySet.update()``, ``bulk_update()``
    and raw saves such as ``loaddata``. Only the anonymization test and demo script write an email that way, to
    recreate entries written before this change; other code must not. If it ever has to, also override
    ``get_db_prep_save`` of the field, which those writes go through.

    Called from the ready() method of the app config.
    """

    def save_no_email(log_entry: LogEntry, add: bool) -> None:
        """Returns the value to save for the actor's email, which is always none.

        Args:
            log_entry (LogEntry): The log entry being saved.
            add (bool): Whether the log entry is new.

        Returns:
            None: The actor's email is never saved.
        """
        log_entry.actor_email = None
        return None

    get_logentry_model().actor_email.field.pre_save = save_no_email
