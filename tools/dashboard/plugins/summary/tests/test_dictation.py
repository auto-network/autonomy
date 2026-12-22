"""Talking to the front page: behavior in Chromium over the real voice store,
and the grant a plugin without a page gives its surface."""
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from tools.dashboard.plugin_api.manifest import PluginManifest


def test_dictation_in_chromium():
    script = Path(__file__).parent / "browser" / "dictation.cjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS front page dictation" in r.stdout


def test_a_plugin_without_a_page_may_declare_voice_and_one_with_a_page_may_not_twice():
    import yaml
    plugins = Path(__file__).resolve().parents[2]
    m = PluginManifest(**yaml.safe_load((plugins / "summary" / "plugin.yaml").read_text()))
    assert not m.has_page and m.voice.live_transcript and m.voice.replace_controls
    paged = yaml.safe_load((plugins / "voice_notes" / "plugin.yaml").read_text())
    with pytest.raises(ValidationError, match="under frontend"):
        PluginManifest(**paged, voice={"live_transcript": True})
