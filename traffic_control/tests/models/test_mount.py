import pytest
from django.contrib.gis.geos import Point
from django.core.exceptions import ValidationError
from factory.django import DjangoModelFactory

from traffic_control.models import MountPlan, MountReal, MountType
from traffic_control.models.mount import PORTAL_MOUNT_TYPE_CODE
from traffic_control.tests.factories import (
    get_mount_type,
    get_owner,
    get_user,
    MountPlanFactory,
    MountRealFactory,
    PortalTypeFactory,
    TrafficSignRealFactory,
)
from traffic_control.tests.utils import MIN_X, MIN_Y
from users.models import User


@pytest.fixture
def user(db):
    yield get_user()


@pytest.fixture
def owner(db):
    yield get_owner()


@pytest.fixture
def mount_type(db):
    yield get_mount_type(code="LIGHTPOLE", description="Lightpole")


@pytest.fixture
def mount_real(db, settings, mount_type, user):
    yield MountRealFactory(
        location=Point(MIN_X + 2, MIN_Y + 1, 0, srid=settings.SRID),
        mount_type=mount_type,
        owner=get_owner(),
        created_by=user,
        updated_by=user,
    )


@pytest.mark.django_db
def test_ordered_traffic_signs_property_return_ordered_traffic_signs(settings, mount_real, mount_type, owner, user):
    traffic_sign_1 = TrafficSignRealFactory(
        location=Point(MIN_X + 1, MIN_Y + 1, 2, srid=settings.SRID),
        legacy_code="100",
        mount_type=mount_type,
        mount_real=mount_real,
        direction=0,
        created_by=user,
        updated_by=user,
        owner=owner,
    )
    traffic_sign_2 = TrafficSignRealFactory(
        location=Point(MIN_X + 1, MIN_Y + 1, 2.5, srid=settings.SRID),
        legacy_code="100",
        mount_type=mount_type,
        mount_real=mount_real,
        direction=0,
        created_by=user,
        updated_by=user,
        owner=owner,
    )
    traffic_sign_3 = TrafficSignRealFactory(
        location=Point(MIN_X + 1, MIN_Y + 1, 1.8, srid=settings.SRID),
        legacy_code="100",
        mount_type=mount_type,
        mount_real=mount_real,
        direction=0,
        created_by=user,
        updated_by=user,
        owner=owner,
    )
    assert list(mount_real.ordered_traffic_signs) == [traffic_sign_2, traffic_sign_1, traffic_sign_3]


MOUNT_FACTORIES = [MountPlanFactory, MountRealFactory]


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__clean__rejects_portal_type_on_other_mount_type(
    factory_class: type[DjangoModelFactory], mount_type: MountType
) -> None:
    """A portal type on a mount that is not a portal is reported as a `portal_type` field error by clean()."""
    mount = factory_class(mount_type=mount_type)
    mount.portal_type = PortalTypeFactory()

    with pytest.raises(ValidationError) as exc_info:
        mount.clean()

    assert exc_info.value.message_dict == {
        "portal_type": ["Portal type can only be set when the mount type is Portal."]
    }


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__clean__rejects_portal_type_without_mount_type(factory_class: type[DjangoModelFactory]) -> None:
    """A portal type needs the portal mount type, so a mount without a mount type cannot have one."""
    mount = factory_class(mount_type=None)
    mount.portal_type = PortalTypeFactory()

    with pytest.raises(ValidationError) as exc_info:
        mount.clean()

    assert "portal_type" in exc_info.value.message_dict


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__save__rejects_portal_type_on_other_mount_type(
    factory_class: type[DjangoModelFactory], mount_type: MountType
) -> None:
    """Paths that skip full_clean() (API, admin import) keep the save() guard."""
    mount = factory_class(mount_type=mount_type)
    mount.portal_type = PortalTypeFactory()

    with pytest.raises(ValidationError) as exc_info:
        mount.save()

    assert "portal_type" in exc_info.value.message_dict
    mount.refresh_from_db()
    assert mount.portal_type is None


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__full_clean__collects_portal_type_field_error(
    factory_class: type[DjangoModelFactory], mount_type: MountType
) -> None:
    """full_clean(), as called by ModelForm._post_clean, collects the field error."""
    mount = factory_class(mount_type=mount_type)
    mount.portal_type = PortalTypeFactory()

    with pytest.raises(ValidationError) as exc_info:
        mount.full_clean()

    assert "portal_type" in exc_info.value.message_dict


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__allows_portal_type_on_portal(factory_class: type[DjangoModelFactory]) -> None:
    """A portal can have a portal type."""
    mount = factory_class(portal=True)

    mount.clean()
    mount.save()

    mount.refresh_from_db()
    assert mount.mount_type.code == PORTAL_MOUNT_TYPE_CODE
    assert mount.portal_type is not None


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__allows_portal_without_portal_type(factory_class: type[DjangoModelFactory]) -> None:
    """The portal type is optional for a portal."""
    mount = factory_class(portal=True, portal_type=None)

    mount.clean()
    mount.save()

    mount.refresh_from_db()
    assert mount.mount_type.code == PORTAL_MOUNT_TYPE_CODE
    assert mount.portal_type is None


