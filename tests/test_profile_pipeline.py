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
