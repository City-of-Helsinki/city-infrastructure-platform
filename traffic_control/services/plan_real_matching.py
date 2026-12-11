"""Find traffic sign reals that likely correspond to traffic sign plans.

Device types count as the same sign when they are the same type or when the device type table links them
through ``legacy_code`` (old style code) in either direction. No knowledge of individual signs is used.
"""

import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from uuid import UUID

from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.geos import Point
from django.contrib.gis.measure import D
from django.db.models import Exists, Model, OuterRef, Q, QuerySet

from traffic_control.enums import Lifecycle
from traffic_control.models import (
    AdditionalSignPlan,
    AdditionalSignReal,
    SignpostPlan,
    SignpostReal,
    TrafficControlDeviceType,
    TrafficSignPlan,
    TrafficSignReal,
)
from traffic_control.services.common import (
    _get_current_validity_period_q,
    device_plan_get_current,
    get_lifecycle_queryset,
)

LinkedDeviceTypes = dict[UUID, frozenset[UUID]]

IN_USE_LIFECYCLES = (Lifecycle.ACTIVE, Lifecycle.TEMPORARILY_ACTIVE)


def in_use(queryset: QuerySet) -> QuerySet:
    """Keep the rows that are not soft-deleted, are active or temporarily active and are valid now.

    The validity period is checked only for models that have one, e.g. not for mounts.

    Args:
        queryset: Queryset of a device model with ``is_active`` and ``lifecycle``.

    Returns:
        The filtered queryset.
    """
    return get_lifecycle_queryset(queryset.filter(_get_current_validity_period_q(queryset.model), is_active=True))


def current_plans_with_real_flag(plan_model: type[Model], real_model: type[Model], plan_field: str) -> QuerySet:
    """Return the in-use, unreplaced plans of a model, annotated with ``has_real``.

    This is the one rule for which plans count as linked. Any non-deleted real counts, whatever its lifecycle: a
    plan can have only one such real, so a plan with an inactive real cannot get another one. Replaced plans are
    left out, because replacing a plan moves its reals to the new plan.

    Args:
        plan_model: Plan model, e.g. ``MountPlan``.
        real_model: Real model linking to it, e.g. ``MountReal``.
        plan_field: Name of the real model's foreign key to the plan, e.g. ``mount_plan``.

    Returns:
        The plans, each with a boolean ``has_real``.
    """
    has_real = real_model.objects.active().filter(**{plan_field: OuterRef("pk")})
    return in_use(device_plan_get_current(plan_model)).annotate(has_real=Exists(has_real))


@dataclass(frozen=True)
class Candidate:
    """A real found near a plan.

    Attributes:
        real_id: Id of the traffic sign real.
        distance: Two-dimensional distance between the plan and the real, in metres.
        location: Location of the real.
        device_type_id: Device type of the real.
        direction: Direction of the real in degrees, or None.
        twin_id: Id of the other face of a double-sided sign merged into this candidate, see ``merge_double_sided``.
        twin_location: Location of the other face, or None.
    """

    real_id: UUID
    distance: float
    location: Point
    device_type_id: UUID
    direction: int | None = None
    twin_id: UUID | None = None
    twin_location: Point | None = None

    @property
    def real_ids(self) -> tuple[UUID, ...]:
        """Ids of the reals this candidate stands for: the real and its twin, if any."""
        return (self.real_id, self.twin_id) if self.twin_id else (self.real_id,)


def build_linked_device_types() -> LinkedDeviceTypes:
    """Map every device type to the device types that count as the same sign.

    A device type is linked to itself, to the types whose ``code`` equals its ``legacy_code`` and to the types
    whose ``legacy_code`` equals its ``code``. Empty legacy codes link nothing.

    Returns:
        Device type id to the ids of the device types counting as the same sign, itself included.
    """
    device_types = list(TrafficControlDeviceType.objects.values_list("id", "code", "legacy_code"))
    ids_by_code: dict[str, set[UUID]] = defaultdict(set)
    ids_by_legacy_code: dict[str, set[UUID]] = defaultdict(set)
    for device_type_id, code, legacy_code in device_types:
        ids_by_code[code].add(device_type_id)
        if legacy_code:
            ids_by_legacy_code[legacy_code].add(device_type_id)

    linked: LinkedDeviceTypes = {}
    for device_type_id, code, legacy_code in device_types:
        same_sign = {device_type_id} | ids_by_legacy_code.get(code, set())
        if legacy_code:
            same_sign |= ids_by_code.get(legacy_code, set())
        linked[device_type_id] = frozenset(same_sign)
    return linked


