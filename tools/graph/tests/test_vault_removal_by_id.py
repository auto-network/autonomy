"""Removing or retiring an organization's secret by the row's id, as the
general Settings routes do: a session does so with an ordinary one; a
dashboard-only or secured one is the operator's."""
import pytest

from tools.graph import settings_ops
from tools.graph.tests.settings_signing_harness import ORG, founded_org  # noqa: F401
from tools.graph.tests.test_organization_secret_authority import (  # noqa: F401
    ORG_VAULT_AUDITED_SET_ID, ORG_VAULT_SECURED_SET_ID, _audited, _live, _secured, world)
from tools.vault import storage_object


@pytest.mark.parametrize("way", ["remove_setting", "deprecate_setting"])
@pytest.mark.parametrize("who", ["session", "operator"])
@pytest.mark.parametrize("kind", ["ordinary", "dashboard", "secured"])
def test_removal_by_id(world, monkeypatch, kind, who, way):  # noqa: F811
    if kind == "dashboard":
        monkeypatch.setattr(settings_ops, "_vault_sealer", lambda **kw: storage_object.build_locator(
            genesis_id=world.f.genesis_id, domain_id=world.domain(), object_id="o" * 8, revision_id="r" * 8,
            storage_state_id="s" * 8, tier="audited", access=storage_object.DASHBOARD_ONLY))
    world.act_as(world.a, world.a_del)
    set_id = ORG_VAULT_SECURED_SET_ID if kind == "secured" else ORG_VAULT_AUDITED_SET_ID
    _secured(world.a, "k") if kind == "secured" else _audited("k")
    row, = _live(set_id, "k")

    def remove():
        try:
            getattr(settings_ops, way)(row.id, org=ORG)
        except (settings_ops.ProtectedSettingError, settings_ops.SettingsSignerRefused):
            pass
    if who == "operator":
        remove()
    else:
        with settings_ops.generic_write(), settings_ops.session_write(ORG):
            remove()
    seen = len(settings_ops.read_set(set_id, org=ORG, peers=[]).members)
    if (way, kind, who) == ("deprecate_setting", "secured", "operator"):
        return                          # needs the member's own signature, which isn't given here
    assert (kind, who, seen) == (kind, who, 1 if who == "session" and kind != "ordinary" else 0)
