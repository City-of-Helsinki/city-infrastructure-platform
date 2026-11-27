import io
import uuid

import pytest
import requests_mock
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework import status
from rest_framework.exceptions import ErrorDetail

from traffic_control.models import (
    AdditionalSignPlan,
    AdditionalSignPlanFile,
    AdditionalSignReal,
    AdditionalSignRealFile,
    BarrierPlan,
    BarrierPlanFile,
    BarrierReal,
    BarrierRealFile,
    MountPlan,
    MountPlanFile,
    MountReal,
    MountRealFile,
    RoadMarkingPlan,
    RoadMarkingPlanFile,
    RoadMarkingReal,
    RoadMarkingRealFile,
    SignpostPlan,
    SignpostPlanFile,
    SignpostReal,
    SignpostRealFile,
    TrafficLightPlan,
    TrafficLightPlanFile,
    TrafficLightReal,
    TrafficLightRealFile,
    TrafficSignPlan,
    TrafficSignPlanFile,
    TrafficSignReal,
    TrafficSignRealFile,
)
from traffic_control.services.virus_scan import get_clam_av_scan_url
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    BarrierPlanFactory,
    BarrierRealFactory,
    get_api_client,
    get_user,
    MountPlanFactory,
    MountRealFactory,
    RoadMarkingPlanFactory,
    RoadMarkingRealFactory,
    SignpostPlanFactory,
    SignpostRealFactory,
    TrafficLightPlanFactory,
    TrafficLightRealFactory,
    TrafficSignPlanFactory,
    TrafficSignRealFactory,
)

DELETE_TEST_PARAMS = (
    (
        AdditionalSignPlanFactory,
        AdditionalSignPlan,
        AdditionalSignPlanFile,
        "additional_sign_plan",
        "additionalsignplan",
    ),
    (
        AdditionalSignRealFactory,
        AdditionalSignReal,
        AdditionalSignRealFile,
        "additional_sign_real",
        "additionalsignreal",
    ),
    (BarrierPlanFactory, BarrierPlan, BarrierPlanFile, "barrier_plan", "barrierplan"),
    (BarrierRealFactory, BarrierReal, BarrierRealFile, "barrier_real", "barrierreal"),
    (MountPlanFactory, MountPlan, MountPlanFile, "mount_plan", "mountplan"),
    (MountRealFactory, MountReal, MountRealFile, "mount_real", "mountreal"),
    (
        RoadMarkingPlanFactory,
        RoadMarkingPlan,
        RoadMarkingPlanFile,
        "road_marking_plan",
        "roadmarkingplan",
    ),
    (
        RoadMarkingRealFactory,
        RoadMarkingReal,
        RoadMarkingRealFile,
        "road_marking_real",
        "roadmarkingreal",
    ),
    (
        SignpostPlanFactory,
        SignpostPlan,
        SignpostPlanFile,
        "signpost_plan",
        "signpostplan",
    ),
    (
        SignpostRealFactory,
        SignpostReal,
        SignpostRealFile,
        "signpost_real",
        "signpostreal",
    ),
    (
        TrafficLightPlanFactory,
        TrafficLightPlan,
        TrafficLightPlanFile,
        "traffic_light_plan",
        "trafficlightplan",
    ),
    (
        TrafficLightRealFactory,
        TrafficLightReal,
        TrafficLightRealFile,
        "traffic_light_real",
        "trafficlightreal",
    ),
    (
        TrafficSignPlanFactory,
        TrafficSignPlan,
        TrafficSignPlanFile,
        "traffic_sign_plan",
        "trafficsignplan",
    ),
    (
        TrafficSignRealFactory,
        TrafficSignReal,
        TrafficSignRealFile,
        "traffic_sign_real",
        "trafficsignreal",
    ),
)

