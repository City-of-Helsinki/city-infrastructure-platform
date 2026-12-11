import json
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from typing import Any, Iterator, Optional, Type
from uuid import UUID

from django.conf import settings
from django.contrib.gis.gdal import AxisOrder
from django.db import models
from django.utils.functional import Promise
from enumfields import Enum
from gisserver.features import ComplexFeatureField, FeatureField, FeatureType
from gisserver.geometries import CRS
from gisserver.operations.base import OutputFormat
from gisserver.operations.wfs20 import GetFeature
from gisserver.output import GeoJsonRenderer, GML32Renderer
from gisserver.projection import FeatureProjection
from gisserver.types import XsdElement

from traffic_control.views.wfs.utils import (
    AnnotatedIdXsdElement,
    DistanceToPlanXsdElement,
    EnumIntegerNameXsdElement,
    IconXsdElement,
    RealCountXsdElement,
)
from traffic_control.views.wfs.workarounds import patch_gml_filter_axis_order

patch_gml_filter_axis_order()

DEFAULT_CRS = CRS.from_srid(settings.SRID)

OTHER_CRS = [
    CRS.from_srid(3067),  # ETRS89 / TM35FIN(E,N)
    CRS.from_srid(4326),  # WGS84
    CRS.from_srid(3857),  # WGS84 / Pseudo-Mercator
]

SOURCE_CONTROLLED_MODEL_FIELDS = [
    FeatureField("source_name", abstract="Name of the source of this device."),
    FeatureField("source_id", abstract="ID of this device in the source."),
]

USER_CONTROLLED_MODEL_FIELDS = [
    FeatureField("created_at", abstract="Date when this device was created."),
    FeatureField("created_by", abstract="User who created this device."),
    FeatureField("updated_at", abstract="Date when this device was last updated."),
    FeatureField("updated_by", abstract="User who last updated this device."),
]

OWNED_DEVICE_MODEL_FIELDS = [
    FeatureField("owner_name_fi", model_attribute="owner.name_fi", abstract="Name of the owner of the device."),
    FeatureField("lifecycle", xsd_class=EnumIntegerNameXsdElement, abstract="Lifecycle of the device."),
]

REPLACEMENT_ANNOTATIONS = {
    "wfs_replaced_by": models.F("replacement_to_new__new"),
    "wfs_replaces": models.F("replacement_to_old__old"),
}

REPLACEABLE_MODEL_FIELDS = [
    FeatureField(
        "replaced_by",
        model_attribute="id",
        # Bound to a local field on purpose; the value comes from the `wfs_replaced_by` annotation.
        # Binding it to the `replacement_to_new.new` relation makes django-gisserver prefetch the
        # replacement table with one ID per rendered feature, which produces huge statements.
        xsd_class=AnnotatedIdXsdElement,
        abstract="ID of the device plan which replaces this device plan",
    ),
    FeatureField(
        "replaces",
        model_attribute="id",
        # Value comes from the `wfs_replaces` annotation, see the note above.
        xsd_class=AnnotatedIdXsdElement,
        abstract="ID of the device plan which this device plan replaces",
    ),
]

REAL_COUNT_FIELDS = [
    FeatureField(
        "real_count",
        model_attribute="id",
        # This is a workaround, as django-gisserver checks that the model attribute is an actual
        # model field; the value itself comes from the queryset's `real_count` annotation.
        xsd_class=RealCountXsdElement,
        abstract="Number of reals that realize this device plan.",
    ),
]

DISTANCE_TO_PLAN_FIELDS = [
    FeatureField(
        "distance_to_plan",
        model_attribute="id",
        # This is a workaround, as django-gisserver checks that the model attribute is an actual
        # model field; the value itself comes from the queryset's `distance_to_plan` annotation.
        xsd_class=DistanceToPlanXsdElement,
        abstract="Distance in meters between this device and the device plan it realizes.",
    ),
]


DEVICE_TYPE_FIELDS = [
    FeatureField(
        "device_type_code",
        model_attribute="device_type.code",
        abstract="Device type code.",
    ),
    FeatureField(
        "device_type_description",
        model_attribute="device_type.description",
        abstract="Device type description.",
    ),
    FeatureField(
        "device_type_icon",
        model_attribute="device_type.icon_file",
        # Bound to the icon relation so django-gisserver includes it in the projection and resolves
        # it with the main query. IconXsdElement renders the icon's file name from it.
        xsd_class=IconXsdElement,
        abstract="Device type icon.",
    ),
]


def _json_default(obj: Any) -> str:
    """Serialize values that the standard library JSON encoder does not support.

    Covers the types orjson serializes natively (dates, times and UUIDs) and the types
    django-gisserver's own ``_json_default`` handles (``Decimal`` and lazy translation strings).

    Args:
        obj (Any): The value the JSON encoder could not serialize.

    Returns:
        str: The value as a JSON string. Dates and times use ISO 8601, like orjson.

    Raises:
        TypeError: If the value's type is not supported.
    """
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, (Decimal, Promise, UUID)):
        return str(obj)
    raise TypeError(f"Unable to serialize {obj.__class__.__name__} to JSON")


def _json_dumps(obj: Any) -> bytes:
    """Serialize a value to compact UTF-8 JSON, matching the output of ``orjson.dumps``.

    Used instead of orjson, which has unpatched CVEs (December 2026).

    Args:
        obj (Any): The value to serialize.

    Returns:
        bytes: The UTF-8 encoded JSON document.
    """
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=_json_default).encode("utf-8")