def find_candidate_reals(
    plan: TrafficSignPlan | SignpostPlan,
    max_distance: float,
    linked_device_types: LinkedDeviceTypes,
    location: Point | None = None,
) -> list[Candidate]:
    """Find active reals near a plan that could be the plan's real, nearest first.

    A candidate has a device type counting as the same sign and is not linked to another plan. A real already
    linked to this plan is included, so that existing links can be evaluated. Traffic sign plans get traffic sign
    reals and signpost plans signpost reals.

    Args:
        plan: Traffic sign or signpost plan to find reals for.
        max_distance: Search distance in metres.
        linked_device_types: Result of ``build_linked_device_types``.
        location: Location to search from instead of the plan's own, used to simulate misplaced plans.

    Returns:
        Candidates ordered by distance, and by id at equal distance so that runs give the same results.
    """
    location = location or plan.location
    device_type_ids = linked_device_types.get(plan.device_type_id, frozenset({plan.device_type_id}))
    real_model, plan_field = (
        (SignpostReal, "signpost_plan") if isinstance(plan, SignpostPlan) else (TrafficSignReal, "traffic_sign_plan")
    )
    reals = (
        in_use(real_model.objects)
        .filter(
            Q(**{f"{plan_field}__isnull": True}) | Q(**{plan_field: plan}),
            device_type_id__in=device_type_ids,
            location__dwithin=(location, D(m=max_distance)),
        )
        .annotate(distance=Distance("location", location))
        .order_by("distance", "id")
        .values_list("id", "distance", "location", "device_type_id", "direction")
    )
    return [
        Candidate(
            real_id=real_id,
            distance=distance.m,
            location=real_location,
            device_type_id=device_type_id,
            direction=direction,
        )
        for real_id, distance, real_location, device_type_id, direction in reals
    ]


DOUBLE_SIDED_MAX_DISTANCE = 0.5
DOUBLE_SIDED_MIN_ANGLE = 160


def merge_double_sided(candidates: list[Candidate]) -> list[Candidate]:
    """Merge reals that look like the two faces of one double-sided sign into a single candidate.

    Two candidates are merged when they are less than ``DOUBLE_SIDED_MAX_DISTANCE`` metres apart and their
    directions differ by at least ``DOUBLE_SIDED_MIN_ANGLE`` degrees. Street scans record e.g. stop signs this
    way. The nearer face stands for the pair and the other becomes its twin. Each real is merged at most once.

    Args:
        candidates: Candidates nearest first, as from ``find_candidate_reals``.

    Returns:
        Candidates nearest first, with twins merged.
    """
    merged: list[Candidate] = []
    used: set[UUID] = set()
    for index, candidate in enumerate(candidates):
        if candidate.real_id in used:
            continue
        twin = next(
            (
                other
                for other in candidates[index + 1 :]
                if other.real_id not in used and _is_other_face(candidate, other)
            ),
            None,
        )
        if twin:
            used.add(twin.real_id)
            candidate = replace(candidate, twin_id=twin.real_id, twin_location=twin.location)
        merged.append(candidate)
    return merged


def _is_other_face(first: Candidate, second: Candidate) -> bool:
    """Tell whether two candidates look like the opposite faces of one sign.

    Args:
        first: A candidate.
        second: Another candidate.

    Returns:
        True if they are close together and face opposite ways.
    """
    if first.direction is None or second.direction is None:
        return False
    if first.location.distance(second.location) >= DOUBLE_SIDED_MAX_DISTANCE:
        return False
    angle = abs(first.direction - second.direction) % 360
    return min(angle, 360 - angle) >= DOUBLE_SIDED_MIN_ANGLE


