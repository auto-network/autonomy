"""The vault audit table closes honestly, and closes NOTHING it cannot answer for.

Reduced with the sweeper itself (2026-08-30): delivered secrets live in each
container's private mount namespace and die with the container, so there is
no host artifact to destroy and no destruction to test. What remains is
bookkeeping — rows must close when their session ends or disappears, must
never close on an ambiguous liveness answer, and legacy shared-root rows
get a best-effort unlink of the real path they recorded.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.dashboard import vault_release_sweeper as sweeper
from tools.dashboard.dao import vault_audit


@pytest.fixture(autouse=True)
def _machine_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)


@pytest.fixture
def destroyed(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "agents.secret_ramfs.destroy_secret_file",
        lambda container, filename, **kw: calls.append((container, filename)),
    )
    return calls


def _record(id, session, *, host_path, expires_at=None, container_path="/run/secrets/cred", now=0):
    vault_audit.record_release(
        id=id, session=session, setting_name="cred",
        release_mode="delivered", expires_at=expires_at,
        container_path=container_path, host_path=host_path, now=now,
    )


def test_past_deadline_lease_destroys_the_exact_file_then_closes(destroyed):
    _record("r", "live", host_path="container-ns:live:/run/secrets/fleet-key",
            container_path="/run/secrets/fleet-key", expires_at=1000)
    out = sweeper.sweep(session_exists=lambda s: True, now=2000)
    assert out == {"destroyed": 1, "closed": 1}
    assert destroyed == [("live", "fleet-key")]   # by exact address, never a scan
    assert vault_audit.get("r")["shred_reason"] == "expired"


def test_gone_session_before_deadline_closes_as_orphaned_no_destroy(destroyed):
    _record("r", "dead", host_path="container-ns:dead:/run/secrets/cred",
            expires_at=10_000)
    out = sweeper.sweep(session_exists=lambda s: False, now=1)
    assert out == {"destroyed": 0, "closed": 1}
    assert destroyed == []   # file already freed with the container's mount
    assert vault_audit.get("r")["shred_reason"] == "orphaned"


def test_live_session_before_deadline_is_left_outstanding(destroyed):
    _record("r", "live", host_path="container-ns:live:/run/secrets/cred",
            expires_at=10_000)
    out = sweeper.sweep(session_exists=lambda s: True, now=1)
    assert out == {"destroyed": 0, "closed": 0}
    assert destroyed == []
    assert vault_audit.get("r")["shredded_at"] is None


def test_ambiguous_liveness_still_destroys_at_deadline_but_not_orphans(destroyed):
    """A failed probe (None) never drives an ORPHAN close, but a past-deadline
    credential is still destroyed — deadline needs no liveness."""
    _record("past", "s", host_path="container-ns:s:/run/secrets/k",
            container_path="/run/secrets/k", expires_at=1000)
    _record("fresh", "s2", host_path="container-ns:s2:/run/secrets/k",
            expires_at=10_000)
    out = sweeper.sweep(session_exists=None, now=2000)
    assert out == {"destroyed": 1, "closed": 1}
    assert destroyed == [("s", "k")]
    assert vault_audit.get("past")["shred_reason"] == "expired"
    assert vault_audit.get("fresh")["shredded_at"] is None


def test_session_end_closes_the_session_leases(destroyed):
    _record("r", "ending", host_path="container-ns:ending:/run/secrets/cred",
            expires_at=10_000)
    out = sweeper.on_session_end("ending", now=5)
    assert out["closed"] == 1
    assert destroyed == []   # file died with the container; ledger-only close
    assert vault_audit.get("r")["shred_reason"] == "session_end"


def test_legacy_shared_root_file_is_unlinked_at_deadline(monkeypatch, destroyed):
    """A past-deadline legacy audit row unlinks its real host path (not nsenter)."""
    import pathlib as _pl
    unlinked = []
    monkeypatch.setattr(_pl.Path, "unlink",
                        lambda self, *a, **k: unlinked.append(str(self)))
    _record("r", "oldsess",
            host_path="/run/autonomy-secrets/oldsess/cred", expires_at=1000)
    sweeper.sweep(session_exists=lambda s: True, now=2000)
    assert unlinked == ["/run/autonomy-secrets/oldsess/cred"]
    assert destroyed == []   # legacy path uses unlink, not the container helper
    assert vault_audit.get("r")["shred_reason"] == "expired"



def test_a_capability_held_release_is_destroyed_when_its_session_is_gone_or_ends(
        tmp_path, monkeypatch):
    from tools.dashboard.plugins.browser import grants

    monkeypatch.setattr(grants, "ROOT", tmp_path / "grants")
    for session in ("auto-gone", "auto-live", "auto-ended"):
        grants.deliver(session, "STOREADDR", "ab" * 32)
        _record(f"r-{session}", session,
                host_path=f"capability:browser:{session}:STOREADDR",
                container_path="capability:browser")
    sweeper.sweep(session_exists=lambda s: s != "auto-gone", now=10)
    assert grants.held("auto-gone", "STOREADDR") is None
    assert grants.held("auto-live", "STOREADDR") == "ab" * 32
    sweeper.on_session_end("auto-ended", now=20)
    assert grants.held("auto-ended", "STOREADDR") is None
    assert grants.held("auto-live", "STOREADDR") == "ab" * 32


# ── many rows (2026-12-25: 30,536 open ones held up a start for hours) ─────


def _many(count, session="ended", *, expires_at=None, name="cred", first=0):
    """*count* releases as they lie in the store, written in one go."""
    import json

    from tools.graph import settings_ops

    _record(f"{session}-{first:06d}", session, expires_at=expires_at,
            container_path=f"/run/secrets/{name}", host_path=f"container-ns:{session}:/run/secrets/{name}")
    db = settings_ops._open("machine", vault_audit.VAULT_AUDIT_SET_ID)
    try:
        row = dict(db.conn.execute("SELECT * FROM settings WHERE key = ?", (f"{session}-{first:06d}",)).fetchone())
        assert json.loads(row["payload"])["session"] == session
        db.conn.executemany(
            f"INSERT INTO settings({', '.join(row)}) VALUES({', '.join('?' * len(row))})",
            [tuple({**row, "id": f"{session}-{n}", "key": f"{session}-{n:06d}"}.values())
             for n in range(first + 1, first + count)])
        db.conn.commit()
    finally:
        db.close()


def _until_nothing_is_left(one_pass, session_exists, now=None):
    passes = []
    while not passes or passes[-1].get("more"):
        passes.append(one_pass(session_exists=session_exists, now=now))
        assert len(passes) < 50
    return passes


def test_thirty_thousand_rows_of_a_session_that_ended_are_closed_in_short_passes(destroyed):
    import time

    _many(30_000)
    began = time.monotonic()
    passes = _until_nothing_is_left(sweeper.reconcile_on_startup, lambda s: False)
    assert sum(p["closed"] for p in passes) == 30_000
    assert max(p["closed"] for p in passes) <= sweeper.PASS_CLOSES
    assert vault_audit.outstanding() == [] and destroyed == []
    assert vault_audit.get("ended-029999")["shred_reason"] == "orphaned"
    assert time.monotonic() - began < 120        # some seconds; one a second would be eight hours


def test_what_is_overdue_goes_before_many_rows_of_mere_bookkeeping(destroyed, monkeypatch):
    monkeypatch.setattr(sweeper, "PASS_CLOSES", 100)
    _many(300)
    _record("urgent", "live", host_path="container-ns:live:/run/secrets/key",
            container_path="/run/secrets/key", expires_at=1000)
    first = sweeper.sweep(session_exists=lambda s: s == "live", now=2000)
    assert destroyed == [("live", "key")] and first["more"]
    assert vault_audit.get("urgent")["shred_reason"] == "expired"


def test_one_file_released_many_times_is_destroyed_once_and_a_gone_session_asks_nobody(destroyed):
    _many(400, "live", expires_at=1000)
    _many(400, "ended", expires_at=1000)
    out = sweeper.sweep(session_exists=lambda s: s == "live", now=2000)
    assert destroyed == [("live", "cred")]
    assert out == {"destroyed": 1, "closed": 800}
    assert vault_audit.get("ended-000007")["shred_reason"] == "expired"


def test_a_file_that_cant_be_destroyed_stays_open_and_keeps_no_other_waiting(monkeypatch):
    tried = []

    def destroy(container, filename, **kw):
        tried.append(container)
        if container.startswith("bad"):
            raise OSError("no")

    monkeypatch.setattr("agents.secret_ramfs.destroy_secret_file", destroy)
    monkeypatch.setattr(sweeper, "PASS_DESTROYS", 2)
    monkeypatch.setattr(sweeper, "_failed", set())
    for n, session in enumerate(("bad1", "bad2", "good")):
        _record(session, session, host_path=f"container-ns:{session}:/run/secrets/cred", expires_at=1000 + n)
    assert "more" not in sweeper.sweep(session_exists=lambda s: True, now=5000)     # not at once again
    sweeper.sweep(session_exists=lambda s: True, now=5000)
    assert tried[:3] == ["bad1", "bad2", "good"]
    assert [rec["id"] for rec in vault_audit.outstanding()] == ["bad1", "bad2"]


def test_grants_of_a_gone_session_go_while_the_answer_is_fresh_and_never_on_an_old_one(tmp_path, monkeypatch):
    """An overdue file whose host never answers: destroying it takes long in
    every pass. Meanwhile the session may start again, with a new grant of the
    same name; and one that is gone may not keep its grant for that."""
    from tools.dashboard.plugins.browser import grants

    there = tmp_path / "grants" / "back" / "login"

    def no_answer(container, filename, **kw):
        grants.deliver("back", "login", "new")          # it started again just now
        raise OSError("no answer")

    monkeypatch.setattr("agents.secret_ramfs.destroy_secret_file", no_answer)
    monkeypatch.setattr(sweeper, "_failed", set())
    monkeypatch.setattr(grants, "ROOT", tmp_path / "grants")
    grants.deliver("back", "login", "old")
    _record("grant", "back", host_path="capability:browser:back:login", container_path="capability:browser")
    _record("due", "live", host_path="container-ns:live:/run/secrets/cred", expires_at=1000)

    monkeypatch.setattr(sweeper, "LIVENESS_HOLDS_S", -1.0)          # listing the rows took long already
    sweeper.sweep(session_exists=lambda s: s == "live", now=2000)
    assert there.exists() and vault_audit.get("grant")["shredded_at"] is None

    grants.deliver("back", "login", "old")
    monkeypatch.setattr(sweeper, "LIVENESS_HOLDS_S", 5.0)
    sweeper.sweep(session_exists=lambda s: s == "live", now=2000)
    assert vault_audit.get("grant")["shred_reason"] == "orphaned"
    assert there.read_text() == "new"
    assert vault_audit.get("due")["shredded_at"] is None


def test_the_end_of_a_session_closes_its_many_rows_and_no_other(destroyed):
    _many(2_000, "ending")
    _many(3, "other")
    assert sweeper.on_session_end("ending", now=5) == {"closed": 2_000}
    assert {rec["session"] for rec in vault_audit.outstanding()} == {"other"}


def test_a_new_installation_has_nothing_to_close():
    assert vault_audit.outstanding() == [] and vault_audit.get("none") is None
    assert sweeper.sweep(session_exists=lambda s: False) == {"destroyed": 0, "closed": 0}


_OTHER_WORKER = """
import sys
from tools.dashboard.dao import vault_audit
ids = [f"ended-{n:06d}" for n in range(3000)]
print("ready", flush=True); sys.stdin.readline()
print(vault_audit.close(ids, reason=sys.argv[1], now=int(sys.argv[2])))
"""


def test_two_workers_side_by_side_close_each_release_once(destroyed):
    import subprocess
    import sys

    _many(3_000)
    root = Path(__file__).resolve().parents[3]
    both = [subprocess.Popen([sys.executable, "-c", _OTHER_WORKER, *how], cwd=root, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            for how in (("orphaned", "11"), ("session_end", "22"))]
    for worker in both:
        assert worker.stdout.readline() == "ready\n"
    for worker in both:
        worker.stdin.write("go\n"); worker.stdin.flush()
    said = [int(worker.communicate(timeout=60)[0]) for worker in both]
    assert sum(said) == 3_000 and vault_audit.outstanding() == []
    whose = [(rec["shred_reason"], rec["shredded_at"]) for rec in map(vault_audit.get, ("ended-000000", "ended-002999"))]
    assert set(whose) <= {("orphaned", 11), ("session_end", 22)}


def test_a_release_is_recorded_once_and_never_over_another():
    _record("r", "s", host_path="container-ns:s:/run/secrets/cred", now=1)
    vault_audit.mark_shredded("r", reason="session_end", now=7)
    with pytest.raises(vault_audit.VaultAuditStoreError, match="already recorded"):
        _record("r", "s", host_path="container-ns:s:/run/secrets/cred", now=9)
    assert vault_audit.get("r")["shredded_at"] == 7
