"""CLI tests for ``graph org`` subcommand group.

Spec: graph://d970d946-f95.

Covers parser dispatch + functional create/list/show/rename/remove flows
against a real on-disk org root (redirected via ``AUTONOMY_ORGS_DIR``).
"""

from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout, redirect_stderr

import pytest

from tools.graph import cli, org_ops, schemas
from tools.graph.schemas.registry import SCHEMAS, UPCONVERTERS


@pytest.fixture(autouse=True)
def _isolate_schema_registry():
    schemas_snap = dict(SCHEMAS)
    upcon_snap = dict(UPCONVERTERS)
    try:
        yield
    finally:
        SCHEMAS.clear()
        SCHEMAS.update(schemas_snap)
        UPCONVERTERS.clear()
        UPCONVERTERS.update(upcon_snap)


@pytest.fixture
def stub_org_schema():
    """Register a permissive ``autonomy.org#1`` stub for CLI tests.

    Auto-registration via ``__init_subclass__`` collides with the
    production class; drop it first. The autouse ``_isolate_registry``
    fixture restores production after the test.
    """
    from tools.graph.schemas.registry import unregister_schema
    unregister_schema("autonomy.org", 1)

    class OrgV1(schemas.SettingSchema):
        set_id = "autonomy.org"
        schema_revision = 1

    return OrgV1


@pytest.fixture
def orgs_root(tmp_path, monkeypatch):
    root = tmp_path / "data" / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_API", raising=False)
    # No GRAPH_DB pin: explicit-org settings resolution must route to the
    # per-org tree — a pin silently swallows those writes (73bad14e) and,
    # under the fail-loud resolver, conflicts. delenv guards ambient leaks.
    monkeypatch.delenv("GRAPH_DB", raising=False)
    # Every machine holds its operator's personal store.
    from tools.graph.db import GraphDB
    root.mkdir(parents=True)
    GraphDB.create_org_db("personal", type_="personal", path=root.parent / "personal.db").close()
    return root


def _make(slug: str, *, type_: str = "shared", identity: str | None = None) -> None:
    """An org store for the list/show/rename/remove commands. Creation itself
    is the org_create approval (tests/test_org_cmd_create.py); these commands
    act on whatever store exists."""
    payload = json.loads(open(identity).read()) if identity else None
    org_ops.create_org(slug, type_=type_, identity_payload=payload)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    rc = 0
    saved_argv = sys.argv
    sys.argv = ["graph"] + argv
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main()
            except SystemExit as e:
                rc = int(e.code) if e.code is not None else 0
    finally:
        sys.argv = saved_argv
    return rc, out.getvalue(), err.getvalue()


# ── parser sanity ──────────────────────────────────────────


def test_org_list_fresh_tree_shows_only_personal(orgs_root):
    """A fresh machine lists exactly its personal store and no shared orgs."""
    rc, out, _ = _run_cli(["org", "list"])
    assert rc == 0
    lines = [l for l in out.splitlines() if l.strip() and not set(l) <= set("─ ")]
    body = [l for l in lines if not l.startswith("SLUG")]
    assert len(body) == 1 and body[0].startswith("personal"), out


def test_org_show_missing_slug_errors(orgs_root):
    rc, _, _ = _run_cli(["org", "show"])
    assert rc != 0


def test_org_create_requires_slug(orgs_root):
    rc, _, _ = _run_cli(["org", "create"])
    assert rc != 0


# ── list / show ─────────────────────────────────────────


def test_list_shows_org(orgs_root, stub_org_schema):
    _make("anchore")
    rc, out, _ = _run_cli(["org", "list"])
    assert rc == 0
    assert "anchore" in out


def test_show_org_without_identity(orgs_root, stub_org_schema):
    _make("anchore")
    rc, out, err = _run_cli(["org", "show", "anchore"])
    assert rc == 0, err
    detail = json.loads(out)
    assert detail["org"]["slug"] == "anchore"
    assert detail["org"]["type"] == "shared"
    assert detail["identity"] is None


