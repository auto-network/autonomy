"""Talking to the front page: behavior in Chromium over the real voice store,
and the grant a plugin without a page gives its surface."""
from pathlib import Path

import pytest
from pydantic import ValidationError

from tools.dashboard.plugin_api.manifest import PluginManifest
from tools.dashboard.plugins.summary.tests import browser


def test_dictation_in_chromium():
    assert "PASS front page dictation" in browser.run("dictation")


def test_a_plugin_without_a_page_may_declare_voice_and_one_with_a_page_may_not_twice():
    import yaml
    plugins = Path(__file__).resolve().parents[2]
    m = PluginManifest(**yaml.safe_load((plugins / "summary" / "plugin.yaml").read_text()))
    assert not m.has_page and m.voice.live_transcript and m.voice.replace_controls
    paged = yaml.safe_load((plugins / "voice_notes" / "plugin.yaml").read_text())
    with pytest.raises(ValidationError, match="under frontend"):
        PluginManifest(**paged, voice={"live_transcript": True})
