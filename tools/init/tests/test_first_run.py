"""First-run initialization tests (bead auto-q1fsp, H3).

All against throwaway tmp roots — nothing here reads or writes this
checkout's real ``data/`` tree, and nothing assumes pre-existing
content (the empty deployment IS the fixture).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess

import pytest

from tools.init.first_run import CREATED, EXISTS, SKIPPED, initialize


@pytest.fixture(autouse=True)
def _clean_first_org_env(monkeypatch):
    """Tests control first-org naming explicitly; shield from session env.

    These tests are hermetic on a per-test ``tmp_path`` deployment root, but
    ``resolve_store`` precedence is store-env → ambient ``AUTONOMY_DATA_ROOT``
    → the ``root`` argument, so any leaked store/ambient env silently outranks
    the root and sends org/TLS/store writes elsewhere. A dashboard test sharing
    this xdist worker sets ``AUTONOMY_ORGS_DIR`` (and the other store envs)
    process-globally at conftest import time; clear the ambient root and every
    store env here so this deployment's ``tmp_path`` root is authoritative.
    """
    monkeypatch.delenv("AUTONOMY_FIRST_ORG", raising=False)
    monkeypatch.delenv("AUTONOMY_FIRST_ORG_NAME", raising=False)
    from tools.data_paths import DATA_ROOT_ENV, STORE_MANIFEST
    monkeypatch.delenv(DATA_ROOT_ENV, raising=False)
    for store in STORE_MANIFEST:
        if store.env:
            monkeypatch.delenv(store.env, raising=False)


def _tables(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    finally:
        conn.close()


def test_initialize_creates_empty_deployment(tmp_path):
    report = initialize(
        tmp_path, first_org="acme", first_org_name="Acme Corp", tls=False,
    )

    data = tmp_path / "data"
    for rel in ("", "orgs", "agent-runs", "session-traces"):
        assert (data / rel).is_dir()

    # The obsolete single-DB store is never provisioned.
    assert not (data / "graph.db").exists()

    # Org DBs: operator-named first org + personal, each with its
    # bootstrap row and identity Setting.
    from tools.graph import org_ops

    orgs = {
        o.slug: o for o in org_ops.list_orgs(root=data / "orgs")
    }
    assert set(orgs) == {"acme", "personal"}
    assert orgs["acme"].type == "shared"
    assert orgs["personal"].type == "personal"

    conn = sqlite3.connect(str(data / "orgs" / "acme.db"))
    try:
        payload = json.loads(
            conn.execute(
                "SELECT payload FROM settings WHERE set_id='autonomy.org'"
            ).fetchone()[0]
        )
    finally:
        conn.close()
    assert payload["name"] == "Acme Corp"

    # Operational DBs exist and are schema'd.
    for filename in (
        "dashboard.db", "auth.db", "dispatch.db",
        "approval_requests.db", "commit_workflow.db",
    ):
        assert (data / filename).exists(), filename
        assert _tables(data / filename), f"{filename} has no tables"

    # Everything except TLS (disabled) actually happened.
    actions = {s.name: s.action for s in report.steps}
    assert actions["tls"] == SKIPPED
    skipped_by_design = {"tls"}
    assert all(
        a == CREATED for n, a in actions.items() if n not in skipped_by_design
    ), actions
    assert report.changed


def test_second_run_is_noop(tmp_path):
    initialize(tmp_path, first_org="acme", tls=False)
    second = initialize(tmp_path, first_org="acme", tls=False)

    assert not second.changed
    for step in second.steps:
        assert step.action in (EXISTS, SKIPPED), (step.name, step.action)

    # Idempotency in the data too: exactly one orgs row, no duplicate
    # allowlist Setting.
    conn = sqlite3.connect(str(tmp_path / "data" / "personal.db"))
    try:
        (n_orgs,) = conn.execute("SELECT COUNT(*) FROM orgs").fetchone()
        (n_allow,) = conn.execute(
            "SELECT COUNT(*) FROM settings "
            "WHERE set_id='autonomy.org.bootstrap-allowlist'"
        ).fetchone()
    finally:
        conn.close()
    assert n_orgs == 1
    assert n_allow == 1


def test_zero_content_search_is_empty_not_error(tmp_path):
    initialize(tmp_path, first_org="acme", tls=False)
    from tools.graph.db import GraphDB

    for db_path in (
        tmp_path / "data" / "graph.db",
        tmp_path / "data" / "orgs" / "acme.db",
    ):
        db = GraphDB(db_path)
        try:
            assert db.search("anything") == []
        finally:
            db.close()


def test_bootstrap_allowlist_setting_seeded_and_valid(tmp_path):
    initialize(tmp_path, first_org="acme", tls=False)

    conn = sqlite3.connect(str(tmp_path / "data" / "personal.db"))
    try:
        row = conn.execute(
            "SELECT key, schema_revision, payload FROM settings "
            "WHERE set_id='autonomy.org.bootstrap-allowlist'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, "bootstrap allowlist Setting missing"
    key, revision, payload_str = row
    assert key == "autonomy"
    payload = json.loads(payload_str)

    from tools.graph import schemas

    schemas.validate_payload(
        "autonomy.org.bootstrap-allowlist", revision, payload,
    )
    # Mirrors the committed YAML, content-free (id prefixes only).
    assert payload["version"] >= 1
    assert payload["canonical"] and payload["published"]


def test_first_org_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_FIRST_ORG", "widgets")
    initialize(tmp_path, tls=False)
    assert (tmp_path / "data" / "orgs" / "widgets.db").exists()
    assert not (tmp_path / "data" / "orgs" / "autonomy.db").exists()


def test_startup_bootstrap_respects_operator_named_org(tmp_path):
    """Dashboard startup (no arg, no env) must not manufacture a default
    'autonomy' org next to one the operator already created via init."""
    initialize(tmp_path, first_org="acme", tls=False)
    from tools.graph import org_ops

    orgs = org_ops.ensure_bootstrap_orgs(root=tmp_path / "data" / "orgs")
    assert {o.slug for o in orgs} == {"acme", "personal"}
    assert not (tmp_path / "data" / "orgs" / "autonomy.db").exists()


def test_no_first_org_named_creates_no_shared_org(tmp_path):
    # No AUTONOMY_FIRST_ORG: first run creates no shared organization. The
    # operator creates or joins one in onboarding, or has none
    # (graph://5f2f5a49-00d D7).
    initialize(tmp_path, tls=False)
    assert not list((tmp_path / "data" / "orgs").glob("*.db"))
    assert (tmp_path / "data" / "personal.db").exists()


def test_invalid_first_org_slug_rejected(tmp_path):
    from tools.graph.org_ops import OrgError

    with pytest.raises(OrgError):
        initialize(tmp_path, first_org="../evil", tls=False)


def test_first_run_follows_nobody(tmp_path):
    """Autonomy's guides come with the software (tools/graph/platform_guides.py)."""
    report = initialize(tmp_path, tls=False)
    conn = sqlite3.connect(str(tmp_path / "data" / "personal.db"))
    try:
        assert conn.execute("SELECT key FROM settings WHERE set_id = 'autonomy.org.follow'").fetchall() == []
    finally:
        conn.close()
    assert not [step for step in report.steps if "follow" in step.name]


