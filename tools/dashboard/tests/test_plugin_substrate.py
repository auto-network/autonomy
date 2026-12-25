"""L1 unit tests for the dashboard plugin substrate.

Covers manifest validation, plugin discovery, Setting-driven enable
filtering, and entrypoint resolution. See bead auto-a79f6 + design note
graph://f77a5415-04f.
"""
from __future__ import annotations

import logging
import json
import sys
import textwrap
from pathlib import Path

import pytest
from starlette.routing import Route

from tools.dashboard.plugin_api import loader
from tools.dashboard.plugin_api.manifest import PluginManifest
from tools.dashboard.plugin_api.schema import PLUGIN_OWNED_SETTING_SET_ID, PLUGIN_TOGGLE_ORG
from tools.graph import ops as graph_ops
from tools.graph import org_ops


# ── Test fixtures: routes used as entrypoint targets ─────────────────


async def _fake_handler(request):  # pragma: no cover — never called
    from starlette.responses import JSONResponse
    return JSONResponse({})


_FAKE_ROUTES = [Route("/api/_test_plugin/ping", _fake_handler)]


def _fake_badge_counter() -> int:  # pragma: no cover — never called
    return 0


def _fake_session_contributions(session_ids, request):  # pragma: no cover
    return {session_id: [] for session_id in session_ids}


# ── Helpers ──────────────────────────────────────────────────────────


_MIN_MANIFEST_FIELDS = {
    "id": "foo",
    "api_version": 1,
    "org": "autonomy",
    "paths": ["/foo"],
    "assets": {"template": "page.html", "script": "page.js"},
    "nav": {"label": "Foo"},
    "frontend": {"alpine_root": "fooPage"},
}


def _min_manifest_yaml(plugin_id: str = "foo", org: str = "autonomy") -> str:
    return textwrap.dedent(f"""
        id: {plugin_id}
        api_version: 1
        org: {org}
        paths:
          - /{plugin_id}
        assets:
          template: page.html
          script: page.js
        nav:
          label: {plugin_id.capitalize()}
        frontend:
          alpine_root: {plugin_id}Page
    """).lstrip()


def test_manifest_accepts_a_strict_capability_projection_link():
    payload = {
        **_MIN_MANIFEST_FIELDS,
        "capability": {
            "contract": "test_execution",
            "implementation": "autonomy/agent-test",
        },
    }
    manifest = PluginManifest.model_validate(payload)
    assert manifest.capability.contract == "test_execution"
    assert manifest.capability.implementation == "autonomy/agent-test"


def test_manifest_supports_contextual_identity_menu_navigation():
    manifest = PluginManifest.model_validate({
        **_MIN_MANIFEST_FIELDS,
        "nav": {
            "label": "Machines",
            "sidebar": False,
            "identity_menu": True,
            "identity_detail": "Personal fleet",
        },
    })
    assert manifest.nav.sidebar is False
    assert manifest.nav.identity_menu is True
    assert manifest.nav.identity_detail == "Personal fleet"


def test_manifest_navigation_defaults_to_sidebar_only():
    manifest = PluginManifest.model_validate(_MIN_MANIFEST_FIELDS)
    assert manifest.nav.sidebar is True
    assert manifest.nav.identity_menu is False
    assert manifest.nav.identity_detail is None


def test_manifest_voice_capabilities_are_explicit_and_default_off():
    ordinary = PluginManifest.model_validate(_MIN_MANIFEST_FIELDS)
    assert ordinary.frontend.voice.live_transcript is False
    assert ordinary.frontend.voice.replace_caption is False
    assert ordinary.frontend.voice.replace_controls is False

    voice_plugin = PluginManifest.model_validate({
        **_MIN_MANIFEST_FIELDS,
        "frontend": {
            "alpine_root": "fooPage",
            "voice": {
                "live_transcript": True,
                "replace_caption": True,
                "replace_controls": True,
            },
        },
    })
    assert voice_plugin.frontend.voice.live_transcript is True
    assert voice_plugin.frontend.voice.replace_caption is True
    assert voice_plugin.frontend.voice.replace_controls is True


def _write_plugin(plugins_dir: Path, dir_name: str, manifest_yaml: str) -> Path:
    pdir = plugins_dir / dir_name
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "plugin.yaml").write_text(manifest_yaml)
    (pdir / "page.html").write_text(
        '<div x-data="fooPage()" data-testid="foo-fragment-root">x</div>'
    )
    (pdir / "page.js").write_text(
        "Alpine.data('fooPage', () => ({ init() {} }));"
    )
    return pdir


