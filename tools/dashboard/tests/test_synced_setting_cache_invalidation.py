"""A Setting row applied by fleet sync invalidates the same in-process caches
a local write does (the sync path bypasses the Settings emit hook)."""

from types import SimpleNamespace

import pytest

from agents import workspace_settings
from tools.dashboard import feature_flags, server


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


@pytest.fixture
def flag_rows(monkeypatch):
    """The stored flag rows, as they change when the other machine's arrive."""
    rows = {}
    monkeypatch.setattr(feature_flags.settings_ops, "read_set", lambda *_a, **_k: SimpleNamespace(
        members=[SimpleNamespace(key=key, payload={"enabled": on}) for key, on in rows.items()]))
    feature_flags.invalidate_cache(all_orgs=True)
    yield rows
    feature_flags.invalidate_cache(all_orgs=True)


@pytest.mark.parametrize("arrival", [
    {"addresses": (_address(feature_flags.FEATURE_FLAGS_SET_ID),)}, {"gap": True},
], ids=["the flag's row", "a gap"])
def test_a_flag_written_on_the_other_machine_takes_effect_here(flag_rows, arrival):
    """2026-12-23: switched on at Home, the row reached SJC, and SJC's running
    dashboard went on serving the flag as off."""
    assert feature_flags.is_enabled("x.on") is False
    flag_rows["x.on"] = True
    assert feature_flags.is_enabled("x.on") is False        # still the copy in memory
    server._invalidate_synced_setting_caches(**arrival)
    assert feature_flags.is_enabled("x.on") is True
    flag_rows["x.on"] = False                               # and off again, the way back
    server._invalidate_synced_setting_caches(**arrival)
    assert feature_flags.is_enabled("x.on") is False


def test_another_synced_row_leaves_the_flags_in_memory(flag_rows):
    assert feature_flags.is_enabled("x.on") is False
    flag_rows["x.on"] = True
    server._invalidate_synced_setting_caches((_address("autonomy.unrelated.set"),))
    assert feature_flags.is_enabled("x.on") is False
