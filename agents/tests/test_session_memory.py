"""A session container's memory limit: which one applies, and how it is set."""

import subprocess

import pytest

from agents import session_memory
from tools.graph.schemas import session_memory as schema
from tools.graph.schemas.registry import SchemaValidationError, validate_payload

GIB = 1024


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A machine like Home; the returned dict is its Settings rows."""
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal:       {48171 * 1024} kB\nMemFree: 1 kB\n")
    monkeypatch.setattr(session_memory, "_MEMINFO", meminfo)
    rows: dict = {}
    monkeypatch.setattr(session_memory, "_payload",
                        lambda set_id, key: rows.get((set_id, key), {}))
    return rows


@pytest.mark.parametrize("machine_mib,gib", [
    (128643, 16),       # SJC
    (48171, 12),        # Home
    (64 * GIB, 16),
    (15900, 8),         # a 16 GiB laptop
    (8 * GIB, 4),       # never above half
])
def test_default_is_a_quarter_between_8_and_16_gib(machine_mib, gib):
    assert schema.default_limit_mib(machine_mib) == gib * GIB


def test_a_sessions_own_limit_then_its_workspaces_then_the_machines(machine):
    machine[schema.DEFAULT_SET_ID, "default"] = {"limit_mib": 10 * GIB}
    assert session_memory.resolve("s1") == (10 * GIB, "machine")
    assert session_memory.resolve("s1", 6 * GIB) == (6 * GIB, "workspace")
    machine[schema.LIMIT_SET_ID, "s1"] = {"limit_mib": 20 * GIB}
    assert session_memory.resolve("s1", 6 * GIB) == (20 * GIB, "session")
    assert session_memory.resolve("s2", 6 * GIB) == (6 * GIB, "workspace")


def test_a_workspace_cannot_raise_the_limit(machine, caplog):
    """Its row can be written by a session of its organization."""
    assert session_memory.resolve("s1", 13 * GIB) == (12 * GIB, "machine")
    assert "asks for 13312 MiB" in caplog.text


@pytest.mark.parametrize("set_id,key", [
    (schema.LIMIT_SET_ID, "auto-t1"), (schema.DEFAULT_SET_ID, "default")])
def test_a_generic_settings_write_cannot_raise_a_limit(set_id, key):
    """`graph set` from any session would otherwise go past the routes."""
    from tools.graph import settings_ops
    with settings_ops.generic_write():
        for write in (settings_ops.upsert_by_key, settings_ops.add_setting):
            with pytest.raises(settings_ops.ProtectedSettingError,
                               match="written only by the dashboard"):
                write(set_id, 1, key, {"limit_mib": 30 * GIB}, org="machine")


def test_no_limit_above_the_machines_ceiling(machine):
    ceiling = 48171 * schema.CEILING_PERCENT // 100
    machine[schema.LIMIT_SET_ID, "s1"] = {"limit_mib": 500 * GIB}
    assert session_memory.resolve("s1").mib == ceiling


def test_unreadable_settings_still_give_a_limit(machine, monkeypatch):
    def broken(set_id, key):
        raise RuntimeError("store locked")
    monkeypatch.setattr(session_memory, "_payload", broken)
    assert session_memory.resolve("s1") == (12 * GIB, "machine")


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
