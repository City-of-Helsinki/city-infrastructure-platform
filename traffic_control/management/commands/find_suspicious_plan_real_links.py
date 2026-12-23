from collections import Counter
from pathlib import Path
from typing import Any

from auditlog.context import set_actor
from django.core.management.base import CommandParser

from command_tracker.management.trackable_command import TrackableCommand
from traffic_control.services.plan_real_link_checks import (
    find_suspicious_links,
    SUGGESTION_MAX_DISTANCE,
    SuspiciousLink,
)
from traffic_control.utils.csv_export import line_wkt, metres, write_csv
from users.utils import get_system_user

DEFAULT_OUTPUT_DIR = "plan_real_matching_results"
SUSPICIOUS_LINKS_FILE = "suspicious_plan_real_links.csv"


class Command(TrackableCommand):
    help = (
        "Find existing links between traffic sign plans and reals that are likely wrong, and write them to "
        f"{SUSPICIOUS_LINKS_FILE} for review. Plans and reals are not changed."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Add the command's arguments.

        Args:
            parser: Argument parser to add the arguments to.
        """
        parser.add_argument(
            "--output-dir",
            default=DEFAULT_OUTPUT_DIR,
            help=f"Directory for the CSV file (default: {DEFAULT_OUTPUT_DIR}).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Run the command.

        Args:
            args: Positional arguments.
            options: Command options.
        """
        with set_actor(get_system_user()):
            links = find_suspicious_links()
            output = Path(options["output_dir"]) / SUSPICIOUS_LINKS_FILE
            self._write_links(links, output)

    def _write_links(self, links: list[SuspiciousLink], output: Path) -> None:
        """Write the suspicious links to a CSV file and print counts.

        Args:
            links: Result of ``find_suspicious_links``.
            output: CSV file to write.
        """
        rows = []
        for link in links:
            suggested = link.suggested_real
            rows.append(
                {
                    "reasons": "; ".join(link.reasons),
                    "plan_id": link.plan_id,
                    "plan_code": link.plan_code,
                    "plan_name": link.plan_name,
                    "plan_x": metres(link.plan_location.x),
                    "plan_y": metres(link.plan_location.y),
                    "real_id": link.real_id,
                    "real_code": link.real_code,
                    "real_name": link.real_name,
                    "real_source_name": link.real_source_name or "",
                    "real_x": metres(link.real_location.x),
                    "real_y": metres(link.real_location.y),
                    "distance_m": metres(link.distance),
                    "suggested_real_id": suggested.real_id if suggested else "",
                    "suggested_real_code": suggested.code if suggested else "",
                    "suggested_real_name": suggested.name if suggested else "",
                    "suggested_real_distance_m": metres(suggested.distance_to_linked_real if suggested else None),
                    "suggested_real_plan_id": (suggested.plan_id or "") if suggested else "",
                    "plan_mount_plan_id": link.plan_mount_plan_id or "",
                    "plan_mount_real_id": link.plan_mount_real_id or "",
                    "real_mount_real_id": link.real_mount_real_id or "",
                    "real_mount_plan_id": link.real_mount_plan_id or "",
                    "mount_distance_m": metres(link.mount_distance),
                    "duplicate_real_id": link.duplicate_real_id or "",
                    "geometry": line_wkt(link.plan_location, link.real_location),
                }
            )
        write_csv(output, rows)

        self.stdout.write(f"Suspicious links: {len(links)}, written to {output}")
        for reasons, count in Counter("; ".join(link.reasons) for link in links).most_common():
            self.stdout.write(f"{count:>6}  {reasons}")
        with_duplicate = sum(1 for link in links if link.duplicate_real_id)
        self.stdout.write(f"Linked real has a probable duplicate: {with_duplicate}")
        with_suggestion = [link.suggested_real for link in links if link.suggested_real]
        unlinked = sum(1 for suggested in with_suggestion if suggested.plan_id is None)
        self.stdout.write(
            f"With a real of the plan's sign within {SUGGESTION_MAX_DISTANCE:g} m of the linked real: "
            f"{len(with_suggestion)} ({unlinked} not linked to any plan)"
        )
        self.stdout.write("\nMost common code pairs of different_sign links (plan code -> real code)")
        code_pairs = Counter((link.plan_code, link.real_code) for link in links if "different_sign" in link.reasons)
        for (plan_code, real_code), count in code_pairs.most_common(20):
            self.stdout.write(f"{count:>6}  {plan_code} -> {real_code}")
