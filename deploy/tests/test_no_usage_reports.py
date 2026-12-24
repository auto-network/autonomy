"""INSTALL.md promises: no telemetry. bd, gh and dolt report their use unless told not to."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
OFF = {"BD_DISABLE_METRICS=1", "GH_TELEMETRY=false", "DOLT_DISABLE_EVENT_FLUSH=1"}


@pytest.mark.parametrize("recipe", ["deploy/Dockerfile", "agents/Dockerfile"])
def test_the_images_switch_the_programs_reports_off(recipe):
    text = (ROOT / recipe).read_text(encoding="utf-8")
    named = {pair for line in re.findall(r"^ENV (.+)$", text, re.M) for pair in line.split()}
    assert OFF <= named


def test_the_trackers_server_reports_nothing():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dolt = text[text.index("\n  dolt:\n"):text.index("\nvolumes:\n")]
    assert re.search(r'^ {6}DOLT_DISABLE_EVENT_FLUSH: "1"', dolt, re.M)
