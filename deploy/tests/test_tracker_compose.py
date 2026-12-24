"""The dashboard and the dispatcher reach the task tracker by its service name, with SQL and with `bd`."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"
OURS = ("BEADS_DOLT_SERVER_HOST", "BEADS_DOLT_SERVER_PORT", "DOLT_SQL_HOST", "COMPOSE_PROFILES")


def _environment(service: str, **asked: str) -> dict:
    if not shutil.which("docker"):
        pytest.skip("docker compose CLI not available")
    env = {name: value for name, value in os.environ.items() if name not in OURS}
    env |= {"AUTONOMY_HOST_HOME": "/home/x", "AUTONOMY_SUBNET": "172.16.0.0/24", **asked}
    shown = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "config", "--format", "json"],
                           capture_output=True, text=True, env=env, timeout=60)
    assert shown.returncode == 0, shown.stderr
    return json.loads(shown.stdout)["services"][service]["environment"]


@pytest.mark.parametrize("service", ["dashboard", "dispatcher"])
def test_bd_asks_the_server_the_sql_reads_ask(service):
    env = _environment(service)
    assert env["BEADS_DOLT_SERVER_HOST"] == env["DOLT_SQL_HOST"] == "dolt"
    assert env["BEADS_DOLT_SERVER_PORT"] == "3306"


@pytest.mark.parametrize("service", ["dashboard", "dispatcher"])
def test_a_node_with_its_tracker_elsewhere_keeps_it(service):
    env = _environment(service, BEADS_DOLT_SERVER_HOST="db.example", BEADS_DOLT_SERVER_PORT="3307")
    assert (env["BEADS_DOLT_SERVER_HOST"], env["BEADS_DOLT_SERVER_PORT"]) == ("db.example", "3307")
