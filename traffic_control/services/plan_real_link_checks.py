"""Find existing links between traffic sign plans and reals that are likely wrong.

Uses the same notion of the same sign as ``plan_real_matching``: the same device type, or device types linked through
``legacy_code`` in either direction. No knowledge of individual signs is used.

A link is suspicious for these reasons:

- ``different_sign``: the real is not the plan's sign.
- ``mount_mismatch``: the plan's mount plan and the real's mount real are both linked, but not to each other.

When the plan's mount plan has no mount real and the real's mount real is linked to another mount plan within
``DUPLICATE_MOUNT_PLAN_MAX_DISTANCE``, the link is not flagged: the same mount was most likely planned twice, which is
a problem of the mount plans rather than of the link.
"""

from dataclasses import dataclass, field
from uuid import UUID

from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.geos import Point
from django.contrib.gis.measure import D

from traffic_control.models import MountPlan, MountReal, TrafficSignPlan, TrafficSignReal
from traffic_control.services.common import device_plan_get_current
from traffic_control.services.plan_real_matching import build_linked_device_types, in_use

SUGGESTION_MAX_DISTANCE = 1.0
DUPLICATE_MAX_DISTANCE = 1.0
DUPLICATE_MAX_ANGLE = 45
DUPLICATE_MOUNT_PLAN_MAX_DISTANCE = 1.0


@dataclass
class SuggestedReal:
    """A real of the plan's own sign near the real the plan is linked to.

    Attributes:
        real_id: Id of the real.
        code: Device type code of the real.
        name: Device type description of the real.
        location: Location of the real.
        distance_to_linked_real: Distance to the linked real in metres.
        plan_id: Id of the plan this real is linked to, or None if it has no plan.
    """

    real_id: UUID
    code: str
    name: str
    location: Point
    distance_to_linked_real: float
    plan_id: UUID | None


@dataclass
class SuspiciousLink:
    """An existing plan-real link that is likely wrong.

    Attributes:
        plan_id: Id of the plan.
        plan_code: Device type code of the plan.
        plan_name: Device type description of the plan.
        plan_location: Location of the plan.
        real_id: Id of the real the plan is linked to.
        real_code: Device type code of the real.
        real_name: Device type description of the real.
        real_location: Location of the real.
        real_source_name: Source of the real, e.g. ``StreetScan2025``.
        reasons: Why the link is suspicious, see the module docstring.
        plan_mount_plan_id: Mount plan of the plan, or None.
        plan_mount_real_id: In-use mount real linked to the plan's mount plan, or None.
        real_mount_real_id: Mount real of the real, or None.
        real_mount_plan_id: Mount plan the real's mount real is linked to, or None.
        mount_distance: Distance in metres between ``plan_mount_real_id`` and ``real_mount_real_id`` when both exist.
        suggested_real: For ``different_sign``, the nearest real of the plan's own sign within
            ``SUGGESTION_MAX_DISTANCE`` of the linked real.
        duplicate_real_id: Another real of the linked real's sign within ``DUPLICATE_MAX_DISTANCE``, facing within
            ``DUPLICATE_MAX_ANGLE`` degrees the same way: probably the same physical sign recorded twice.
    """

    plan_id: UUID
    plan_code: str
    plan_name: str
    plan_location: Point
    real_id: UUID
    real_code: str
    real_name: str
    real_location: Point
    real_source_name: str | None
    reasons: list[str] = field(default_factory=list)
    plan_mount_plan_id: UUID | None = None
    plan_mount_real_id: UUID | None = None
    real_mount_real_id: UUID | None = None
    real_mount_plan_id: UUID | None = None
    mount_distance: float | None = None
    suggested_real: SuggestedReal | None = None
    duplicate_real_id: UUID | None = None

    @property
    def distance(self) -> float:
        """Distance between the plan and the linked real in metres."""
        return self.plan_location.distance(self.real_location)