def _write_setting_plugin(
    plugins_dir: Path,
    *,
    payload: dict,
    plugin_id: str = "settingplug",
) -> Path:
    yaml = _min_manifest_yaml(plugin_id) + textwrap.dedent("""
        settings:
          - set_id: dashboard.agent-actions
            schema_revision: 2
            key: design.refresh-preview
            state: curated
            payload_file: agent_actions/refresh_preview.json
            uninstall: deprecate_if_unchanged
    """)
    pdir = _write_plugin(plugins_dir, plugin_id, yaml)
    action_dir = pdir / "agent_actions"
    action_dir.mkdir()
    (action_dir / "refresh_preview.json").write_text(json.dumps(payload))
    return pdir


def _agent_action_payload(label: str = "Refresh Preview & Summary") -> dict:
    return {
        "asset_type": "design",
        "label": label,
        "icon": "wand",
        "model": "claude-haiku-4-5-20251001",
        "prompt_template": "Design: {design[design_id]}\\nRevision: {asset[id]}\\n",
        "estimated_seconds": 30,
        "writes": ["design.thumbnail", "design.description"],
    }


@pytest.fixture
def org_graph(tmp_path, monkeypatch):
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    org_ops.create_org(
        "autonomy",
        type_="shared",
        identity_payload={"name": "Autonomy"},
        root=orgs_dir,
    )
    return orgs_dir


# ── Manifest validation ──────────────────────────────────────────────


def test_manifest_validates_required_fields():
    """PluginManifest rejects manifests missing any required field."""
    PluginManifest.model_validate(_MIN_MANIFEST_FIELDS)

    for key in ("id", "api_version", "org", "paths", "assets", "nav", "frontend"):
        bad = {k: v for k, v in _MIN_MANIFEST_FIELDS.items() if k != key}
        with pytest.raises(Exception):
            PluginManifest.model_validate(bad)

    # Nested required fields under assets / nav / frontend
    bad = {**_MIN_MANIFEST_FIELDS, "assets": {"script": "page.js"}}
    with pytest.raises(Exception):
        PluginManifest.model_validate(bad)
    bad = {**_MIN_MANIFEST_FIELDS, "assets": {"template": "page.html"}}
    with pytest.raises(Exception):
        PluginManifest.model_validate(bad)
    bad = {**_MIN_MANIFEST_FIELDS, "nav": {}}
    with pytest.raises(Exception):
        PluginManifest.model_validate(bad)
    bad = {**_MIN_MANIFEST_FIELDS, "frontend": {}}
    with pytest.raises(Exception):
        PluginManifest.model_validate(bad)


def test_manifest_entrypoints_all_optional():
    """Manifest with entrypoints: {} or omitted validates; each entrypoint
    field is optional independently.
    """
    PluginManifest.model_validate(_MIN_MANIFEST_FIELDS)
    PluginManifest.model_validate({**_MIN_MANIFEST_FIELDS, "entrypoints": {}})
    PluginManifest.model_validate({
        **_MIN_MANIFEST_FIELDS,
        "entrypoints": {"api": "x.y:routes"},
    })
    PluginManifest.model_validate({
        **_MIN_MANIFEST_FIELDS,
        "entrypoints": {"badge_counter": "x.y:count"},
    })
    PluginManifest.model_validate({
        **_MIN_MANIFEST_FIELDS,
        "entrypoints": {"session_contributions": "x.y:contribute"},
    })
    PluginManifest.model_validate({
        **_MIN_MANIFEST_FIELDS,
        "entrypoints": {"schemas": ["x.y:S1", "x.y:S2"]},
    })


# ── Discovery / validation ───────────────────────────────────────────


def test_loader_skips_invalid_yaml(tmp_path, caplog):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    # malformed YAML — colons piled up so PyYAML raises
    bad_dir = plugins_dir / "broken"
    bad_dir.mkdir()
    (bad_dir / "plugin.yaml").write_text("not: valid: yaml: ::: [")
    _write_plugin(plugins_dir, "good", _min_manifest_yaml("good"))

    with caplog.at_level(logging.WARNING):
        discovered = loader.discover(plugins_dir=plugins_dir)

    ids = {d.manifest.id for d in discovered}
    assert "good" in ids
    assert "broken" not in ids
    assert any("broken" in record.getMessage() for record in caplog.records)


