from pathlib import Path

from tools.dashboard.plugin_api import loader


PLUGIN_DIR = Path(__file__).resolve().parents[1]


def test_fleet_plugin_is_an_identity_menu_page_not_a_sidebar_app(monkeypatch):
    monkeypatch.setattr(loader, "_read_plugin_settings", lambda org=None: {})
    [plugin] = [
        item for item in loader.load_enabled(plugins_dir=PLUGIN_DIR.parent)
        if item.id == "fleet"
    ]
    assert plugin.id == "fleet"
    assert plugin.paths == ["/fleet"]
    assert plugin.manifest.nav.sidebar is False
    assert plugin.manifest.nav.identity_menu is True
    assert plugin.manifest.nav.identity_detail == "Your computers, in sync"
    assert [route.path for route in plugin.routes] == [
        "/api/plugins/fleet/view",
        "/api/plugins/fleet/counters/reset",
        "/api/plugins/fleet/machines/{machine_id}/name",
        "/api/plugins/fleet/serve/{reservation_id}/open",
    ]
    assert plugin.session_contributions is not None
    assert plugin.background is not None


def test_nobody_is_sent_to_the_invitations_link():
    """Opened in a browser it leads nowhere; the install code is the way."""
    from pathlib import Path
    page = (Path(__file__).parents[1] / "page.html").read_text()
    assert "Copy install code" in page and "install Autonomy with the install code" in page
    assert "invitation.url" not in page and "open the link" not in page