SIMULATION_CHECKS = (
    "only_candidate",
    "gap_3d_plus_5",
    "gap_min50",
    "gap_min100",
    "mutual_nearest",
    "gap_3d_plus_5+mutual",
    "gap_min50+mutual",
    "gap_3d_plus_5+as_match",
    "gap_min50+as_match",
    "tier_high",
    "tier_medium",
)
BAND_CHECKS = (
    "gap_3d_plus_5",
    "gap_min50",
    "gap_min100",
    "gap_3d_plus_5+mutual",
    "gap_min50+mutual",
    "tier_high",
    "tier_medium",
)
SIMULATION_SEED = 0
GAP_MIN_RADII = {"gap_3d_plus_5": 0.0, "gap_min50": 50.0, "gap_min100": 100.0}
DISTANCE_BANDS = ((2.0, "<2"), (5.0, "2-5"), (10.0, "5-10"), (25.0, "10-25"), (50.0, "25-50"), (math.inf, ">=50"))


@dataclass
class CheckCounts:
    """How often a check picked a real, and how often the pick was the linked real.

    Attributes:
        picked: Plans for which the check picked a real.
        correct: Picks that were the real the plan is linked to.
    """

    picked: int = 0
    correct: int = 0

    @property
    def precision(self) -> float | None:
        """Share of correct picks, or None without picks."""
        return self.correct / self.picked if self.picked else None


@dataclass
class SimulationRow:
    """Outcome of matching existing links after moving each plan a fixed distance.

    Attributes:
        offset: Distance in metres each plan was moved, in a random direction.
        links: Number of simulated links.
        linked_real_found: Links whose real was within ``3 * offset + 5`` metres of the moved plan.
        no_candidates: Links with no candidate at all within the search radius.
        nearest_bands: Links per distance band of the nearest candidate, ``"none"`` without candidates.
        checks: Counts per check name, see ``SIMULATION_CHECKS``.
    """

    offset: float
    links: int = 0
    linked_real_found: int = 0
    no_candidates: int = 0
    nearest_bands: Counter[str] = field(default_factory=Counter)
    checks: dict[str, CheckCounts] = field(default_factory=lambda: {name: CheckCounts() for name in SIMULATION_CHECKS})


@dataclass
class SimulationResult:
    """Simulation outcome per offset, and the gap checks' outcome per observed nearest distance.

    Attributes:
        rows: One row per offset.
        by_band: Counts per (gap check name, distance band label), over all offsets. The band is that of the
            nearest candidate's distance, which is also known for real unlinked plans.
        plans_with_additional_signs: Simulated plans that have at least one additional sign plan.
    """

    rows: list[SimulationRow]
    by_band: dict[tuple[str, str], CheckCounts]
    plans_with_additional_signs: int = 0


AdditionalSignTypes = dict[UUID, tuple[UUID, ...]]


def load_additional_sign_types() -> tuple[AdditionalSignTypes, AdditionalSignTypes]:
    """Load the device types of the active additional signs under each traffic sign plan and real.

    Returns:
        Device type ids of additional signs by parent plan id, and by parent real id.
    """
    by_plan: dict[UUID, list[UUID]] = defaultdict(list)
    for parent_id, device_type_id in (
        in_use(AdditionalSignPlan.objects).filter(parent__isnull=False).values_list("parent_id", "device_type_id")
    ):
        by_plan[parent_id].append(device_type_id)
    by_real: dict[UUID, list[UUID]] = defaultdict(list)
    for parent_id, device_type_id in (
        in_use(AdditionalSignReal.objects).filter(parent__isnull=False).values_list("parent_id", "device_type_id")
    ):
        by_real[parent_id].append(device_type_id)
    return (
        {key: tuple(value) for key, value in by_plan.items()},
        {key: tuple(value) for key, value in by_real.items()},
    )


