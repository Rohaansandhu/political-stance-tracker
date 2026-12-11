"""Tests for the Yea-only prototype (calc_yea_only_ideology.py)."""

import os

# llm_common (imported through the amendment client) builds an API client at import time
os.environ.setdefault("CLIENT", "openai")
os.environ.setdefault("OPENAI_API_KEY", "test")

import calc_member_ideology as cmi  # noqa: E402
from calc_yea_only_ideology import (  # noqa: E402
    filter_yea_votes,
    get_yea_spec_hash,
    is_yea,
    merge_votes_by_member,
)


def analysis(partisan):
    return {
        "political_categories": {
            "primary_categories": [
                {"name": "Healthcare", "partisan_score": partisan, "impact_score": 1.0}
            ]
        }
    }


BILLS = {"s1-118": analysis(-0.6), "s2-118": analysis(0.4), "s3-118": analysis(-0.2)}


def vote(n, choice):
    return {
        "vote_id": f"s{n}-118.2024",
        "bill": {"type": "s", "number": n, "congress": 118},
        "vote": choice,
    }


def score(votes):
    p = cmi.create_legislator_profile(
        {"member_id": "S1", "name": "S1", "party": "D", "state": "VT"}, votes, BILLS
    )
    return p["vote_count"], p["primary_categories"].get("Healthcare")


def test_is_yea_covers_house_and_senate_spellings():
    assert is_yea({"vote": "Yea"}) and is_yea({"vote": "Aye"}) and is_yea({"vote": " yea "})
    for other in ("Nay", "No", "Not Voting", "Present", ""):
        assert not is_yea({"vote": other})


def test_filter_keeps_only_yeas():
    votes = [vote(1, "Yea"), vote(2, "Nay"), vote(3, "Not Voting"), vote(3, "Aye")]
    assert [v["vote"] for v in filter_yea_votes(votes)] == ["Yea", "Aye"]


def test_nay_no_longer_flips_position():
    # A Nay on a liberal bill reads as conservative in the normal pipeline...
    _, normal = score([vote(1, "Nay"), vote(3, "Yea")])
    assert normal["score"] > 0
    # ...but with Yea votes only, the member's position is just what they voted for
    count, yea_only = score(filter_yea_votes([vote(1, "Nay"), vote(3, "Yea")]))
    assert count == 1
    assert yea_only == {**yea_only, "score": -0.2, "bill_count": 1}


def test_member_with_only_nays_gets_no_profile_scores():
    count, healthcare = score(filter_yea_votes([vote(1, "Nay"), vote(2, "Not Voting")]))
    assert count == 0 and healthcare is None


def test_spec_hash_suffix():
    base = "gpt-6-luna_5_ax1_all_senate_all"
    assert get_yea_spec_hash(base) == base + "_yea1"
    assert get_yea_spec_hash(base, party_relative=True) == base + "_yea1-pr"


def test_combined_spec_hash_puts_amendments_first():
    base = "gpt-6-luna_5_ax1_all_senate_all"
    assert get_yea_spec_hash(base, amendment_schema=1) == base + "_amd1-combined_yea1"
    assert get_yea_spec_hash(base, True, 1) == base + "_amd1-combined_yea1-pr"


def test_merge_votes_by_member():
    passage = {"A": [vote(1, "Yea")], "B": [vote(2, "Yea")]}
    amendments = {"A": [{"vote_id": "s9-118.2024", "vote": "Yea"}], "C": [vote(3, "Yea")]}
    merged = merge_votes_by_member(passage, amendments)
    assert [v["vote_id"] for v in merged["A"]] == ["s1-118.2024", "s9-118.2024"]
    assert set(merged) == {"A", "B", "C"}
    assert len(passage["A"]) == 1  # inputs are left alone


def test_yea_amendment_votes_score_with_passage_votes():
    bills = {**BILLS, "samdt5-118": analysis(-0.8)}
    amendment_yea = {
        "vote_id": "s50-118.2024",
        "bill": {"type": "samdt", "number": 5, "congress": 118},
        "vote": "Yea",
    }
    votes = filter_yea_votes([vote(1, "Nay"), vote(3, "Yea"), amendment_yea])
    p = cmi.create_legislator_profile(
        {"member_id": "S1", "name": "S1", "party": "D", "state": "VT"}, votes, bills
    )
    healthcare = p["primary_categories"]["Healthcare"]
    assert healthcare["bill_count"] == 2
    assert healthcare["score"] == round((-0.2 - 0.8) / 2, 3)


# --- congress centering ---------------------------------------------------------------

