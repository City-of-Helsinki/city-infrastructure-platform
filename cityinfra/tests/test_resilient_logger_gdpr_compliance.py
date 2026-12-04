from pprint import pprint
from typing import Any

import pytest
from auditlog.context import set_actor
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group, Permission
from helusers.models import ADGroup
from resilient_logger.sources.abstract_log_source_entry import AbstractLogSourceEntry
from resilient_logger.sources.django_audit_log_source_entry import DjangoAuditLogSourceEntry
from resilient_logger.utils import get_resilient_logger_config
from resilient_logger.workarounds.utils import safe_object_repr
from rest_framework.authtoken.models import Token

from cityinfra.logger_extra.resilient_logger import cityinfra_resolve_actor
from traffic_control.models import AdditionalSignPlan
from traffic_control.services.virus_scan import add_virus_scan_errors_to_auditlog
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    AdditionalSignRealFileFactory,
    OperationalAreaFactory,
    ResponsibleEntityFactory,
    UserDeactivationStatusFactory,
    UserFactory,
)
from users.models import User
from users.utils import AUDITLOG_MISSING_VALUE, REDACTED_AUDIT_VALUE

pytestmark = pytest.mark.usefixtures("settings")

# Written out instead of read from the auditlog registration, so that a field dropped from it fails the tests
MASKED_USER_FIELDS = [
    "first_name",
    "last_name",
    "email",
    "username",
    "additional_information",
    "password",
    "department_name",
]


@pytest.fixture
def actor():
    result = UserFactory.create(
        email="erica.esimerkinen@example.com",
        first_name="Erika",
        last_name="Esimerkinen",
        username="erica_esimerkinen",
    )
    return result


@pytest.fixture
def user(actor):
    with set_actor(actor):
        return UserFactory.create(
            email="erkki.esimerkki@example.com",
            first_name="Erkki",
            last_name="Esimerkki",
            username="erkki_esimerkki",
        )


@pytest.fixture
def additional_sign_plan(actor):
    with set_actor(actor):
        return AdditionalSignPlanFactory.create(
            seasonal_validity_period_information="",
        )


@pytest.fixture(autouse=True)
def clear_config_cache():
    get_resilient_logger_config.cache_clear()
    yield


# Utility checks


def user_pii_leaks(user, logentry: AbstractLogSourceEntry):
    """
    Checks for user PII leaks in a LogEntry object
    """
    leaks = []
    document = logentry.get_document()
    audit_event = document["audit_event"]
    for user_field in ["email", "first_name", "last_name", "username"]:
        for event_field in audit_event:
            # NOTE (2026-05-18 thiago)
            # This check is unreliable in cases such as very short strings or None values, our test strings are long
            # enough, plus "leaking" of None values is irrelevant for the tests.
            if str(getattr(user, user_field)) in str(audit_event[event_field]):
                leaks.append(f"User {user_field} found in LogEntry '{event_field}' field")
    if leaks:
        print("LEAKY AUDIT EVENT DOCUMENT")
        pprint(audit_event)
        print("LEAKY AUDIT EVENT DOCUMENT")
    else:
        print("good audit log event document")
        pprint(audit_event)
        print("good audit log event document")
    return leaks


def value_referenced(value: Any, logentry: AbstractLogSourceEntry):
    """
    Checks for references to a particular value in a LogEntry object
    """
    value_repr = safe_object_repr(value)
    result = value_repr in str(logentry.get_document())
    if result:
        print(f">>> value {value_repr} referenced in")
        pprint(logentry.get_document())
    else:
        print(f">>> VALUE {value_repr} NOT REFERENCED IN")
        pprint(logentry.get_document())
    return result


# Operations on User objects


