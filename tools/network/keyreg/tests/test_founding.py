"""Identity creation and founding as a goal (beads auto-2vseu, auto-awyxd).

Founding is one window and goes to the registry first (auto-awyxd, ruled
2026-11-21): in memory the org root and the founding batch, then the
registration and the checkpoint seed with nothing stored, then the store and
the local steps, then the serve certificate. The org_founded goal records
that built order; these tests make a founding order that skips one of its
artifacts, or stores before the registry, fail, and hold the built order to
the planner's minimum.
"""

import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import keyreg  # noqa: E402

GOAL = "org_founded"


@pytest.fixture(scope="module")
def registry():
    return keyreg.load()


def _all_scenarios(registry):
    return [(goal_id, i, s)
            for goal_id, goal in registry["goals"].items()
            for i, s in enumerate(goal.get("scenarios") or [])]


def test_every_goal_records_scenarios(registry):
    """A goal with no scenarios has nothing the plan tests reproduce."""
    assert all(goal.get("scenarios") for goal in registry["goals"].values())


def test_every_recorded_scenario_reproduces(registry):
    for goal_id, _i, scenario in _all_scenarios(registry):
        current, minimal, openings = keyreg.explain_current(
            registry, goal_id, scenario["from"], scenario["rules"])
        assert current.reached, (goal_id, scenario["from"])
        assert current.ceremonies == scenario["current"], (goal_id, scenario["from"])
        assert minimal.openings == scenario["minimal"], (goal_id, scenario["from"])
        for actor, count in scenario["current"].items():
            extra = sum(1 for o in openings if o.actor == actor and o.extra)
            assert count - extra == scenario["minimal"][actor], (goal_id, actor, openings)


def test_founding_recorded_counts(registry):
    """Built and minimal: everything in the founding window; from a fresh
    machine the identity opening stays its own."""
    table = {s["from"]: (s["current"], s["minimal"])
             for s in registry["goals"][GOAL]["scenarios"]}
    assert table["identity_held"] == ({"founder": 1, "joiner": 0}, {"founder": 1, "joiner": 0})
    assert table["fresh"] == ({"founder": 2, "joiner": 0}, {"founder": 1, "joiner": 0})


def _with_order(registry, order):
    data = copy.deepcopy(registry)
    data["goals"][GOAL]["current_order"] = order
    return data


def _step(name, runs, ceremony=True):
    return {"step": name, "actor": "founder", "ceremony": ceremony, "runs": runs}


#: The built order (auto-awyxd): registry first, then the store.
BUILT = ["ceremony.org_found_prepare", "ceremony.registration",
         "ceremony.checkpoint_seed", "route.org_shell_create",
         "ceremony.org_found", "ceremony.serve_cert_mint"]


@pytest.mark.parametrize("dropped", [
    "ceremony.registration", "ceremony.checkpoint_seed", "ceremony.serve_cert_mint"])
def test_a_founding_that_skips_a_phase_does_not_reach_the_goal(registry, dropped):
    """The Windows walk: founding reports success with no registration. An
    order that never runs a phase leaves its artifact missing."""
    data = _with_order(registry, [_step("F0", [r for r in BUILT if r != dropped])])
    current, _minimal, _openings = keyreg.explain_current(data, GOAL, "identity_held")
    assert not current.reached


def test_the_one_window_founding_reaches_the_goal_at_the_minimum(registry):
    """auto-awyxd's order: the in-memory root registers and seeds before the
    store, then the local steps and the serve certificate, in one opening."""
    data = _with_order(registry, [_step("F0", BUILT)])
    current, minimal, openings = keyreg.explain_current(data, GOAL, "identity_held")
    assert current.reached
    assert current.ceremonies == {"founder": 1, "joiner": 0}
    assert current.ceremonies == minimal.openings
    assert not any(o.extra for o in openings)


@pytest.mark.parametrize("order", [
    # the seed before the registration
    ["ceremony.org_found_prepare", "ceremony.checkpoint_seed", "ceremony.registration",
     "route.org_shell_create", "ceremony.org_found", "ceremony.serve_cert_mint"],
    # the store before the registry: the order auto-awyxd retired
    ["ceremony.org_found_prepare", "route.org_shell_create", "ceremony.org_found",
     "ceremony.registration", "ceremony.checkpoint_seed", "ceremony.serve_cert_mint"],
    # the serve certificate before the seed
    ["ceremony.org_found_prepare", "ceremony.registration", "route.org_shell_create",
     "ceremony.org_found", "ceremony.serve_cert_mint", "ceremony.checkpoint_seed"],
])
def test_the_phases_run_in_dependency_order(registry, order):
    """Registration before the seed; both before anything is stored
    (auto-awyxd); the seed before the serve certificate."""
    data = _with_order(registry, [_step("F0", order)])
    current, _minimal, _openings = keyreg.explain_current(data, GOAL, "identity_held")
    assert not current.reached


def test_founding_produces_what_org_sync_pull_assumes_of_f0(registry):
    """Every founder-side artifact org_sync_pull's starting states take as
    "F0 done" and a founding mutation produces is required by org_founded."""
    producers = keyreg.workflow_producers(registry)
    founding = {"ceremony.org_found_prepare", "ceremony.org_found", "ceremony.registration",
                "ceremony.checkpoint_seed", "ceremony.serve_cert_mint"}
    required = set(registry["goals"][GOAL]["requires"])
    for state in registry["goals"]["org_sync_pull"]["states"].values():
        for ref in state["holds"]:
            if founding & set(producers.get(ref, [])):
                assert ref in required, ref
