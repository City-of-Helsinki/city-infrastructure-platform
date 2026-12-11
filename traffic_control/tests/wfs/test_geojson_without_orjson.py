"""Tests for the WFS GeoJSON output, which is serialized without orjson."""

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable
from unittest.mock import patch

import orjson
import pytest
from django.utils.translation import gettext_lazy

from traffic_control.models import AdditionalSignPlan, AdditionalSignReal
from traffic_control.tests.factories import AdditionalSignPlanFactory, AdditionalSignRealFactory
from traffic_control.tests.wfs.wfs_utils import (
    geojson_feature_property,
    geojson_get_features,
    test_point_helsinki,
    wfs_get_features_geojson,
)
from traffic_control.views.wfs.common import _json_dumps

ADDITIONAL_SIGN_CASES = (
    ("additionalsignplan", AdditionalSignPlanFactory),
    ("additionalsignreal", AdditionalSignRealFactory),
)


@pytest.fixture
def forbid_orjson():
    """Make every ``orjson.dumps`` call made by django-gisserver fail the test.

    Yields:
        MagicMock: The mock that replaced ``orjson.dumps``.
    """
    with patch("gisserver.output.geojson.orjson.dumps", side_effect=AssertionError("orjson.dumps called")) as mock:
        yield mock


@pytest.mark.parametrize("model_name, factory", ADDITIONAL_SIGN_CASES)
@pytest.mark.django_db
def test__wfs_geojson__does_not_call_orjson(
    forbid_orjson, model_name: str, factory: Callable[..., AdditionalSignPlan | AdditionalSignReal]
) -> None:
    device = factory(location=test_point_helsinki, content_s={"Tekstiä": "ä ö å"})

    geojson = wfs_get_features_geojson(model_name)

    features = geojson_get_features(geojson)
    assert len(features) == 1
    assert geojson_feature_property(features[0], "content_s") == device.content_s
    forbid_orjson.assert_not_called()


@pytest.mark.parametrize("model_name, factory", ADDITIONAL_SIGN_CASES)
@pytest.mark.django_db
def test__wfs_geojson__renders_all_features_and_footer(
    forbid_orjson, model_name: str, factory: Callable[..., AdditionalSignPlan | AdditionalSignReal]
) -> None:
    devices = factory.create_batch(3, location=test_point_helsinki)

    geojson = wfs_get_features_geojson(model_name)

    feature_ids = {feature["id"] for feature in geojson_get_features(geojson)}
    assert feature_ids == {f"{model_name}.{device.pk}" for device in devices}
    assert geojson["type"] == "FeatureCollection"
    assert geojson["numberReturned"] == 3
    assert geojson["links"] == []


@pytest.mark.django_db
def test__wfs_geojson__multiple_typenames_with_empty_first_type_is_valid_json() -> None:
    """Checks that an empty sub-collection does not add a stray separator between features."""
    devices = AdditionalSignRealFactory.create_batch(2, location=test_point_helsinki)

    geojson = wfs_get_features_geojson("(additionalsignplan)(additionalsignreal)")

    feature_ids = {feature["id"] for feature in geojson_get_features(geojson)}
    assert feature_ids == {f"additionalsignreal.{device.pk}" for device in devices}


@pytest.mark.parametrize(
    "value",
    (
        {"created_at": datetime(2026, 12, 11, 12, 30, 15, 123456, tzinfo=timezone.utc)},
        {"created_at": datetime(2026, 12, 11, 12, 30, 15, tzinfo=timezone.utc)},
        {"day": date(2026, 12, 11)},
        {"id": uuid.UUID("12345678-1234-5678-1234-567812345678")},
        {"text": "Tekstiä ä ö å €", "empty": "", "none": None},
        {"rows": [["Teksti", "Hei"], ["Määrä", 3], ["Bool", True]], "nested": {"a": [1.5, -2]}},
    ),
)
def test__json_dumps__matches_orjson(value: Any) -> None:
    assert _json_dumps(value) == orjson.dumps(value)


@pytest.mark.parametrize(
    "value, expected",
    (
        (Decimal("1.50"), b'"1.50"'),
        (gettext_lazy("Hello"), b'"Hello"'),
    ),
)
def test__json_dumps__serializes_decimal_and_lazy_strings_as_strings(value: Any, expected: bytes) -> None:
    assert _json_dumps(value) == expected


def test__json_dumps__unsupported_type_raises_type_error() -> None:
    with pytest.raises(TypeError, match="Unable to serialize object"):
        _json_dumps(object())
