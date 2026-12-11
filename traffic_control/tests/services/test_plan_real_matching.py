from dataclasses import replace
from datetime import date, timedelta
from uuid import uuid4

import pytest
from django.conf import settings
from django.contrib.gis.geos import Point

from traffic_control.enums import Lifecycle
from traffic_control.models import TrafficSignPlan
from traffic_control.services.plan_real_matching import (
    _mark_shared_reals,
    additional_signs_state,
    build_linked_device_types,
    Candidate,
    find_candidate_reals,
    MATCH_CHECKS,
    match_unlinked_plans,
    merge_double_sided,
    PlanMatch,
    simulate_offsets,
    SIMULATION_CHECKS,
)
from traffic_control.tests.factories import (
    AdditionalSignPlanFactory,
    AdditionalSignRealFactory,
    get_traffic_sign_plan,
    TrafficControlDeviceTypeFactory,
    TrafficSignRealFactory,
)

BASE_X = 25496000.0
BASE_Y = 6673000.0


def _point(dx: float = 0.0) -> Point:
    """Return a point ``dx`` metres east of a fixed location in Helsinki."""
    return Point(BASE_X + dx, BASE_Y, 0.0, srid=settings.SRID)


@pytest.mark.django_db
def test_build_linked_device_types_links_old_and_new_codes_both_ways():
    new_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="361")
    old_type = TrafficControlDeviceTypeFactory(code="361", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="C33", legacy_code="")

    linked = build_linked_device_types()

    assert linked[new_type.id] == {new_type.id, old_type.id}
    assert linked[old_type.id] == {old_type.id, new_type.id}
    assert linked[other_type.id] == {other_type.id}


@pytest.mark.django_db
def test_find_candidate_reals_filters_by_distance_type_and_existing_links():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="361")
    old_type = TrafficControlDeviceTypeFactory(code="361", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="C33", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    other_plan = get_traffic_sign_plan(location=_point(50), device_type=device_type)

    near_same = TrafficSignRealFactory(location=_point(1), device_type=device_type)
    near_old_code = TrafficSignRealFactory(location=_point(1.5), device_type=old_type)
    TrafficSignRealFactory(location=_point(1), device_type=other_type)
    TrafficSignRealFactory(location=_point(1), device_type=device_type, traffic_sign_plan=other_plan)
    TrafficSignRealFactory(location=_point(3), device_type=device_type)

    candidates = find_candidate_reals(plan, 2, build_linked_device_types())

    assert [c.real_id for c in candidates] == [near_same.id, near_old_code.id]
    assert candidates[0].distance == pytest.approx(1)


@pytest.mark.django_db
def test_find_candidate_reals_orders_equally_distant_reals_by_id() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    reals = [TrafficSignRealFactory(location=_point(1), device_type=device_type) for _ in range(5)]

    candidates = find_candidate_reals(plan, 2, build_linked_device_types())

    assert [c.real_id for c in candidates] == sorted(real.id for real in reals)


@pytest.mark.django_db
def test_inactive_lifecycle_reals_and_plans_are_ignored():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type, source_id="100")
    TrafficSignRealFactory(location=_point(1), device_type=device_type, lifecycle=Lifecycle.INACTIVE)
    temporary = TrafficSignRealFactory(
        location=_point(2), device_type=device_type, lifecycle=Lifecycle.TEMPORARILY_ACTIVE
    )
    inactive_plan = get_traffic_sign_plan(location=_point(2), device_type=device_type, source_id="101")
    TrafficSignPlan.objects.filter(id=inactive_plan.id).update(lifecycle=Lifecycle.TEMPORARILY_INACTIVE)
    plan_with_inactive_real = get_traffic_sign_plan(location=_point(500), device_type=device_type, source_id="102")
    TrafficSignRealFactory(
        location=_point(500),
        device_type=device_type,
        lifecycle=Lifecycle.INACTIVE,
        traffic_sign_plan=plan_with_inactive_real,
    )

    candidates = find_candidate_reals(plan, 10, build_linked_device_types())

    assert [c.real_id for c in candidates] == [temporary.id]
    assert [match.plan_id for match in match_unlinked_plans()] == [plan.id]


@pytest.mark.django_db
def test_simulate_offsets_finds_lone_real_without_additional_signs():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)

    result = simulate_offsets([3])

    (row,) = result.rows
    assert row.links == 1
    assert row.linked_real_found == 1
    not_passed = {"gap_3d_plus_5+as_match", "gap_min50+as_match", "tier_medium"}
    for name in SIMULATION_CHECKS:
        expected = (0, 0) if name in not_passed else (1, 1)
        assert (row.checks[name].picked, row.checks[name].correct) == expected, name
    assert (result.by_band[("gap_min100", "2-5")].picked, result.by_band[("gap_min100", "2-5")].correct) == (1, 1)


