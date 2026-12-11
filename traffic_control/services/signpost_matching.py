"""List candidate signpost reals for signpost plans without a real, for manual review."""

from collections import defaultdict
from dataclasses import dataclass, field
from uuid import UUID

from django.contrib.gis.geos import Point

from traffic_control.models import MountReal, SignpostPlan, SignpostReal
from traffic_control.services.plan_real_matching import (
    build_linked_device_types,
    Candidate,
    current_plans_with_real_flag,
    find_candidate_reals,
    in_use,
    MATCH_SEARCH_RADIUS,
)


@dataclass
class SignpostCandidate:
    """A signpost real that could belong to a signpost plan.

    Attributes:
        candidate: The real and its distance from the plan.
        code: Device type code of the real.
        name: Device type description of the real.
        txt: Text of the real. Read by OCR, so it may contain errors.
        on_plans_mount: The real is on the mount real linked to the plan's mount plan.
    """

    candidate: Candidate
    code: str
    name: str
    txt: str
    on_plans_mount: bool


@dataclass
class SignpostPlanCandidates:
    """The nearest candidate reals of one signpost plan without a real.

    Attributes:
        plan_id: Id of the signpost plan.
        plan_code: Device type code of the plan.
        plan_name: Device type description of the plan.
        plan_txt: Text of the plan.
        plan_location: Location of the plan.
        candidate_count: All candidates within ``MATCH_SEARCH_RADIUS`` metres.
        candidates: The nearest candidates.
    """

    plan_id: UUID
    plan_code: str
    plan_name: str
    plan_txt: str
    plan_location: Point
    candidate_count: int = 0
    candidates: list[SignpostCandidate] = field(default_factory=list)


def list_signpost_candidates(max_candidates: int = 3) -> list[SignpostPlanCandidates]:
    """List the nearest candidate reals of every unlinked signpost plan, see ``current_plans_with_real_flag``.

    Candidates are found like for traffic signs, see ``find_candidate_reals``. There are too few signposts to
    measure confidence rules with, so the candidates are only listed, for review.

    Args:
        max_candidates: How many of the nearest candidates to list per plan.

    Returns:
        One entry per plan, ordered by plan id.
    """
    linked_device_types = build_linked_device_types()
    plans = (
        current_plans_with_real_flag(SignpostPlan, SignpostReal, "signpost_plan")
        .filter(has_real=False)
        .select_related("device_type")
        .order_by("id")
    )
    mount_reals_by_mount_plan: dict[UUID, set[UUID]] = defaultdict(set)
    for mount_plan_id, mount_real_id in (
        in_use(MountReal.objects).filter(mount_plan__isnull=False).values_list("mount_plan_id", "id")
    ):
        mount_reals_by_mount_plan[mount_plan_id].add(mount_real_id)

    results = []
    for plan in plans:
        found = find_candidate_reals(plan, MATCH_SEARCH_RADIUS, linked_device_types)
        nearest = found[:max_candidates]
        details = {
            real_id: (code, name, txt, mount_real_id)
            for real_id, code, name, txt, mount_real_id in SignpostReal.objects.filter(
                id__in=[c.real_id for c in nearest]
            ).values_list("id", "device_type__code", "device_type__description", "txt", "mount_real_id")
        }
        plans_mount_reals = mount_reals_by_mount_plan.get(plan.mount_plan_id, set())
        results.append(
            SignpostPlanCandidates(
                plan_id=plan.id,
                plan_code=plan.device_type.code if plan.device_type else "",
                plan_name=(plan.device_type.description or "") if plan.device_type else "",
                plan_txt=plan.txt or "",
                plan_location=plan.location,
                candidate_count=len(found),
                candidates=[
                    SignpostCandidate(
                        candidate=c,
                        code=details[c.real_id][0] or "",
                        name=details[c.real_id][1] or "",
                        txt=details[c.real_id][2] or "",
                        on_plans_mount=details[c.real_id][3] in plans_mount_reals,
                    )
                    for c in nearest
                ],
            )
        )
    return results
