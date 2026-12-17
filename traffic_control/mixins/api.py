import logging
from typing import Any

from rest_framework import mixins, serializers, status
from rest_framework.generics import get_object_or_404
from rest_framework.request import Request
from rest_framework.response import Response

logger = logging.getLogger(__name__)


def is_usercreatable_model(model):
    return hasattr(model, "created_by")


def is_userupdatable_model(model):
    return hasattr(model, "updated_by")


def is_softdeletable_model(object_or_model):
    model = object_or_model
    return hasattr(model, "soft_delete")


class UserCreateMixin(mixins.CreateModelMixin):
    """Automatically apply user information to model from the request on create if model is user creatable"""

    def perform_create(self, serializer: serializers.BaseSerializer) -> None:
        """Saves a new object with the request's user as its creator and updater.

        Args:
            serializer (serializers.BaseSerializer): The validated serializer.
        """
        if is_usercreatable_model(serializer.Meta.model):
            serializer.save(created_by=self.request.user, updated_by=self.request.user)
        else:
            logger.warning("Model %s does not support created_by field, saving anyways", serializer.Meta.model.__name__)
            serializer.save()


class UserUpdateMixin(mixins.UpdateModelMixin):
    """Automatically apply user information to model from the request on update if model is user updatable."""

    def perform_update(self, serializer: serializers.BaseSerializer) -> None:
        """Saves the object with the request's user as its updater.

        Args:
            serializer (serializers.BaseSerializer): The validated serializer.
        """
        if is_userupdatable_model(serializer.Meta.model):
            serializer.save(updated_by=self.request.user)
        else:
            logger.warning("Model %s does not support updated_by field, saving anyways", serializer.Meta.model.__name__)
            serializer.save()


class SoftDeleteMixin(mixins.DestroyModelMixin):
    """Soft delete mixin. Marks the entity as deleted instead of deleting if entity is softdeletable."""

    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Soft deletes the object as the request's user, or deletes it if the model cannot be soft deleted.

        Args:
            request (Request): The incoming DRF request.
            *args: Positional arguments from the URL.
            **kwargs: Keyword arguments from the URL.

        Returns:
            Response: An empty 204 No Content response.
        """
        instance = self.get_object()
        if is_softdeletable_model(instance):
            instance.soft_delete(request.user)
        else:
            logger.warning("Model %s does not support soft delete, doing full delete", instance.__class__.__name__)
            super().perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AuditLoggingMixin(UserCreateMixin, UserUpdateMixin, SoftDeleteMixin):
    """
    Mixin that adds audit logging functionality to create, update and delete operations.
    Combines UserCreateMixin, UserUpdateMixin and SoftDeleteMixin.
    """


class ReplaceableModelMixin(mixins.RetrieveModelMixin):
    def get_object(self):
        """
        Get object without filtering, PlanReplacementFilterSet sets default value for is_replaced to False
        without this replaced objects would never be fetched.
        """
        obj = get_object_or_404(queryset=self.get_queryset(), pk=self.kwargs["pk"])
        # May raise a permission denied
        self.check_object_permissions(self.request, obj)

        return obj
