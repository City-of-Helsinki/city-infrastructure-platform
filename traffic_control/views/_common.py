from django.contrib.contenttypes.models import ContentType
from django.core import exceptions
from django.db.models import Model, Prefetch
from django.utils.translation import gettext_lazy as _
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from guardian.shortcuts import get_objects_for_user
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import DjangoModelPermissionsOrAnonReadOnly
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ModelViewSet

from traffic_control.mixins import AuditLoggingMixin
from traffic_control.permissions import ObjectInsideOperationalAreaOrAnonReadOnly
from traffic_control.schema import geo_format_parameter
from traffic_control.services.virus_scan import (
    add_virus_scan_errors_to_auditlog,
    get_error_details_message,
    VirusScanError,
    VirusScanSource,
)
from traffic_control.utils import get_file_upload_obstacles

__all__ = (
    "prefetch_replacements",
    "FileUploadViews",
    "TrafficControlViewSet",
    "PermissionFilteredFilePrefetchMixin",
    "OperationViewSet",
)


def prefetch_replacements(queryset):
    """Prefetch replacement relations with nested plan objects to avoid N+1 queries.

    Args:
        queryset: A QuerySet for a replaceable device plan model.

    Returns:
        QuerySet: The same queryset with optimised replacement prefetches applied.
    """
    replacement_rel = queryset.model._meta.get_field("replacement_to_new")
    replacement_model = replacement_rel.related_model
    return queryset.prefetch_related(
        Prefetch("replacement_to_new", queryset=replacement_model.objects.select_related("new")),
        Prefetch("replacement_to_old", queryset=replacement_model.objects.select_related("old")),
    )


