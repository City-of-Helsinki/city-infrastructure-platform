# LIIK-734: Find reals for unlinked traffic sign, mount and signpost plans

## Goal

Earlier work linked traffic sign reals to plans where the match was obvious
(`traffic_control/analyze_utils/plan_to_real_mapping.py`: for each real, the closest plan with the same code).
This ticket goes the other way: for traffic sign plans that still have no real, find the real that most likely
belongs to them. The ticket was later refined to cover mount plans and signpost plans too.

Requirements agreed during the work:

- **Precision first.** A wrong link is much worse than a missed one.
- **Plans may be far from their real**, tens or even a couple hundred metres.
- **Every result gets a confidence**, so that near-certain cases need no manual review.
- **No sign-specific rules.** Signs count as the same only through the device type table's `code` ↔ `legacy_code`
  links. Troublesome signs may be left out for now by filtering the CSV on `plan_code`.
- **Read only.** No links are written yet.

## What has been built

A management command, `find_reals_for_unlinked_plans`, that does not change plans or reals, and the services
`traffic_control/services/plan_real_matching.py` (traffic signs),
`traffic_control/services/mount_link_derivation.py` (mounts) and `traffic_control/services/signpost_matching.py`
(signposts). Tests are next to them in
`traffic_control/tests/services/`.

