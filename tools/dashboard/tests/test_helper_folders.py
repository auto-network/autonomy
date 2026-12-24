"""The folders the sign-in helpers are started on lie in memory and are gone
after a start of the computer. Whoever makes them again, the dashboard ends up
with its own, and each helper stands on it."""
from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from tools.dashboard import service_auth, service_status, web_gateway_supervisor
from tools.dashboard.web_gateway_supervisor import AuthHelper, ComposeGatewayRuntime
from tools.network import passkey_gate as gate_helper
from tools.network import service_auth as network_auth


@pytest.fixture
def made_by_docker(monkeypatch):
    """Folders registered here report root as their owner; root itself runs
    no test."""
    from pathlib import Path

    foreign: set[int] = set()
    real = Path.lstat

    def lstat(self):
        at = real(self)
        if at.st_ino in foreign:
            return SimpleNamespace(st_uid=os.geteuid() + 1, st_ino=at.st_ino)
        return at

    monkeypatch.setattr(Path, "lstat", lstat)
    return lambda *paths: foreign.update(real(path).st_ino for path in paths)


def test_both_levels_made_by_docker_are_put_aside_together(tmp_path, made_by_docker):
    folder = tmp_path / "service-auth" / "dashboard-passkey"
    folder.mkdir(parents=True)
    theirs = {folder.stat().st_ino, folder.parent.stat().st_ino}
    made_by_docker(folder, folder.parent)
    assert service_auth.own_folder(folder) == folder
    assert not theirs & {folder.stat().st_ino, folder.parent.stat().st_ino}
    assert folder.stat().st_mode & 0o777 == 0o700
    (folder / "gate.json").write_text("{}")
    # Not ours to empty, so it is left beside, under another name.
    assert len([p for p in tmp_path.iterdir() if p.name.startswith(".service-auth.")]) == 1


def test_only_the_lower_level_made_by_docker(tmp_path, made_by_docker):
    root = tmp_path / "service-auth"
    folder, other = root / "dashboard-passkey", root / "org-oidc-acme"
    folder.mkdir(parents=True)
    other.mkdir()
    (other / "client-secret").write_text("kept")
    made_by_docker(folder)
    above = root.stat().st_ino
    service_auth.own_folder(folder)
    assert root.stat().st_ino == above and (other / "client-secret").read_text() == "kept"
    assert sorted(p.name for p in root.iterdir()) == ["dashboard-passkey", "org-oidc-acme"]


def test_a_folder_of_our_own_stays_the_very_same(tmp_path):
    folder = tmp_path / "service-auth" / "dashboard-passkey"
    service_auth.own_folder(folder)
    (folder / "gate.json").write_text("{}")
    first = folder.stat().st_ino
    service_auth.own_folder(folder)
    assert folder.stat().st_ino == first and (folder / "gate.json").exists()


def test_no_helper_lets_docker_make_a_missing_folder(tmp_path):
    services = [
        gate_helper.render_helper_service(tmp_path / "gate", "r", image="node", port=4180),
        network_auth.render_helper_service(tmp_path / "oidc", "r"),
    ]
    binds = [v for service in services for v in service["volumes"] if v["type"] == "bind"]
    assert len(binds) == 4
    assert all(v["bind"] == {"create_host_path": False} for v in binds)


def _runtime(tmp_path):
    calls = []

    async def runner(argv, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    return ComposeGatewayRuntime(runner=runner, helper_override=str(tmp_path / "compose.json")), calls


@pytest.mark.asyncio
async def test_a_new_worker_brings_the_helpers_up_and_makes_none_anew(tmp_path):
    helper = AuthHelper("org-oidc:acme", str(tmp_path / "acme"), "r1")
    first, _ = _runtime(tmp_path)
    await first.reconcile_helpers((helper,), "gateway-1")
    second, calls = _runtime(tmp_path)
    await second.reconcile_helpers((helper,), "gateway-1")
    assert len(calls) == 1 and "up" in calls[0] and "--force-recreate" not in calls[0]
    await second.reconcile_helpers((helper,), "gateway-1")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_after_a_start_of_the_computer_every_helper_is_made_anew(tmp_path):
    """The record is gone with the memory; also when a round without any
    helper came first (the vault still locked)."""
    helper = AuthHelper("org-oidc:acme", str(tmp_path / "acme"), "r1")
    first, _ = _runtime(tmp_path)
    await first.reconcile_helpers((helper,), "gateway-1")
    (tmp_path / "compose.json").unlink()
    second, calls = _runtime(tmp_path)
    await second.reconcile_helpers((), "gateway-2")
    assert calls == []
    await second.reconcile_helpers((helper,), "gateway-2")
    assert "--force-recreate" in calls[-1]
    assert json.loads((tmp_path / "compose.json").read_text())["x-gateway"] == "gateway-2"


def test_an_address_that_answers_unavailable_says_why(monkeypatch, caplog):
    monkeypatch.setattr(web_gateway_supervisor, "_said_unavailable", {})
    for _ in range(3):
        try:
            raise PermissionError(13, "Permission denied", "/run/somewhere/gate.json")
        except PermissionError:
            web_gateway_supervisor._say_unavailable("personal", "r1")
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1
    monkeypatch.setattr(web_gateway_supervisor._supervisor, "status",
                        lambda: {"state": "healthy", "advertised_routes": ["r1"]})
    ok, detail = service_status._gateway_advertises("r1")
    assert ok is False
    assert detail == "the address answers 'unavailable': its files couldn't be written (Permission denied)"
    assert service_status._gateway_advertises("r2")[0] is False
