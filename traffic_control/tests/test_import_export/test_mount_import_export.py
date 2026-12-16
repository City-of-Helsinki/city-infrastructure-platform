import pytest
from factory.django import DjangoModelFactory
from import_export.resources import ModelResource

from traffic_control.models import MountPlan, MountReal
from traffic_control.resources import MountPlanResource, MountPlanToRealTemplateResource, MountRealResource
from traffic_control.tests.factories import MountPlanFactory, MountRealFactory, MountTypeFactory
from traffic_control.tests.test_import_export.utils import file_formats, get_import_dataset

MOUNT_IMPORT_CASES = (
    (MountPlan, MountPlanResource, MountPlanFactory),
    (MountReal, MountRealResource, MountRealFactory),
)


@pytest.mark.django_db
def test__mount_real__export():
    obj = MountRealFactory()
    dataset = MountRealResource().export()

    assert dataset.dict[0]["location"] == str(obj.location)
    assert dataset.dict[0]["owner__name_fi"] == obj.owner.name_fi
    assert dataset.dict[0]["lifecycle"] == obj.lifecycle.name
    assert dataset.dict[0]["base"] == obj.base
    assert dataset.dict[0]["source_name"] == obj.source_name
    assert dataset.dict[0]["source_id"] == obj.source_id


@pytest.mark.parametrize(("model", "resource", "factory"), MOUNT_IMPORT_CASES)
@pytest.mark.parametrize("format", file_formats)
@pytest.mark.django_db
def test__mount__import(model, resource, factory, format):
    factory()
    dataset = get_import_dataset(resource, format=format, delete_columns=["id"])
    model.objects.all().delete()

    result = resource().import_data(dataset, raise_errors=True)
    assert not result.has_errors()
    assert model.objects.all().count() == 1


@pytest.mark.parametrize("real_preexists", (True, False), ids=lambda x: "real_preexists" if x else "real_nonexists")
@pytest.mark.django_db
def test__mount_plan_export_real_import(real_preexists):
    """Test that a plan object can be exported as its real object (referencing to the plan)"""

    plan_obj = MountPlanFactory()
    real_obj = MountRealFactory(mount_plan=plan_obj) if real_preexists else None

    exported_dataset = MountPlanToRealTemplateResource().export()
    assert len(exported_dataset) == 1

    real = exported_dataset.dict[0]
    assert real["mount_plan__id"] == plan_obj.id

    if real_preexists:
        assert real["id"] == real_obj.id
    else:
        assert real["id"] is None


@pytest.mark.parametrize(("model", "resource", "factory"), MOUNT_IMPORT_CASES)
@pytest.mark.parametrize("format", file_formats)
@pytest.mark.django_db
def test__mount__import__portal_with_portal_type(
    model: type[MountPlan] | type[MountReal],
    resource: type[ModelResource],
    factory: type[DjangoModelFactory],
    format: str,
) -> None:
    """A portal can be imported with a portal type."""
    portal_type = factory(portal=True).portal_type
    dataset = get_import_dataset(resource, format=format, delete_columns=["id"])
    model.objects.all().delete()

    result = resource().import_data(dataset, raise_errors=True)

    assert not result.has_errors()
    assert model.objects.get().portal_type == portal_type


@pytest.mark.parametrize(("model", "resource", "factory"), MOUNT_IMPORT_CASES)
@pytest.mark.parametrize("mount_type_code", ("WALL", ""), ids=("other_mount_type", "no_mount_type"))
@pytest.mark.parametrize("format", file_formats)
@pytest.mark.django_db
def test__mount__import__portal_type_on_non_portal_is_rejected(
    model: type[MountPlan] | type[MountReal],
    resource: type[ModelResource],
    factory: type[DjangoModelFactory],
    format: str,
    mount_type_code: str,
) -> None:
    """A mount with a portal type is not imported unless its mount type is the portal one."""
    MountTypeFactory(code="WALL")
    factory(portal=True)
    dataset = get_import_dataset(resource, format=format, delete_columns=["id"])
    row = dataset.dict[0]
    row["mount_type__code"] = mount_type_code
    dataset.dict = [row]
    model.objects.all().delete()

    result = resource().import_data(dataset, raise_errors=False)

    assert not result.has_errors()
    assert result.has_validation_errors()
    assert result.invalid_rows[0].error.message_dict == {
        "portal_type": ["Portal type can only be set when the mount type is Portal."]
    }
    assert model.objects.count() == 0