def _break_portal_type_rule(mount: MountPlan | MountReal, mount_type: MountType) -> None:
    """Make a saved portal break the rule in the database, as the rows from before the rule do.

    Args:
        mount (MountPlan | MountReal): A saved portal that has a portal type.
        mount_type (MountType): A mount type that is not the portal one.
    """
    type(mount).objects.filter(pk=mount.pk).update(mount_type=mount_type)
    mount.refresh_from_db()


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__save__with_other_update_fields_skips_portal_type_rule(
    factory_class: type[DjangoModelFactory], mount_type: MountType
) -> None:
    """A save limited to unrelated fields cannot break the rule, so a mount that already does can be saved."""
    mount = factory_class(portal=True)
    _break_portal_type_rule(mount, mount_type)

    mount.txt = "changed"
    mount.save(update_fields=["txt"])

    mount.refresh_from_db()
    assert mount.txt == "changed"


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
@pytest.mark.parametrize(
    "update_fields", (["mount_type"], ["mount_type_id"], ["portal_type"], ["txt", "portal_type_id"])
)
def test__mount__save__with_rule_update_fields_keeps_portal_type_rule(
    factory_class: type[DjangoModelFactory], mount_type: MountType, update_fields: list[str]
) -> None:
    """A save limited with update_fields is still validated when it writes the mount type or the portal type."""
    mount = factory_class(portal=True)
    mount.mount_type = mount_type

    with pytest.raises(ValidationError) as exc_info:
        mount.save(update_fields=update_fields)

    assert "portal_type" in exc_info.value.message_dict


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__save__with_update_fields_iterator_writes_only_those_fields(
    factory_class: type[DjangoModelFactory], mount_type: MountType
) -> None:
    """An iterator of field names is read for the rule first, and must still limit what Django writes."""
    mount = factory_class(portal=True)
    mount.mount_type = mount_type
    mount.txt = "changed"

    mount.save(update_fields=iter(["txt"]))

    mount.refresh_from_db()
    assert mount.txt == "changed"
    assert mount.mount_type.code == PORTAL_MOUNT_TYPE_CODE


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__queryset_soft_delete__works_for_mount_breaking_the_rule(
    factory_class: type[DjangoModelFactory], mount_type: MountType, user: User
) -> None:
    """The admin's bulk soft delete goes through a mount from before the rule, and does not block the valid ones."""
    model_class = factory_class._meta.model
    breaking = factory_class(portal=True)
    _break_portal_type_rule(breaking, mount_type)
    factory_class()

    model_class.objects.all().soft_delete(user)

    assert not model_class.objects.filter(is_active=True).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("factory_class", MOUNT_FACTORIES)
def test__mount__soft_delete__works_for_mount_breaking_the_rule(
    factory_class: type[DjangoModelFactory], mount_type: MountType, user: User
) -> None:
    """A mount from before the rule can be soft deleted without fixing it first, and stays as it was otherwise."""
    mount = factory_class(portal=True)
    _break_portal_type_rule(mount, mount_type)
    updated_at = mount.updated_at

    mount.soft_delete(user)

    mount.refresh_from_db()
    assert not mount.is_active
    assert mount.deleted_by == user
    assert mount.deleted_at is not None
    assert mount.updated_at > updated_at
    assert mount.mount_type == mount_type
    assert mount.portal_type is not None


@pytest.mark.django_db
@pytest.mark.parametrize("model_class", [MountPlan, MountReal])
def test__mount__clean__does_not_raise_on_empty_instance(model_class: type[MountPlan] | type[MountReal]) -> None:
    """clean() must not blow up on an instance without relations, as the admin calls it anyway."""
    model_class().clean()
