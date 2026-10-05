"""Beads from a machine without a tracker (operator, 2026-10-05: option 1).

An organization's beads are one Dolt database on one machine, recorded in
``autonomy.beads.tracker-home``. A bead route on any other machine of the
operator's fleet runs on the holding machine (scoped forward), so `graph bead`
and the bead reads work from an SJC session. The parity simulator plays both
machines; a fake `bd` records what ran, and against which tracker.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tools.dashboard import beads_home
from tools.dashboard.tests.parity_sim import HOME_PUB, SJC_PUB, ParitySim


@pytest.fixture
def sim(test_app, monkeypatch):
    from tools.dashboard import server

    sim = ParitySim(test_app, monkeypatch).install()
    ran = []

    async def fake_json(cmd, *args, empty=None, beads_dir=None, **kw):
        ran.append((tuple(cmd[:2]), str(beads_dir) if beads_dir else None))
        if cmd[:2] == ["bd", "create"]:
            return {"id": "auto-new1", "title": cmd[2]}
        return empty if empty is not None else {"id": cmd[2] if len(cmd) > 2 else None}

    async def fake_run(cmd, timeout=30, stdin_data=None, beads_dir=None):
        ran.append((tuple(cmd[:2]), str(beads_dir) if beads_dir else None))
        if cmd[:2] == ["bd", "create"]:
            return json.dumps({"id": "auto-new1"}), "", 0
        return "[]", "", 0

    monkeypatch.setattr(server, "run_cli_json", fake_json)
    monkeypatch.setattr(server, "run_cli", fake_run)
    sim.ran = ran
    return sim


def _place(monkeypatch, pub):
    monkeypatch.setattr(beads_home, "holder", lambda org: pub)


def test_a_bead_read_runs_where_the_tracker_is(sim, monkeypatch):
    """Home holds no tracker; it is recorded on SJC: the read crosses."""
    _place(monkeypatch, SJC_PUB)

    async def go():
        before = len(sim.calls)
        got = await sim.call("GET", "/api/bead/auto-x1", "local")
        return got, sim.calls[before:]

    got, crossed = asyncio.run(go())
    assert got.status == 200, got
    assert [c[3] for c in crossed] == ["/api/bead/auto-x1"], "the read went to SJC"
    assert ("bd", "show") in [r[0] for r in sim.ran]


def test_graph_bead_creates_where_the_tracker_is(sim, monkeypatch):
    _place(monkeypatch, SJC_PUB)

    async def go():
        before = len(sim.calls)
        got = await sim.call("POST", "/api/graph/bead", "local",
                             body={"title": "filed from SJC", "priority": 2})
        return got, sim.calls[before:]

    got, crossed = asyncio.run(go())
    assert [c[3] for c in crossed] == ["/api/graph/bead"]
    assert ("bd", "create") in [r[0] for r in sim.ran], got


def test_no_forward_when_the_tracker_is_here_or_unrecorded(sim, monkeypatch):
    for pub in (HOME_PUB, None):
        _place(monkeypatch, pub)

        async def go():
            before = len(sim.calls)
            await sim.call("GET", "/api/bead/auto-x1", "local")
            return sim.calls[before:]

        assert asyncio.run(go()) == [], f"holder {pub!r} must run here"


def test_a_forwarded_call_is_never_sent_on(sim, monkeypatch):
    """The receiving machine runs it even if its own record names another
    machine (a stale record must not bounce a call around the fleet)."""
    _place(monkeypatch, SJC_PUB)

    async def go():
        await sim.call("GET", "/api/bead/auto-x1", "local")
        return len([c for c in sim.calls if c[3] == "/api/bead/auto-x1"])

    assert asyncio.run(go()) == 1, "one hop, not a loop"


def test_provisioning_refuses_a_second_tracker(monkeypatch):
    from tools import beads_provision

    monkeypatch.setattr(beads_home, "elsewhere", lambda org: SJC_PUB)
    with pytest.raises(beads_provision.BeadsProvisionError, match="is on machine"):
        beads_provision.beads_dir_for_write("anchore-new-org")


def test_record_is_written_once(monkeypatch):
    rows = {}
    monkeypatch.setattr(beads_home, "_local_pub", lambda: HOME_PUB)
    monkeypatch.setattr(beads_home, "holder", lambda org: rows.get(org))

    from tools.graph import ops as graph_ops

    def add_setting(set_id, rev, key, payload, **kw):
        rows[key] = payload["machine_pub"]
    monkeypatch.setattr(graph_ops, "add_setting", add_setting)
    assert beads_home.record("autonomy", "existing tracker") is True
    assert beads_home.record("autonomy", "existing tracker") is False
    assert rows == {"autonomy": HOME_PUB}


def test_startup_claims_only_trackers_this_machine_holds(monkeypatch, tmp_path):
    """Review of 0017: an organization that merely falls back to the shared
    tracker is not claimed; its own dir, or the shared tracker's own
    organization, is."""
    from types import SimpleNamespace

    from tools import data_paths
    from tools.graph import org_ops

    (tmp_path / ".beads" / "orgs" / "anchore").mkdir(parents=True)
    (tmp_path / ".beads" / "orgs" / "anchore" / "metadata.json").write_text("{}")
    (tmp_path / ".beads" / "metadata.json").write_text("{}")
    monkeypatch.setattr(data_paths, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(beads_home, "_has_tracker_service", lambda: True)
    monkeypatch.setattr(org_ops, "list_orgs", lambda: [SimpleNamespace(slug=s) for s in
                                                       ("autonomy", "anchore", "widgets", "personal")])
    recorded = []
    monkeypatch.setattr(beads_home, "record", lambda org, by: recorded.append(org) or True)
    assert sorted(beads_home.claim_existing()) == ["anchore", "autonomy"]
    assert "widgets" not in recorded


def test_a_machine_without_a_tracker_claims_nothing(monkeypatch):
    monkeypatch.setattr(beads_home, "_has_tracker_service", lambda: False)
    assert beads_home.claim_existing() == []