@pytest.mark.skipif(
    shutil.which("openssl") is None, reason="openssl not installed"
)
def test_tls_selfsigned_generation(tmp_path):
    report = initialize(tmp_path, first_org="acme", tls_domain="unit.test")
    actions = {s.name: s.action for s in report.steps}
    assert actions["tls"] == CREATED

    crt = tmp_path / "data" / "tls.crt"
    key = tmp_path / "data" / "tls.key"
    assert crt.exists() and key.exists()
    assert (key.stat().st_mode & 0o777) == 0o600

    subject = subprocess.run(
        ["openssl", "x509", "-in", str(crt), "-noout", "-subject"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert "unit.test" in subject

    from tools.dashboard import tls_certificate
    assert tls_certificate.read_certificate(crt).own is True      # the mark is really in it

    # Second run leaves the pair untouched.
    before = crt.read_bytes()
    second = initialize(tmp_path, first_org="acme", tls_domain="unit.test")
    assert {s.action for s in second.steps if s.name == "tls"} == {EXISTS}
    assert crt.read_bytes() == before


from tools.dashboard.tls_certificate import OWN_ORGANIZATION  # noqa: E402


def _pair(data, days, *, names="DNS:localhost,DNS:box", issuer=None, ours=True):
    """A certificate that runs *days* more, signed by itself or by another."""
    data.mkdir(exist_ok=True)
    crt, key = data / "tls.crt", data / "tls.key"
    sign = [] if issuer is None else ["-CA", str(issuer / "tls.crt"), "-CAkey", str(issuer / "tls.key")]
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-sha256", "-days", str(days), "-nodes", "-keyout", str(key), "-out", str(crt),
                    "-subj", f"/O={OWN_ORGANIZATION}/CN=box" if ours else "/CN=box", "-addext", f"subjectAltName={names}", *sign], capture_output=True, check=True)
    return crt.read_bytes(), key.read_bytes()


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
@pytest.mark.parametrize("days,theirs,renews", [(20, "", True), (1, "", True), (30, "", False), (5, "issued", False), (5, "homemade", False)])
def test_a_start_renews_the_certificate_made_here_in_time(tmp_path, days, theirs, renews):
    """One that somebody put there is never touched, however soon it runs out."""
    data = tmp_path / "data"
    if theirs == "issued":
        _pair(tmp_path / "ca", 400, ours=False)
    before = _pair(data, days, **{"": {}, "homemade": {"ours": False},             # self-signed, for localhost, as every guide has it
                                  "issued": {"ours": False, "names": "DNS:box.tail1.ts.net", "issuer": tmp_path / "ca"}}[theirs])
    report = initialize(tmp_path, first_org="acme")
    assert {s.name: s.action for s in report.steps}["tls"] == (CREATED if renews else EXISTS)
    after = ((data / "tls.crt").read_bytes(), (data / "tls.key").read_bytes())
    assert (after[0] != before[0] and after[1] != before[1]) if renews else after == before
    pub = lambda *a: subprocess.run(["openssl", *a], capture_output=True, check=True).stdout  # noqa: E731
    assert pub("x509", "-in", str(data / "tls.crt"), "-noout", "-pubkey") == pub("pkey", "-in", str(data / "tls.key"), "-pubout")
    assert (data / "tls.key").stat().st_mode & 0o777 == 0o600 or not renews
    assert not list(data.glob("*.new"))


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
def test_a_renewal_that_fails_leaves_the_pair_that_is_served(tmp_path, monkeypatch):
    before = _pair(tmp_path / "data", 3)
    from tools.init import first_run
    monkeypatch.setattr(first_run.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no"))
    report = first_run.InitReport(str(tmp_path))
    first_run._init_tls(tmp_path / "data", report, domain=None)
    assert ((tmp_path / "data" / "tls.crt").read_bytes(), (tmp_path / "data" / "tls.key").read_bytes()) == before


@pytest.mark.skipif(
    shutil.which("openssl") is None, reason="openssl not installed"
)
def test_tls_half_pair_left_alone(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "tls.crt").write_text("not really a cert")
    report = initialize(tmp_path, first_org="acme")
    actions = {s.name: s.action for s in report.steps}
    assert actions["tls"] == SKIPPED
    assert not (tmp_path / "data" / "tls.key").exists()
    assert (tmp_path / "data" / "tls.crt").read_text() == "not really a cert"