def test_loader_skips_unsupported_api_version(tmp_path, caplog):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    bad_yaml = _min_manifest_yaml("bad").replace("api_version: 1", "api_version: 999")
    _write_plugin(plugins_dir, "bad", bad_yaml)
    _write_plugin(plugins_dir, "good", _min_manifest_yaml("good"))

    with caplog.at_level(logging.WARNING):
        discovered = loader.discover(plugins_dir=plugins_dir)

    ids = {d.manifest.id for d in discovered}
    assert ids == {"good"}
    assert any("999" in record.getMessage() or "api_version" in record.getMessage()
               for record in caplog.records)


def test_loader_rejects_duplicate_ids(tmp_path, caplog):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    yaml1 = _min_manifest_yaml("dup")
    yaml2 = _min_manifest_yaml("dup")
    _write_plugin(plugins_dir, "dir-a", yaml1)
    _write_plugin(plugins_dir, "dir-b", yaml2)
    _write_plugin(plugins_dir, "ok", _min_manifest_yaml("ok"))

    with caplog.at_level(logging.WARNING):
        discovered = loader.discover(plugins_dir=plugins_dir)

    ids = {d.manifest.id for d in discovered}
    assert ids == {"ok"}
    assert any("dup" in record.getMessage() for record in caplog.records)


# ── Entrypoint resolution ────────────────────────────────────────────


def test_loader_resolves_entrypoints(tmp_path, monkeypatch):
    """A plugin with entrypoints.api set has its `routes` populated with
    the resolved Route list after load_enabled.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    yaml = _min_manifest_yaml("withapi") + (
        "entrypoints:\n"
        "  api: tools.dashboard.tests.test_plugin_substrate:_FAKE_ROUTES\n"
    )
    _write_plugin(plugins_dir, "withapi", yaml)

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    loaded = loader.load_enabled(plugins_dir=plugins_dir)

    by_id = {p.id: p for p in loaded}
    assert "withapi" in by_id
    # Loader returns the resolved list — same length and Route paths as
    # the entrypoint target. (Object identity check is fragile under
    # pytest-xdist module re-imports.)
    routes = by_id["withapi"].routes
    assert len(routes) == 1
    assert routes[0].path == "/api/_test_plugin/ping"


def test_loader_resolves_session_contribution_callback(tmp_path, monkeypatch):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    yaml = _min_manifest_yaml("sessionplug") + (
        "entrypoints:\n"
        "  session_contributions: "
        "tools.dashboard.tests.test_plugin_substrate:_fake_session_contributions\n"
    )
    _write_plugin(plugins_dir, "sessionplug", yaml)

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    [plugin] = loader.load_enabled(plugins_dir=plugins_dir)

    # Compare the import target rather than object identity: xdist can import
    # the test module twice under different module objects.
    assert plugin.session_contributions.__name__ == _fake_session_contributions.__name__
    assert plugin.session_contributions(["auto-1"], None) == {"auto-1": []}


def test_loader_handles_entrypoint_import_error(tmp_path, monkeypatch, caplog):
    """A manifest pointing at a missing module is downgraded to disabled +
    logged; siblings still load.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    bad_yaml = _min_manifest_yaml("bad") + (
        "entrypoints:\n"
        "  api: this.module.does.not.exist:routes\n"
    )
    _write_plugin(plugins_dir, "bad", bad_yaml)
    _write_plugin(plugins_dir, "good", _min_manifest_yaml("good"))

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    with caplog.at_level(logging.WARNING):
        loaded = loader.load_enabled(plugins_dir=plugins_dir)

    ids = {p.id for p in loaded}
    assert "good" in ids
    assert "bad" not in ids
    assert any("bad" in r.getMessage() or "this.module" in r.getMessage()
               for r in caplog.records)


# ── Enable filtering / bootstrap ─────────────────────────────────────


def test_bootstrap_default_enabled(tmp_path, monkeypatch):
    """A plugin with no `dashboard.plugin#1` row loads as enabled (when
    its directory does NOT start with `_`).
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "foo", _min_manifest_yaml("foo"))

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    assert {p.id for p in loaded} == {"foo"}


def test_setting_disable_excludes_plugin(tmp_path, monkeypatch):
    """`dashboard.plugin#1: {enabled: false}` keyed by plugin id excludes
    the plugin from `load_enabled` output.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "foo", _min_manifest_yaml("foo"))
    _write_plugin(plugins_dir, "bar", _min_manifest_yaml("bar"))

    monkeypatch.setattr(loader, "_read_plugin_settings",
                        lambda org=None: {"foo": {"enabled": False}})
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    assert {p.id for p in loaded} == {"bar"}


