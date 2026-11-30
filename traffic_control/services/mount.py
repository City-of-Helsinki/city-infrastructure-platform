from django.db.models import Q

from traffic_control.models import (
    AdditionalSignPlan,
    MountPlan,
    MountPlanReplacement,
    MountReal,
    TrafficSignPlan,
)
from traffic_control.services.common import (
    device_plan_create,
    device_plan_get_active,
    device_plan_get_current,
    device_plan_replace,
    device_plan_soft_delete,
    device_plan_unreplace,
    device_plan_update,
)
from users.models import User


def mount_plan_get_active():
    return device_plan_get_active(MountPlan)


def mount_plan_get_current():
    return device_plan_get_current(MountPlan)


def mount_plan_create(data: dict) -> MountPlan:
    return device_plan_create(
        model=MountPlan,
        replace_method=mount_plan_replace,
        data=data,
    )


def mount_plan_update(instance: MountPlan, data: dict) -> MountPlan:
    return device_plan_update(
        model=MountPlan,
        replace_method=mount_plan_replace,
        unreplace_method=mount_plan_unreplace,
        instance=instance,
        data=data,
    )


def mount_plan_replace(*, old: MountPlan, new: MountPlan):
    device_plan_replace(
        real_model=MountReal,
        plan_relation_name="mount_plan",
        replacement_model=MountPlanReplacement,
        unreplace_method=mount_plan_unreplace,
        old=old,
        new=new,
    )


def mount_plan_unreplace(instance: MountPlan):
    device_plan_unreplace(replacement_model=MountPlanReplacement, instance=instance)


def mount_plan_soft_delete(instance: MountPlan, user: User):
    device_plan_soft_delete(
        real_model=MountReal,
        plan_relation_name="mount_plan",
        unreplace_method=mount_plan_unreplace,
        instance=instance,
        user=user,
    )


MountPlanSign = TrafficSignPlan | AdditionalSignPlan

_SIGN_RELATED_FIELDS = ("device_type", "device_type__icon_file")


def mount_plan_signs_by_height(mount_plan: MountPlan) -> list[MountPlanSign]:
    """Lists the traffic sign plans and additional sign plans on a mount plan, top to bottom.

    An additional sign plan is included when it is on the mount plan itself or under a traffic sign plan that is.
    Soft-deleted signs are included.

    Args:
        mount_plan (MountPlan): The mount plan whose signs are listed.

    Returns:
        list[MountPlanSign]: The signs ordered by height, highest first. At equal height a traffic sign comes before
            an additional sign, and signs without a height come last.
    """
    traffic_signs = TrafficSignPlan.objects.filter(mount_plan=mount_plan).select_related(*_SIGN_RELATED_FIELDS)
    additional_signs = (
        AdditionalSignPlan.objects.filter(Q(mount_plan=mount_plan) | Q(parent__mount_plan=mount_plan))
        .distinct()
        .select_related(*_SIGN_RELATED_FIELDS)
    )
    return sorted([*traffic_signs, *additional_signs], key=_height_sort_key)


def _height_sort_key(sign: MountPlanSign) -> tuple[bool, int, int]:
    """Builds the sort key that orders signs top to bottom.

    Args:
        sign (MountPlanSign): The sign to sort.

    Returns:
        tuple[bool, int, int]: Missing height flag, negated height and sign kind (traffic sign first).
    """
    return sign.height is None, -(sign.height or 0), 0 if isinstance(sign, TrafficSignPlan) else 1
