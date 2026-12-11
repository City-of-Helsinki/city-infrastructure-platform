from http import HTTPStatus
from pprint import pprint
from typing import Any

import pytest
from auditlog.context import set_actor
from auditlog.models import LogEntry
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse
from helusers.models import ADGroup
from resilient_logger.workarounds.utils import safe_object_repr

from traffic_control.models import TrafficSignReal
from traffic_control.tests.factories import (
    get_api_client,
    get_user,
    OperationalAreaFactory,
    ResponsibleEntityFactory,
    TrafficSignRealFactory,
    UserFactory,
)
from users.models import User


@pytest.fixture
def actor():
    return UserFactory.create(
        email="erika.esimerkinen@example.com",
        first_name="Erika",
        last_name="Esimerkinen",
        username="erika_esimerkinen",
    )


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
def traffic_sign_real(actor):
    with set_actor(actor):
        return TrafficSignRealFactory.create(
            created_by=actor,
            updated_by=actor,
        )


# Utility checks
# NOTE (2026-04-30 thiago)
# These checks merely check for the presence of PII data in the log entries, they don't otherwise analyze whether such
# data is placed in the correct fields, since that kind of check belongs in django-auditlog tests or other application
# tests about logs being written correctly.


def user_pii_leaks(user: User | UserFactory, logentry: LogEntry):
    """
    Checks for user PII leaks in a LogEntry object
    """
    leaks = []
    for user_field in ["email", "first_name", "last_name", "username"]:
        for logentry_field in logentry.__dict__:
            # NOTE (2026-04-30 thiago)
            # This check is unreliable in cases such as very short strings or None values, our test strings are long
            # enough, plus "leaking" of None values is irrelevant for the tests.
            if str(getattr(user, user_field)) in str(getattr(logentry, logentry_field)):
                leaks.append(f"User {user_field} found in LogEntry '{logentry_field}' field")
    if leaks:
        print("LEAKY AUDIT EVENT DOCUMENT")
        pprint(logentry.__dict__)
        print("LEAKY AUDIT EVENT DOCUMENT")
    else:
        print("good audit log event document")
        pprint(logentry.__dict__)
        print("good audit log event document")
    return leaks


def value_referenced(value: Any, logentry: LogEntry):
    """
    Checks for references to a particular value in a LogEntry object
    """
    value_repr = safe_object_repr(value)
    result = value_repr in str(logentry.__dict__)
    if result:
        print(f">>> value {value} referenced in")
        pprint(logentry.__dict__)
    else:
        print(f">>> VALUE {value} NOT REFERENCED IN")
        pprint(logentry.__dict__)
    return result


# Operations on User objects


@pytest.mark.django_db
def test__user_created_auditlog_does_not_leak_user_pii(user):
    logentries = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.CREATE)
    assert logentries.count() == 1
    assert user_pii_leaks(user, logentries[0]) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, logentries[0]), "log entry should reference user PK"


@pytest.mark.django_db
def test__user_updated_auditlog_does_not_leak_user_pii(user):
    user.email = "xavier.example@example.com"
    user.first_name = "Xavier"
    user.last_name = "Example"
    user.username = "xavier_example"
    user.save()
    logentries = LogEntry.objects.get_for_object(user).filter(action=LogEntry.Action.UPDATE)
    assert logentries.count() == 1
    assert user_pii_leaks(user, logentries[0]) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, logentries[0]), "log entry should reference user PK"


@pytest.mark.django_db
def test__user_deleted_auditlog_does_not_leak_user_pii(user):
    user.delete()
    logentries = LogEntry.objects.get_for_model(User).filter(action=LogEntry.Action.DELETE)
    assert logentries.count() == 1
    assert user_pii_leaks(user, logentries[0]) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, logentries[0]), "log entry should reference user PK"


# Operations on other objects


@pytest.mark.django_db
def test__object_created_does_not_leak_actor_pii(actor, traffic_sign_real):
    logentries = LogEntry.objects.get_for_object(traffic_sign_real).filter(action=LogEntry.Action.CREATE)
    assert logentries.count() == 1
    assert user_pii_leaks(actor, logentries[0]) == [], "log entry should not store actor PII"
    assert value_referenced(actor.pk, logentries[0]), "log entry should reference actor PK"


@pytest.mark.django_db
def test__object_updated_does_not_leak_actor_pii(actor, user, traffic_sign_real):
    with set_actor(actor):
        traffic_sign_real.updated_by = user
        traffic_sign_real.save()

    logentries = LogEntry.objects.get_for_object(traffic_sign_real).filter(action=LogEntry.Action.UPDATE)
    assert logentries.count() == 1
    assert user_pii_leaks(actor, logentries[0]) == [], "log entry should not store actor PII"
    assert value_referenced(actor.pk, logentries[0]), "log entry should reference actor PK"
    assert user_pii_leaks(user, logentries[0]) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, logentries[0]), "log entry should reference user PK"


