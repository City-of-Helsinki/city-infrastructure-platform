from django.db import models
from django.utils import timezone


class SoftDeleteQuerySet(models.QuerySet):
    """Provides convenient methods for soft deletable QuerySet"""

    # Relations that a save of each row reads: the parent FKs that the audit log signals read and the
    # relations their __str__ uses, and relations that save() itself reads, such as the device type and
    # the plan. soft_delete() and other code that saves rows in a loop load them with the rows, using
    # with_save_relations(), to avoid one query per row.
    save_select_related: tuple[str, ...] = ()

    def active(self):
        return self.filter(is_active=True)

    def deleted(self):
        return self.filter(is_active=False)

    def with_save_relations(self) -> "SoftDeleteQuerySet":
        """Returns the queryset with the relations in ``save_select_related`` loaded with the rows.

        Use it when the rows are saved one by one, so that the audit log signals of each save do not read
        the related objects with separate queries. The queryset is returned unchanged when it defers fields,
        e.g. with ``only()``, or locks rows with ``select_for_update()``, because ``select_related`` cannot be
        combined with those.

        Returns:
            SoftDeleteQuerySet: The queryset that loads the relations, or the unchanged queryset.
        """
        deferred_fields, _ = self.query.deferred_loading
        if not self.save_select_related or deferred_fields or self.query.select_for_update:
            return self
        return self.select_related(*self.save_select_related)

    def soft_delete(self, user: object) -> None:
        """Soft deletes the rows of the queryset by saving each row.

        Django sends no signals for update() or other bulk operations, so each row is saved separately to
        create its audit log entries. The relations in ``save_select_related`` are loaded with the rows, see
        ``with_save_relations()``. If performance becomes an issue, the changes and audit log entries need to be
        bulk created.

        Args:
            user (object): The user who soft deletes the rows.
        """
        deleted_at = timezone.now()
        for obj in self.with_save_relations():
            obj.is_active = False
            obj.deleted_at = deleted_at
            obj.deleted_by = user
            obj.save(update_fields=["is_active", "deleted_at", "deleted_by"])


def order_queryset_by_z_coord_desc(queryset, geometry_field="location"):
    """Order an queryset based on point geometry's z coordinate"""
    return queryset.annotate(
        z_coord=models.ExpressionWrapper(
            models.Func(geometry_field, function="ST_Z"),
            output_field=models.FloatField(),
        )
    ).order_by("-z_coord")