def test_show_org_with_identity(orgs_root, stub_org_schema, tmp_path):
    payload_file = tmp_path / "id.json"
    payload_file.write_text(json.dumps({
        "name": "Anchore",
        "byline": "Security platform",
        "color": "#2D7DD2",
        "favicon": "/static/orgs/anchore.png",
        "type": "shared",
    }))
    _make("anchore", identity=str(payload_file))
    rc, out, err = _run_cli(["org", "show", "anchore"])
    assert rc == 0, err
    detail = json.loads(out)
    assert detail["identity"] is not None
    assert detail["identity"]["payload"]["name"] == "Anchore"
    assert detail["identity"]["publication_state"] == "canonical"


def test_show_org_returns_the_resolvers_row_not_the_newest(orgs_root, stub_org_schema, tmp_path):
    """A joiner's machine holds the founder's SIGNED identity row, which keeps
    its founding created_at when the charter is edited, and its own newer
    UNSIGNED seed at the same key (auto-v7xu9). show_org returns the row the
    settings resolver ranks first, the signed one, not the newest."""
    import sqlite3

    payload_file = tmp_path / "seed.json"
    payload_file.write_text(json.dumps({"name": "Anchore"}))
    _make("anchore", identity=str(payload_file))      # the joiner's unsigned seed
    db = sqlite3.connect(orgs_root / "anchore.db")
    seed = db.execute("SELECT schema_revision, created_at FROM settings "
                      "WHERE set_id='autonomy.org' AND key='anchore'").fetchone()
    db.execute(
        "INSERT INTO settings(id, set_id, schema_revision, key, payload, publication_state, "
        "created_at, updated_at, signed_at, signing_key, signature, terminal_persona) "
        "VALUES('founder-row', 'autonomy.org', ?, 'anchore', ?, 'canonical', "
        "'2000-01-01T00:00:00Z', ?, ?, ?, ?, ?)",
        (seed[0], json.dumps({"name": "Anchore", "byline": "Synced from the founder"}), seed[1],
         1_700_000_000_000, "ab" * 32, "cd" * 64, "ef" * 32))
    db.commit()
    db.close()

    detail = org_ops.show_org("anchore")
    assert detail["identity"]["id"] == "founder-row"
    assert detail["identity"]["payload"]["byline"] == "Synced from the founder"


# ── remove ────────────────────────────────────────────────


@pytest.fixture
def dashboard(monkeypatch):
    """`graph org remove` is the dashboard's DELETE /api/orgs/<slug>
    (auto-epr2e): only the dashboard knows whether the org's channel is
    armed. The CLI's transport (link_cmd._api_request) is pointed at the real
    route in-process, which runs the real org_ops on this test's tree; the
    caller is a global (host-local) bearer."""
    import urllib.error

    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.responses import JSONResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, server, unlock_routes
    from tools.graph import link_cmd

    def authenticate(request):
        if request.headers.get("authorization") == "Bearer local":
            return ("host-local", None), None
        return None, JSONResponse({"error": "invalid bearer"}, status_code=401)

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    app = Starlette(
        routes=[Route("/api/orgs/{slug}", server.api_orgs_delete, methods=["DELETE"])],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=authenticate,
                               verify_cookie=lambda _v: None, cookie_name="unused")],
    )
    calls = []
    with TestClient(app) as client:
        def transport(method, path, **_):
            calls.append((method, path))
            response = client.request(method, path, headers={"Authorization": "Bearer local"})
            if response.status_code >= 400:
                raise urllib.error.HTTPError(path, response.status_code, "refused", {},
                                             io.BytesIO(response.content))
            return response.json()

        monkeypatch.setattr(link_cmd, "_api_request", transport)
        yield calls


def test_remove_unreferenced(orgs_root, stub_org_schema, dashboard):
    _make("anchore")
    rc, out, err = _run_cli(["org", "remove", "anchore"])
    assert rc == 0, err
    assert not (orgs_root / "anchore.db").exists()
    assert dashboard == [("DELETE", "/api/orgs/anchore")]