@pytest.mark.django_db
def test_simulate_offsets_checks_only_see_the_match_search_radius() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)

    (row,) = simulate_offsets([40]).rows

    # The real is 40 m away, so the gap check would need 125 m, more than the matcher searches.
    assert row.linked_real_found == 1
    assert row.checks["only_candidate"].picked == 1
    assert row.checks["mutual_nearest"].picked == 1
    assert row.checks["gap_3d_plus_5"].picked == 0


@pytest.mark.django_db
def test_simulate_offsets_directions_of_an_offset_do_not_depend_on_other_offsets() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    for index in range(10):
        dx = 1000.0 * index
        plan = get_traffic_sign_plan(location=_point(dx), device_type=device_type)
        TrafficSignRealFactory(location=_point(dx), device_type=device_type, traffic_sign_plan=plan)
        # Nearer than the linked real when the plan moves roughly east.
        TrafficSignRealFactory(location=_point(dx + 12), device_type=device_type)

    (alone,) = simulate_offsets([10]).rows
    _, after_other = simulate_offsets([5, 10]).rows

    assert alone == after_other


@pytest.mark.django_db
def test_simulate_offsets_gap_check_skips_close_second_candidate():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)
    TrafficSignRealFactory(location=_point(2), device_type=device_type)

    (row,) = simulate_offsets([10]).rows

    assert row.checks["gap_3d_plus_5"].picked == 0


@pytest.mark.django_db
def test_simulate_offsets_gap_min_radius_looks_further_around():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)
    TrafficSignRealFactory(location=_point(40), device_type=device_type)

    (row,) = simulate_offsets([2]).rows

    assert row.checks["gap_3d_plus_5"].picked == 1
    assert row.checks["gap_min50"].picked == 0
    assert row.checks["gap_min100"].picked == 0


@pytest.mark.django_db
def test_simulate_offsets_hidden_linked_real_makes_every_pick_wrong():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)
    TrafficSignRealFactory(location=_point(3), device_type=device_type)

    (row,) = simulate_offsets([2], hide_linked_real=True).rows

    assert row.linked_real_found == 0
    assert row.checks["gap_min100"].picked == 1
    assert row.checks["gap_min100"].correct == 0


@pytest.mark.django_db
def test_simulate_offsets_counts_plans_without_candidates():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)

    (present,) = simulate_offsets([0]).rows
    (hidden,) = simulate_offsets([0], hide_linked_real=True).rows

    assert present.no_candidates == 0
    assert hidden.no_candidates == 1
    assert present.nearest_bands == {"<2": 1}
    assert hidden.nearest_bands == {"none": 1}


@pytest.mark.django_db
def test_additional_signs_state():
    new_type = TrafficControlDeviceTypeFactory(code="H20", legacy_code="871")
    old_type = TrafficControlDeviceTypeFactory(code="871", legacy_code="")
    other_type = TrafficControlDeviceTypeFactory(code="H21", legacy_code="")
    linked = build_linked_device_types()

    assert additional_signs_state((), (), linked) == "none"
    assert additional_signs_state((new_type.id, other_type.id), (other_type.id, old_type.id), linked) == "match"
    assert additional_signs_state((new_type.id,), (other_type.id,), linked) == "mismatch"
    assert additional_signs_state((new_type.id,), (), linked) == "mismatch"
    assert additional_signs_state((new_type.id,), (old_type.id, other_type.id), linked) == "mismatch"


@pytest.mark.django_db
def test_simulate_offsets_additional_sign_mismatch_blocks_wrong_nearest_real():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    additional_type = TrafficControlDeviceTypeFactory(code="H20", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    AdditionalSignPlanFactory(location=_point(), device_type=additional_type, parent=plan)
    linked_real = TrafficSignRealFactory(location=_point(20), device_type=device_type, traffic_sign_plan=plan)
    AdditionalSignRealFactory(location=_point(20), device_type=additional_type, parent=linked_real)
    TrafficSignRealFactory(location=_point(1), device_type=device_type)

    result = simulate_offsets([0])

    (row,) = result.rows
    assert result.plans_with_additional_signs == 1
    assert (row.checks["gap_3d_plus_5"].picked, row.checks["gap_3d_plus_5"].correct) == (1, 0)
    assert row.checks["gap_3d_plus_5+as_match"].picked == 0


@pytest.mark.django_db
def test_simulate_offsets_mutual_nearest_counts_other_unlinked_plans():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type, source_id="100")
    TrafficSignRealFactory(location=_point(), device_type=device_type, traffic_sign_plan=plan)

    (row,) = simulate_offsets([10]).rows

    assert row.links == 1
    assert (row.checks["mutual_nearest"].picked, row.checks["mutual_nearest"].correct) == (1, 1)

    get_traffic_sign_plan(location=_point(), device_type=device_type, source_id="999")

    (row,) = simulate_offsets([10]).rows

    assert row.checks["mutual_nearest"].picked == 0
    assert row.checks["gap_3d_plus_5+mutual"].picked == 0


