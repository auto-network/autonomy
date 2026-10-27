"""A Setting row applied by fleet sync invalidates the same in-process caches
a local write does (the sync path bypasses the Settings emit hook)."""

from types import SimpleNamespace

from agents import workspace_settings
from tools.dashboard import server


def _address(set_id):
    return SimpleNamespace(set_id=set_id, schema_revision=1, key="k")


def test_a_synced_org_identity_row_moves_the_override_generation():
    before = workspace_settings.overrides_generation()
    server._invalidate_synced_setting_caches((_address(workspace_settings.ORG_SET_ID),))
    assert workspace_settings.overrides_generation() == before + 1


def test_an_unrelated_synced_row_leaves_the_org_identity_cache_alone():
    before = workspace_settings.overrides_generation()
    server._invalidate_synced_setting_caches((_address("autonomy.unrelated.set"),))
    assert workspace_settings.overrides_generation() == before


def test_a_gap_drops_every_cache():
    before = workspace_settings.overrides_generation()
    server._invalidate_synced_setting_caches((), gap=True)
    assert workspace_settings.overrides_generation() == before + 1


def test_the_identity_resolved_after_a_synced_row_is_not_the_cached_one(monkeypatch):
    """The SJC-2 symptom: an org's identity looked up before its identity row
    arrived by sync kept the slug as its name until a restart."""
    from tools.dashboard import org_identity

    rows = {}
    monkeypatch.setattr(workspace_settings, "load_org_overrides", lambda: dict(rows))
    workspace_settings.invalidate_caches()
    assert org_identity.resolve_org_identity("ember")["name"] == "ember"   # generated fallback
    rows["ember"] = SimpleNamespace(name="Ember", byline="", color="", favicon=None,
                                      icon_data_uri=None, initial="")
    assert org_identity.resolve_org_identity("ember")["name"] == "ember"   # still cached
    server._invalidate_synced_setting_caches((_address(workspace_settings.ORG_SET_ID),))
    assert org_identity.resolve_org_identity("ember")["name"] == "Ember"