def additional_signs_state(
    plan_types: tuple[UUID, ...],
    real_types: tuple[UUID, ...],
    linked_device_types: LinkedDeviceTypes,
) -> str:
    """Compare the additional signs under a plan and a real.

    Args:
        plan_types: Device type ids of the plan's additional signs.
        real_types: Device type ids of the real's additional signs.
        linked_device_types: Result of ``build_linked_device_types``.

    Returns:
        ``"none"`` if neither has additional signs, ``"match"`` if they pair up one to one with device types
        counting as the same sign, otherwise ``"mismatch"``.
    """
    if not plan_types and not real_types:
        return "none"
    if len(plan_types) != len(real_types):
        return "mismatch"
    return "match" if _pairs_up(list(plan_types), list(real_types), linked_device_types) else "mismatch"


def _pairs_up(plan_types: list[UUID], real_types: list[UUID], linked_device_types: LinkedDeviceTypes) -> bool:
    """Tell whether two equally long lists of device types pair up one to one as the same signs.

    Args:
        plan_types: Device type ids on the plan side.
        real_types: Device type ids on the real side.
        linked_device_types: Result of ``build_linked_device_types``.

    Returns:
        True if every plan side type can be paired with a different real side type counting as the same sign.
    """
    if not plan_types:
        return True
    first, rest = plan_types[0], plan_types[1:]
    same_sign = linked_device_types.get(first, frozenset({first}))
    return any(
        real_type in same_sign and _pairs_up(rest, real_types[:i] + real_types[i + 1 :], linked_device_types)
        for i, real_type in enumerate(real_types)
    )


def distance_band(distance: float) -> str:
    """Return the label of the distance band a distance falls in, see ``DISTANCE_BANDS``.

    Args:
        distance: Distance in metres.

    Returns:
        Band label, e.g. ``"2-5"``.
    """
    return next(label for upper, label in DISTANCE_BANDS if distance < upper)


def simulate_offsets(
    offsets: list[float],
    hide_linked_real: bool = False,
) -> SimulationResult:
    """Simulate misplaced plans by moving linked plans and matching them again.

    Every in-use, unreplaced plan with an in-use real is moved the offset distance in a random direction and
    candidates are searched within
    ``max(3 * offset + 15, 105)`` metres of the moved location. The checks pick a real as follows:

    - ``only_candidate``: the only candidate within ``3 * offset + 5`` metres. Uses the known offset, so it only
      shows what is achievable.
    - ``gap_3d_plus_5``: the nearest candidate at distance d, if no other candidate lies within ``3 * d + 5``
      metres. ``gap_min50`` / ``gap_min100`` look at least 50 / 100 metres around.
    - ``mutual_nearest``: the nearest candidate, if no other unlinked plan with the same sign is at least as close
      to it.
    - ``...+mutual`` / ``...+as_match``: the gap check and ``mutual_nearest`` / matching additional signs agree.

    The checks see only the candidates within ``MATCH_SEARCH_RADIUS``, like ``match_unlinked_plans``.

    With ``hide_linked_real`` the linked real is removed from the candidates, which simulates plans whose real does
    not exist (never built or removed). Every pick is then a wrong link.

    Args:
        offsets: Distances in metres to move the plans.
        hide_linked_real: Leave the linked real out of the candidates.

    Returns:
        Counts per offset and, for ``BAND_CHECKS``, per observed nearest distance band.
    """
    linked_device_types = build_linked_device_types()
    additional_by_plan, additional_by_real = load_additional_sign_types()
    links = list(
        in_use(TrafficSignReal.objects)
        .filter(traffic_sign_plan__in=in_use(device_plan_get_current(TrafficSignPlan)))
        .select_related("traffic_sign_plan")
        .only("id", "traffic_sign_plan__id", "traffic_sign_plan__location", "traffic_sign_plan__device_type_id")
        .order_by("id")
    )
    result = SimulationResult(
        rows=[],
        by_band={(name, label): CheckCounts() for name in BAND_CHECKS for _, label in DISTANCE_BANDS},
        plans_with_additional_signs=sum(1 for real in links if real.traffic_sign_plan_id in additional_by_plan),
    )
    for offset in offsets:
        row = SimulationRow(offset=offset)
        rng = random.Random(f"{SIMULATION_SEED}:{float(offset)}")
        search_radius = max(3 * offset + 15, max(GAP_MIN_RADII.values()) + 5)
        for real in links:
            plan = real.traffic_sign_plan
            angle = rng.uniform(0, 2 * math.pi)
            moved = Point(
                plan.location.x + offset * math.cos(angle),
                plan.location.y + offset * math.sin(angle),
                plan.location.z,
                srid=plan.location.srid,
            )
            candidates = merge_double_sided(
                find_candidate_reals(plan, search_radius, linked_device_types, location=moved)
            )
            if hide_linked_real:
                candidates = [c for c in candidates if real.id not in c.real_ids]
            nearest_state = (
                additional_signs_state(
                    additional_by_plan.get(plan.id, ()),
                    additional_by_real.get(candidates[0].real_id, ()),
                    linked_device_types,
                )
                if candidates
                else ""
            )
            _count_simulation(result, row, real.id, plan.id, candidates, nearest_state, linked_device_types)
        result.rows.append(row)
    return result


