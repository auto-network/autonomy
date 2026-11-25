"""The host service image carries raptorq at the dashboard image's pin
(graph://e76eed17-f80 §8.2): its Dockerfile selects its Python pins out of
deploy/requirements.txt by name, so this checks the selection, not a copy.
The platform session image pins the same raptorq, so a fountain-coded object
decodes with one codec version wherever it is read."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def _requirements_pin(name: str) -> str:
    text = (ROOT / "deploy/requirements.txt").read_text()
    return re.search(rf"^{name}==(\S+)$", text, re.M).group(1)


def test_the_host_service_image_installs_raptorq_at_the_dashboard_pin():
    dockerfile = (ROOT / "tools/fleet/hostsvc/Dockerfile").read_text()
    select = re.search(r"grep -E '(\^\([^']+\)==)' /tmp/dashboard-requirements.txt", dockerfile)
    count = int(re.search(r'test "\$\(wc -l < /tmp/hostsvc-requirements.txt\)" -eq (\d+)', dockerfile).group(1))
    lines = (ROOT / "deploy/requirements.txt").read_text().splitlines()
    chosen = [line for line in lines if re.match(select.group(1), line)]
    assert len(chosen) == count, chosen
    assert f"raptorq=={_requirements_pin('raptorq')}" in chosen


def test_the_platform_session_image_pins_the_dashboard_raptorq():
    platform = (ROOT / "agents/Dockerfile.platform").read_text()
    assert re.findall(r'"raptorq==([^"]+)"', platform) == [_requirements_pin("raptorq")]