from calc_yea_only_ideology import center_analyses, compute_congress_baselines  # noqa: E402


def test_cc_spec_hash_and_exclusive_with_pr():
    assert get_yea_spec_hash("m_5_ax1_all_house_all", congress_centered=True).endswith("_yea1-cc")
    try:
        get_yea_spec_hash("x", party_relative=True, congress_centered=True)
        assert False, "expected ValueError"
    except ValueError:
        pass


def _hc(partisan, impact=1.0):
    return {
        "political_categories": {
            "primary_categories": [
                {"name": "Healthcare", "partisan_score": partisan, "impact_score": impact}
            ]
        },
        "axis_scores": [{"axis": "economic", "position": partisan, "relevance": impact}],
    }


def _yea(bill_type, n, congress, chamber="h"):
    return {
        "vote_id": f"{chamber}{n}-{congress}.2020",
        "bill": {"type": bill_type, "number": n, "congress": congress},
        "vote": "Yea",
    }


def test_baseline_is_party_midpoint_per_congress():
    bills = {"hr1-117": _hc(-0.8), "hr2-117": _hc(-0.2), "hr3-118": _hc(0.6, 0.5)}
    votes = {
        "D1": [_yea("hr", 1, 117), _yea("hr", 2, 117), _yea("hr", 3, 118)],
        "R1": [_yea("hr", 2, 117), _yea("hr", 3, 118)],
    }
    base = compute_congress_baselines(votes, bills, bills, {"D1": "D", "R1": "R"})
    # 117: D mean (-0.8 + -0.2)/2 = -0.5, R mean -0.2 -> midpoint -0.35
    assert abs(base[("category", 117, "Healthcare")] - (-0.35)) < 1e-9
    # 118: both 0.6 * 0.5 = 0.3
    assert abs(base[("category", 118, "Healthcare")] - 0.3) < 1e-9
    assert abs(base[("axis", 118, "economic")] - 0.3) < 1e-9


def test_chamber_filter_and_non_yeas_ignored():
    bills = {"hr1-117": _hc(-0.8), "s1-117": _hc(0.9)}
    votes = {"D1": [_yea("hr", 1, 117), _yea("s", 1, 117, chamber="s"),
                    {**_yea("hr", 1, 117), "vote": "Nay"}]}
    base = compute_congress_baselines(votes, bills, {}, {"D1": "D"}, chamber="house")
    assert abs(base[("category", 117, "Healthcare")] - (-0.8)) < 1e-9


def test_center_analyses_shifts_weighted_score_and_leaves_input_alone():
    bills = {"hr3-118": _hc(0.6, 0.5)}
    base = {("category", 118, "Healthcare"): 0.1, ("axis", 118, "economic"): 0.2}
    cb, ca = center_analyses(bills, bills, base)
    cat = cb["hr3-118"]["political_categories"]["primary_categories"][0]
    assert abs(cat["partisan_score"] * cat["impact_score"] - (0.3 - 0.1)) < 1e-9
    ax = ca["hr3-118"]["axis_scores"][0]
    assert abs(ax["position"] * ax["relevance"] - (0.3 - 0.2)) < 1e-9
    assert bills["hr3-118"]["political_categories"]["primary_categories"][0]["partisan_score"] == 0.6


def test_centering_removes_majority_lean():
    # Two Democrats with the same votes relative to their congress; one served under a
    # GOP majority (every passing bill leans right), one under a D majority.
    bills = {
        "hr1-115": _hc(0.4), "hr2-115": _hc(0.2),   # GOP House: D votes for the milder one
        "hr1-117": _hc(-0.4), "hr2-117": _hc(-0.2),  # D House: D votes for the stronger one
    }
    votes = {
        "D115": [_yea("hr", 2, 115)], "R115": [_yea("hr", 1, 115), _yea("hr", 2, 115)],
        "D117": [_yea("hr", 1, 117), _yea("hr", 2, 117)], "R117": [_yea("hr", 2, 117)],
    }
    cauc = {"D115": "D", "R115": "R", "D117": "D", "R117": "R"}
    base = compute_congress_baselines(votes, bills, bills, cauc)
    cb, _ = center_analyses(bills, bills, base)

    def hc(member):
        p = cmi.create_legislator_profile(
            {"member_id": member, "name": member, "party": cauc[member], "state": "X"},
            votes[member], cb,
        )
        return p["primary_categories"]["Healthcare"]["score"]

    # Raw, D115 would score +0.2 (conservative) and D117 -0.3. Centered, both sit left of center.
    assert hc("D115") < 0 and hc("D117") < 0
    assert hc("R115") > 0 and hc("R117") > 0