TIE_TOLERANCE = 0.05


def has_competing_plan(
    candidate: Candidate, plan_id: UUID, distance: float, linked_device_types: LinkedDeviceTypes
) -> bool:
    """Tell whether another unlinked plan with the same sign is at least as close to a real.

    Args:
        candidate: The real.
        plan_id: The plan the real was found for.
        distance: Distance between the real and the plan.
        linked_device_types: Result of ``build_linked_device_types``.

    Returns:
        True if a competing plan lies within ``distance + TIE_TOLERANCE`` of the real, or of its twin when the real
        is a double-sided sign. The plan's distance to the sign is its distance to the nearer face, so a plan as
        close to either face competes. The tolerance makes plans at the same distance, e.g. at the very same spot,
        count as competitors despite rounding.
    """
    radius = D(m=distance + TIE_TOLERANCE)
    near_sign = Q(location__dwithin=(candidate.location, radius))
    if candidate.twin_location:
        near_sign |= Q(location__dwithin=(candidate.twin_location, radius))
    device_type_ids = linked_device_types.get(candidate.device_type_id, frozenset({candidate.device_type_id}))
    return (
        current_plans_with_real_flag(TrafficSignPlan, TrafficSignReal, "traffic_sign_plan")
        .filter(near_sign, has_real=False, device_type_id__in=device_type_ids)
        .exclude(id=plan_id)
        .exists()
    )


def evaluate_checks(
    plan_id: UUID,
    candidates: list[Candidate],
    nearest_additional_state: str,
    search_radius: float,
    linked_device_types: LinkedDeviceTypes,
) -> dict[str, bool]:
    """Tell which checks accept the nearest candidate as the plan's real.

    See ``simulate_offsets`` for the checks. ``only_candidate`` is not included because it needs a known offset.

    Args:
        plan_id: Id of the plan the candidates were found for.
        candidates: Candidates nearest first, at least one.
        nearest_additional_state: Additional sign comparison with the nearest candidate.
        search_radius: Radius the candidates were searched within.
        linked_device_types: Result of ``build_linked_device_types``.

    Returns:
        Check name to whether it passes.
    """
    nearest = candidates[0]
    second_distance = candidates[1].distance if len(candidates) > 1 else math.inf
    passes: dict[str, bool] = {}
    for name, min_radius in GAP_MIN_RADII.items():
        gap_needed = max(3 * nearest.distance + 5, min_radius)
        passes[name] = gap_needed <= search_radius and second_distance > gap_needed
    passes["mutual_nearest"] = not has_competing_plan(nearest, plan_id, nearest.distance, linked_device_types)
    for gap in ("gap_3d_plus_5", "gap_min50"):
        passes[f"{gap}+mutual"] = passes[gap] and passes["mutual_nearest"]
        passes[f"{gap}+as_match"] = passes[gap] and nearest_additional_state == "match"
    return passes


