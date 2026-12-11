"""
Prototype: legislator profiles built from Yea votes only, under a new spec_hash.

A member's position comes only from the bills they voted for. Nay, Not Voting and Present
contribute nothing, so a Nay "from the left" on a bill that doesn't go far enough (or
"from the right" on one that goes too far) can no longer read as the opposite position.

  default             plain averages over Yea votes        spec suffix _yea1
  --party_relative    each Yea vote counts as its weighted score minus what the caucus's
                      average vote on that roll call would have scored, i.e.
                      score x (1 - caucus mean vote): a Yea on a bill the caucus
                      backed unanimously moves nothing, a Yea on one it opposed
                      moves a lot                         spec suffix _yea1-pr
  --congress_centered each Yea counts relative to its congress's chamber center: the
                      midpoint of the Democratic and Republican average Yea scores in
                      that congress, per category and per axis. Without it, whoever
                      served mostly under one party's majority picks up that majority's
                      lean, because nearly every Yea goes to a bill that passed
                                                          spec suffix _yea1-cc
  --amendments        also count Yea votes on substantive amendments ("agree to" roll
                      calls only, so a Yea always backs the amendment); the spec becomes
                      <spec>_amd1-combined_yea1 (or ..._yea1-pr)

The Yea-only vote records are built in memory and passed to calc_member_ideology, which
runs unchanged; member_votes and every existing profile spec are never written to. The
agreement index only sees Yea votes too. The institutional axis still comes from every
roll call, since it measures party loyalty rather than a position.

Usage:
    python3 src/calc_yea_only_ideology.py --model gpt-6-luna --chamber senate [--party_relative] [--amendments]
"""

import argparse
import copy
from collections import defaultdict

from analysis.amendment_analysis_client import AMENDMENT_SCHEMA_VERSION
import calc_amendment_ideology as cai
import calc_member_ideology as cmi
from calc_institutional import calculate_institutional_scores
import db.db_utils as db_utils
from utils.vote_utils import build_bill_id, get_vote_value

YEA_SCHEMA_VERSION = 1
# Every spelling of a Yea in member_votes ("Aye" is the House's)
YEA_STRINGS = ["Yea", "Aye", "Yes", "Y"]


def get_yea_spec_hash(
    base_spec_hash, party_relative=False, amendment_schema=None, congress_centered=False
):
    """
    '..._all_senate_all' -> '..._all_senate_all_yea1' (or '_yea1-pr', '_yea1-cc'). With an
    amendment_schema, the amendment combined spec comes first: '..._amd1-combined_yea1'.
    """
    if party_relative and congress_centered:
        raise ValueError("party_relative and congress_centered can't be combined")
    if amendment_schema is not None:
        base_spec_hash = cai.get_amendment_spec_hash(base_spec_hash, amendment_schema, "combined")
    suffix = f"_yea{YEA_SCHEMA_VERSION}"
    if party_relative:
        suffix += "-pr"
    elif congress_centered:
        suffix += "-cc"
    return base_spec_hash + suffix


def is_yea(vote_record):
    return get_vote_value(vote_record.get("vote", "")) == 1


def filter_yea_votes(vote_records):
    """Only the records that are Yea votes."""
    return [v for v in vote_records if is_yea(v)]


def build_yea_votes_by_member(chamber=None):
    """{member_id: [Yea vote records]} from member_votes, optionally one chamber only."""
    query = {"vote": {"$in": YEA_STRINGS}}
    if chamber:
        query["vote_id"] = {"$regex": f"^{cmi.CHAMBER_CODES[chamber]}"}
    projection = {"_id": 0, "member_id": 1, "vote_id": 1, "bill": 1, "vote": 1, "date": 1}

    votes_by_member = defaultdict(list)
    for record in db_utils.get_collection("member_votes").find(query, projection):
        # The query already picks Yeas; this keeps the definition in one place
        if is_yea(record):
            votes_by_member[record["member_id"]].append(record)

    total = sum(len(v) for v in votes_by_member.values())
    print(f"Loaded {total} Yea votes for {len(votes_by_member)} members")
    return dict(votes_by_member)


def merge_votes_by_member(*vote_dicts):
    """{member_id: [records]} dicts merged into one (records are concatenated)."""
    merged = defaultdict(list)
    for votes in vote_dicts:
        for member_id, records in votes.items():
            merged[member_id].extend(records)
    return dict(merged)


def congress_of_record(vote_record):
    """The congress a vote record's bill (or amendment) belongs to, or None."""
    congress = (vote_record.get("bill") or {}).get("congress")
    return int(congress) if congress is not None else None


def load_member_caucuses():
    """member_id -> D or R (independents get the party they caucus with)."""
    caucus_parties = cmi.load_caucus_parties()
    caucuses = {}
    for leg in db_utils.get_collection("members_with_votes").find({}, {"member_id": 1, "party": 1}):
        caucus = cmi.profile_caucus(leg.get("party"), leg["member_id"], caucus_parties)
        if caucus:
            caucuses[leg["member_id"]] = caucus
    return caucuses