def test_plugin_asset_rev_changes_when_page_assets_change(tmp_path, monkeypatch):
    """The `/api/plugins` contract needs a cheap stable token so the SPA can
    reload page assets after live deploys instead of reusing stale JS.
    """
    from tools.dashboard.server import _plugin_asset_rev

    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    pdir = _write_plugin(plugins_dir, "foo", _min_manifest_yaml("foo"))

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    [plugin] = loader.load_enabled(plugins_dir=plugins_dir)
    before = _plugin_asset_rev(plugin)

    page_js = pdir / "page.js"
    page_js.write_text(page_js.read_text() + "\n// rev bump\n")

    after = _plugin_asset_rev(plugin)
    assert before
    assert after
    assert before != after


# An unbound operator with no selected org gets null (the shell's own scope
# applies), never the manifest's org (auto-2v6ay.2).
@pytest.mark.parametrize("caller_org, expected_org", [("anchore", "anchore"), (None, None)])
def test_api_plugins_browser_scope_respects_org_bearer(tmp_path, monkeypatch, caller_org, expected_org):
    import asyncio
    import json
    from starlette.requests import Request
    from tools.dashboard import api_auth, server

    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "slides", _min_manifest_yaml("slides", org="autonomy"))
    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    monkeypatch.setattr(loader, "reconcile_declared_settings", lambda *a, **kw: None)
    monkeypatch.setattr(server, "PLUGIN_REGISTRY", loader.load_enabled(plugins_dir=plugins_dir))
    principal = api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION if caller_org else api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
        subject="viewer", org=caller_org,
    )
    request = Request({
        "type": "http", "method": "GET", "path": "/api/plugins",
        "query_string": b"", "headers": [], "state": {"api_principal": principal},
    })
    response = asyncio.run(server.api_plugins(request))
    assert response.status_code == 200
    assert json.loads(response.body)["plugins"][0]["org"] == expected_org


def test_api_plugins_has_style_reflects_declared_style_asset(tmp_path, monkeypatch):
    """`/api/plugins`'s `has_style` field is what the SPA shell
    (`refreshPlugins()` in app.js) reads to decide whether to inject a
    `<link rel="stylesheet">` for a plugin's `page.css` — until this
    field existed, no plugin's page.css was ever linked into the page
    at all (declared in the manifest, served as a static file, but
    nothing consumed it). Regression coverage for that gap: a plugin
    with no `style` in its manifest must not claim one.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "nostyle", _min_manifest_yaml("nostyle"))

    styled_yaml = _min_manifest_yaml("styled").replace(
        "  script: page.js\n", "  script: page.js\n  style: page.css\n",
    )
    styled_dir = _write_plugin(plugins_dir, "styled", styled_yaml)
    (styled_dir / "page.css").write_text(".styled-plugin { color: red; }")

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    loaded = {p.id: p for p in loader.load_enabled(plugins_dir=plugins_dir)}

    assert bool(loaded["nostyle"].style) is False
    assert bool(loaded["styled"].style) is True


def test_pure_frontend_plugin_loads(tmp_path, monkeypatch):
    """A plugin with no `entrypoints` block loads cleanly; substrate
    registers page+fragment routes only, no API routes appended.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "pure", _min_manifest_yaml("pure"))

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    by_id = {p.id: p for p in loaded}
    assert "pure" in by_id
    assert by_id["pure"].routes == []
    assert by_id["pure"].badge_counter is None
    assert by_id["pure"].session_contributions is None
    assert by_id["pure"].schemas == []


def test_manifest_default_enabled_false_ships_dormant(tmp_path, monkeypatch):
    """``default_enabled: false`` in the manifest disables the plugin
    until an operator flips the dashboard.plugin#1 row, even when the
    directory name doesn't follow the ``_``-prefix sample convention.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    yaml = _min_manifest_yaml("dormant") + "default_enabled: false\n"
    _write_plugin(plugins_dir, "dormant", yaml)
    _write_plugin(plugins_dir, "ordinary", _min_manifest_yaml("ordinary"))

    # No Setting rows → bootstrap defaults run.
    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    ids = {p.id for p in loaded}
    assert ids == {"ordinary"}, (
        f"default_enabled=false plugin should be dormant; got {ids}"
    )

    # An explicit enable flips it on.
    monkeypatch.setattr(
        loader,
        "_read_plugin_settings",
        lambda org=None: {"dormant": {"enabled": True}},
    )
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    ids = {p.id for p in loaded}
    assert ids == {"dormant", "ordinary"}


def test_manifest_default_enabled_true_overrides_underscore_dir(tmp_path, monkeypatch):
    """An ``_``-prefixed directory whose manifest declares
    ``default_enabled: true`` boots enabled — the explicit field wins
    over the directory-name fallback.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    yaml = _min_manifest_yaml("active") + "default_enabled: true\n"
    _write_plugin(plugins_dir, "_active", yaml)

    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    assert {p.id for p in loaded} == {"active"}


