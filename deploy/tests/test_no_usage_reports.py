"""INSTALL.md promises: no telemetry. bd, gh and dolt report their use unless told not to."""

import json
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


def test_npm_doesnt_ask_for_a_newer_npm_in_a_session():
    assert "NPM_CONFIG_UPDATE_NOTIFIER=false" in (ROOT / "agents/Dockerfile").read_text(encoding="utf-8")


def test_every_container_of_a_session_image_build_says_whose_it_is():
    """remove.sh finds by it what a cut-off build left behind."""
    steps = [line for line in (ROOT / "agents/Dockerfile").read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    assert steps[:2] == ["FROM ubuntu:24.04", "LABEL autonomy.recipe=session"]


def _sessions_policies(text):
    written = re.search(r"echo '(\{[^']*\})' > /etc/opt/chrome_for_testing/policies/managed/autonomy\.json", text)[1]
    return json.loads(written.replace("\\\n", "\n"))


def test_the_sessions_browser_has_its_policies_and_safe_browsing_is_left_alone():
    text = (ROOT / "agents/Dockerfile").read_text(encoding="utf-8")
    policies = _sessions_policies(text)
    assert policies["MetricsReportingEnabled"] is False and policies["ComponentUpdatesEnabled"] is False
    assert not [name for name in policies if "SafeBrowsing" in name]
    assert "ENV AGENT_BROWSER_NO_VERSION_CHECK=1" in text


def test_the_shared_browser_is_as_quiet_as_a_persons_browser_can_be():
    """Every rule of it that a session's Chrome has too says the same; what a
    person or a website would miss has no rule."""
    shared = json.loads((ROOT / "tools/browser_broker/image/chrome-policy.json").read_text(encoding="utf-8"))
    session = _sessions_policies((ROOT / "agents/Dockerfile").read_text(encoding="utf-8"))
    only_here = {"CommandLineFlagSecurityWarningsEnabled", "PasswordManagerEnabled"}
    assert {name: session.get(name) for name in shared.keys() - only_here} == {
        name: shared[name] for name in shared.keys() - only_here}
    assert shared["ComponentUpdatesEnabled"] is False and shared["SearchSuggestEnabled"] is False
    assert not [name for name in shared if re.search(
        "SafeBrowsing|Notification|DefaultSearch|Signin|Sync|BackgroundMode|Variations|Prediction", name)]
