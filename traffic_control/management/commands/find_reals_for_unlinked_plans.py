import csv
from collections import Counter
from pathlib import Path
from typing import Any

from django.contrib.gis.geos import GEOSGeometry
from django.core.management.base import CommandError, CommandParser

from command_tracker.management.trackable_command import TrackableCommand
from traffic_control.services.mount_link_derivation import (
    derive_mount_links,
    existing_mount_votes,
    MOUNT_STATUSES,
    MountMatch,
    new_mount_votes,
)
from traffic_control.services.plan_real_matching import (
    BAND_CHECKS,
    CONFIDENCES,
    DISTANCE_BANDS,
    MATCH_CHECKS,
    match_unlinked_plans,
    PlanMatch,
    simulate_offsets,
    SIMULATION_CHECKS,
    SIMULATION_SEED,
)
from traffic_control.services.signpost_matching import list_signpost_candidates, SignpostPlanCandidates

DEFAULT_OUTPUT_DIR = "plan_real_matching_results"
MATCHES_FILE = "unlinked_plan_matches.csv"
MOUNT_MATCHES_FILE = "unlinked_mount_matches.csv"
SIGNPOST_CANDIDATES_FILE = "unlinked_signpost_candidates.csv"


class Command(TrackableCommand):
    help = (
        "Find traffic sign reals that likely belong to traffic sign plans without a real. Plans and reals are not "
        "changed. "
        "--match writes the best candidate of every unlinked plan to a CSV file. "
        "--simulate-offsets moves the plans of existing links a given distance and checks how the matcher copes. "
        "--match-mounts derives mount plan links from the links of the signs on the mounts. "
        "--list-signposts lists candidate reals of unlinked signpost plans for review."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Add the command's arguments.

        Args:
            parser: Argument parser to add the arguments to.
        """
        parser.add_argument(
            "--simulate-offsets",
            type=float,
            nargs="+",
            help="Move the plans of existing links these distances in metres in random directions and match again.",
        )
        parser.add_argument(
            "--hide-linked-real",
            action="store_true",
            help=(
                "With --simulate-offsets, leave each plan's linked real out of the candidates to simulate plans "
                "without a real. Every pick is then a wrong link."
            ),
        )
        parser.add_argument(
            "--match",
            action="store_true",
            help=f"Find the best candidate real for every unlinked plan and write the results to {MATCHES_FILE}.",
        )
        parser.add_argument(
            "--match-mounts",
            action="store_true",
            help=(
                "Find the mount real of every unlinked mount plan from the links of the signs on it, including new "
                f"high confidence traffic sign matches, and write the results to {MOUNT_MATCHES_FILE}."
            ),
        )
        parser.add_argument(
            "--list-signposts",
            action="store_true",
            help=(
                "List the nearest candidate reals of every unlinked signpost plan in "
                f"{SIGNPOST_CANDIDATES_FILE}, for review."
            ),
        )
        parser.add_argument(
            "--output-dir",
            default=DEFAULT_OUTPUT_DIR,
            help=f"Directory for the CSV files (default: {DEFAULT_OUTPUT_DIR}).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Run the command.

        Args:
            args: Positional arguments.
            options: Command options.
        """
        if not any(options[name] for name in ("simulate_offsets", "match", "match_mounts", "list_signposts")):
            raise CommandError("Give --match, --match-mounts, --list-signposts or --simulate-offsets.")

        output_dir = Path(options["output_dir"])
        if options["simulate_offsets"]:
            self._simulate(sorted(options["simulate_offsets"]), options["hide_linked_real"])
        matches: list[PlanMatch] | None = None
        if options["match"]:
            matches = match_unlinked_plans()
            self._write_matches(matches, output_dir / MATCHES_FILE)
        if options["match_mounts"]:
            if matches is None:
                matches = match_unlinked_plans()
            votes = new_mount_votes(matches)
            self._write_mount_matches(
                derive_mount_links(existing_mount_votes(), votes), output_dir / MOUNT_MATCHES_FILE
            )
        if options["list_signposts"]:
            self._write_signpost_candidates(list_signpost_candidates(), output_dir / SIGNPOST_CANDIDATES_FILE)

    def _write_signpost_candidates(self, plans: list[SignpostPlanCandidates], output: Path) -> None:
        """Write the candidate reals of unlinked signpost plans to a CSV file, one row per candidate.

        Plans without candidates get one row with empty candidate columns.

        Args:
            plans: Result of ``list_signpost_candidates``.
            output: CSV file to write.
        """
        rows = []
        for plan in plans:
            plan_columns = {
                "plan_id": plan.plan_id,
                "plan_code": plan.plan_code,
                "plan_name": plan.plan_name,
                "plan_txt": plan.plan_txt,
                "plan_x": _metres(plan.plan_location.x),
                "plan_y": _metres(plan.plan_location.y),
                "candidates": plan.candidate_count,
            }
            rows += [
                {
                    **plan_columns,
                    "rank": rank,
                    "real_id": real.candidate.real_id,
                    "real_code": real.code,
                    "real_name": real.name,
                    "real_txt": real.txt,
                    "distance_m": _metres(real.candidate.distance),
                    "on_plans_mount": int(real.on_plans_mount),
                    "geometry": _line_wkt(plan.plan_location, real.candidate.location),
                }
                for rank, real in enumerate(plan.candidates, start=1)
            ] or [plan_columns]
        _write_csv(output, rows)
        with_candidates = sum(bool(plan.candidates) for plan in plans)
        self.stdout.write(
            f"\nUnlinked signpost plans: {len(plans)}, {with_candidates} with candidates, written to {output}"
        )

    def _write_mount_matches(self, matches: list[MountMatch], output: Path) -> None:
        """Write the derived mount links to a CSV file and print counts.

        Args:
            matches: Result of ``derive_mount_links``.
            output: CSV file to write.
        """
        rows = [
            {
                "status": match.status,
                "mount_plan_id": match.mount_plan_id,
                "mount_real_id": match.mount_real_id,
                "plan_x": _metres(match.plan_location.centroid.x if match.plan_location else None),
                "plan_y": _metres(match.plan_location.centroid.y if match.plan_location else None),
                "real_x": _metres(match.real_location.centroid.x if match.real_location else None),
                "real_y": _metres(match.real_location.centroid.y if match.real_location else None),
                "existing_votes": match.existing_votes,
                "new_votes": match.new_votes,
                "other_votes": match.other_votes,
                "other_mount_plans": match.other_mount_plans,
                "real_linked_elsewhere": int(match.real_linked_elsewhere),
                "real_in_use": int(match.real_in_use),
                "plan_mount_type": match.plan_mount_type,
                "real_mount_type": match.real_mount_type,
                "distance_m": _metres(match.distance),
                "reasons": "; ".join(match.reasons),
                "geometry": _line_wkt(match.plan_location, match.real_location),
            }
            for match in matches
        ]
        _write_csv(output, rows)

        self.stdout.write(f"\nUnlinked mount plans with votes: {len(matches)}, written to {output}")
        statuses = Counter(match.status for match in matches)
        for status in MOUNT_STATUSES:
            self.stdout.write(f"{status:>8} {statuses[status]:>7}")
        self.stdout.write("Review reasons")
        for reason, count in Counter(reason for match in matches for reason in match.reasons).most_common():
            self.stdout.write(f"{count:>7}  {reason}")
        only_new = sum(match.status == "link" and not match.existing_votes for match in matches)
        self.stdout.write(f"Links supported only by new traffic sign matches: {only_new}")

    def _write_matches(self, matches: list[PlanMatch], output: Path) -> None:
        """Write the best candidate real of every unlinked plan to a CSV file and print counts.

        Args:
            matches: Result of ``match_unlinked_plans``.
            output: CSV file to write.
        """
        rows = []
        for match in matches:
            best = match.best
            rows.append(
                {
                    "confidence": match.confidence,
                    "plan_id": match.plan_id,
                    "plan_code": match.plan_code,
                    "plan_name": match.plan_name,
                    "plan_x": _metres(match.plan_location.x),
                    "plan_y": _metres(match.plan_location.y),
                    "source_name": match.source_name or "",
                    "real_id": best.real_id if best else "",
                    "twin_real_id": (best.twin_id or "") if best else "",
                    "real_code": match.best_code,
                    "real_name": match.best_name,
                    "real_x": _metres(best.location.x if best else None),
                    "real_y": _metres(best.location.y if best else None),
                    "distance_m": _metres(best.distance if best else None),
                    "distance_band": match.band,
                    "second_distance_m": _metres(match.second_distance),
                    "candidates": match.candidate_count,
                    "additional_signs": match.additional_signs,
                    **{name: int(match.checks[name]) if best else "" for name in MATCH_CHECKS},
                    "shares_real": int(match.shares_real),
                    "geometry": _line_wkt(match.plan_location, best.location if best else None),
                }
            )
        _write_csv(output, rows)

        self.stdout.write(f"\nUnlinked plans: {len(matches)}, written to {output}")
        self.stdout.write(f"{'confidence':>10} {'plans':>7}")
        confidences = Counter(match.confidence for match in matches)
        for confidence in CONFIDENCES:
            self.stdout.write(f"{confidence:>10} {confidences[confidence]:>7}")
        shared = sum(match.shares_real for match in matches)
        self.stdout.write(f"Low because the real is shared with another plan: {shared}")

        self.stdout.write("\nPlans by confidence and distance band of the best real")
        self.stdout.write(f"{'band':>6} " + " ".join(f"{c:>7}" for c in CONFIDENCES[:-1]))
        by_band = Counter((match.band, match.confidence) for match in matches if match.best)
        for _, band in DISTANCE_BANDS:
            self.stdout.write(f"{band:>6} " + " ".join(f"{by_band[(band, c)]:>7}" for c in CONFIDENCES[:-1]))

    def _simulate(self, offsets: list[float], hide_linked_real: bool) -> None:
        """Print how the matcher does when the plans of existing links are moved.

        Args:
            offsets: Distances in metres to move the plans.
            hide_linked_real: Leave the linked real out of the candidates.
        """
        result = simulate_offsets(offsets, hide_linked_real)
        hidden = ", linked real hidden: every pick is a wrong link" if hide_linked_real else ""
        self.stdout.write(
            f"\nSimulation of moved plans (seed {SIMULATION_SEED}, search radius max(3 * offset + 15, 105) m{hidden})"
        )
        links = result.rows[0].links if result.rows else 0
        self.stdout.write(f"Plans with additional signs: {result.plans_with_additional_signs} of {links}")
        for row in result.rows:
            self.stdout.write(f"Offset {row.offset} m: no candidates within the search radius for {row.no_candidates}")
        band_labels = [label for _, label in DISTANCE_BANDS] + ["none"]
        self.stdout.write("\nLinks per distance band of the nearest candidate, all links")
        self.stdout.write(f"{'offset_m':>8} " + " ".join(f"{label:>6}" for label in band_labels))
        for row in result.rows:
            self.stdout.write(f"{row.offset:>8} " + " ".join(f"{row.nearest_bands[label]:>6}" for label in band_labels))
        self.stdout.write(
            f"{'offset_m':>8} {'links':>6} {'real_found':>10} {'check':>20} {'picked':>7} {'correct':>7} "
            f"{'wrong':>6} {'precision':>9} {'coverage':>9}"
        )
        for row in result.rows:
            for name in SIMULATION_CHECKS:
                counts = row.checks[name]
                precision = f"{counts.precision:.4f}" if counts.precision is not None else "-"
                coverage = f"{counts.correct / row.links:.4f}" if row.links else "-"
                self.stdout.write(
                    f"{row.offset:>8} {row.links:>6} {row.linked_real_found:>10} {name:>20} {counts.picked:>7} "
                    f"{counts.correct:>7} {counts.picked - counts.correct:>6} {precision:>9} {coverage:>9}"
                )

        self.stdout.write("\nChecks by distance to the nearest candidate, all offsets together")
        self.stdout.write(f"{'check':>22} {'nearest_m':>9} {'picked':>7} {'correct':>7} {'wrong':>6} {'precision':>9}")
        for name in BAND_CHECKS:
            for _, band in DISTANCE_BANDS:
                counts = result.by_band[(name, band)]
                precision = f"{counts.precision:.4f}" if counts.precision is not None else "-"
                self.stdout.write(
                    f"{name:>22} {band:>9} {counts.picked:>7} {counts.correct:>7} "
                    f"{counts.picked - counts.correct:>6} {precision:>9}"
                )


def _metres(value: float | None) -> str:
    """Format a coordinate or distance in metres for the CSV files.

    Args:
        value: The value, or None.

    Returns:
        The value with two decimals, or an empty string for None.
    """
    return f"{value:.2f}" if value is not None else ""


def _line_wkt(start: GEOSGeometry | None, end: GEOSGeometry | None) -> str:
    """Return a two-dimensional WKT line from one location to another, for opening the CSV files in QGIS.

    Locations that are not points, e.g. some mount plans, are represented by their centroid.

    Args:
        start: Location of the plan, or None.
        end: Location of the real, or None.

    Returns:
        The line, or an empty string if either location is missing.
    """
    if not start or not end:
        return ""
    first, second = start.centroid, end.centroid
    return f"LINESTRING ({first.x:.2f} {first.y:.2f}, {second.x:.2f} {second.y:.2f})"


def _write_csv(output: Path, rows: list[dict[str, Any]]) -> None:
    """Write rows to a CSV file, creating its directory.

    The header lists every key in the order they first appear. Rows missing a key get an empty value there.

    Args:
        output: CSV file to write.
        rows: The rows.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(dict.fromkeys(key for row in rows for key in row)), restval="")
        writer.writeheader()
        writer.writerows(rows)
