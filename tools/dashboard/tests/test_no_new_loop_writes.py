"""No new save into a graph store on the event loop (auto-kd6tl).

``data_loop_writes.txt`` names those that are left. They go one by one, and an
entry that no longer does it may be taken off. A save on the loop holds the
whole dashboard up while somebody else writes there."""

from __future__ import annotations

from pathlib import Path

from tools.dashboard.tests import loop_writes


def test_none_is_added():
    known = set(Path(__file__).with_name("data_loop_writes.txt").read_text().split())
    found = loop_writes.find()
    assert not found - known, (
        "these write to a store on the event loop: give the write to store_saves.save, or to asyncio.to_thread")
    # what every session uses all day, and what writes by itself, is off it
    assert not [name for name in found if "graph_setting" in name or "_registry" in name or "SessionMonitor" in name]