def _count_simulation(
    result: SimulationResult,
    row: SimulationRow,
    linked_real_id: UUID,
    plan_id: UUID,
    candidates: list[Candidate],
    nearest_additional_state: str,
    linked_device_types: LinkedDeviceTypes,
) -> None:
    """Add one moved plan's outcome to the simulation result.

    Args:
        result: Result whose per-band counts to update.
        row: Row of the current offset to update.
        linked_real_id: Id of the real the plan is actually linked to.
        plan_id: Id of the moved plan.
        candidates: Candidates found from the moved location, nearest first.
        nearest_additional_state: Additional sign comparison with the nearest candidate, see
            ``additional_signs_state``.
        linked_device_types: Result of ``build_linked_device_types``.
    """
    row.links += 1
    within_offset_radius = [c for c in candidates if c.distance <= 3 * row.offset + 5]
    row.linked_real_found += any(linked_real_id in c.real_ids for c in within_offset_radius)
    row.nearest_bands[distance_band(candidates[0].distance) if candidates else "none"] += 1
    if not candidates:
        row.no_candidates += 1
        return

    nearest = candidates[0]
    passes = {"only_candidate": len(within_offset_radius) == 1}
    matcher_candidates = [c for c in candidates if c.distance <= MATCH_SEARCH_RADIUS]
    if matcher_candidates:
        checks = evaluate_checks(
            plan_id, matcher_candidates, nearest_additional_state, MATCH_SEARCH_RADIUS, linked_device_types
        )
        passes.update(checks)
    else:
        passes.update(dict.fromkeys(MATCH_CHECKS, False))
    tier = confidence_tier(passes, nearest.distance)
    passes["tier_high"] = tier == "high"
    passes["tier_medium"] = tier == "medium"

    correct = linked_real_id in nearest.real_ids
    band = distance_band(nearest.distance)
    for name, passed in passes.items():
        if not passed:
            continue
        row.checks[name].picked += 1
        row.checks[name].correct += correct
        if name in BAND_CHECKS:
            result.by_band[(name, band)].picked += 1
            result.by_band[(name, band)].correct += correct


MATCH_SEARCH_RADIUS = 105.0
MATCH_CHECKS = (
    "gap_3d_plus_5",
    "gap_min50",
    "gap_min100",
    "mutual_nearest",
    "gap_3d_plus_5+mutual",
    "gap_min50+mutual",
    "gap_3d_plus_5+as_match",
)
CONFIDENCES = ("high", "medium", "low", "none")
HIGH_MAX_DISTANCE = 5.0
MEDIUM_MAX_DISTANCE = 10.0


def confidence_tier(checks: dict[str, bool], distance: float) -> str:
    """Return the confidence of the nearest candidate being the plan's real.

    ``high``, meant for linking without review: passes ``gap_min50+mutual`` within 2 metres,
    ``gap_3d_plus_5+as_match`` and ``mutual_nearest``, or ``gap_3d_plus_5+mutual`` within 5 metres. ``medium``, meant
    for review: passes ``gap_3d_plus_5+mutual`` within 10 metres. ``low``: anything else. The limits follow the
    simulations of LIIK-734 on production data. Requiring ``mutual_nearest`` everywhere keeps two plans from sharing
    a high or medium match.

    Args:
        checks: Check name to whether it passes, see ``evaluate_checks``.
        distance: Distance to the nearest candidate in metres.

    Returns:
        ``high``, ``medium`` or ``low``.
    """
    near_and_alone = checks["gap_min50+mutual"] and distance < 2
    additional_signs_agree = checks["gap_3d_plus_5+as_match"] and checks["mutual_nearest"]
    if near_and_alone or additional_signs_agree:
        return "high"
    if checks["gap_3d_plus_5+mutual"] and distance < HIGH_MAX_DISTANCE:
        return "high"
    if checks["gap_3d_plus_5+mutual"] and distance < MEDIUM_MAX_DISTANCE:
        return "medium"
    return "low"


