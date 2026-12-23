"""What a connector's process applied is known to the dashboard.

Two real processes on one set of stores: the connector's own task set in a
child, this process as the dashboard. The child writes a row the way sync
does, past the dashboard, and names it to the scheduler's hook."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest

from agents import workspace_settings
from tools.dashboard import connector_link, server, settings_arrival
from tools.dashboard import link_serving_supervisor as sup
from tools.network.fleet_sync_scheduler import MaterializedSettingsAddress

CHILD = r'''
import asyncio, json, sys
from types import SimpleNamespace
from tools.dashboard import link_serving
from tools.graph import settings_ops
from tools.graph.schemas.workspace import WORKSPACE_SET_ID
from tools.network import fleet_sync_scheduler as fss


class Connector:
    """A connector without a relay; what arrives is said on its stdin."""
    async def run(self):
        loop = asyncio.get_running_loop()
        while line := await loop.run_in_executor(None, sys.stdin.readline):
            key, payload, named = json.loads(line)
            settings_ops.upsert_by_key(WORKSPACE_SET_ID, 2, key, payload, org="personal")
            row = SimpleNamespace(mutation=SimpleNamespace(table="settings", address=(WORKSPACE_SET_ID, 2, key)))
            fss._emit_settings_materialized([row] if named else (), gap=not named)

asyncio.run(link_serving._run_connector_with_control(Connector(), sys.argv[1]))
'''


@pytest.fixture(autouse=True)
def _links(monkeypatch):
    monkeypatch.setattr(connector_link, "_handlers", {})
    monkeypatch.setattr(connector_link, "_links", {})


async def _until(true, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if true():
            return True
        await asyncio.sleep(0.05)
    return False


def test_a_workspace_that_arrived_in_the_connector_is_in_the_dashboards_list(monkeypatch, tmp_path):
    from tools.graph import org_ops
    (tmp_path / "orgs").mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    org_ops.ensure_bootstrap_orgs()
    ctl = tmp_path / "c.ctl"
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(ctl)], stdin=subprocess.PIPE, text=True,
                             cwd=str(server._REPO_ROOT), env={**os.environ, "PYTHONPATH": str(server._REPO_ROOT)})

    def arrives(key, *, named):
        child.stdin.write(json.dumps([key, {"name": key, "image": "autonomy-session-platform", "harness": "claude", "working_dir": "/workspace"}, named]) + "\n")
        child.stdin.flush()

    async def scenario():
        settings_arrival.listen(server._invalidate_synced_setting_caches)
        assert await _until(ctl.exists, 60)
        descriptor = json.loads(ctl.read_text())
        monkeypatch.setattr(sup, "local_stream_endpoint", lambda scope: (descriptor["stream"], descriptor["auth"]))
        workspaces = lambda: set(workspace_settings.load_workspaces())
        assert not {"before", "shed", "lathe"} & workspaces()
        # It arrives while no dashboard is attached: told once one is.
        arrives("before", named=True)
        await asyncio.sleep(1.5)
        assert "before" not in workspaces()
        holder = connector_link.Holder(lambda: ["personal"])
        try:
            await holder.once()
            assert await _until(lambda: "before" in workspaces())
            arrives("shed", named=True)
            assert await _until(lambda: "shed" in workspaces())
            arrives("lathe", named=False)               # a first copy names nothing
            assert await _until(lambda: "lathe" in workspaces())
        finally:
            await holder.stop()
    try:
        asyncio.run(scenario())
    finally:
        child.kill()
        child.wait()


class _Link:
    """The stream to a dashboard, with the answers it gives in turn."""

    def __init__(self, *answers):
        self.sent, self._answers = [], list(answers)

    async def call(self, capability, item, timeout):
        self.sent.append(item)
        answer = self._answers.pop(0) if self._answers else {"ok": True}
        if isinstance(answer, Exception):
            raise answer
        return answer


def _address(key, set_id="some.set"):
    return MaterializedSettingsAddress(set_id, 1, key)


def _told(monkeypatch, link, steps, expected):
    monkeypatch.setattr(settings_arrival, "GATHER_S", 0.02)
    monkeypatch.setattr(settings_arrival, "RETRY_S", 0.02)

    async def scenario():
        teller = settings_arrival.Teller(link)
        task = asyncio.create_task(teller.run())
        steps(teller)
        assert await _until(lambda: len(link.sent) >= expected, 5)
        await asyncio.sleep(0.1)
        assert not task.done()
        task.cancel()
    asyncio.run(scenario())
    return link.sent


def test_a_burst_is_one_message_and_nothing_is_sent_when_nothing_arrived(monkeypatch):
    def burst(teller):
        teller.hook((), False)
        for key in ("b", "a", "b"):
            teller.hook((_address(key),), False)
    assert _told(monkeypatch, _Link(), burst, 1) == [
        {"gap": False, "addresses": [["some.set", 1, "a"], ["some.set", 1, "b"]]}]


def test_what_was_not_acknowledged_is_sent_again_with_what_came_since(monkeypatch):
    link = _Link({"ok": False, "refusal": "dashboard-unavailable"}, ConnectionError("gone"))
    sent = _told(monkeypatch, link, lambda teller: teller.hook((_address("a"),), True), 3)
    assert sent == [{"gap": True, "addresses": [["some.set", 1, "a"]]}] * 3


def test_a_long_first_copy_says_so_now_and_then_and_its_end_is_told(monkeypatch):
    """A gap makes the dashboard forget everything it holds. What is named
    doesn't wait for the next one."""
    monkeypatch.setattr(settings_arrival, "GATHER_S", 0.01)
    monkeypatch.setattr(settings_arrival, "GAP_EVERY_S", 0.5)
    link = _Link()

    async def scenario():
        teller = settings_arrival.Teller(link)
        task, began = asyncio.create_task(teller.run()), time.monotonic()
        while time.monotonic() - began < 1.2:
            teller.hook((), True)
            await asyncio.sleep(0.005)
        during = len(link.sent)
        teller.hook((_address("named"),), False)
        assert await _until(lambda: len(link.sent) > during, 0.3)
        assert await _until(lambda: link.sent[-1]["gap"], 2)
        await asyncio.sleep(0.7)
        task.cancel()
        return during
    assert asyncio.run(scenario()) == 3                      # at 0, 0.5 and 1.0
    assert link.sent[3:] == [{"gap": False, "addresses": [["some.set", 1, "named"]]}, {"gap": True, "addresses": []}]


def test_too_many_to_name_says_only_that_something_arrived(monkeypatch):
    many = tuple(_address(str(n)) for n in range(settings_arrival.MAX_ADDRESSES + 1))
    assert _told(monkeypatch, _Link(), lambda teller: teller.hook(many, False), 1) == [{"gap": True, "addresses": []}]


@pytest.mark.parametrize("request_, expected", [
    ({"addresses": [["s", 1, "k"]], "gap": False}, ((MaterializedSettingsAddress("s", 1, "k"),), False)),
    ({"addresses": [["s", 1]], "gap": False}, ((), True)),
    ({"addresses": [[1, 1, "k"]], "gap": False}, ((), True)),
    ({}, ((), True)),
])
def test_what_the_dashboard_cannot_read_still_counts_as_arrived(request_, expected):
    heard = []
    settings_arrival.listen(lambda addresses=(), gap=False: heard.append((addresses, gap)))
    assert asyncio.run(connector_link._handlers[settings_arrival.CAPABILITY](request_))["ok"] is True
    assert heard == [expected]
