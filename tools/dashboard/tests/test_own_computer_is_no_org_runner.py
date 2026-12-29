"""A runner of one's own is reached by its name in the fleet, never as another
member's in an organization."""
from types import SimpleNamespace

from tools.dashboard import org_runners, org_sync_channels, remote_api


def test_only_another_members_runner_is_an_organization_target(monkeypatch):
    mine, theirs = "a" * 64, "b" * 64
    channel = SimpleNamespace(persona_pub=mine)
    monkeypatch.setattr(org_sync_channels, "provider", lambda: lambda: {"shed": channel})
    monkeypatch.setattr(org_runners, "_offers", lambda slug, ch: {
        "1" * 64: {"persona_pub": mine}, "2" * 64: {"persona_pub": theirs}})
    assert remote_api._org_runner("1" * 64) is None
    assert remote_api._org_runner("2" * 64) == {"org": "shed", "persona_pub": theirs, "machine_pub": "2" * 64}