@pytest.mark.django_db
def test_match_unlinked_plans_confidence_tiers():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")

    def plan_with_reals(x: float, real_offsets: list[float]):
        plan = get_traffic_sign_plan(location=_point(x), device_type=device_type, source_id=str(x))
        return plan, [TrafficSignRealFactory(location=_point(x + dx), device_type=device_type) for dx in real_offsets]

    high_plan, (high_real,) = plan_with_reals(0, [1])
    alone_within_5_plan, _ = plan_with_reals(1000, [3])
    medium_plan, _ = plan_with_reals(2000, [7])
    alone_but_far_plan, _ = plan_with_reals(3000, [20])
    low_plan, _ = plan_with_reals(4000, [1, 3])
    none_plan, _ = plan_with_reals(5000, [])
    linked_plan, _ = plan_with_reals(6000, [])
    TrafficSignRealFactory(location=_point(6000), device_type=device_type, traffic_sign_plan=linked_plan)

    matches = {match.plan_id: match for match in match_unlinked_plans()}

    assert linked_plan.id not in matches
    assert matches[high_plan.id].confidence == "high"
    assert matches[high_plan.id].best.real_id == high_real.id
    assert matches[alone_within_5_plan.id].confidence == "high"
    assert matches[medium_plan.id].confidence == "medium"
    assert matches[alone_but_far_plan.id].checks["gap_3d_plus_5+mutual"]
    assert matches[alone_but_far_plan.id].confidence == "low"
    assert matches[low_plan.id].confidence == "low"
    assert matches[low_plan.id].candidate_count == 2
    assert matches[none_plan.id].confidence == "none"


@pytest.mark.django_db
def test_match_unlinked_plans_competing_plan_lowers_confidence():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    further = get_traffic_sign_plan(location=_point(), device_type=device_type, source_id="100")
    TrafficSignRealFactory(location=_point(1), device_type=device_type)
    closer = get_traffic_sign_plan(location=_point(1), device_type=device_type, source_id="999")

    matches = {match.plan_id: match for match in match_unlinked_plans()}

    assert matches[further.id].confidence == "low"
    assert matches[closer.id].confidence == "high"


@pytest.mark.django_db
def test_match_unlinked_plans_additional_sign_match_needs_mutual_nearest_for_high():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    additional_type = TrafficControlDeviceTypeFactory(code="H20", legacy_code="")
    real = TrafficSignRealFactory(location=_point(), device_type=device_type)
    AdditionalSignRealFactory(location=_point(), device_type=additional_type, parent=real)
    further = get_traffic_sign_plan(location=_point(-10), device_type=device_type, source_id="100")
    AdditionalSignPlanFactory(location=_point(-10), device_type=additional_type, parent=further)
    closer = get_traffic_sign_plan(location=_point(1), device_type=device_type, source_id="101")

    matches = {match.plan_id: match for match in match_unlinked_plans()}

    assert matches[further.id].checks["gap_3d_plus_5+as_match"]
    assert matches[further.id].confidence != "high"
    assert matches[closer.id].confidence == "high"


@pytest.mark.django_db
def test_match_unlinked_plans_plans_at_the_same_spot_are_not_high():
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    TrafficSignRealFactory(location=_point(1), device_type=device_type)
    for source_id in ("100", "101"):
        get_traffic_sign_plan(location=_point(), device_type=device_type, source_id=source_id)

    matches = match_unlinked_plans()

    assert len(matches) == 2
    assert all(match.checks["mutual_nearest"] is False for match in matches)
    assert all(match.confidence == "low" for match in matches)


def _candidate(dx: float, direction: int | None) -> Candidate:
    return Candidate(
        real_id=uuid4(), distance=abs(dx), location=_point(dx), device_type_id=uuid4(), direction=direction
    )


