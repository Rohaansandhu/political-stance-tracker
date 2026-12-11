"""Tests for the shared profile pipeline helpers in calc_member_ideology."""

import argparse

import pytest

import calc_member_ideology as cmi


@pytest.fixture
def fake_loaders(monkeypatch):
    """Roll-call loaders that answer from fixed passage/extra tables and record their calls."""
    passage = {"h1-118.2024": 0.5}
    calls = []

    def contest(congress=None, chamber=None, vote_ids=None):
        calls.append(("contest", congress, chamber, vote_ids))
        return dict(passage) if vote_ids is None else {v: 0.9 for v in vote_ids}

    def means(congress=None, chamber=None, vote_ids=None, caucus_parties=None):
        calls.append(("means", congress, chamber, vote_ids, caucus_parties))
        ids = passage if vote_ids is None else vote_ids
        return {v: {"D": 1.0, "R": -1.0} for v in ids}

    monkeypatch.setattr(cmi, "load_contest_weights", contest)
    monkeypatch.setattr(cmi, "load_party_vote_means", means)
    monkeypatch.setattr(cmi, "load_caucus_parties", lambda: {"S1": "D"})
    return calls


def test_vote_context_passage_only(fake_loaders):
    weights, means = cmi.load_vote_context(118, "house")
    assert weights == {"h1-118.2024": 0.5}
    assert set(means) == {"h1-118.2024"}
    assert ("contest", 118, "house", None) in fake_loaders


def test_vote_context_merges_extra_roll_calls(fake_loaders):
    weights, means = cmi.load_vote_context(118, "house", {"h9-118.2024"})
    assert weights == {"h1-118.2024": 0.5, "h9-118.2024": 0.9}
    assert set(means) == {"h1-118.2024", "h9-118.2024"}
    # Caucus parties are loaded once and shared by both party-means queries
    assert [c[4] for c in fake_loaders if c[0] == "means"] == [{"S1": "D"}] * 2


def test_vote_context_without_passage(fake_loaders):
    weights, means = cmi.load_vote_context(118, "house", {"h9-118.2024"}, include_passage=False)
    assert weights == {"h9-118.2024": 0.9}
    assert set(means) == {"h9-118.2024"}


@pytest.fixture
def recorded_steps(monkeypatch):
    """Replace each finishing step with one that records its name and passes profiles on."""
    steps = []

    def step(name):
        def run(profiles, *args, **kwargs):
            steps.append((name, args, kwargs))
            return profiles + [name]
        return run

    for name in (
        "apply_party_relative",
        "apply_bayesian_weighting",
        "add_within_party_z",
        "generate_rankings",
        "apply_agreement",
    ):
        monkeypatch.setattr(cmi, name, step(name))
    return steps


def test_finalize_profiles_runs_every_step_in_order(recorded_steps):
    result = cmi.finalize_profiles([])
    assert result == [
        "apply_party_relative",
        "apply_bayesian_weighting",
        "apply_bayesian_weighting",
        "add_within_party_z",
        "generate_rankings",
        "apply_agreement",
    ]
    assert recorded_steps[2] == (
        "apply_bayesian_weighting", ("axes",), {"skip": {cmi.INSTITUTIONAL}}
    )


def test_finalize_profiles_can_skip_party_relative(recorded_steps):
    result = cmi.finalize_profiles([], party_relative=False)
    assert "apply_party_relative" not in result
    assert result[-1] == "apply_agreement"


def test_spec_args_shared_by_profile_scripts():
    args = cmi.add_spec_args(argparse.ArgumentParser()).parse_args(
        ["--model", "m", "--chamber", "house", "--bill_type", "hr", "s", "--dry_run"]
    )
    assert (args.model, args.chamber, args.bill_type, args.dry_run) == (
        "m", "house", ["hr", "s"], True
    )
    assert (args.schema, args.axis_schema, args.congress) == (None, None, None)


def test_save_profiles_dry_run_writes_nothing(monkeypatch, capsys):
    written = []
    monkeypatch.setattr(cmi, "write_profiles_to_db", written.append)
    cmi.save_profiles([{"member_id": "A"}], dry_run=True)
    assert written == [] and "built 1 profiles" in capsys.readouterr().out
    cmi.save_profiles([{"member_id": "A"}])
    assert written == [[{"member_id": "A"}]]


# --- vote filter (keep) ---------------------------------------------------------------

DB_VOTES = [
    {"member_id": "S1", "vote_id": "s1-118.2024", "vote": "Yea"},
    {"member_id": "S1", "vote_id": "s2-118.2024", "vote": "Nay"},
    {"member_id": "S1", "vote_id": "h3-117.2022", "vote": "Yea"},  # House vote, same id
]
EXTRA_VOTES = {"S1": [{"member_id": "S1", "vote_id": "s9-118.2024", "vote": "Nay"}]}


def is_yea_record(v):
    return v["vote"] == "Yea"


@pytest.fixture
def member_votes(monkeypatch):
    class Collection:
        def find(self, query):
            return iter([d for d in DB_VOTES if d["member_id"] == query["member_id"]])

    monkeypatch.setattr(cmi.db_utils, "get_collection", lambda name: Collection())


def test_gather_without_keep_is_unchanged(member_votes):
    assert cmi.gather_legislator_votes("S1", EXTRA_VOTES) == DB_VOTES + EXTRA_VOTES["S1"]
    assert cmi.gather_legislator_votes("S1", EXTRA_VOTES, keep=None) == (
        cmi.gather_legislator_votes("S1", EXTRA_VOTES)
    )


def test_gather_keep_filters_db_and_extra_votes_after_chamber(member_votes):
    votes = cmi.gather_legislator_votes("S1", EXTRA_VOTES, chamber="senate", keep=is_yea_record)
    assert [v["vote_id"] for v in votes] == ["s1-118.2024"]
    votes = cmi.gather_legislator_votes("S1", EXTRA_VOTES, keep=is_yea_record)
    assert [v["vote_id"] for v in votes] == ["s1-118.2024", "h3-117.2022"]


def test_process_all_legislators_passes_keep_through(monkeypatch):
    seen = []

    class Members:
        def find(self):
            return iter([{"member_id": "S1", "name": "S1", "party": "D", "state": "VT"}])

    monkeypatch.setattr(cmi.db_utils, "get_collection", lambda name: Members())
    monkeypatch.setattr(cmi, "load_caucus_parties", lambda: {})
    monkeypatch.setattr(
        cmi, "gather_legislator_votes", lambda *args: seen.append(args) or []
    )
    cmi.process_all_legislators({}, "m", "spec", chamber="senate", keep=is_yea_record)
    assert seen == [("S1", None, True, "senate", is_yea_record)]