def compute_congress_baselines(votes_by_member, bill_analyses, axis_analyses, caucuses, chamber=None):
    """
    {("category" | "axis", congress, name): center}. The center is the midpoint of the D
    and R average weighted Yea scores on that name in that congress (just the one party's
    average when only one party has Yeas there).
    """
    code = cmi.CHAMBER_CODES.get(chamber) if chamber else None
    sums = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))

    def add(key, caucus, value):
        acc = sums[key][caucus]
        acc[0] += value
        acc[1] += 1

    for member_id, records in votes_by_member.items():
        caucus = caucuses.get(member_id)
        if caucus not in cmi.PARTIES:
            continue
        for record in records:
            if code and not str(record.get("vote_id", "")).startswith(code):
                continue
            if not is_yea(record):
                continue
            bill_id = build_bill_id(record.get("bill") or {})
            congress = congress_of_record(record)
            if congress is None:
                continue
            analysis = bill_analyses.get(bill_id)
            if analysis:
                for cat in analysis.get("political_categories", {}).get("primary_categories", []):
                    if isinstance(cat, dict) and cat.get("name") and cat.get("partisan_score", 0) != 0:
                        add(
                            ("category", congress, cat["name"]),
                            caucus,
                            cat["partisan_score"] * cat.get("impact_score", 0),
                        )
            axis_analysis = axis_analyses.get(bill_id)
            if axis_analysis:
                for ax in axis_analysis.get("axis_scores", []):
                    if ax.get("position", 0) != 0 and ax.get("relevance", 0) != 0:
                        add(("axis", congress, ax["axis"]), caucus, ax["position"] * ax["relevance"])

    baselines = {}
    for key, by_caucus in sums.items():
        means = [total / n for total, n in by_caucus.values() if n]
        if means:
            baselines[key] = sum(means) / len(means)
    return baselines


