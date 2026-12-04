from pprint import pprint
from typing import Any

import pytest
from auditlog.context import set_actor
from auditlog.models import LogEntry
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from helusers.models import ADGroup
from resilient_logger.sources.abstract_log_source_entry import AbstractLogSourceEntry
from resilient_logger.sources.django_audit_log_source_entry import DjangoAuditLogSourceEntry
from resilient_logger.utils import get_resilient_logger_config
from resilient_logger.workarounds.utils import safe_object_repr

from traffic_control.models import AdditionalSignPlan, AdditionalSignPlanFile
from traffic_control.services.virus_scan import add_virus_scan_errors_to_auditlog
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    OperationalAreaFactory,
    ResponsibleEntityFactory,
    UserFactory,
)

pytestmark = pytest.mark.usefixtures("settings")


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
    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.CREATE).last()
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
    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.UPDATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_deleted_resilient_logger_does_not_leak_user_pii(django_user_model, user):
    user.delete()
    auditlog_entry = LogEntry.objects.get_for_model(django_user_model).filter(action=LogEntry.Action.DELETE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_masked_fields_resilient_logger_does_not_leak_partial_values(actor, user):
    with set_actor(actor):
        user.email = "erkki.uusi@example.com"
        user.first_name = "Erkki-Pekka"
        user.save()
    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.UPDATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    changes = resilient_log_entry.get_document()["audit_event"]["extra"]["changes"]
    assert changes["email"] == ["********", "********"], "masked fields should be fully redacted"
    assert changes["first_name"] == ["********", "********"], "masked fields should be fully redacted"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__user_free_text_resilient_logger_does_not_leak_user_pii(actor, user):
    with set_actor(actor):
        user.additional_information = f"Contact: {user.email}"
        user.save()
    auditlog_entry = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.UPDATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    changes = resilient_log_entry.get_document()["audit_event"]["extra"]["changes"]
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert changes["additional_information"] == ["", "********"], "free text should be fully redacted"


@pytest.mark.django_db
def test__user_password_change_resilient_logger_does_not_leak_password_hash(actor):
    with set_actor(actor):
        user = UserFactory.create(username="erkki_salasana", password=make_password("correct horse battery staple"))
        user_pk, password_hashes = user.pk, [user.password]
        user.set_password("another correct horse battery")
        user.save()
        password_hashes.append(user.password)
        user.delete()

    auditlog_entries = LogEntry.objects.filter(object_pk=str(user_pk)).order_by("id")
    actions = [auditlog_entry.action for auditlog_entry in auditlog_entries]
    assert actions == [LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE]
    for auditlog_entry in auditlog_entries:
        resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
        changes = resilient_log_entry.get_document()["audit_event"]["extra"]["changes"]
        assert changes["password"] == ["********", "********"], "password should be fully redacted"
        assert not [h for h in password_hashes if h in str(resilient_log_entry.get_document())], "password hash leaked"


# Operations on other objects


@pytest.mark.django_db
def test__object_created_resilient_logger_does_not_leak_actor_pii(actor, additional_sign_plan):
    auditlog_entry = LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.CREATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


@pytest.mark.django_db
def test__object_updated_resilient_logger_does_not_leak_actor_pii(actor, user, additional_sign_plan):
    with set_actor(actor):
        additional_sign_plan.updated_by = user
        additional_sign_plan.save()
    auditlog_entry = LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.UPDATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"
    assert user_pii_leaks(user, resilient_log_entry) == [], "resilient log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "resilient log entry should reference user PK"


@pytest.mark.django_db
def test__object_deleted_resilient_logger_does_not_leak_actor_pii(actor, additional_sign_plan, django_user_model):
    with set_actor(actor):
        additional_sign_plan.delete()
    auditlog_entry = LogEntry.objects.get_for_model(AdditionalSignPlan).filter(action=LogEntry.Action.DELETE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


# Log entries our code writes itself


@pytest.mark.django_db
def test__file_relation_resilient_logger_does_not_leak_actor_pii(actor, additional_sign_plan):
    with set_actor(actor):
        AdditionalSignPlanFile.objects.create(
            additional_sign_plan=additional_sign_plan, file=SimpleUploadedFile("file.txt", b"contents")
        )
    auditlog_entry = LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.UPDATE).last()
    assert "relations" in auditlog_entry.changes_dict, "the plan should log the added file"
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "resilient log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "resilient log entry should reference actor PK"


@pytest.mark.django_db
def test__virus_scan_failure_resilient_logger_does_not_leak_actor_pii(actor, additional_sign_plan):
    errors = [{"detail": "file.pdf is infected", "viruses": ["Eicar-Test-Signature"], "file_name": "file.pdf"}]
    add_virus_scan_errors_to_auditlog(errors, actor, additional_sign_plan)
    auditlog_entry = LogEntry.objects.get_for_object(additional_sign_plan).filter(action=LogEntry.Action.ACCESS).last()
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
    auditlog_entry = LogEntry.objects.get_for_object(actor).filter(action=LogEntry.Action.UPDATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(actor, resilient_log_entry) == [], "log entry should not store actor PII"
    assert value_referenced(actor.pk, resilient_log_entry), "log entry should reference actor PK"
    assert value_referenced(related_obj, resilient_log_entry), "log entry should reference related object"

    with set_actor(actor):
        getattr(related_obj, related_relation).add(user)
        related_obj.save()
    auditlog_entry = LogEntry.objects.get_for_object(related_obj).filter(action=LogEntry.Action.UPDATE).last()
    resilient_log_entry = DjangoAuditLogSourceEntry(auditlog_entry)
    assert user_pii_leaks(user, resilient_log_entry) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, resilient_log_entry), "log entry should reference user PK"
    assert value_referenced(related_obj, resilient_log_entry), "log entry should reference related object"