# ── Plugin install-org scoping (substrate v1.1) ──────────────────────


def test_manifest_requires_org_field():
    """``PluginManifest`` rejects manifests missing the ``org`` field.

    The manifest's ``org`` declares the install scope — the org-DB
    where the plugin's ``dashboard.plugin#1`` toggle row lives.
    """
    bad = {k: v for k, v in _MIN_MANIFEST_FIELDS.items() if k != "org"}
    with pytest.raises(Exception):
        PluginManifest.model_validate(bad)


def test_loader_reads_every_toggle_from_the_personal_store(tmp_path, monkeypatch):
    """Toggles live in the operator's personal store whatever each manifest
    names (auto-2v6ay.2, ruling a): a manifest org a node lacks failed the
    read every 30 s."""
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "alpha", _min_manifest_yaml("alpha", org="autonomy"))
    _write_plugin(plugins_dir, "bravo", _min_manifest_yaml("bravo", org="anchore"))

    calls: list[str | None] = []

    def fake_read_plugin_settings(org=None):
        calls.append(org)
        if org == "personal":
            return {"alpha": {"enabled": True}, "bravo": {"enabled": False}}
        return {}

    monkeypatch.setattr(loader, "_read_plugin_settings", fake_read_plugin_settings)
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    assert {p.id for p in loaded} == {"alpha"}
    assert set(calls) == {"personal"}


def test_loader_handles_missing_org_db(tmp_path, monkeypatch):
    """Manifest declaring an org with no DB / no rows falls through to
    ``default_enabled`` (existing v1 bootstrap rule).
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "ghost", _min_manifest_yaml("ghost", org="nonexistent"))

    # ``read_set`` against a missing org-DB returns no rows → empty dict.
    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})

    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    # Bootstrap default (dir name does not start with ``_``) → enabled.
    assert {p.id for p in loaded} == {"ghost"}


def test_setting_payload_org_overrides_manifest_org(tmp_path, monkeypatch):
    """Toggle row ``{enabled: true, org: anchore}`` causes
    ``LoadedPlugin.effective_org`` to be ``anchore`` regardless of
    ``manifest.org: autonomy``.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "switched", _min_manifest_yaml("switched", org="autonomy"))

    def fake_settings(org=None):
        if org == "personal":
            return {"switched": {"enabled": True, "org": "anchore"}}
        return {}

    monkeypatch.setattr(loader, "_read_plugin_settings", fake_settings)
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    by_id = {p.id: p for p in loaded}
    assert by_id["switched"].effective_org == "anchore"


def test_setting_without_org_keeps_manifest_org(tmp_path, monkeypatch):
    """Toggle row ``{enabled: true}`` (no ``org`` key) keeps
    ``effective_org = manifest.org``.
    """
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "stable", _min_manifest_yaml("stable", org="autonomy"))

    def fake_settings(org=None):
        if org == "personal":
            return {"stable": {"enabled": True}}
        return {}

    monkeypatch.setattr(loader, "_read_plugin_settings", fake_settings)
    loaded = loader.load_enabled(plugins_dir=plugins_dir)
    by_id = {p.id: p for p in loaded}
    assert by_id["stable"].effective_org == "autonomy"


# ── Plugin-owned graph Settings ─────────────────────────────────────


def test_plugin_declared_setting_installs_and_tracks_owner(tmp_path, org_graph):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_setting_plugin(plugins_dir, payload=_agent_action_payload())

    loaded = loader.load_all(plugins_dir=plugins_dir)
    results = loader.reconcile_declared_settings(loaded)

    assert results[0]["action"] == "installed"
    action = graph_ops.read_set(
        "dashboard.agent-actions",
        org="autonomy",
        peers=[],
    ).to_dict()["design.refresh-preview"]
    assert action.payload["asset_type"] == "design"

    owner = graph_ops.read_set(
        PLUGIN_OWNED_SETTING_SET_ID,
        org="autonomy",
        peers=[],
    ).to_dict()["settingplug:dashboard.agent-actions#2:design.refresh-preview"]
    assert owner.payload["plugin_id"] == "settingplug"
    assert owner.payload["status"] == "managed"
    assert owner.payload["setting_id"] == action.id
    assert owner.payload["installed_payload_hash"]