@dataclass
class PlanMatch:
    """The best candidate real for one unlinked plan, with the evidence for it.

    Attributes:
        plan_id: Id of the plan.
        source_name: Source name of the plan.
        plan_code: Device type code of the plan.
        plan_name: Device type description of the plan.
        plan_location: Location of the plan.
        candidate_count: Candidates within ``MATCH_SEARCH_RADIUS`` metres, the faces of a double-sided sign
            counted once.
        best: Nearest candidate, or None without candidates. Its ``twin_id`` is the other face of a double-sided
            sign, if any.
        best_code: Device type code of the nearest candidate.
        best_name: Device type description of the nearest candidate.
        second_distance: Distance to the second nearest candidate in metres, or None.
        additional_signs: Additional sign comparison with the nearest candidate, see ``additional_signs_state``.
        checks: Check name to whether it passes, see ``MATCH_CHECKS``. Empty without candidates.
        shares_real: The nearest candidate, or its twin, is also the high or medium match of another plan, which
            gives both plans ``low`` confidence.
    """

    plan_id: UUID
    source_name: str | None
    plan_code: str
    plan_name: str
    plan_location: Point
    candidate_count: int = 0
    best: Candidate | None = None
    best_code: str = ""
    best_name: str = ""
    second_distance: float | None = None
    additional_signs: str = ""
    checks: dict[str, bool] = field(default_factory=dict)
    shares_real: bool = False

    @property
    def band(self) -> str:
        """Distance band of the nearest candidate, or an empty string without candidates."""
        return distance_band(self.best.distance) if self.best else ""

    @property
    def confidence(self) -> str:
        """Confidence of the nearest candidate being the plan's real, see ``confidence_tier``.

        ``low`` regardless of the checks when the real is shared with another plan, see ``shares_real``.
        """
        if not self.best:
            return "none"
        if self.shares_real:
            return "low"
        return confidence_tier(self.checks, self.best.distance)


def match_unlinked_plans() -> list[PlanMatch]:
    """Find the best candidate real for every in-use, unreplaced plan without a real.

    Plans whose high or medium real is also another plan's high or medium real get ``low`` confidence, see
    ``PlanMatch.shares_real``.

    Returns:
        One match per unlinked plan, ordered by plan id.
    """
    linked_device_types = build_linked_device_types()
    additional_by_plan, additional_by_real = load_additional_sign_types()
    device_types = {
        device_type_id: (code, description or "")
        for device_type_id, code, description in TrafficControlDeviceType.objects.values_list(
            "id", "code", "description"
        )
    }
    plans = (
        current_plans_with_real_flag(TrafficSignPlan, TrafficSignReal, "traffic_sign_plan")
        .filter(has_real=False)
        .only("id", "location", "device_type_id", "source_name")
        .order_by("id")
        .iterator(chunk_size=500)
    )
    matches = []
    for plan in plans:
        match = PlanMatch(
            plan_id=plan.id,
            source_name=plan.source_name,
            plan_code=device_types.get(plan.device_type_id, ("", ""))[0],
            plan_name=device_types.get(plan.device_type_id, ("", ""))[1],
            plan_location=plan.location,
        )
        candidates = merge_double_sided(find_candidate_reals(plan, MATCH_SEARCH_RADIUS, linked_device_types))
        match.candidate_count = len(candidates)
        if candidates:
            match.best = candidates[0]
            match.best_code, match.best_name = device_types.get(match.best.device_type_id, ("", ""))
            match.second_distance = candidates[1].distance if len(candidates) > 1 else None
            match.additional_signs = additional_signs_state(
                additional_by_plan.get(plan.id, ()),
                additional_by_real.get(match.best.real_id, ()),
                linked_device_types,
            )
            match.checks = evaluate_checks(
                plan.id, candidates, match.additional_signs, MATCH_SEARCH_RADIUS, linked_device_types
            )
        matches.append(match)
    _mark_shared_reals(matches)
    return matches


def _mark_shared_reals(matches: list[PlanMatch]) -> None:
    """Set ``shares_real`` on the matches whose high or medium real is also another match's high or medium real.

    ``mutual_nearest`` should already prevent this. This guarantees it, whatever the geometry.

    Args:
        matches: Matches to update.
    """
    confident = [match for match in matches if match.confidence in ("high", "medium")]
    plans_by_real = Counter(real_id for match in confident for real_id in match.best.real_ids)
    for match in confident:
        match.shares_real = any(plans_by_real[real_id] > 1 for real_id in match.best.real_ids)