@pytest.mark.django_db
def test__object_deleted_does_not_leak_actor_pii(actor, traffic_sign_real):
    with set_actor(actor):
        traffic_sign_real.delete()

    logentries = LogEntry.objects.get_for_model(TrafficSignReal).filter(action=LogEntry.Action.DELETE)
    assert logentries.count() == 1
    assert user_pii_leaks(actor, logentries[0]) == [], "log entry should not store actor PII"
    assert value_referenced(actor.pk, logentries[0]), "log entry should reference actor PK"


# Actor email
# auditlog would store the actor's email next to the actor, see users.audit_log.drop_audit_log_actor_email


@pytest.mark.django_db
def test__set_actor_auditlog_does_not_store_actor_email(actor: User, traffic_sign_real: TrafficSignReal) -> None:
    """Checks that a log entry written within set_actor, as in management commands, references the actor by id only.

    Args:
        actor (User): The user who created the traffic sign.
        traffic_sign_real (TrafficSignReal): The traffic sign created within set_actor.
    """
    logentry = LogEntry.objects.get_for_object(traffic_sign_real).get(action=LogEntry.Action.CREATE)
    assert logentry.actor == actor, "log entry should reference the actor"
    assert logentry.actor_email is None, "log entry should not store the actor's email"


@pytest.mark.django_db
def test__auditlog_does_not_store_given_actor_email(actor: User, traffic_sign_real: TrafficSignReal) -> None:
    """Checks that an actor email set on a log entry is not stored, whoever sets it.

    Args:
        actor (User): The user whose email is set on the log entry.
        traffic_sign_real (TrafficSignReal): The traffic sign whose log entry is changed.
    """
    logentry = LogEntry.objects.get_for_object(traffic_sign_real).get(action=LogEntry.Action.CREATE)
    logentry.actor_email = actor.email
    logentry.save()

    logentry.refresh_from_db()
    assert logentry.actor_email is None, "log entry should not store the actor's email"


@pytest.mark.django_db
def test__auditlog_bulk_create_does_not_store_actor_email(actor: User, traffic_sign_real: TrafficSignReal) -> None:
    """Checks that an actor email set on log entries created in bulk is not stored either.

    Args:
        actor (User): The user whose email is set on the log entry.
        traffic_sign_real (TrafficSignReal): The traffic sign whose log entry is copied.
    """
    logentry = LogEntry.objects.get_for_object(traffic_sign_real).get(action=LogEntry.Action.CREATE)
    logentry.pk = None
    logentry.actor_email = actor.email
    (created_logentry,) = LogEntry.objects.bulk_create([logentry])

    created_logentry.refresh_from_db()
    assert created_logentry.actor_email is None, "log entry should not store the actor's email"


@pytest.mark.django_db
def test__admin_auditlog_does_not_store_actor_email(client: Client, traffic_sign_real: TrafficSignReal) -> None:
    """Checks that a log entry written in the admin, where AuditlogMiddleware sets the actor, references it by id only.

    Args:
        client (Client): The Django test client.
        traffic_sign_real (TrafficSignReal): The traffic sign deleted in the admin.
    """
    admin = get_user(admin=True)
    client.force_login(admin)
    response = client.post(
        reverse("admin:traffic_control_trafficsignreal_delete", args=[traffic_sign_real.pk]), data={"post": "yes"}
    )

    assert response.status_code == HTTPStatus.FOUND
    logentry = LogEntry.objects.get_for_object(traffic_sign_real).latest("id")
    assert logentry.actor == admin, "log entry should reference the actor"
    assert logentry.actor_email is None, "log entry should not store the actor's email"


@pytest.mark.django_db
def test__api_auditlog_does_not_store_actor_email(traffic_sign_real: TrafficSignReal) -> None:
    """Checks that a log entry written through the API, where the view sets the actor, references it by id only.

    Args:
        traffic_sign_real (TrafficSignReal): The traffic sign deleted through the API.
    """
    admin = get_user(admin=True)
    response = get_api_client(admin, use_token_auth=True).delete(
        reverse("v1:trafficsignreal-detail", kwargs={"pk": traffic_sign_real.pk})
    )

    assert response.status_code == HTTPStatus.NO_CONTENT
    logentry = LogEntry.objects.get_for_object(traffic_sign_real).latest("id")
    assert logentry.actor == admin, "log entry should reference the actor"
    assert logentry.actor_email is None, "log entry should not store the actor's email"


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

    getattr(actor, actor_relation).add(related_obj)
    actor.save()
    logentries = LogEntry.objects.get_for_object(actor).filter(action=LogEntry.Action.UPDATE)
    assert logentries.count() == 1
    assert user_pii_leaks(actor, logentries[0]) == [], "log entry should not store actor PII"
    assert value_referenced(actor.pk, logentries[0]), "log entry should reference actor PK"
    assert value_referenced(related_obj, logentries[0]), "log entry should reference related object"

    getattr(related_obj, related_relation).add(user)
    related_obj.save()
    logentries = LogEntry.objects.get_for_object(related_obj).filter(action=LogEntry.Action.UPDATE)
    assert logentries.count() == 1
    assert user_pii_leaks(user, logentries[0]) == [], "log entry should not store user PII"
    assert value_referenced(user.pk, logentries[0]), "log entry should reference user PK"
    assert value_referenced(related_obj, logentries[0]), "log entry should reference related object"