def test_plugin_declared_setting_update_preserves_ownership(tmp_path, org_graph):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    pdir = _write_setting_plugin(
        plugins_dir,
        payload=_agent_action_payload("Original Primer"),
    )
    loaded = loader.load_all(plugins_dir=plugins_dir)
    loader.reconcile_declared_settings(loaded)

    new_payload = _agent_action_payload("Updated Primer")
    (pdir / "agent_actions" / "refresh_preview.json").write_text(json.dumps(new_payload))
    loaded = loader.load_all(plugins_dir=plugins_dir)
    results = loader.reconcile_declared_settings(loaded)

    assert results[0]["action"] == "updated"
    action = graph_ops.read_set(
        "dashboard.agent-actions",
        org="autonomy",
        peers=[],
    ).to_dict()["design.refresh-preview"]
    assert action.payload["label"] == "Updated Primer"
    owner = graph_ops.read_set(
        PLUGIN_OWNED_SETTING_SET_ID,
        org="autonomy",
        peers=[],
    ).to_dict()["settingplug:dashboard.agent-actions#2:design.refresh-preview"]
    assert owner.payload["status"] == "managed"
    assert owner.payload["plugin_payload_hash"] == owner.payload["installed_payload_hash"]


def test_plugin_declared_setting_drift_is_not_overwritten(tmp_path, org_graph):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    pdir = _write_setting_plugin(
        plugins_dir,
        payload=_agent_action_payload("Plugin Primer"),
    )
    loaded = loader.load_all(plugins_dir=plugins_dir)
    loader.reconcile_declared_settings(loaded)

    operator_payload = _agent_action_payload("Operator Primer")
    graph_ops.upsert_by_key(
        "dashboard.agent-actions",
        2,
        "design.refresh-preview",
        operator_payload,
        state="curated",
        org="autonomy",
    )
    plugin_update = _agent_action_payload("Plugin Update")
    (pdir / "agent_actions" / "refresh_preview.json").write_text(json.dumps(plugin_update))
    loaded = loader.load_all(plugins_dir=plugins_dir)
    results = loader.reconcile_declared_settings(loaded)

    assert results[0]["action"] == "drifted"
    action = graph_ops.read_set(
        "dashboard.agent-actions",
        org="autonomy",
        peers=[],
    ).to_dict()["design.refresh-preview"]
    assert action.payload["label"] == "Operator Primer"
    owner = graph_ops.read_set(
        PLUGIN_OWNED_SETTING_SET_ID,
        org="autonomy",
        peers=[],
    ).to_dict()["settingplug:dashboard.agent-actions#2:design.refresh-preview"]
    assert owner.payload["status"] == "drifted"


def test_plugin_declared_setting_force_overwrites_drift(tmp_path, org_graph):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    pdir = _write_setting_plugin(
        plugins_dir,
        payload=_agent_action_payload("Plugin Primer"),
    )
    loaded = loader.load_all(plugins_dir=plugins_dir)
    loader.reconcile_declared_settings(loaded)

    operator_payload = _agent_action_payload("Operator Primer")
    graph_ops.upsert_by_key(
        "dashboard.agent-actions",
        2,
        "design.refresh-preview",
        operator_payload,
        state="curated",
        org="autonomy",
    )
    plugin_update = _agent_action_payload("Plugin Update")
    (pdir / "agent_actions" / "refresh_preview.json").write_text(json.dumps(plugin_update))
    loaded = loader.load_all(plugins_dir=plugins_dir)
    results = loader.reconcile_declared_settings(loaded, force=True)

    assert results[0]["action"] == "forced"
    action = graph_ops.read_set(
        "dashboard.agent-actions",
        org="autonomy",
        peers=[],
    ).to_dict()["design.refresh-preview"]
    assert action.payload["label"] == "Plugin Update"
    owner = graph_ops.read_set(
        PLUGIN_OWNED_SETTING_SET_ID,
        org="autonomy",
        peers=[],
    ).to_dict()["settingplug:dashboard.agent-actions#2:design.refresh-preview"]
    assert owner.payload["status"] == "managed"
    assert owner.payload["plugin_payload_hash"] == owner.payload["installed_payload_hash"]
    assert owner.payload["current_payload_hash"] == owner.payload["installed_payload_hash"]


