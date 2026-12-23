"""A session container's memory limit: which one applies, and how it is set."""

import subprocess

import pytest

from agents import session_memory
from tools.graph.schemas import session_memory as schema
from tools.graph.schemas.registry import SchemaValidationError, validate_payload

GIB = 1024


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A 48 GiB machine; the returned dict is its Settings rows."""
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal:       {48 * GIB * 1024} kB\nMemFree: 1 kB\n")
    monkeypatch.setattr(session_memory, "_MEMINFO", meminfo)
    rows: dict = {}
    monkeypatch.setattr(session_memory, "_payload",
                        lambda set_id, key: rows.get((set_id, key), {}))
    return rows


def test_sixteen_gib_without_any_row_and_half_of_a_small_machine(machine, monkeypatch):
    assert session_memory.resolve("s1") == (16 * GIB, "machine")
    monkeypatch.setattr(session_memory, "machine_mib", lambda: 16 * GIB)
    assert session_memory.resolve("s1") == (8 * GIB, "machine")


def test_session_wins_over_workspace_wins_over_machine(machine):
    machine[schema.DEFAULT_SET_ID, "default"] = {"limit_mib": 12 * GIB}
    assert session_memory.resolve("s1") == (12 * GIB, "machine")
    assert session_memory.resolve("s1", 18 * GIB) == (18 * GIB, "workspace")
    machine[schema.LIMIT_SET_ID, "s1"] = {"limit_mib": 20 * GIB}
    assert session_memory.resolve("s1", 16 * GIB) == (20 * GIB, "session")
    assert session_memory.resolve("s2", 16 * GIB) == (16 * GIB, "workspace")


def test_no_limit_above_the_machines_ceiling(machine):
    ceiling = 48 * GIB * schema.CEILING_PERCENT // 100
    assert session_memory.resolve("s1", 500 * GIB).mib == ceiling
    machine[schema.LIMIT_SET_ID, "s1"] = {"limit_mib": 500 * GIB}
    assert session_memory.resolve("s1").mib == ceiling


def test_unreadable_settings_still_give_a_limit(machine, monkeypatch):
    def broken(set_id, key):
        raise RuntimeError("store locked")
    monkeypatch.setattr(session_memory, "_payload", broken)
    assert session_memory.resolve("s1") == (16 * GIB, "machine")


def test_swap_is_inside_the_limit():
    assert session_memory.docker_args(session_memory.Limit(2048, "machine")) == [
        "--memory", "2048m", "--memory-swap", "2048m"]
    assert session_memory.docker_args(None) == []


def test_apply_updates_the_running_container(monkeypatch):
    calls = []

    def run(cmd, **_kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, len(calls) - 1, "", "no such container\n")
    monkeypatch.setattr(session_memory.subprocess, "run", run)
    assert session_memory.apply("s1", 2048) is None
    assert calls[0] == ["docker", "update", "--memory", "2048m", "--memory-swap", "2048m", "s1"]
    assert session_memory.apply("s1", 2048) == "no such container"


@pytest.mark.parametrize("set_id,payload", [
    (schema.DEFAULT_SET_ID, {"limit_mib": 0}),
    (schema.DEFAULT_SET_ID, {"limit_mib": True}),
    (schema.LIMIT_SET_ID, {"limit_mib": 100}),
    (schema.LIMIT_SET_ID, {"limit_mib": "2048"}),
    (schema.LIMIT_SET_ID, {}),
])
def test_schemas_refuse(set_id, payload):
    with pytest.raises(SchemaValidationError):
        validate_payload(set_id, 1, payload)


def test_a_workspace_row_may_carry_a_limit():
    row = {"name": "w", "image": "i"}
    validate_payload("autonomy.workspace", 2, {**row, "memory_limit_mib": 16384})
    with pytest.raises(SchemaValidationError):
        validate_payload("autonomy.workspace", 2, {**row, "memory_limit_mib": 5})