def _congress_of_id(analysis_id):
    try:
        return int(str(analysis_id).rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return None


def center_analyses(bill_analyses, axis_analyses, baselines):
    """
    Copies of the analyses shifted so each weighted score becomes (score - center of its
    congress). A bill belongs to one congress, so the shift goes into the analysis itself:
    partisan_score -= center / impact_score, position -= center / relevance.
    """
    def shift(value, weight, center):
        shifted = value - center / weight
        # A zero means "not scored" downstream; keep a centered score from vanishing
        return shifted if shifted != 0 else 1e-9

    centered_bills = {}
    for bill_id, analysis in bill_analyses.items():
        congress = _congress_of_id(bill_id)
        analysis = copy.deepcopy(analysis)
        for cat in analysis.get("political_categories", {}).get("primary_categories", []):
            if not (isinstance(cat, dict) and cat.get("name")):
                continue
            impact = cat.get("impact_score", 0)
            center = baselines.get(("category", congress, cat["name"]))
            if cat.get("partisan_score", 0) != 0 and impact and center is not None:
                cat["partisan_score"] = shift(cat["partisan_score"], impact, center)
        centered_bills[bill_id] = analysis

    centered_axes = {}
    for bill_id, analysis in axis_analyses.items():
        congress = _congress_of_id(bill_id)
        analysis = copy.deepcopy(analysis)
        for ax in analysis.get("axis_scores", []):
            relevance = ax.get("relevance", 0)
            center = baselines.get(("axis", congress, ax.get("axis")))
            if ax.get("position", 0) != 0 and relevance and center is not None:
                ax["position"] = shift(ax["position"], relevance, center)
        centered_axes[bill_id] = analysis
    return centered_bills, centered_axes


def build_yea_amendment_votes(args):
    """
    (amendment analyses, {member_id: [Yea amendment vote records]}, amendment roll call ids).
    The records are built in memory from rollcall_votes, as calc_amendment_ideology does.
    """
    analyses = cai.load_amendment_analyses(
        args.model, args.amendment_schema, args.congress, args.bill_type
    )
    if not analyses:
        raise SystemExit("No substantive amendment analyses found for these filters")
    all_votes = cai.build_amendment_votes_by_member(analyses)
    vote_ids = {r["vote_id"] for records in all_votes.values() for r in records}
    yea_votes = {}
    for member_id, records in all_votes.items():
        yeas = filter_yea_votes(records)
        if yeas:
            yea_votes[member_id] = yeas
    total = sum(len(v) for v in yea_votes.values())
    print(f"Kept {total} Yea amendment votes from {len(vote_ids)} roll calls")
    return analyses, yea_votes, vote_ids


def build_profiles(args):
    """Compute the profiles for one spec. Returns (spec_hash, profiles)."""
    bill_analyses = cmi.load_bill_analyses_from_db(
        args.model, args.schema, args.congress, args.bill_type
    )
    if not bill_analyses:
        raise SystemExit("No bill analyses found for these filters")
    axis_analyses = cmi.load_axis_analyses_from_db(
        args.model, args.axis_schema, args.congress, args.bill_type
    )

    yea_votes = build_yea_votes_by_member(args.chamber)
    contest_weights = cmi.load_contest_weights(args.congress, args.chamber)
    party_means = (
        cmi.load_party_vote_means(args.congress, args.chamber) if args.party_relative else None
    )

    amendment_schema = None
    if args.amendments:
        amendment_schema = args.amendment_schema or AMENDMENT_SCHEMA_VERSION
        amendment_analyses, amendment_votes, amendment_vote_ids = build_yea_amendment_votes(args)
        # Keys can't collide: amendment ids start with hamdt/samdt
        bill_analyses = {**bill_analyses, **amendment_analyses}
        axis_analyses = {**axis_analyses, **amendment_analyses}
        yea_votes = merge_votes_by_member(yea_votes, amendment_votes)
        # Amendment roll calls count toward agreement (and the party baseline) like passage ones
        contest_weights.update(cmi.load_contest_weights(vote_ids=amendment_vote_ids))
        if party_means is not None:
            party_means.update(cmi.load_party_vote_means(vote_ids=amendment_vote_ids))

    congress_centered = getattr(args, "congress_centered", False)
    if congress_centered:
        baselines = compute_congress_baselines(
            yea_votes, bill_analyses, axis_analyses, load_member_caucuses(), args.chamber
        )
        print(f"Centering on {len(baselines)} (congress, category/axis) baselines")
        bill_analyses, axis_analyses = center_analyses(bill_analyses, axis_analyses, baselines)

    base_spec_hash = cmi.get_spec_hash(
        args.model, args.schema, args.congress, args.chamber, args.bill_type, args.axis_schema
    )
    spec_hash = get_yea_spec_hash(
        base_spec_hash, args.party_relative, amendment_schema, congress_centered
    )
    print(f"spec_hash: {spec_hash}")

    institutional_scores = calculate_institutional_scores(args.congress, args.chamber)
    profiles = cmi.process_all_legislators(
        bill_analyses,
        args.model,
        spec_hash,
        args.schema,
        args.chamber,
        axis_analyses,
        args.axis_schema,
        institutional_scores,
        contest_weights,
        extra_votes_by_member=yea_votes,
        include_db_votes=False,
        party_means=party_means,
    )
    if args.party_relative:
        profiles = cmi.apply_party_relative(profiles)

    profiles = cmi.apply_bayesian_weighting(profiles)
    profiles = cmi.apply_bayesian_weighting(profiles, "axes", skip={cmi.INSTITUTIONAL})
    profiles = cmi.add_within_party_z(profiles)
    profiles = cmi.generate_rankings(profiles)
    profiles = cmi.apply_agreement(profiles)

    for profile in profiles:
        profile["vote_set"] = "yea_only"
        profile["yea_schema_version"] = YEA_SCHEMA_VERSION
        profile["party_relative"] = bool(args.party_relative)
        profile["congress_centered"] = bool(congress_centered)
        if amendment_schema is not None:
            profile["amendment_schema_version"] = amendment_schema
            profile["vote_set"] = "yea_only_combined"
    return spec_hash, profiles


def parse_args():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", required=True, help="Model of the analyses to use")
    parser.add_argument("--schema", type=int, help="Category schema version (default: latest)")
    parser.add_argument("--axis_schema", type=int, help="Axis schema version (default: latest)")
    parser.add_argument("--congress", type=int, help="Only this congress")
    parser.add_argument("--chamber", help="house or senate")
    parser.add_argument("--bill_type", nargs="+", help="Bill type(s) to use")
    parser.add_argument(
        "--party_relative",
        action="store_true",
        help="Score each Yea relative to the caucus's average vote on that roll call",
    )
    parser.add_argument(
        "--congress_centered",
        action="store_true",
        help="Score each Yea relative to its congress's chamber center (D/R midpoint)",
    )
    parser.add_argument(
        "--amendments",
        action="store_true",
        help="Also count Yea votes on substantive amendments (combined spec)",
    )
    parser.add_argument(
        "--amendment_schema", type=int, help="Amendment schema version (default: latest)"
    )
    parser.add_argument(
        "--dry_run", action="store_true", help="Build the profiles but don't write them"
    )
    return parser.parse_args()


if __name__ == "__main__":
    cli_args = parse_args()
    cmi.check_inputs(
        cli_args.model, cli_args.schema, cli_args.congress, cli_args.chamber, cli_args.bill_type
    )
    _, built_profiles = build_profiles(cli_args)
    if cli_args.dry_run:
        print(f"Dry run: built {len(built_profiles)} profiles, nothing written")
    else:
        cmi.write_profiles_to_db(built_profiles)