@pytest.mark.django_db
def test__user_created_resilient_logger_does_not_leak_user_pii(user):
    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.CREATE).latest("id")
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_updated_resilient_logger_does_not_leak_user_pii(user):
    user.email = "xavier.example@example.com"
    user.first_name = "Xavier"
    user.last_name = "Example"
    user.username = "xavier_example"
    user.save()
    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.UPDATE).latest("id")
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_deleted_resilient_logger_does_not_leak_user_pii(django_user_model, user):
    user.delete()
    auditlog_entry = (
        LogEntry.objects.get_for_model(django_user_model).filter(action=LogEntry.Action.DELETE).latest("id")
    )
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_lifecycle_resilient_logger_does_not_leak_masked_fields(actor: User) -> None:
    """Checks that a user's masked fields, including the password hash, are redacted on create, change and delete.

    Args:
        actor (User): The user who creates, changes and deletes the other user.
    """
    assert set(auditlog.get_model_fields(User)["mask_fields"]) == set(MASKED_USER_FIELDS), "test every masked field"
    before = {
        "username": "erkki_salasana",
        "email": "erkki.salasana@example.com",
        "first_name": "Erkki",
        "last_name": "Salasana",
        "additional_information": "Contact: erkki.salasana@example.com",
        "department_name": "Kaupunkiympäristön toimiala",
        "password": make_password("correct horse battery staple"),
    }
    after = {
        "username": "erkki_uusi",
        "email": "erkki.uusi@example.com",
        "first_name": "Erkki-Pekka",
        "last_name": "Uusi-Salasana",
        "additional_information": "Contact: erkki.uusi@example.com",
        "department_name": "Kasvatuksen ja koulutuksen toimiala",
        "password": make_password("another correct horse battery"),
    }
    with set_actor(actor):
        user = UserFactory.create(**before)
        user_pk = user.pk
        for field, value in after.items():
            setattr(user, field, value)
        user.save()
        user.delete()

    redacted, missing = REDACTED_AUDIT_VALUE, AUDITLOG_MISSING_VALUE
    expected_changes = {
        LogEntry.Action.CREATE: {field: [missing, redacted] for field in MASKED_USER_FIELDS},
        LogEntry.Action.UPDATE: {field: [redacted, redacted] for field in MASKED_USER_FIELDS},
        LogEntry.Action.DELETE: {field: [redacted, missing] for field in MASKED_USER_FIELDS},
    }
    personal_values = [*before.values(), *after.values()]
    auditlog_entries = LogEntry.objects.get_for_model(User).filter(object_pk=str(user_pk)).order_by("id")
    actions = [auditlog_entry.action for auditlog_entry in auditlog_entries]
    assert actions == list(expected_changes), "the user should be logged as created, changed and deleted"
    for auditlog_entry in auditlog_entries:
        document = DjangoAuditLogSourceEntry(auditlog_entry).get_document()
        for field, expected in expected_changes[auditlog_entry.action].items():
            assert auditlog_entry.changes_dict[field] == expected, f"log entry should redact {field}"
            assert document["audit_event"]["extra"]["changes"][field] == expected, f"document should redact {field}"
        stored_and_sent = f"{auditlog_entry.object_repr} {document}"
        assert not [value for value in personal_values if value in stored_and_sent], "personal data was logged"


@pytest.mark.django_db
def test__user_deactivation_status_resilient_logger_does_not_leak_user_pii(actor: User, user: User) -> None:
    """Checks that a user's deactivation status is logged without the user's personal data, such as the username.

    Args:
        actor (User): The user who deactivates the other user.
        user (User): The user who is deactivated.
    """
    with set_actor(actor):
        deactivation_status = UserDeactivationStatusFactory.create(user=user)
    auditlog_entry = (
        LogEntry.objects.get_for_object(deactivation_status).filter(action=LogEntry.Action.CREATE).latest("id")
    )
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user.username not in auditlog_entry.object_repr, "log entry should not store the username"
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_deleted_with_loaded_relations_resilient_logger_does_not_leak_token_or_username(
    actor: User, user: User
) -> None:
    """Checks that deleting a user whose API token and deactivation status are loaded logs neither of them as text.

    The token's text is the token itself, and the deactivation status's text contains the username.

    Args:
        actor (User): The user who deletes the other user.
        user (User): The user who is deleted.
    """
    token = Token.objects.create(user=user)  # no factory exists for DRF tokens
    UserDeactivationStatusFactory.create(user=user)
    user_with_relations = User.objects.select_related("auth_token", "deactivation_status").get(pk=user.pk)
    with set_actor(actor):
        user_with_relations.delete()

    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.DELETE).latest("id")
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert token.key not in str(resilient_log_entry.get_document()), "the API token should not be logged"
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"


def test__user_one_to_one_relations_are_excluded_from_audit_log() -> None:
    """Checks that every one-to-one relation to a user is left out of the user's audit log.

    When such a relation is loaded, auditlog logs it as its text, which can contain personal data or credentials.
    """
    one_to_one_relations = {relation.name for relation in User._meta.related_objects if relation.one_to_one}
    excluded_fields = set(auditlog.get_model_fields(User)["exclude_fields"])
    assert one_to_one_relations <= excluded_fields, "a new one-to-one relation to User must be excluded"


# Operations on other objects


@pytest.mark.django_db
def test__object_created_resilient_logger_does_not_leak_actor_pii(actor, additional_sign_plan):
    auditlog_entry = (
        LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.CREATE).latest("id")
    )
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