def find_suspicious_links() -> list[SuspiciousLink]:
    """Find suspicious in-use links between current traffic sign plans and reals.

    Plans, reals, mount plans and mount reals must be in use, see ``in_use``.

    Returns:
        Suspicious links ordered by plan id.
    """
    linked_device_types = build_linked_device_types()
    mount_plans = in_use(device_plan_get_current(MountPlan))
    mount_plan_locations = dict(mount_plans.values_list("id", "location"))
    mount_real_by_plan = dict(
        in_use(MountReal.objects).filter(mount_plan__in=mount_plans).values_list("mount_plan_id", "id")
    )
    mount_plan_by_real = {real_id: plan_id for plan_id, real_id in mount_real_by_plan.items()}
    links = (
        in_use(TrafficSignReal.objects)
        .filter(traffic_sign_plan__in=in_use(device_plan_get_current(TrafficSignPlan)))
        .order_by("traffic_sign_plan_id")
        .values_list(
            "id",
            "location",
            "source_name",
            "device_type_id",
            "device_type__code",
            "device_type__description",
            "direction",
            "mount_real_id",
            "traffic_sign_plan_id",
            "traffic_sign_plan__location",
            "traffic_sign_plan__device_type_id",
            "traffic_sign_plan__device_type__code",
            "traffic_sign_plan__device_type__description",
            "traffic_sign_plan__mount_plan_id",
        )
        .iterator(chunk_size=2000)
    )
    suspicious = []
    for (
        real_id,
        real_location,
        real_source_name,
        real_type_id,
        real_code,
        real_name,
        real_direction,
        real_mount_id,
        plan_id,
        plan_location,
        plan_type_id,
        plan_code,
        plan_name,
        plan_mount_id,
    ) in links:
        plan_type_ids = linked_device_types.get(plan_type_id, frozenset({plan_type_id}))
        plan_mount_real_id = mount_real_by_plan.get(plan_mount_id)
        real_mount_plan_id = mount_plan_by_real.get(real_mount_id)
        reasons = []
        if real_type_id not in plan_type_ids:
            reasons.append("different_sign")
        if plan_mount_id and real_mount_id and plan_mount_real_id != real_mount_id:
            if plan_mount_real_id or (
                real_mount_plan_id
                and not _same_spot(mount_plan_locations.get(plan_mount_id), mount_plan_locations[real_mount_plan_id])
            ):
                reasons.append("mount_mismatch")
        if not reasons:
            continue
        real_type_ids = linked_device_types.get(real_type_id, frozenset({real_type_id}))
        suspicious.append(
            SuspiciousLink(
                plan_id=plan_id,
                plan_code=plan_code,
                plan_name=plan_name,
                plan_location=plan_location,
                real_id=real_id,
                real_code=real_code,
                real_name=real_name,
                real_location=real_location,
                real_source_name=real_source_name,
                reasons=reasons,
                plan_mount_plan_id=plan_mount_id,
                plan_mount_real_id=plan_mount_real_id,
                real_mount_real_id=real_mount_id,
                real_mount_plan_id=real_mount_plan_id,
                suggested_real=(
                    _suggest_real(real_id, real_location, plan_type_ids) if "different_sign" in reasons else None
                ),
                duplicate_real_id=_find_duplicate(real_id, real_location, real_direction, real_type_ids),
            )
        )
    _add_mount_distances(suspicious)
    return suspicious


def _same_spot(first: Point | None, second: Point) -> bool:
    """Tell whether two mount plans are within ``DUPLICATE_MOUNT_PLAN_MAX_DISTANCE`` of each other.

    Args:
        first: Location of the first mount plan, or None if it is not in use.
        second: Location of the second mount plan.

    Returns:
        True if they are that close. Locations that are not points are compared by their centroid.
    """
    return first is not None and first.centroid.distance(second.centroid) < DUPLICATE_MOUNT_PLAN_MAX_DISTANCE


def _add_mount_distances(links: list[SuspiciousLink]) -> None:
    """Set the distance between the plan's and the real's mount real where both exist.

    Args:
        links: Links to update in place.
    """
    pairs = [link for link in links if link.plan_mount_real_id and link.real_mount_real_id]
    mount_ids = {mount_id for link in pairs for mount_id in (link.plan_mount_real_id, link.real_mount_real_id)}
    locations = dict(MountReal.objects.filter(id__in=mount_ids).values_list("id", "location"))
    for link in pairs:
        link.mount_distance = locations[link.plan_mount_real_id].centroid.distance(
            locations[link.real_mount_real_id].centroid
        )


def _find_duplicate(
    real_id: UUID, location: Point, direction: int | None, device_type_ids: frozenset[UUID]
) -> UUID | None:
    """Find another in-use real that is probably the same physical sign as a real.

    Args:
        real_id: Id of the real.
        location: Location of the real.
        direction: Direction of the real in degrees, or None.
        device_type_ids: Device types counting as the real's sign.

    Returns:
        Id of the nearest real of the same sign within ``DUPLICATE_MAX_DISTANCE`` facing within
        ``DUPLICATE_MAX_ANGLE`` degrees the same way, by id at equal distance, or None. Reals without a direction
        have no duplicates.
    """
    if direction is None:
        return None
    nearby = (
        in_use(TrafficSignReal.objects)
        .filter(
            device_type_id__in=device_type_ids,
            location__dwithin=(location, D(m=DUPLICATE_MAX_DISTANCE)),
            direction__isnull=False,
        )
        .exclude(id=real_id)
        .annotate(distance=Distance("location", location))
        .order_by("distance", "id")
        .values_list("id", "direction")
    )
    for other_id, other_direction in nearby:
        angle = abs(direction - other_direction) % 360
        if min(angle, 360 - angle) <= DUPLICATE_MAX_ANGLE:
            return other_id
    return None


def _suggest_real(linked_real_id: UUID, location: Point, device_type_ids: frozenset[UUID]) -> SuggestedReal | None:
    """Find the nearest in-use real of the plan's sign near the linked real.

    Args:
        linked_real_id: Id of the real the plan is linked to.
        location: Location of that real.
        device_type_ids: Device types counting as the plan's sign.

    Returns:
        The nearest such real within ``SUGGESTION_MAX_DISTANCE``, by id at equal distance, or None.
    """
    nearest = (
        in_use(TrafficSignReal.objects)
        .filter(device_type_id__in=device_type_ids, location__dwithin=(location, D(m=SUGGESTION_MAX_DISTANCE)))
        .exclude(id=linked_real_id)
        .annotate(distance=Distance("location", location))
        .order_by("distance", "id")
        .values_list(
            "id", "device_type__code", "device_type__description", "location", "distance", "traffic_sign_plan_id"
        )
        .first()
    )
    if nearest is None:
        return None
    real_id, code, name, real_location, distance, plan_id = nearest
    return SuggestedReal(
        real_id=real_id,
        code=code,
        name=name,
        location=real_location,
        distance_to_linked_real=distance.m,
        plan_id=plan_id,
    )