| Option | What it does |
|---|---|
| `--match` | For every unlinked plan, finds the best candidate real and writes it, with the evidence and a confidence tier, to `plan_real_matching_results/unlinked_plan_matches.csv` |
| `--match-mounts` | For every unlinked mount plan, finds the mount real that the signs on it point to, see [Mount links](#mount-links). Writes `plan_real_matching_results/unlinked_mount_matches.csv` |
| `--list-signposts` | For every unlinked signpost plan, lists the three nearest candidate reals for review, see [Signposts](#signposts). Writes `plan_real_matching_results/unlinked_signpost_candidates.csv` |
| `--output-dir` | Another directory for the CSV files above. Default: `plan_real_matching_results` |

Example: `uv run ./manage.py find_reals_for_unlinked_plans --match`.

The CSV files are results to review, not part of the code, and are not committed.

Every CSV has the device type descriptions of the plan and the real (`plan_name`, `real_name`) and a `geometry`
column: a WKT line from the plan to the real, in EPSG:3879, empty without a real. QGIS opens it as a line layer
(Layer → Add Layer → Add Delimited Text Layer, geometry definition "Well known text (WKT)"); `plan_x` and `plan_y`
give the plans as points. A mount plan that is not a point is represented by its centroid.

## Matching rules

### Which reals are candidates

- **Same sign:** the device types are the same, or linked through `legacy_code` in either direction (handles old and
  new style codes, e.g. `5311` ↔ `E6`).
- **Not already linked** to another plan.
- **In use:** not soft-deleted, lifecycle Active or Temporarily active, and within the validity period, if one is
  set. Plans are filtered the same way.
- **Within 105 m** of the plan.
- **Both faces of a double-sided sign count as one candidate:** two reals of the same sign under 0.5 m apart whose
  directions differ by at least 160°. Street scans record e.g. bus, tram and taxi stop signs this way. The CSV
  lists the other face as `twin_real_id`.

Plan direction cannot be used: almost all plans have direction 0 or none.

### Checks on the nearest candidate (distance d)

| Check | Passes when |
|---|---|
| `gap_3d_plus_5` | No other candidate within 3·d + 5 m |
| `gap_min50` / `gap_min100` | As above, but always looks at least 50 / 100 m around |
| `mutual_nearest` | No other unlinked plan of the same sign is as close to the real, or to its other face (5 cm tolerance for ties) |
| `as_match` | The plan's and the real's additional signs pair up one to one as the same signs |

### Confidence tiers

| Tier | Meant for | Rule |
|---|---|---|
| high | Linking without review | `gap_3d_plus_5` + `mutual_nearest` with d < 5 m |
| medium | Manual review | `gap_3d_plus_5` + `mutual_nearest` with d < 10 m |
| low | Not to be linked | Has candidates, but fails the above |
| none | Nothing to link | No candidate within 105 m |

Requiring `mutual_nearest` in every high and medium rule keeps two plans from sharing a real. As a safety net, plans
whose high or medium real (either face) is also another plan's high or medium real get low (`shares_real` in the
CSV). The limits come from the production results below. The simulations counted the tiers directly (`tier_high`, `tier_medium`).

### Duplicate plans

Every plan is matched on its own. Copies of the same plan from repeated imports, as in the test environment's data,
compete for the same real, fail `mutual_nearest` and get low, so they are not linked. Production has no such copies.

A copy of a plan that already has a real is not caught: reals linked to other plans are not candidates, so the gap
check does not see them, and `mutual_nearest` only looks at unlinked plans. The unlinked copy then gets a nearby
unlinked real of the same sign. On production data (2026-12-09), this gives 2 high and 7 medium matches whose plan
lies within 1 m of a plan with the same sign that already has a real. Counting all reals linked to other plans in the
gap check was tried and left out: it would also turn 129 high and 36 medium matches to low where the other plan
stands next to its own real and the plan next to the picked one, i.e. two plans for two signs.

## How precision is estimated

Manual review of random samples was slow and mostly confirmed obvious cases, so precision is estimated from the
data instead. The simulations below were run with the command's `--simulate-offsets` and `--hide-linked-real`
options, which were removed afterwards to keep the code small, in the commit
`refactor: remove offset simulation and redundant high rule`. To run them again, check out the commit before it
(`git log --grep 'remove offset simulation'`, then its parent).

1. **When the real exists** (`--simulate-offsets`): moves the plans of existing links by given distances in random
   directions and counts how often each rule picks the linked real.
2. **When the real does not exist** (`--hide-linked-real`): the same, but the linked real is treated as
   nonexistent, so every pick is wrong. Simulates plans whose sign was never built.
3. **How many unlinked plans have a real:** compare the distance to the nearest candidate among unlinked plans with
   the two simulated cases. A real that exists is almost always within a few metres, so the share of unlinked plans
   whose nearest candidate is 10 m or more away tells how many have no real.
4. **Expected wrong links per tier** = (plans without a real) × (rate from step 2).

Caveats: the simulations use plans that already have a link, which may be easier cases than the unlinked ones. The
"real does not exist" simulation also counts duplicate records of the same physical sign, and picks that reveal a
wrong existing link, as wrong. For the high tier, these were classified separately (see below).

## Results on production data (sanitized dump of 2026-12-09)

### Plans

| | Count |
|---|---|
| Traffic sign plans | 16,602 |
| Without a linked real, all processed by `--match` | 12,075 |
| …of which zebra crossings | 2,562 |

### When the real exists (existing links, offset 0)

| Rule | Picks the linked real | Wrong picks |
|---|---|---|
| `gap_min50` + `mutual_nearest` | 2,014 of 4,303 | 3 |
| `gap_3d_plus_5` + `mutual_nearest` | 3,873 of 4,303 | 16, of which 11 are the other face of the same zebra crossing sign and 1 a zebra crossing plan linked to a `B5` real (see below) |
| high tier | 3,865 of 4,303 | 16, the same as above |
| medium tier | 7 of 4,303 | 0 |

### When the real does not exist (linked real hidden, offset 0)

Every pick is a wrong link. Of 4,303 plans, 1,321 have no candidate at all.

| Tier | Wrong picks | Rate |
|---|---|---|
| high | 61 (34 under 2 m, 21 at 2–5 m, 6 at 5–25 m through `as_match`, see below) | 1.4% |
| medium | 43 | 1.0% |

Not all of these picks are really wrong. The 61 high picks, classified by comparing the picked real with the hidden
one:

| Kind | Picks | What it means |
|---|---|---|
| Existing link wrong | 16 | The hidden real is a different sign than the plan; the pick is the plan's own sign on the same pole, so probably right |
| Duplicate record | 13 | Under 1 m from the hidden real and facing the same way: the same physical sign recorded twice, mostly within the same survey |
| Same spot, other direction | 3 | On the same pole, facing about 90–150° differently; may be a second sign |
| Different sign | 29 | Really wrong, mostly 2–6 m from the hidden real, among several signs of the same kind close together |

So about 29–32 picks, 0.7%, are really wrong.

The simulations were run while matching additional signs (`as_match`) still gave high at any distance. That rule was
removed: it produced the 6 high picks at 5–25 m above, while its right picks at that distance could hardly be
measured, as 4,261 of the 4,303 linked reals are within 2 m of their plan. Those picks now get medium or low. The
other simulation figures are unchanged.

### Match results and estimated precision

About 41% of unlinked plans other than zebra crossings seem to have no real at all, about 14% are in areas with
hardly any reals, and about 45% have their real close by. Zebra crossing plans are mostly built: only about 19% seem
to have no real.

| Tier | Plans | Estimated wrong links | Estimated precision |
|---|---|---|---|
| high | 4,005 (2,339 under 2 m, 1,666 at 2–5 m) | about 30 | about 99% |
| medium | 634 (all 5–10 m) | up to about 50 | about 92% |
| low | 4,606 | | not to be linked |
| none | 2,830 | | nothing to link |

The estimate for high: about 4,400 unlinked plans seem to have no real, and 0.7% of them get a really wrong high
pick (about 30). Counting every pick of the hidden-real simulation as wrong gives 1.4%, about 60, and 98% precision.
The medium estimate counts every pick as wrong: the 43 medium picks and at most the 6 former high ones, about 1.1%
of 4,400.

The simulated picks are almost all under 2 m, while 1,666 of the unlinked high matches are at 2–5 m, where most of
the really wrong picks were. The estimate is least certain there.

So about **4,000 plans** could be linked at an estimated 99% precision. About 1,445 of them are zebra crossings:
they rarely pass `gap_min50`, because a crossing almost always has another crossing sign within 50 m, but most are
alone within 3·d + 5 m and under 2 m from their real. Most of the remaining plans either seem to have no real or
are ambiguous: several similar signs close together.

## Mount links

Mounts are matched differently from signs. A mount by itself is only "a pole somewhere", so its location is weak
evidence. Instead, the signs on a mount vote:

- **A vote:** a traffic sign or signpost plan on the mount plan is linked to a real; the vote goes to the mount of
  that real. Votes come from existing links and from the new high tier traffic sign matches.
- **Which mount plans:** in use, not replaced, and without a mount real. Any non-deleted mount real counts, whatever
  its lifecycle, as for traffic signs and signposts. Mount plans without votes are left out.
- **The result:** the mount real with the most votes, with these columns: votes from existing links and from new
  matches, votes for other mount reals, distance, and both mount types.

| Status | Rule |
|---|---|
| link | Nothing below applies |
| review | Votes for other mount reals, the mount real is already linked to another mount plan, another unlinked mount plan points at the same mount real, the mount real is not in use, or the mount types differ |

A mount type missing on either side counts as unknown, not as different. Over 1,100 mount reals on production have
no mount type.

How reliable a mount link is depends on the sign links behind it. Where both an existing traffic sign link and the
mount link of its mounts exist, the mounts agree in 3,040 of 3,181 cases (96%).

### Results on production data

| | Mount plans |
|---|---|
| Mount plans in use | 15,357 |
| …without a mount real | 11,400 |
| …of which with votes | 3,901 |
| link | 2,935 (678 with votes from existing links, 2,257 only from new matches) |
| review | 966 |

Of the links, 1,682 are under 2 m between the mount plan and the mount real, 1,189 at 2–5 m and 64 further. 419
have more than one vote. Review reasons: different mount type 554 (e.g. plan `POLE`, real `OTHER`, `WALL` or
`POST`), mount real already linked 264, shared with another mount plan 196, conflicting votes 24.

## Signposts

Only 28 signpost plans are in use on production, 21 of them without a real, and only 7 signpost reals are linked.
That is too few to measure confidence rules with, so signposts get a plain candidate list for review instead of
tiers.

- **Candidates:** found like for traffic signs: same sign through `code` ↔ `legacy_code`, not linked to another
  plan, in use, within 105 m. Up to three nearest per plan, one CSV row each.
- **Evidence for the reviewer:** the distance, whether the candidate is on the mount real linked to the plan's
  mount plan (`on_plans_mount`), and the texts of the plan and the real. The texts are shown, not compared, because
  real texts are OCR.

Result on production: 10 of the 21 plans have a candidate, each exactly one, 1.8–15.8 m away. None is on the plan's
mount, and none of the texts are filled in. One real is the only candidate of two plans at the same spot, coded
`6512` and `F24.3`.

## Findings along the way

- **Duplicate reals.** The same physical sign sometimes has two active reals under 1 m apart, facing the same way.
  Most are both from `StreetScan2025`; the rest pair an older `StreetScan` real with a `StreetScan2025` one.
- **Some existing links are wrong.** The hidden-real classification found 16 plans linked to a real of a different
  sign while another real stands on the same pole: 11 zebra crossings linked to the opposite-variant face, and e.g.
  "end of no parking zone" (`3742`) linked to "no parking zone" (`3732`), `425` to `E5`, `D3.1` to `E1_2`, `E1` to
  `B5`. The cases, with ids, are in [LIIK-734-data-issues.md](LIIK-734-data-issues.md); fixing them is outside this
  ticket.
- **A mismatch in additional signs is not evidence against a match.** Of the correct high picks in the simulation,
  968 of 3,881 have additional signs that differ from the plan's: the real has a plate the plan lacks (290) or the
  other way round (146), the types differ (362), or the counts differ (170). Plans and scans record additional
  signs differently, and scanned types and texts can be misread. Demoting mismatches to medium would remove about 17
  wrong picks but push about 970 right ones to review, so mismatches are ignored. A full match picked right 541
  times, but those picks are high anyway, and it gave the 6 wrong high picks at 5–25 m, so it does not raise the
  confidence. Additional sign texts are not compared, because real texts are OCR.
- **Zebra crossings** were first excluded because the right (`E1` / `5111`) and left (`E1_2` / `5112` / `511`)
  variants seemed to be mixed up. On production data, about 95% of existing zebra crossing links agree with the
  device type table. The rest point at the opposite variant, and they turned out to be **double-sided signs**: the
  two faces of one crossing sign show the pedestrian walking right and left, and the street scan records them as two
  reals with different codes, at the same spot, facing opposite ways. The matcher picks the face whose variant
  matches the plan. So zebra crossings need no special handling and are no longer excluded.
- **Additional signs** are not linked by this work; they are only used as evidence.
- **Existing traffic sign and mount links disagree** in 141 of 3,181 cases: the sign real's mount is linked to
  another mount plan than the sign plan's. All of them are the same mount planned twice, see
  [the data issues](LIIK-734-data-issues.md#6-mount-data).

## Suspicious existing links

`find_suspicious_plan_real_links` checks the existing links between in-use traffic sign plans and reals and writes
the likely wrong ones to `plan_real_matching_results/suspicious_plan_real_links.csv` (`--output-dir` as above). It
does not change any data. Reasons, in the `reasons` column:

- `different_sign`: the real is not the plan's sign, not even through `code` ↔ `legacy_code`. If a real of the
  plan's sign stands within 1 m of the linked real, it is given as `suggested_real_id`; `suggested_real_plan_id`
  tells whether it is linked to another plan.
- `mount_mismatch`: the plan's mount plan has an in-use mount real, and the real is on another mount real. A plan
  whose mount plan has no mount real is not checked for its mount: on this data, all such disagreements were the
  same mount planned twice, a mount plan problem rather than a wrong link.

`duplicate_real_id` shows another real under 1 m away facing within 45° the same way: probably the same sign
recorded twice. It is information only, not a reason.

On production data (2026-12-09): 137 links, 120 `different_sign` and 18 `mount_mismatch` (1 with both). All 16
different-sign links found earlier are among them, with the same suggested real; 18 links have a suggestion in
total. The rest mostly pair closely related codes, e.g. `3732` → `C39` (19), `3742` → `C40` (14), `3636` → `3635`
(12) and `p` variants such as `C39p` → `C39`. These may be gaps in the device type table's `code` ↔ `legacy_code`
links rather than wrong links, which is a question for the traffic sign experts.

A check for a clearly closer real (one the matcher would pick with high confidence, at least 2 m closer to the plan
than the linked real) was tried and left out: 4,261 of the 4,303 links have their real within 2 m of the plan, and
only one link had such a real.

## Scope

This ticket delivers the tool. The tiers and their distance limits are defaults backed by the simulations above;
judging which matches to accept is left to the people who work with the traffic sign data. The CSV has the
distances and checks for that.

Data issues found along the way are listed in [LIIK-734-data-issues.md](LIIK-734-data-issues.md). Fixing them is
outside this ticket.

## Possible follow-ups

- **Writing links:** a separate, explicit step, e.g. an `--apply` option limited to a chosen tier, with a dry run and
  an audit log.
- **Duplicate reals:** when the best real has a duplicate record, decide which one gets the link.
- **Additional signs:** derive additional sign links from the traffic sign links.

## Open questions for the people using the results

- Is about 99% precision acceptable for linking the high tier without review?
- When the same physical sign has two reals (a duplicate record), which one should get the link?
