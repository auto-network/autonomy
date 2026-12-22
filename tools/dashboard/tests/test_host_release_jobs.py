"""Host cron jobs' audited vault releases (host_release.JOB_RELEASES)."""
import stat

from tools.dashboard import host_release


def _vault(monkeypatch, rows, warm=True):
    from tools.graph import settings_ops

    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: warm)
    monkeypatch.setattr(settings_ops, "read_set_key",
                        lambda set_id, key, *, org, peers=None: rows.get(key))


def test_release_jobs_writes_the_analytics_token_for_the_cron(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(tmp_path))
    monkeypatch.setattr("tools.network.storagekit.memory_cache.assert_memory_backed",
                        lambda p: None)
    _vault(monkeypatch, {"cloudflare.auto.network.analytics": {"payload": {"value": "cf-read\n"}}})
    host_release.release_jobs()
    f = tmp_path / "ara-analytics" / "cloudflare-analytics-token"
    assert f.read_text() == "cf-read"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700


def test_a_cold_vault_releases_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(tmp_path))
    _vault(monkeypatch, {}, warm=False)
    host_release.release_jobs()
    assert not (tmp_path / "ara-analytics").exists()
