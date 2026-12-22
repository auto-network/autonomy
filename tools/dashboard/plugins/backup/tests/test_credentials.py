"""The offsite backup's credentials (auto-uy896, auto-5gdao, auto-f687z).

The secrets are three autonomy.host.release rows, released like every other
(tools/dashboard/tests/test_host_release_jobs.py). What is the backup's own:
the non-secret offsite.env that follows them, and the /backup page's status.
"""
from __future__ import annotations

import stat

import pytest

from tools.dashboard import host_release
from tools.dashboard.plugins.backup import credentials as C

CONFIG = {"offsite_enabled": True, "offsite_provider": "b2",
          "offsite_bucket": "autonomy-backups"}


@pytest.fixture
def secrets(monkeypatch):
    """The release status of the backup's rows."""
    state = {"status": "ok"}
    monkeypatch.setattr(host_release, "subdir_status", lambda subdir: state["status"])
    return state


def _release(tmp_path, config=CONFIG, check=lambda d: None):
    return C.release_offsite(config, directory=tmp_path / "backup", memory_check=check)


def test_offsite_env_is_written_0600_beside_the_released_secrets(secrets, tmp_path):
    checked = []
    assert _release(tmp_path, check=checked.append) == "ok"
    f = tmp_path / "backup" / "offsite.env"
    assert checked == [f.parent]                       # ramfs check before any write
    assert f.read_text() == "BACKUP_PROVIDER=b2\nBACKUP_BUCKET=autonomy-backups\n"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


@pytest.mark.parametrize("status", ["vault-cold", "not-released", "no-rows", "release-failed"])
def test_offsite_env_waits_for_the_secrets_and_is_kept_without_news(secrets, tmp_path, status):
    secrets["status"] = status
    assert _release(tmp_path) == status
    assert not (tmp_path / "backup" / "offsite.env").exists()
    secrets["status"] = "ok"
    _release(tmp_path)
    secrets["status"] = status
    assert _release(tmp_path) == status
    assert (tmp_path / "backup" / "offsite.env").exists()


@pytest.mark.parametrize("change, status", [
    ({"offsite_enabled": False}, "disabled"),
    ({"offsite_bucket": ""}, "unconfigured"),
    ({"offsite_provider": ""}, "unconfigured"),
])
def test_configuration_that_cannot_run_removes_offsite_env(secrets, tmp_path, change, status):
    _release(tmp_path)
    assert _release(tmp_path, {**CONFIG, **change}) == status
    assert not (tmp_path / "backup" / "offsite.env").exists()
    assert C.status({**CONFIG, **change}) == status


def test_unsealed_secrets_remove_offsite_env(secrets, tmp_path):
    _release(tmp_path)
    secrets["status"] = "unsealed"
    assert _release(tmp_path) == "unsealed"
    assert not (tmp_path / "backup" / "offsite.env").exists()


def test_a_release_that_cannot_reach_ramfs_writes_nothing(secrets, tmp_path):
    def not_ramfs(directory):
        raise RuntimeError("tmpfs swaps to disk")

    assert _release(tmp_path, check=not_ramfs) == "release-failed"
    assert not (tmp_path / "backup" / "offsite.env").exists()


@pytest.mark.parametrize("bucket", ["b\nRESTIC_PASSWORD=x", "$(touch /tmp/p)", "a'b", "-x"])
def test_a_bucket_shell_could_interpret_is_never_released(secrets, tmp_path, bucket):
    """The host cron run reads offsite.env into shell variables."""
    _release(tmp_path)
    assert _release(tmp_path, {**CONFIG, "offsite_bucket": bucket}) == "release-refused"
    assert not (tmp_path / "backup" / "offsite.env").exists()


def test_the_page_status_is_the_rows_status(secrets):
    assert C.status(CONFIG) == "ok"
    secrets["status"] = "vault-cold"
    assert C.status(CONFIG) == "vault-cold"


def test_a_drill_releases_the_rows_before_offsite_env(monkeypatch):
    order = []
    monkeypatch.setattr(host_release, "release_subdir", lambda s: order.append(s) or "ok")
    monkeypatch.setattr(C, "release_offsite", lambda config=None: order.append("env") or "ok")
    assert C.release_now() == "ok"
    assert order == ["backup", "env"]


def test_unlock_releases_the_rows_before_offsite_env(monkeypatch):
    from tools.dashboard import unlock_routes

    order = []
    monkeypatch.setattr(host_release, "release_all", lambda: order.append("rows"))
    monkeypatch.setattr(C, "release_offsite", lambda config=None: order.append("env"))
    unlock_routes._release_to_host()
    assert order == ["rows", "env"]


def test_config_schema_carries_provider_and_bucket():
    from tools.graph.schemas.registry import validate_payload
    from tools.dashboard.plugins.backup.entrypoints import schemas as S
    validate_payload(S.CONFIG_SET_ID, S.SCHEMA_REVISION,
                     {"offsite_provider": "b2",
                      "offsite_bucket": "autonomy-backups"})
    with pytest.raises(Exception):
        validate_payload(S.CONFIG_SET_ID, S.SCHEMA_REVISION,
                         {"offsite_provider": "gdrive"})