@pytest.mark.django_db
def test__object_updated_resilient_logger_does_not_leak_actor_pii(actor, user, additional_sign_plan):
    with set_actor(actor):
        additional_sign_plan.updated_by = user
        additional_sign_plan.save()
    auditlog_entry = (
        LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.UPDATE).latest("id")
    )
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__object_deleted_resilient_logger_does_not_leak_actor_pii(actor, additional_sign_plan, django_user_model):
    with set_actor(actor):
        additional_sign_plan.delete()
    auditlog_entry = (
        LogEntry.objects.get_for_model(AdditionalSignPlan).filter(action=LogEntry.Action.DELETE).latest("id")
    )
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


@pytest.mark.django_db
def test__object_created_resilient_logger_identifies_actor_without_email(
    actor: User, additional_sign_plan: AdditionalSignPlan
) -> None:
    """Checks that the actor of a log entry is identified by ids only, with no part of the actor's email.

    Args:
        actor (User): The user who created the object.
        additional_sign_plan (AdditionalSignPlan): The object the actor created.
    """
    auditlog_entry = (
        LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.CREATE).latest("id")
    )
    actor_data = DjangoAuditLogSourceEntry(auditlog_entry).get_document()["audit_event"]["actor"]
    expected = {"uuid": str(actor.uuid), "version": actor.uuid.version, "email": None, "cityinfra_pk": actor.pk}
    assert actor_data == expected, "the actor should be identified by ids only"


@pytest.mark.parametrize("actor_data", [None, {"value": "unknown"}], ids=["no_actor", "unknown_actor"])
def test__actor_resolver_without_a_user(actor_data: dict | None) -> None:
    """Checks that an entry without a known user gets an actor with no values.

    Args:
        actor_data (dict | None): What resilient-logger passes for the actor.
    """
    assert cityinfra_resolve_actor(actor_data) == {"uuid": None, "version": None, "email": None, "cityinfra_pk": None}


# Log entries our code writes itself


@pytest.mark.django_db
def test__file_relation_resilient_logger_does_not_leak_actor_pii(actor: User) -> None:
    """Checks that the entry logged on a device when a file is attached to it contains no data of the actor.

    Args:
        actor (User): The user who attaches the file.
    """
    additional_sign_real = AdditionalSignRealFactory()
    with set_actor(actor):
        AdditionalSignRealFileFactory(additional_sign_real=additional_sign_real)
    auditlog_entry = (
        LogEntry.objects.get_for_object(additional_sign_real).filter(action=LogEntry.Action.UPDATE).latest("id")
    )
    assert "relations" in auditlog_entry.changes_dict, "the device should log the attached file"
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


@pytest.mark.django_db
def test__virus_scan_failure_resilient_logger_does_not_leak_actor_pii(
    actor: User, additional_sign_plan: AdditionalSignPlan
) -> None:
    """Checks that the entry logged for a virus scan failure contains no data of the uploader.

    Args:
        actor (User): The user who uploads the infected file.
        additional_sign_plan (AdditionalSignPlan): The device the file is uploaded to.
    """
    errors = [{"detail": "file.pdf is infected", "viruses": ["Eicar-Test-Signature"], "file_name": "file.pdf"}]
    with set_actor(actor):
        add_virus_scan_errors_to_auditlog(errors, actor, additional_sign_plan)
    auditlog_entry = (
        LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.ACCESS).latest("id")
    )
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


# M2M tests


@pytest.mark.django_db
@pytest.mark.parametrize(
    "get_related_obj, actor_relation, related_relation",
    [
        (OperationalAreaFactory, "operational_areas", "users"),
        (ResponsibleEntityFactory, "responsible_entities", "users"),
        (lambda: Group.objects.create(name="Test group"), "groups", "user_set"),
        (lambda: ADGroup.objects.create(name="Test AD group"), "ad_groups", "user_set"),
        (lambda: Permission.objects.get(codename="add_user"), "user_permissions", "user_set"),
    ],
    ids=["operational_area", "responsible_entity", "group", "ad_group", "user_permission"],
)
def test__m2m_relations_do_not_leak_user_pii(actor, user, get_related_obj, actor_relation, related_relation):
    related_obj = get_related_obj()
    with set_actor(actor):
        getattr(actor, actor_relation).add(related_obj)
        actor.save()
    auditlog_entry = LogEntry.objects.get_for_object(actor).filter(action=LogEntry.Action.UPDATE).latest("id")
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "log entry should reference actor PK"
    assert value_referenced(related_obj, resilient_log_entry), "log entry should reference related object"

    with set_actor(actor):
        getattr(related_obj, related_relation).add(user)
        related_obj.save()
    auditlog_entry = LogEntry.objects.get_for_object(related_obj).filter(action=LogEntry.Action.UPDATE).latest("id")
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "log entry should reference user PK"
    assert value_referenced(related_obj, resilient_log_entry), "log entry should reference related object"