def test_remove_missing_errors(orgs_root, dashboard):
    rc, _, err = _run_cli(["org", "remove", "ghost"])
    assert rc != 0
    assert "not found" in err.lower()


def test_remove_refuses_when_referenced(orgs_root, stub_org_schema, dashboard):
    """Settings keyed by the org's slug in a peer DB block removal."""
    _make("anchore")
    # Insert a Setting in personal.db keyed by 'anchore' to simulate
    # an operator override referencing the anchore org.
    import sqlite3
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    conn.execute(
        "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
        "publication_state, created_at, updated_at) "
        "VALUES('s1','autonomy.org.identity-override',1,'anchore',"
        "'{\"name\": \"My Anchore\"}','canonical','t','t')"
    )
    conn.commit()
    conn.close()

    rc, _, err = _run_cli(["org", "remove", "anchore"])
    assert rc != 0
    assert "reference" in err.lower()
    assert (orgs_root / "anchore.db").exists()


def test_remove_force_overrides_references(orgs_root, stub_org_schema, dashboard):
    _make("anchore")
    import sqlite3
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    conn.execute(
        "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
        "publication_state, created_at, updated_at) "
        "VALUES('s1','autonomy.org.identity-override',1,'anchore',"
        "'{}','canonical','t','t')"
    )
    conn.commit()
    conn.close()
    rc, out, err = _run_cli(["org", "remove", "anchore", "--force"])
    assert rc == 0, err
    assert not (orgs_root / "anchore.db").exists()
    assert dashboard == [("DELETE", "/api/orgs/anchore?force=1")]


# ── rename ────────────────────────────────────────────────


@pytest.mark.parametrize("slug, new", [("anchore", "anchore-prod"), ("ghost", "specter")])
def test_rename_refuses_before_it_touches_anything(orgs_root, stub_org_schema, slug, new):
    """It left a store that opened under neither name (auto-thfv9)."""
    _make("anchore")
    held = (orgs_root / "anchore.db").read_bytes()
    rc, out, err = _run_cli(["org", "rename", slug, new])
    assert rc == 2 and out == "" and "can't be renamed" in err and err.count("\n") == 1
    assert (orgs_root / "anchore.db").read_bytes() == held
    assert [f.name for f in orgs_root.glob("*.db")] == ["anchore.db"]


# What the repair of auto-thfv9 has to keep.


def test_rename_moves_file_and_preserves_uuid(orgs_root, stub_org_schema):
    _make("anchore")
    before = org_ops.get_org("anchore")
    org_ops.rename_org("anchore", "anchore-prod")
    assert not (orgs_root / "anchore.db").exists()
    assert (orgs_root / "anchore-prod.db").exists()
    after = org_ops.get_org("anchore-prod")
    assert after is not None
    assert after.id == before.id


def test_rename_rewrites_identity_setting_key(orgs_root, stub_org_schema, tmp_path):
    payload_file = tmp_path / "id.json"
    payload_file.write_text(json.dumps({"name": "Anchore", "type": "shared"}))
    _make("anchore", identity=str(payload_file))
    org_ops.rename_org("anchore", "anchore-prod")
    detail = json.loads(_run_cli(["org", "show", "anchore-prod"])[1])
    assert detail["identity"] is not None
    assert detail["identity"]["key"] == "anchore-prod"
    # Payload retains the human-friendly display name; only structural
    # references (key + payload.org) get rewritten.
    assert detail["identity"]["payload"]["name"] == "Anchore"


def test_rename_to_existing_slug_errors(orgs_root, stub_org_schema):
    _make("anchore")
    _make("anchore-prod")
    with pytest.raises(org_ops.OrgExistsError):
        org_ops.rename_org("anchore", "anchore-prod")


def test_rename_missing_source_errors(orgs_root):
    with pytest.raises(org_ops.OrgNotFoundError):
        org_ops.rename_org("ghost", "specter")