def test_merge_double_sided_merges_only_close_opposite_faces():
    front, back = _candidate(1.0, 90), _candidate(1.2, 265)
    same_way = _candidate(1.1, 90)
    no_direction = _candidate(1.3, None)
    far_back = _candidate(5.0, 270)

    merged = merge_double_sided([front, same_way, back, no_direction, far_back])

    assert [c.real_id for c in merged] == [front.real_id, same_way.real_id, no_direction.real_id, far_back.real_id]
    assert merged[0].twin_id == back.real_id
    assert merged[0].real_ids == (front.real_id, back.real_id)
    assert all(c.twin_id is None for c in merged[1:])


@pytest.mark.django_db
def test_match_unlinked_plans_double_sided_sign_can_be_high():
    device_type = TrafficControlDeviceTypeFactory(code="E6", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type, source_id="100")
    front = TrafficSignRealFactory(location=_point(1), device_type=device_type, direction=90)
    back = TrafficSignRealFactory(location=_point(1.1), device_type=device_type, direction=270)

    (match,) = match_unlinked_plans()

    assert match.plan_id == plan.id
    assert match.candidate_count == 1
    assert set(match.best.real_ids) == {front.id, back.id}
    assert match.confidence == "high"


@pytest.mark.django_db
def test_simulate_offsets_hiding_a_real_hides_its_other_face():
    device_type = TrafficControlDeviceTypeFactory(code="E6", legacy_code="")
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type)
    TrafficSignRealFactory(location=_point(), device_type=device_type, direction=90, traffic_sign_plan=plan)
    TrafficSignRealFactory(location=_point(0.1), device_type=device_type, direction=270)

    (present,) = simulate_offsets([0]).rows
    (hidden,) = simulate_offsets([0], hide_linked_real=True).rows

    assert (present.checks["gap_min50"].picked, present.checks["gap_min50"].correct) == (1, 1)
    assert hidden.no_candidates == 1


@pytest.mark.django_db
def test_reals_and_plans_outside_their_validity_period_are_ignored() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="C32", legacy_code="")
    yesterday, tomorrow = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    plan = get_traffic_sign_plan(location=_point(), device_type=device_type, source_id="100")
    TrafficSignRealFactory(location=_point(1), device_type=device_type, validity_period_end=yesterday)
    TrafficSignRealFactory(location=_point(2), device_type=device_type, validity_period_start=tomorrow)
    valid = TrafficSignRealFactory(
        location=_point(3), device_type=device_type, validity_period_start=yesterday, validity_period_end=tomorrow
    )
    expired_plan = get_traffic_sign_plan(location=_point(100), device_type=device_type, source_id="101")
    TrafficSignPlan.objects.filter(id=expired_plan.id).update(validity_period_end=yesterday)

    candidates = find_candidate_reals(plan, 10, build_linked_device_types())

    assert [c.real_id for c in candidates] == [valid.id]
    assert [match.plan_id for match in match_unlinked_plans()] == [plan.id]


@pytest.mark.django_db
def test_match_unlinked_plans_plans_at_opposite_faces_of_a_double_sided_sign_are_not_high() -> None:
    device_type = TrafficControlDeviceTypeFactory(code="E6", legacy_code="")
    west_plan = get_traffic_sign_plan(location=_point(0), device_type=device_type, source_id="100")
    TrafficSignRealFactory(location=_point(1), device_type=device_type, direction=90)
    TrafficSignRealFactory(location=_point(1.4), device_type=device_type, direction=270)
    east_plan = get_traffic_sign_plan(location=_point(2.4), device_type=device_type, source_id="101")

    matches = {match.plan_id: match for match in match_unlinked_plans()}

    assert matches[west_plan.id].best.twin_id and matches[east_plan.id].best.twin_id
    assert matches[west_plan.id].checks["mutual_nearest"] is False
    assert matches[east_plan.id].checks["mutual_nearest"] is False
    assert matches[west_plan.id].confidence == "low"
    assert matches[east_plan.id].confidence == "low"


def test_mark_shared_reals_lowers_every_plan_sharing_a_real() -> None:
    front, back, other = _candidate(1.0, 90), _candidate(1.2, 270), _candidate(1.0, None)

    def match(best: Candidate) -> PlanMatch:
        return PlanMatch(
            plan_id=uuid4(),
            source_name=None,
            plan_code="E6",
            plan_name="",
            plan_location=_point(),
            best=best,
            checks=dict.fromkeys(MATCH_CHECKS, True),
        )

    first, second, alone = match(replace(front, twin_id=back.real_id)), match(back), match(other)
    assert {m.confidence for m in (first, second, alone)} == {"high"}

    _mark_shared_reals([first, second, alone])

    assert (first.shares_real, second.shares_real, alone.shares_real) == (True, True, False)
    assert (first.confidence, second.confidence, alone.confidence) == ("low", "low", "high")