def test_plugin_declared_setting_disabled_deprecates_unchanged_row(
    tmp_path,
    org_graph,
):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_setting_plugin(plugins_dir, payload=_agent_action_payload())
    loaded = loader.load_all(plugins_dir=plugins_dir)
    loader.reconcile_declared_settings(loaded)

    # Toggles live in the personal store at a band no wider than curated
    # (auto-2v6ay.2, e5fd45de).
    graph_ops.upsert_by_key(
        "dashboard.plugin",
        1,
        "settingplug",
        {"enabled": False},
        state="curated",
        org=PLUGIN_TOGGLE_ORG,
    )
    results = loader.reconcile_declared_settings(loaded)

    assert results[0]["action"] == "deprecated"
    assert "design.refresh-preview" not in graph_ops.read_set(
        "dashboard.agent-actions",
        org="autonomy",
        peers=[],
    ).to_dict()
    owner = graph_ops.read_set(
        PLUGIN_OWNED_SETTING_SET_ID,
        org="autonomy",
        peers=[],
    ).to_dict()["settingplug:dashboard.agent-actions#2:design.refresh-preview"]
    assert owner.payload["status"] == "uninstalled"


# ── Settings-only plugins (no page) ─────────────────────────────────


_SETTINGS_ONLY_FIELDS = {"id": "rows", "api_version": 1, "org": "personal"}


def test_manifest_accepts_a_settings_only_plugin():
    manifest = PluginManifest.model_validate(_SETTINGS_ONLY_FIELDS)
    assert manifest.has_page is False
    assert manifest.paths == []
    assert manifest.nav is None and manifest.assets is None and manifest.frontend is None


def test_manifest_rejects_a_partial_page():
    for key in ("paths", "assets", "nav", "frontend"):
        bad = {**_SETTINGS_ONLY_FIELDS, key: _MIN_MANIFEST_FIELDS[key]}
        with pytest.raises(Exception):
            PluginManifest.model_validate(bad)