@extend_schema(methods=("get",), parameters=[geo_format_parameter])
class TrafficControlViewSet(ModelViewSet, AuditLoggingMixin):
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    ordering_fields = "__all__"
    ordering = ["-created_at"]
    permission_classes = [
        DjangoModelPermissionsOrAnonReadOnly,
        ObjectInsideOperationalAreaOrAnonReadOnly,
    ]
    serializer_classes = {}

    def get_queryset(self):
        if self.action == "list":
            return self.get_list_queryset()
        return self.get_default_queryset()

    def get_default_queryset(self):
        return self.queryset

    def get_list_queryset(self):
        return self.get_default_queryset()

    def get_serializer_class(self):
        geo_format = self.request.query_params.get("geo_format")
        serializer_class = None

        if self.request.method == "GET":
            if geo_format == "geojson":
                serializer_class = self.serializer_classes.get("geojson")
            else:
                serializer_class = self.serializer_classes.get("default")
        else:
            if geo_format == "geojson":
                serializer_class = self.serializer_classes.get("geojson_input") or self.serializer_classes.get(
                    "geojson"
                )
            else:
                serializer_class = self.serializer_classes.get("input") or self.serializer_classes.get("default")

        return serializer_class

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Check that the location of the to-be-created object is within the
        # user's operational area.
        user = request.user
        location = serializer.validated_data.get("location")
        if location and not user.location_is_in_operational_area(location):
            raise PermissionDenied("Location outside allowed operational area.")

        self.perform_create(serializer)
        output_serializer = self.serializer_classes.get("default")
        output_data = output_serializer(serializer.instance, context=serializer.context).data
        headers = self.get_success_headers(output_data)
        return Response(output_data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        if getattr(instance, "_prefetched_objects_cache", None):
            # If 'prefetch_related' has been applied to a queryset, we need to
            # forcibly invalidate the prefetch cache on the instance.
            instance._prefetched_objects_cache = {}

        output_serializer = self.serializer_classes.get("default")
        output_data = output_serializer(serializer.instance, context=serializer.context).data
        return Response(output_data)


class PermissionFilteredFilePrefetchMixin:
    # Mixin to automatically prefetch permission-filtered files to solve N+1 problems.
    # Requires the ViewSet to define file_queryset, file_related_name, and file_permission_codename.

    file_queryset = None
    file_related_name = "files"
    file_permission_codename = None

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if self.file_queryset is None or not self.file_permission_codename:
            return qs

        if user and user.is_authenticated:
            # Pre-warm Django's ContentType cache for the file model.  Guardian's
            # get_objects_for_user() makes two separate ContentType.objects.get()
            # calls from this same code location: one via _get_ct_cached() and one
            # via get_content_type(queryset.model) → get_for_model() → .get().
            # With the cache already warm, the second call becomes a cache hit and
            # never reaches the database, keeping zeal's per-location count at 1.
            ContentType.objects.get_for_model(self.file_queryset.model)
            permitted_files = get_objects_for_user(
                user,
                self.file_permission_codename,
                klass=self.file_queryset,
                accept_global_perms=True,
            )
            viewable_files = permitted_files | self.file_queryset.filter(is_public=True)
        else:
            viewable_files = self.file_queryset.filter(is_public=True)

        return qs.prefetch_related(Prefetch(self.file_related_name, queryset=viewable_files.distinct()))


class FileUploadViews(GenericViewSet):
    file_queryset = None
    file_serializer = None
    file_relation = None

    def get_file_relation(self):
        return self.file_relation

    def get_file_serializer(self):
        return self.file_serializer

    def _virus_scan_failure_response(
        self, request: Request, virus_scan_errors: list[VirusScanError], parent: Model
    ) -> Response:
        """Write virus scan errors to the audit log and return them as a 400 response.

        The error must be returned as a response, not raised: DRF's exception handler marks the request's
        transaction (``ATOMIC_REQUESTS``) for rollback, which would discard the audit log entries.

        Args:
            request: The current request.
            virus_scan_errors: Errors of the virus scan.
            parent: Object the files were uploaded to.

        Returns:
            400 response with the virus scan failure message.
        """
        add_virus_scan_errors_to_auditlog(
            virus_scan_errors,
            request.user,
            parent,
            source=VirusScanSource.API,
            file_model=self.file_queryset.model,
        )
        return Response(
            [f"Virus scan failure: {get_error_details_message(virus_scan_errors)}"],
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(
        methods=("POST",),
        detail=True,
        url_path="files",
        parser_classes=(MultiPartParser,),
    )
    def post_files(self, request, *args, **kwargs):
        serializer_class = self.get_file_serializer()
        obj = self.get_object()
        relation = self.get_file_relation()
        serializer_cache = []
        files = []

        # Validate request data
        illegal_file_types, virus_scan_errors = get_file_upload_obstacles(request.data)
        if illegal_file_types:
            raise ValidationError(f"Illegal file types: {illegal_file_types}")
        if virus_scan_errors:
            return self._virus_scan_failure_response(request, virus_scan_errors, obj)

        # Pass the pre-fetched parent instance via context so that
        # FileProxySerializerMixin can replace the FK field with a
        # CachedRelatedField, avoiding an extra Model.objects.get()
        # call per file (N+1).
        upload_context = {
            "request": request,
            "file_parent_instance": obj,
            "file_relation_key": relation,
        }
        for _filename, file in request.data.items():
            serializer = serializer_class(
                data={relation: obj.id, "file": file},
                context=upload_context,
            )
            serializer.is_valid(raise_exception=True)
            serializer_cache.append(serializer)

        # Validation passed - Proceed with saving everything
        for serializer in serializer_cache:
            serializer.save()
            files.append(serializer.data)

        return Response({"files": files})

    @action(
        methods=(
            "PATCH",
            "DELETE",
        ),
        detail=True,
        url_path="files/(?P<file_pk>[^/.]+)",
        parser_classes=(MultiPartParser,),
    )
    def change_file(self, request, file_pk, *args, **kwargs):
        if request.method == "DELETE":
            try:
                obj = self.get_object()
                params = {"id": file_pk, self.get_file_relation(): obj.id}
                instance = self.file_queryset.get(**params)
            except exceptions.ObjectDoesNotExist:
                return Response({"detail": _("File not found.")}, status=status.HTTP_404_NOT_FOUND)

            instance.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        if request.method == "PATCH":
            instance = self.file_queryset.get(id=file_pk)
            illegal_file_types, virus_scan_errors = get_file_upload_obstacles(request.data)
            if illegal_file_types:
                raise ValidationError(f"Illegal file types: {illegal_file_types}")
            if virus_scan_errors:
                parent = getattr(instance, self.get_file_relation())
                return self._virus_scan_failure_response(request, virus_scan_errors, parent)

            serializer_class = self.get_file_serializer()
            serializer = serializer_class(
                instance=instance, data=request.data, partial=True, context={"request": request}
            )

            serializer.is_valid(raise_exception=True)
            serializer.save()

            return Response(serializer.data)

        return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)


class OperationViewSet(ModelViewSet, AuditLoggingMixin):
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    ordering_fields = "__all__"
    ordering = ["-created_at"]
    permission_classes = [
        DjangoModelPermissionsOrAnonReadOnly,
    ]
    serializer_classes = {}