FILE_UPLOAD_PARAMS = (
    (AdditionalSignPlanFactory, AdditionalSignPlan, "additionalsignplan"),
    (AdditionalSignRealFactory, AdditionalSignReal, "additionalsignreal"),
    (BarrierPlanFactory, BarrierPlan, "barrierplan"),
    (BarrierRealFactory, BarrierReal, "barrierreal"),
    (MountPlanFactory, MountPlan, "mountplan"),
    (MountRealFactory, MountReal, "mountreal"),
    (RoadMarkingPlanFactory, RoadMarkingPlan, "roadmarkingplan"),
    (RoadMarkingRealFactory, RoadMarkingReal, "roadmarkingreal"),
    (SignpostPlanFactory, SignpostPlan, "signpostplan"),
    (SignpostRealFactory, SignpostReal, "signpostreal"),
    (TrafficLightPlanFactory, TrafficLightPlan, "trafficlightplan"),
    (TrafficLightRealFactory, TrafficLightReal, "trafficlightreal"),
    (TrafficSignPlanFactory, TrafficSignPlan, "trafficsignplan"),
    (TrafficSignRealFactory, TrafficSignReal, "trafficsignreal"),
)


DUMMY_OK_CLAMAV_RESPONSE = {"data": {"result": [{"is_infected": False, "name": "Ok", "viruses": []}]}}


@pytest.fixture
def mock_api():
    with requests_mock.Mocker() as m:
        yield m