class CustomGeoJsonRenderer(GeoJsonRenderer):
    """GeoJSON renderer that serializes with the standard library ``json`` module instead of orjson.

    orjson 3.11.6 has CVEs without a released fix (December 2026), and the public WFS endpoint
    would pass user-entered data to ``orjson.dumps``. ``render_stream`` and ``render_feature``
    mirror django-gisserver 2.4.0's ``GeoJsonRenderer``, with every ``orjson.dumps`` call replaced
    by ``_json_dumps``. Recheck them against upstream when upgrading django-gisserver, and remove
    them once a fixed orjson is in use.

    Deliberate deviation: ``render_stream`` tracks the feature separator across all sub-collections.
    Upstream writes ``",\n"`` before every sub-collection after the first, even an empty one, which
    produces invalid JSON when a multi-typename request has a type without matching features.
    """

    def render_stream(self) -> Iterator[bytes]:
        """Stream the GeoJSON FeatureCollection in chunks.

        Returns:
            Iterator[bytes]: The response body in chunks of about ``chunk_size`` bytes.
        """
        self.output = output = BytesIO()

        # Write the header object without its closing "}", so the features can follow it.
        output.write(_json_dumps(self.get_header())[:-1])
        output.write(b',\n  "features": [\n')

        is_first = True
        for sub_collection in self.collection.results:
            projection = sub_collection.projection
            for instance in self.read_features(sub_collection):
                if not is_first:
                    output.write(b",\n")
                is_first = False
                output.write(self.render_feature(projection, instance))

                if output.tell() > self.chunk_size:
                    json_chunk = output.getvalue()
                    output.seek(0)
                    output.truncate(0)
                    yield json_chunk

        # Write the footer object without its opening "{", so it continues the header object.
        output.write(b"\n  ],\n")
        output.write(_json_dumps(self.get_footer())[1:])
        output.write(b"\n")
        yield output.getvalue()

    def render_feature(self, projection: FeatureProjection, instance: models.Model) -> bytes:
        """Render a single GeoJSON feature.

        Args:
            projection (FeatureProjection): The feature projection that is being rendered.
            instance (models.Model): The Django model instance to render.

        Returns:
            bytes: The feature as a JSON object.
        """
        properties = self.get_properties(projection, projection.xsd_root_elements, instance)
        feature_type = projection.feature_type

        json_geometry_name = b""
        if feature_type.show_name_field:
            name = feature_type.get_display_value(instance)
            json_geometry_name = b'"geometry_name":%b,' % _json_dumps(name)

        return b'    {"type":"Feature","id":%b,%b"geometry":%b,"properties":%b}' % (
            _json_dumps(f"{feature_type.name}.{instance.pk}"),
            json_geometry_name,
            self.render_geometry(projection, instance),
            _json_dumps(properties),
        )

    def _format_geojson_value(self, value):
        """Add support for formatting Enums"""
        if isinstance(value, Enum):
            return value.label
        return super()._format_geojson_value(value)

    def render_geometry(self, projection: FeatureProjection, instance: models.Model) -> bytes:
        """Render the main geometry, honouring custom ``XsdElement.get_value()`` implementations.

        The default implementation reads the geometry through the ORM path of the element, which
        bypasses elements such as ``CentroidLocationXsdElement`` that expose a model property
        instead of a database field.

        Args:
            projection: The feature projection that is being rendered.
            instance: The Django model instance to render the geometry for.

        Returns:
            bytes: The GeoJSON encoded geometry, or ``b"null"`` when there is no geometry.
        """
        geometry = self._get_geometry(projection, instance)
        if geometry is None:
            return b"null"

        # GeoJSON always uses x/y (longitude/latitude) ordering.
        projection.output_crs.apply_to(geometry, axis_order=AxisOrder.TRADITIONAL)
        return geometry.json.encode()

    @staticmethod
    def _get_geometry(projection: FeatureProjection, instance: models.Model):
        """Resolve the geometry value that should be rendered for an instance.

        Args:
            projection: The feature projection that is being rendered.
            instance: The Django model instance to read the geometry from.

        Returns:
            GEOSGeometry | None: The geometry to render, or ``None`` when there is none.
        """
        geo_element = projection.main_geometry_element
        if geo_element is None:
            return None
        return geo_element.get_value(instance)


class CustomGetFeature(GetFeature):
    def get_output_formats(self) -> list[OutputFormat]:
        """List the supported output formats for ``GetFeature``.

        Database-side rendering is intentionally not used, because the custom geometry elements
        (e.g. centroid) resolve their value in Python through ``get_value()``.

        Returns:
            list[OutputFormat]: The output formats offered by this operation.
        """
        return [
            OutputFormat("application/gml+xml", version="3.2", renderer_class=GML32Renderer, title="GML"),
            OutputFormat("text/xml", subtype="gml/3.2.1", renderer_class=GML32Renderer, title="GML 3.2.1"),
            OutputFormat(
                "application/json",
                subtype="geojson",
                charset="utf-8",
                renderer_class=CustomGeoJsonRenderer,
                title="GeoJSON",
            ),
        ]


class DescribedFeatureField(FeatureField):
    """FeatureField with an added description attribute"""

    def __init__(
        self,
        name,
        model_attribute=None,
        model=None,
        parent: Optional[ComplexFeatureField] = None,
        feature_type: Optional[FeatureType] = None,
        abstract=None,
        xsd_class: Optional[Type[XsdElement]] = None,
        description: str = "",
    ):
        self.description = description
        super().__init__(
            name,
            model_attribute=model_attribute,
            model=model,
            parent=parent,
            feature_type=feature_type,
            abstract=abstract,
            xsd_class=xsd_class,
        )