def test_loader_loads_a_settings_only_plugin(tmp_path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    _write_plugin(plugins_dir, "rows", "id: rows\napi_version: 1\norg: personal\n")
    loaded = loader.load_all(plugins_dir=plugins_dir)
    by_id = {p.id: p for p in loaded}
    assert by_id["rows"].paths == []
    assert by_id["rows"].nav_label is None
    assert by_id["rows"].template is None


def test_getting_started_plugin_installs_two_personal_workspaces(org_graph):
    """The shipped Getting Started plugin (graph://5f2f5a49-00d v11 §10.6)
    installs its two workspace rows and two primer blocks into personal.db
    at raw, and load_workspaces discovers them as personal workspaces."""
    from agents import workspace_settings

    # A real node's personal store exists before the dashboard reconciles
    # plugins: first run / startup creates it with its inventory row.
    org_ops.ensure_bootstrap_orgs(root=org_graph)

    loaded = [p for p in loader.load_all() if p.id == "getting_started"]
    assert len(loaded) == 1
    assert loaded[0].manifest.has_page is False
    assert loaded[0].manifest.org == "personal"

    results = loader.reconcile_declared_settings(loaded)
    assert sorted((r["set_id"], r["key"], r["action"]) for r in results) == [
        ("autonomy.workspace", "getting-started", "installed"),
        ("autonomy.workspace", "idea-board", "installed"),
        ("autonomy.workspace.primer", "getting-started", "installed"),
        ("autonomy.workspace.primer", "idea-board", "installed"),
    ]
    workspace_settings.invalidate_caches()
    workspaces = workspace_settings.load_workspaces()
    for wid in ("getting-started", "idea-board"):
        ws = workspaces[wid]
        assert ws.graph_project == "personal"
        assert ws.image == "autonomy-session-platform"
        assert ws.repos == ()
    rows = graph_ops.read_set("autonomy.workspace.primer", org="personal", peers=[]).to_dict()
    assert "## Getting Started" in rows["getting-started"].payload["markdown"]
    assert rows["getting-started"].state == "raw"

    # A second reconcile changes nothing.
    again = loader.reconcile_declared_settings(loaded)
    assert {r["action"] for r in again} == {"unchanged"}


def test_every_organization_starts_with_send_to(org_graph):
    """A new installation offers "Send To…" in every organization; one whose
    organization has it already keeps its own row, changed or not."""
    org_ops.ensure_bootstrap_orgs(root=org_graph)
    org_ops.create_org("shed")
    org_ops.create_org("library")
    own = {"asset_type": "*", "label": "Hand over", "universal": True, "writes": []}
    graph_ops.upsert_by_key("dashboard.agent-actions", 2, "session.send-to", own, state="raw", org="library")

    loaded = [p for p in loader.load_all() if p.id == "agent_actions"]
    assert len(loaded) == 1 and loaded[0].manifest.has_page is False
    done = {r["org"]: r["action"] for r in loader.reconcile_declared_settings(loaded)}
    assert (done["shed"], done["personal"], done["library"]) == ("installed", "installed", "conflict")

    def offered(org):
        return graph_ops.read_set("dashboard.agent-actions", org=org, peers=[]).to_dict()["session.send-to"].payload
    assert (offered("shed")["label"], offered("shed")["universal"]) == ("Send To…", True)
    assert offered("library")["label"] == "Hand over"
    again = {r["org"]: r["action"] for r in loader.reconcile_declared_settings(loaded)}
    assert (again["shed"], offered("library")["label"]) == ("unchanged", "Hand over")


def test_plugin_declared_setting_skips_a_followed_mirror(tmp_path, monkeypatch):
    """A manifest naming an organization this node only follows has nothing
    to install: the mirror is read-only (graph://5f2f5a49-00d §10.4), so the
    loader records the skip instead of a refused write per startup (fresh
    follower node, compose simulation 2026-09-27)."""
    from tools.graph.db import _ORG_TYPE_CACHE, GraphDB

    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()
    GraphDB.create_org_db(
        "autonomy", type_="followed", org_id="2d4b90cb-1e89-452b-82cb-68ca44fd8e52",
    ).close()
    try:
        plugins_dir = tmp_path / "plugins"
        plugins_dir.mkdir()
        _write_setting_plugin(plugins_dir, payload=_agent_action_payload())
        monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})

        loaded = loader.load_all(plugins_dir=plugins_dir)
        results = loader.reconcile_declared_settings(loaded)

        # A manifest naming an org never makes it a target (auto-2v6ay.2):
        # the setting goes to every shared org this node holds -- a followed
        # mirror is not one -- plus personal. Nothing touches the mirror.
        assert results and all(r.get("org") == "personal" for r in results)
        assert graph_ops.read_set(
            "dashboard.agent-actions", org="autonomy", peers=[],
        ).to_dict() == {}
    finally:
        GraphDB.close_all_pooled()
        _ORG_TYPE_CACHE.clear()



def test_toggles_are_copied_into_personal_once_preferring_the_manifest_org(monkeypatch):
    """auto-2v6ay.2: a node's existing toggles (Home: five rows in autonomy)
    are carried into personal, not silently reverted to defaults."""
    from types import SimpleNamespace
    from tools.graph import org_ops, settings_ops
    import tools.graph.db as graph_db

    rows = {"autonomy": {"mission_control": {"enabled": True}, "backup": {"enabled": True}},
            "anchore": {"backup": {"enabled": False}, "nexus": {"enabled": True}},
            "personal": {"nexus": {"enabled": False}}}
    written = {}
    monkeypatch.setattr(org_ops, "list_orgs", lambda: [
        SimpleNamespace(slug=s) for s in ("anchore", "autonomy", "personal", "machine")])
    monkeypatch.setattr(graph_db, "is_followed_org", lambda slug, **k: False)
    monkeypatch.setattr(settings_ops, "read_owned_set", lambda set_id, org: SimpleNamespace(
        members=[SimpleNamespace(key=k, payload=v) for k, v in rows.get(org, {}).items()]))
    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: dict(rows[org]))
    monkeypatch.setattr(settings_ops, "upsert_by_key",
                        lambda set_id, rev, key, payload, org, state: written.update({key: (org, payload)}))
    plugins = [SimpleNamespace(id="backup", manifest=SimpleNamespace(org="autonomy")),
               SimpleNamespace(id="mission_control", manifest=SimpleNamespace(org="autonomy")),
               SimpleNamespace(id="nexus", manifest=SimpleNamespace(org="autonomy"))]
    copied = loader.migrate_plugin_toggles_to_personal(plugins)
    assert copied == {"backup": "autonomy", "mission_control": "autonomy"}
    assert written["backup"] == ("personal", {"enabled": True})     # manifest org wins
    assert "nexus" not in written                                    # personal already decided