@pytest.fixture(autouse=True)
def settings(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return settings


@pytest.mark.django_db
@pytest.mark.parametrize("factory,model_class,url_name", FILE_UPLOAD_PARAMS)
def test_file_upload(factory, model_class, url_name, mock_api):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()

    mock_api.post(get_clam_av_scan_url("v1"), status_code=200, json=DUMMY_OK_CLAMAV_RESPONSE)
    post_response = api_client.post(
        reverse(f"v1:{url_name}-post-files", kwargs={"pk": obj.pk}),
        data={
            "file1.txt": io.BytesIO(b"File 1 contents"),
            "file2.txt": io.BytesIO(b"File 2 contents"),
        },
        format="multipart",
    )

    obj.refresh_from_db()
    assert post_response.status_code == status.HTTP_200_OK
    assert model_class.objects.count() == 1
    assert obj.files.count() == 2
    with open(obj.files.get(file__endswith="file1.txt").file.path, "r") as f:
        assert f.read() == "File 1 contents"
    with open(obj.files.get(file__endswith="file2.txt").file.path, "r") as f:
        assert f.read() == "File 2 contents"


@pytest.mark.django_db
@pytest.mark.parametrize("factory,model_class,url_name", FILE_UPLOAD_PARAMS)
def test_file_upload_illegal_type(factory, model_class, url_name, mock_api):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()

    mock_api.post(get_clam_av_scan_url("v1"), status_code=200, json=DUMMY_OK_CLAMAV_RESPONSE)
    post_response = api_client.post(
        reverse(f"v1:{url_name}-post-files", kwargs={"pk": obj.pk}),
        data={
            "file1.illegal": io.BytesIO(b"File 1 contents"),
            "file2.illegal2": io.BytesIO(b"File 2 contents"),
        },
        format="multipart",
    )

    obj.refresh_from_db()
    assert post_response.status_code == status.HTTP_400_BAD_REQUEST
    assert model_class.objects.count() == 1
    assert obj.files.count() == 0
    assert "illegal" in post_response.json()[0]
    assert "illegal2" in post_response.json()[0]


@pytest.mark.django_db
@pytest.mark.parametrize("factory,model_class,url_name", FILE_UPLOAD_PARAMS)
def test_file_upload_with_virus(factory, model_class, url_name, mock_api):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()

    mock_api.post(
        get_clam_av_scan_url("v1"),
        status_code=200,
        json={"data": {"result": [{"is_infected": True, "name": "file1.txt", "viruses": ["koli"]}]}},
    )
    post_response = api_client.post(
        reverse(f"v1:{url_name}-post-files", kwargs={"pk": obj.pk}),
        data={
            # File content does not matter as clamav request is mocked
            "file1.txt": io.BytesIO(b"Does not matter"),
        },
        format="multipart",
    )

    obj.refresh_from_db()
    assert post_response.status_code == status.HTTP_400_BAD_REQUEST
    assert model_class.objects.count() == 1
    assert obj.files.count() == 0
    assert post_response.json() == ["Virus scan failure: file1.txt is infected"]

    log_entry = LogEntry.objects.get(changes="virusscan")
    assert log_entry.actor == user
    assert log_entry.content_type == ContentType.objects.get_for_model(model_class)
    assert log_entry.object_pk == str(obj.pk)
    assert log_entry.object_repr == str(obj)
    # Request id is added to the data by logger_extra
    assert (
        log_entry.additional_data.items()
        >= {
            "detail": "file1.txt is infected",
            "viruses": ["koli"],
            "file_name": "file1.txt",
            "source": "api",
            "file_model": obj.files.model._meta.label_lower,
        }.items()
    )


@pytest.mark.django_db
def test_file_patch_with_virus(mock_api: requests_mock.Mocker) -> None:
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = TrafficSignRealFactory()
    file_obj = TrafficSignRealFile.objects.create(
        file=SimpleUploadedFile("original.txt", b"Original"), traffic_sign_real=obj
    )

    mock_api.post(
        get_clam_av_scan_url("v1"),
        status_code=200,
        json={"data": {"result": [{"is_infected": True, "name": "file1.txt", "viruses": ["koli"]}]}},
    )
    patch_response = api_client.patch(
        reverse("v1:trafficsignreal-change-file", kwargs={"pk": obj.pk, "file_pk": file_obj.pk}),
        data={"file": SimpleUploadedFile("file1.txt", b"Does not matter")},
        format="multipart",
    )

    file_obj.refresh_from_db()
    assert patch_response.status_code == status.HTTP_400_BAD_REQUEST
    assert patch_response.json() == ["Virus scan failure: file1.txt is infected"]
    assert file_obj.file.name.endswith("original.txt")

    log_entry = LogEntry.objects.get(changes="virusscan")
    assert log_entry.actor == user
    assert log_entry.content_type == ContentType.objects.get_for_model(TrafficSignReal)
    assert log_entry.object_pk == str(obj.pk)
    assert log_entry.additional_data["source"] == "api"
    assert log_entry.additional_data["file_model"] == "traffic_control.trafficsignrealfile"


@pytest.mark.django_db
@pytest.mark.parametrize("factory,model_class,url_name", FILE_UPLOAD_PARAMS)
def test_invalid_file_upload(factory, model_class, url_name, mock_api):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()

    mock_api.post(get_clam_av_scan_url("v1"), status_code=200, json=DUMMY_OK_CLAMAV_RESPONSE)
    post_response = api_client.post(
        reverse(f"v1:{url_name}-post-files", kwargs={"pk": obj.pk}),
        data={"file1": io.BytesIO(b"File contents"), "file2": "This is not a file"},
        format="multipart",
    )

    obj.refresh_from_db()
    assert post_response.status_code == status.HTTP_400_BAD_REQUEST
    assert model_class.objects.count() == 1
    assert obj.files.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "factory,model_class,file_model_class,related_name,url_name",
    (
        (
            AdditionalSignPlanFactory,
            AdditionalSignPlan,
            AdditionalSignPlanFile,
            "additional_sign_plan",
            "additionalsignplan",
        ),
        (
            AdditionalSignRealFactory,
            AdditionalSignReal,
            AdditionalSignRealFile,
            "additional_sign_real",
            "additionalsignreal",
        ),
        (BarrierPlanFactory, BarrierPlan, BarrierPlanFile, "barrier_plan", "barrierplan"),
        (BarrierRealFactory, BarrierReal, BarrierRealFile, "barrier_real", "barrierreal"),
        (MountPlanFactory, MountPlan, MountPlanFile, "mount_plan", "mountplan"),
        (MountRealFactory, MountReal, MountRealFile, "mount_real", "mountreal"),
        (
            RoadMarkingPlanFactory,
            RoadMarkingPlan,
            RoadMarkingPlanFile,
            "road_marking_plan",
            "roadmarkingplan",
        ),
        (
            RoadMarkingRealFactory,
            RoadMarkingReal,
            RoadMarkingRealFile,
            "road_marking_real",
            "roadmarkingreal",
        ),
        (
            SignpostPlanFactory,
            SignpostPlan,
            SignpostPlanFile,
            "signpost_plan",
            "signpostplan",
        ),
        (
            SignpostRealFactory,
            SignpostReal,
            SignpostRealFile,
            "signpost_real",
            "signpostreal",
        ),
        (
            TrafficLightPlanFactory,
            TrafficLightPlan,
            TrafficLightPlanFile,
            "traffic_light_plan",
            "trafficlightplan",
        ),
        (
            TrafficLightRealFactory,
            TrafficLightReal,
            TrafficLightRealFile,
            "traffic_light_real",
            "trafficlightreal",
        ),
        (
            TrafficSignPlanFactory,
            TrafficSignPlan,
            TrafficSignPlanFile,
            "traffic_sign_plan",
            "trafficsignplan",
        ),
        (
            TrafficSignRealFactory,
            TrafficSignReal,
            TrafficSignRealFile,
            "traffic_sign_real",
            "trafficsignreal",
        ),
    ),
)
def test_file_rewrite(factory, model_class, file_model_class, related_name, url_name, mock_api):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()
    file_obj = file_model_class.objects.create(
        **{
            related_name: obj,
            "file": SimpleUploadedFile("temp.txt", b"File contents"),
        },
    )

    mock_api.post(get_clam_av_scan_url("v1"), status_code=200, json=DUMMY_OK_CLAMAV_RESPONSE)
    patch_response = api_client.patch(
        reverse(
            f"v1:{url_name}-change-file",
            kwargs={"pk": obj.id, "file_pk": file_obj.id},
        ),
        data={"file": SimpleUploadedFile("rewritten.csv", b"Rewritten file contents")},
        format="multipart",
    )
    obj.refresh_from_db()
    file_obj.refresh_from_db()
    assert patch_response.status_code == status.HTTP_200_OK
    assert model_class.objects.count() == 1
    assert obj.files.count() == 1
    with open(file_obj.file.path, "r") as f:
        assert f.read() == "Rewritten file contents"


