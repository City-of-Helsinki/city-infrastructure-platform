from django.db.models import Q, QuerySet

from traffic_control.models import (
    AdditionalSignPlan,
    AdditionalSignReal,
    MountPlan,
    MountPlanReplacement,
    MountReal,
    TrafficSignPlan,
    TrafficSignReal,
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


MountSign = TrafficSignPlan | AdditionalSignPlan | TrafficSignReal | AdditionalSignReal

_SIGN_RELATED_FIELDS = ("device_type", "device_type__icon_file")


def mount_plan_signs_by_height(mount_plan: MountPlan) -> list[MountSign]:
    """Lists the traffic sign plans and additional sign plans on a mount plan, top to bottom.

    An additional sign plan is included when it is on the mount plan itself or under a traffic sign plan that is.
    Soft-deleted signs are included.

    Args:
        mount_plan (MountPlan): The mount plan whose signs are listed.

    Returns:
        list[MountSign]: The signs ordered as described in ``_signs_by_height``.
    """
    return _signs_by_height(
        TrafficSignPlan.objects.filter(mount_plan=mount_plan),
        AdditionalSignPlan.objects.filter(Q(mount_plan=mount_plan) | Q(parent__mount_plan=mount_plan)),
    )


def mount_real_signs_by_height(mount_real: MountReal) -> list[MountSign]:
    """Lists the traffic sign reals and additional sign reals on a mount real, top to bottom.

    An additional sign real is included when it is on the mount real itself or under a traffic sign real that is.
    Soft-deleted signs are included.

    Args:
        mount_real (MountReal): The mount real whose signs are listed.

    Returns:
        list[MountSign]: The signs ordered as described in ``_signs_by_height``.
    """
    return _signs_by_height(
        TrafficSignReal.objects.filter(mount_real=mount_real),
        AdditionalSignReal.objects.filter(Q(mount_real=mount_real) | Q(parent__mount_real=mount_real)),
    )


def _signs_by_height(traffic_signs: QuerySet, additional_signs: QuerySet) -> list[MountSign]:
    """Merges traffic signs and additional signs into one list ordered top to bottom.

    Args:
        traffic_signs (QuerySet): The traffic signs to list.
        additional_signs (QuerySet): The additional signs to list. Filtering through the parent follows a foreign
            key, so a row matches at most once and no DISTINCT is needed.

    Returns:
        list[MountSign]: The signs ordered by height, highest first. At equal height a traffic sign comes before
            an additional sign, then the newest first like the additional sign inlines. Signs without a height come
            last, ordered by the z coordinate of their location, highest first.
    """
    signs = [
        *traffic_signs.select_related(*_SIGN_RELATED_FIELDS),
        *additional_signs.select_related(*_SIGN_RELATED_FIELDS),
    ]
    return sorted(signs, key=_height_sort_key)


def _height_sort_key(sign: MountSign) -> tuple[bool, int, float, int, float]:
    """Builds the sort key that orders signs top to bottom, with a stable order for equal heights.

    ``height`` is in centimetres above the ground while the z coordinate is an elevation in metres, so the two are
    never compared: the z coordinate only orders the signs that have no height.

    Args:
        sign (MountSign): The sign to sort.

    Returns:
        tuple[bool, int, float, int, float]: Missing height flag, negated height, negated z coordinate for signs
            without a height, sign kind (traffic sign first) and negated creation time (newest first).
    """
    has_height = sign.height is not None
    is_traffic_sign = isinstance(sign, (TrafficSignPlan, TrafficSignReal))
    return (
        not has_height,
        -(sign.height or 0),
        0.0 if has_height else -_z_coordinate(sign),
        0 if is_traffic_sign else 1,
        -sign.created_at.timestamp(),
    )


def _z_coordinate(sign: MountSign) -> float:
    """Returns the z coordinate of a sign's location, or negative infinity when it has none.

    Args:
        sign (MountSign): The sign whose location is read.

    Returns:
        float: The z coordinate, or ``-inf`` so that a sign without one is listed lowest.
    """
    z = sign.location.z if sign.location is not None else None
    return float("-inf") if z is None else z
