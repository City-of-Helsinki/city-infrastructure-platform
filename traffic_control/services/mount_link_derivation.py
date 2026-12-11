"""Derive links between mount plans and mount reals from the links of the signs on them."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from uuid import UUID

from django.contrib.gis.geos import GEOSGeometry

from traffic_control.models import (
    MountPlan,
    MountReal,
    SignpostPlan,
    SignpostReal,
    TrafficSignPlan,
    TrafficSignReal,
)
from traffic_control.services.plan_real_matching import (
    current_plans_with_real_flag,
    in_use,
    IN_USE_LIFECYCLES,
    PlanMatch,
)

MOUNT_STATUSES = ("link", "review")
MountVote = tuple[UUID, UUID]


@dataclass
class MountMatch:
    """The mount real voted for by the signs of one unlinked mount plan, with the evidence for it.

    Attributes:
        mount_plan_id: Id of the mount plan.
        mount_real_id: Id of the mount real with the most votes.
        existing_votes: Votes for it from existing traffic sign and signpost links.
        new_votes: Votes for it from the given new traffic sign matches.
        other_votes: Votes for other mount reals.
        other_mount_plans: Other unlinked mount plans whose most voted mount real is the same.
        real_linked_elsewhere: The mount real is already linked to another mount plan.
        real_in_use: The mount real is not soft-deleted and is active or temporarily active.
        same_mount_type: The mount plan and the mount real have the same mount type, or either has none.
        distance: Distance between the mount plan and the mount real in metres.
        plan_location: Location of the mount plan, or None.
        real_location: Location of the mount real, or None.
        plan_mount_type: Mount type code of the mount plan.
        real_mount_type: Mount type code of the mount real.
        reasons: Why the match needs review, empty for a ``link``.
    """

    mount_plan_id: UUID
    mount_real_id: UUID
    existing_votes: int = 0
    new_votes: int = 0
    other_votes: int = 0
    other_mount_plans: int = 0
    real_linked_elsewhere: bool = False
    real_in_use: bool = True
    same_mount_type: bool = True
    distance: float | None = None
    plan_location: GEOSGeometry | None = None
    real_location: GEOSGeometry | None = None
    plan_mount_type: str = ""
    real_mount_type: str = ""
    reasons: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        """``link`` when nothing speaks against the mount real, otherwise ``review``, see ``reasons``."""
        return "review" if self.reasons else "link"


def existing_mount_votes() -> list[MountVote]:
    """Return a mount plan and mount real pair for every existing traffic sign and signpost link.

    Only links whose plan and real are in use and both have a mount count.

    Returns:
        (mount plan id, mount real id) pairs, one per link.
    """
    votes: list[MountVote] = []
    for model, plan_model, plan_field in (
        (TrafficSignReal, TrafficSignPlan, "traffic_sign_plan"),
        (SignpostReal, SignpostPlan, "signpost_plan"),
    ):
        votes += (
            in_use(model.objects)
            .filter(
                **{f"{plan_field}__in": in_use(plan_model.objects)},
                **{f"{plan_field}__mount_plan__isnull": False},
                mount_real__isnull=False,
            )
            .values_list(f"{plan_field}__mount_plan_id", "mount_real_id")
        )
    return votes


def new_mount_votes(matches: list[PlanMatch]) -> list[MountVote]:
    """Return a mount plan and mount real pair for every new high confidence traffic sign match.

    Only high matches vote: lower tiers are meant for review, so they must not create links without one.

    Args:
        matches: Result of ``match_unlinked_plans``.

    Returns:
        (mount plan id, mount real id) pairs, one per match where the plan's sign and the matched real both have a
        mount.
    """
    picked = [match for match in matches if match.confidence == "high"]
    plan_mounts = dict(
        TrafficSignPlan.objects.filter(
            id__in=[match.plan_id for match in picked], mount_plan__isnull=False
        ).values_list("id", "mount_plan_id")
    )
    real_mounts = dict(
        TrafficSignReal.objects.filter(
            id__in=[match.best.real_id for match in picked], mount_real__isnull=False
        ).values_list("id", "mount_real_id")
    )
    votes: list[MountVote] = []
    for match in picked:
        if match.best.real_id in real_mounts and match.plan_id in plan_mounts:
            votes.append((plan_mounts[match.plan_id], real_mounts[match.best.real_id]))
    return votes


def derive_mount_links(existing_votes: list[MountVote], new_votes: list[MountVote]) -> list[MountMatch]:
    """Find the mount real of every unlinked mount plan that the signs on it vote for.

    A mount plan gets one vote for each sign on it that is linked to a real: the vote goes to the mount of that
    real. The mount real with the most votes is reported. It is a ``link`` only if all votes agree, the mount real
    is in use and not linked to another mount plan, no other unlinked mount plan's votes point at it, and the mount
    types are the same. A missing mount type counts as unknown, not as different. Otherwise it is for ``review``.
    Mount plans without votes are left out.

    Args:
        existing_votes: Result of ``existing_mount_votes``.
        new_votes: Result of ``new_mount_votes``, or an empty list.

    Returns:
        One match per unlinked mount plan with votes, ordered by mount plan id.
    """
    unlinked_plans = {
        plan_id: (location, mount_type)
        for plan_id, location, mount_type in current_plans_with_real_flag(MountPlan, MountReal, "mount_plan")
        .filter(has_real=False)
        .values_list("id", "location", "mount_type__code")
    }

    existing_by_plan: dict[UUID, Counter[UUID]] = defaultdict(Counter)
    all_by_plan: dict[UUID, Counter[UUID]] = defaultdict(Counter)
    for votes, is_existing in ((existing_votes, True), (new_votes, False)):
        for plan_id, real_id in votes:
            if plan_id in unlinked_plans:
                all_by_plan[plan_id][real_id] += 1
                if is_existing:
                    existing_by_plan[plan_id][real_id] += 1

    top_real = {plan_id: counter.most_common(1)[0][0] for plan_id, counter in all_by_plan.items()}
    plans_per_real = Counter(top_real.values())
    reals = {
        real_id: (location, mount_type, linked_plan_id, is_active, lifecycle)
        for real_id, location, mount_type, linked_plan_id, is_active, lifecycle in MountReal.objects.filter(
            id__in=set(top_real.values())
        ).values_list("id", "location", "mount_type__code", "mount_plan_id", "is_active", "lifecycle")
    }

    matches = []
    for plan_id in sorted(top_real):
        real_id = top_real[plan_id]
        plan_location, plan_type = unlinked_plans[plan_id]
        real_location, real_type, linked_plan_id, is_active, lifecycle = reals[real_id]
        votes = all_by_plan[plan_id]
        match = MountMatch(
            mount_plan_id=plan_id,
            mount_real_id=real_id,
            existing_votes=existing_by_plan[plan_id][real_id],
            new_votes=votes[real_id] - existing_by_plan[plan_id][real_id],
            other_votes=sum(votes.values()) - votes[real_id],
            other_mount_plans=plans_per_real[real_id] - 1,
            real_linked_elsewhere=linked_plan_id not in (None, plan_id),
            real_in_use=is_active and lifecycle in IN_USE_LIFECYCLES,
            same_mount_type=not plan_type or not real_type or plan_type == real_type,
            distance=_distance(plan_location, real_location),
            plan_location=plan_location,
            real_location=real_location,
            plan_mount_type=plan_type or "",
            real_mount_type=real_type or "",
        )
        match.reasons = _review_reasons(match)
        matches.append(match)
    return matches


def _distance(first: GEOSGeometry | None, second: GEOSGeometry | None) -> float | None:
    """Return the 2D distance between two geometries in metres, or None if either is missing."""
    return first.distance(second) if first and second else None


def _review_reasons(match: MountMatch) -> list[str]:
    """Return why a mount match needs review, or an empty list.

    Args:
        match: Match to check.

    Returns:
        Short reasons.
    """
    reasons = []
    if match.other_votes:
        reasons.append("conflicting votes")
    if match.real_linked_elsewhere:
        reasons.append("mount real already linked")
    if match.other_mount_plans:
        reasons.append("shared with another mount plan")
    if not match.real_in_use:
        reasons.append("mount real not in use")
    if not match.same_mount_type:
        reasons.append("different mount type")
    return reasons