@pytest.mark.django_db
@pytest.mark.parametrize("factory,model_class,file_model_class,related_name,url_name", DELETE_TEST_PARAMS)
def test_file_delete(factory, model_class, file_model_class, related_name, url_name):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()
    file_obj = file_model_class.objects.create(
        **{
            related_name: obj,
            "file": SimpleUploadedFile("temp.txt", b"File contents"),
        },
    )

    delete_response = api_client.delete(
        reverse(
            f"v1:{url_name}-change-file",
            kwargs={"pk": obj.id, "file_pk": file_obj.id},
        ),
    )

    obj.refresh_from_db()
    assert delete_response.status_code == status.HTTP_204_NO_CONTENT
    assert model_class.objects.count() == 1
    assert obj.files.count() == 0
    assert not file_model_class.objects.filter(pk=file_obj.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("factory,model_class,file_model_class,related_name,url_name", DELETE_TEST_PARAMS)
def test_file_delete_with_non_existing_base_object(factory, model_class, file_model_class, related_name, url_name):
    user = get_user("test_superuser", admin=True)
    api_client = get_api_client(user)
    obj = factory()
    non_existing_uuid = uuid.uuid4()
    file_obj = file_model_class.objects.create(
        **{
            related_name: obj,
            "file": SimpleUploadedFile("temp.txt", b"File contents"),
        },
    )

    delete_response = api_client.delete(
        reverse(
            f"v1:{url_name}-change-file",
            kwargs={"pk": non_existing_uuid, "file_pk": file_obj.id},
        ),
    )

    obj.refresh_from_db()
    expected_error_detail = ErrorDetail(
        string=f"No {model_class._meta.object_name} matches the given query.", code="not_found"
    )
    assert delete_response.status_code == status.HTTP_404_NOT_FOUND
    assert delete_response.data.get("detail") == expected_error_detail
    assert model_class.objects.count() == 1
    assert obj.files.count() == 1
    assert file_model_class.objects.filter(pk=file_obj.pk).exists()


@pytest.mark.parametrize(
    "factory, model_class, file_model_class, related_name, url_name",
    (
        (
            AdditionalSignPlanFactory,
            AdditionalSignPlan,
            AdditionalSignPlanFile,
            "additional_sign_plan",
            "additionalsignplan",
        ),
        (
            AdditionalSignRealFactory,
            AdditionalSignReal,
            AdditionalSignRealFile,
            "additional_sign_real",
            "additionalsignreal",
        ),
        (
            BarrierPlanFactory,
            BarrierPlan,
            BarrierPlanFile,
            "barrier_plan",
            "barrierplan",
        ),
        (
            BarrierRealFactory,
            BarrierReal,
            BarrierRealFile,
            "barrier_real",
            "barrierreal",
        ),
        (
            MountPlanFactory,
            MountPlan,
            MountPlanFile,
            "mount_plan",
            "mountplan",
        ),
        (
            MountRealFactory,
            MountReal,
            MountRealFile,
            "mount_real",
            "mountreal",
        ),
        (
            RoadMarkingPlanFactory,
            RoadMarkingPlan,
            RoadMarkingPlanFile,
            "road_marking_plan",
            "roadmarkingplan",
        ),
        (
            RoadMarkingRealFactory,
            RoadMarkingReal,
            RoadMarkingRealFile,
            "road_marking_real",
            "roadmarkingreal",
        ),
        (
            SignpostPlanFactory,
            SignpostPlan,
            SignpostPlanFile,
            "signpost_plan",
            "signpostplan",
        ),
        (
            SignpostRealFactory,
            SignpostReal,
            SignpostRealFile,
            "signpost_real",
            "signpostreal",
        ),
        (
            TrafficLightPlanFactory,
            TrafficLightPlan,
            TrafficLightPlanFile,
            "traffic_light_plan",
            "trafficlightplan",
        ),
        (
            TrafficLightRealFactory,
            TrafficLightReal,
            TrafficLightRealFile,
            "traffic_light_real",
            "trafficlightreal",
        ),
        (
            TrafficSignPlanFactory,
            TrafficSignPlan,
            TrafficSignPlanFile,
            "traffic_sign_plan",
            "trafficsignplan",
        ),
        (
            TrafficSignRealFactory,
            TrafficSignReal,
            TrafficSignRealFile,
            "traffic_sign_real",
            "trafficsignreal",
        ),
    ),
)
@pytest.mark.parametrize(
    "method, view_type, expected_status",
    (
        ("OPTIONS", "change-file", status.HTTP_200_OK),
        ("OPTIONS", "post-files", status.HTTP_200_OK),
        ("GET", "change-file", status.HTTP_405_METHOD_NOT_ALLOWED),
        ("GET", "post-files", status.HTTP_405_METHOD_NOT_ALLOWED),
        ("HEAD", "change-file", status.HTTP_405_METHOD_NOT_ALLOWED),
        ("HEAD", "post-files", status.HTTP_405_METHOD_NOT_ALLOWED),
        ("POST", "change-file", status.HTTP_401_UNAUTHORIZED),
        ("POST", "post-files", status.HTTP_401_UNAUTHORIZED),
        ("PUT", "change-file", status.HTTP_401_UNAUTHORIZED),
        ("PUT", "post-files", status.HTTP_401_UNAUTHORIZED),
        ("PATCH", "change-file", status.HTTP_401_UNAUTHORIZED),
        ("PATCH", "post-files", status.HTTP_401_UNAUTHORIZED),
        ("DELETE", "change-file", status.HTTP_401_UNAUTHORIZED),
        ("DELETE", "post-files", status.HTTP_401_UNAUTHORIZED),
    ),
)
@pytest.mark.django_db
def test__file_operations_by_anonymous_user(
    method,
    view_type,
    expected_status,
    factory,
    model_class,
    file_model_class,
    related_name,
    url_name,
):
    """
    Test that for unauthorized user the API responses 401 unauthorized, but OK for safe methods.
    """
    client = get_api_client(user=None)
    obj = factory()
    file_obj = file_model_class.objects.create(
        **{
            related_name: obj,
            "file": SimpleUploadedFile("temp.txt", b"File contents"),
        },
    )
    kwargs = {"pk": obj.id}
    if view_type == "change-file":
        kwargs["file_pk"] = file_obj.id

    resource_path = reverse(f"v1:{url_name}-{view_type}", kwargs=kwargs)

    response = client.generic(method, resource_path)

    obj.refresh_from_db()
    assert response.status_code == expected_status
    assert model_class.objects.count() == 1
    assert obj.files.count() == 1
    assert file_model_class.objects.filter(pk=file_obj.pk).exists()
