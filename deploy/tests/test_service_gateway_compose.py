"""Compose contract for the dormant, node-local Service gateway (auto-dbex5)."""

from __future__ import annotations

import json
import re
import socket
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "docker-compose.yml"
NODE_DOCKERFILE = REPO_ROOT / "deploy/Dockerfile"
ACCEPTANCE_OVERRIDE = (
    REPO_ROOT / "tools/network/acceptance/compose.service-gateway.yml"
)
BOOTSTRAP = REPO_ROOT / "deploy/service-gateway/bootstrap.json"
GATEWAY_DOCKERFILE = REPO_ROOT / "deploy/Dockerfile.service-gateway"


def test_node_image_bakes_the_compose_plugin_used_by_gateway_supervision():
    dockerfile = NODE_DOCKERFILE.read_text(encoding="utf-8")

    assert "ARG DOCKER_COMPOSE_VERSION=5.5.0" in dockerfile
    assert (
        "ARG DOCKER_COMPOSE_SHA256_AMD64="
        "c57ab918abd5b05ca7e7d0f275875dd1330a695074f309dc9eab1b49efafcd4b"
        in dockerfile
    )
    assert "docker-compose-linux-${cpu}" in dockerfile
    assert "/usr/local/lib/docker/cli-plugins/docker-compose" in dockerfile
    assert "docker compose version" in dockerfile


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def _volume_sources(service: dict) -> list[str]:
    sources = []
    for volume in service.get("volumes", []):
        if isinstance(volume, str):
            sources.append(volume.split(":", 1)[0])
        else:
            sources.append(str(volume.get("source", "")))
    return sources


def test_service_gateway_is_digest_pinned_dormant_and_not_host_published():
    gateway = _compose()["services"]["service-gateway"]

    assert gateway["image"] == (
        "${AUTONOMY_SERVICE_GATEWAY_IMAGE:-autonomy-service-gateway:local}"
    )
    assert gateway["build"] == {
        "context": ".",
        "dockerfile": "deploy/Dockerfile.service-gateway",
    }
    assert gateway["profiles"] == ["service-gateway"]
    # This pinned image has no ENTRYPOINT; its default CMD includes the binary.
    # Replacing CMD must therefore retain `caddy` as argv[0].
    assert gateway["command"] == [
        "caddy",
        "run",
        "--config",
        "/etc/caddy/bootstrap/bootstrap.json",
    ]
    assert "ports" not in gateway
    assert gateway["networks"] == ["default"]
    assert gateway["expose"] == ["9443"]


def test_service_gateway_has_the_fixed_container_security_boundary():
    gateway = _compose()["services"]["service-gateway"]

    assert gateway["user"] == "1000:1000"
    assert gateway["read_only"] is True
    assert gateway["cap_drop"] == ["ALL"]
    assert "cap_add" not in gateway
    assert gateway["security_opt"] == ["no-new-privileges:true"]
    assert gateway["pids_limit"] == 64
    assert gateway["mem_limit"] == "128m"
    assert str(gateway["cpus"]) == "0.5"
    assert set(gateway["tmpfs"]) == {
        "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "/data:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000,mode=0700",
        "/config:rw,noexec,nosuid,nodev,size=4m,uid=1000,gid=1000,mode=0700",
    }
    assert gateway["healthcheck"]["test"] == [
        "CMD-SHELL",
        "test -S /run/autonomy-service-gateway/admin.sock && kill -0 1",
    ]
    assert gateway["healthcheck"]["interval"] == "1s"
    assert gateway["healthcheck"]["start_interval"] == "1s"


def test_service_gateway_image_strips_the_unused_privileged_port_capability():
    dockerfile = GATEWAY_DOCKERFILE.read_text()

    assert dockerfile.startswith(
        "FROM docker.io/library/caddy:2.11.4-alpine@"
        "sha256:5f5c8640aae01df9654968d946d8f1a56c497f1dd5c5cda4cf95ab7c14d58648\n"
    )
    assert "setcap -r /usr/bin/caddy" in dockerfile
    assert 'test -z "$(getcap /usr/bin/caddy)"' in dockerfile


def test_service_gateway_mounts_only_config_control_and_ramfs_certificate_input():
    compose = _compose()
    gateway = compose["services"]["service-gateway"]
    dashboard = compose["services"]["dashboard"]
    sources = _volume_sources(gateway)

    assert "/var/run/docker.sock" not in sources
    assert "service-gateway-control" in sources
    assert "${AUTONOMY_KEYCACHE_HOST:-/run/autonomy-keycache}/service-gateway" in sources
    # The bootstrap config is read from the code volume, never a host checkout
    # (auto-8pohz: a published node has none).
    assert not any(isinstance(v, str) and "AUTONOMY_HOST_ROOT" in v for v in gateway["volumes"])
    assert any(
        isinstance(volume, dict)
        and volume.get("type") == "volume"
        and volume.get("source") == "autonomy-code"
        and volume.get("target") == "/etc/caddy/bootstrap"
        and volume.get("read_only") is True
        and volume.get("volume", {}).get("subpath") == "deploy/service-gateway"
        for volume in gateway["volumes"]
    )
    assert any(
        isinstance(volume, dict)
        and volume.get("source") == "${AUTONOMY_KEYCACHE_HOST:-/run/autonomy-keycache}/service-gateway"
        and volume.get("target") == "/run/autonomy-service-gateway-certs"
        and volume.get("read_only") is True
        and volume.get("bind", {}).get("create_host_path") is False
        for volume in gateway["volumes"]
    )
    assert "service-gateway-control:/run/autonomy-service-gateway" in dashboard["volumes"]
    assert "service-gateway-control" in compose["volumes"]


def test_bootstrap_exposes_only_a_non_persisting_unix_admin_endpoint():
    config = json.loads(BOOTSTRAP.read_text())

    assert config == {
        "admin": {
            "listen": "unix//run/autonomy-service-gateway/admin.sock|0660",
            "config": {"persist": False},
        }
    }


def test_acceptance_override_is_the_only_host_port_publication():
    override = yaml.safe_load(ACCEPTANCE_OVERRIDE.read_text())
    gateway = override["services"]["service-gateway"]

    assert gateway["ports"] == ["127.0.0.1:${SERVICE_GATEWAY_TEST_PORT:-8443}:9443"]


_FAKE_DOCKER = r"""#!PYTHON
import os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["T_LOG"], "a") as log:
    log.write("docker " + " ".join(args).replace("\n", " ") + "\n")
code = os.environ["T_CODE_VOLUME"]
if args[:1] == ["port"]:  # the test machine's own 8080 may be in use: then it is this node's
    print("127.0.0.1:8080")
if args[:1] == ["inspect"]:
    print(os.environ.get("T_DASHBOARD", "running 0"))
if args[:1] == ["version"]:
    print(os.environ.get("T_PLATFORM", "linux/amd64") if "Arch" in args[-1] else "1.47")
if args[:2] == ["volume", "inspect"]:
    sys.exit(0 if os.path.isdir(code) else 1)
if args[:2] == ["volume", "create"]:
    os.makedirs(code)
if args[:1] == ["run"] and "--entrypoint" in args and args[args.index("--entrypoint") + 1] == "test":
    sys.exit(1)  # is that file there? No: no restore broke off here
if args[:1] == ["run"] and "-v" in args and "autonomy-code:/app" in args and "-c" in args:
    script = args[args.index("-c") + 1].replace("/app/", code + "/")
    sys.exit(subprocess.run(["sh", "-c", script]).returncode)
"""


def test_install_prebuilds_the_profile_image_without_starting_the_gateway(tmp_path):
    """Path A's installer (deploy/quickstart.sh) builds the gateway image with
    the node's, and nothing it runs creates or starts the gateway: the profile
    stays inactive until the dashboard's supervisor needs it. Observed in the
    installer's Docker call stream against a stand-in daemon."""
    import os
    import subprocess
    import sys

    source = tmp_path / "source"
    (source / "tools" / "network").mkdir(parents=True)
    (source / "tools" / "network" / "network_preflight.py").write_text(
        "import sys\nprint('AUTONOMY_SUBNET=10.9.0.0/24' if '--env' in sys.argv else 'clear')\n")
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "source"], check=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(_FAKE_DOCKER.replace("PYTHON", sys.executable))
    (bin_dir / "curl").write_text("#!/bin/sh\nexit ${T_CURL:-0}\n")
    (bin_dir / "sleep").write_text('#!/bin/sh\ncase "$1" in 0.*) exec /bin/sleep "$1" ;; esac\n')
    for tool in ("docker", "curl", "sleep"):
        (bin_dir / tool).chmod(0o755)
    log = tmp_path / "calls.log"
    code = tmp_path / "code-volume"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", HOME=str(tmp_path),
               T_LOG=str(log), T_CODE_VOLUME=str(code))
    env.pop("WSL_DISTRO_NAME", None)

    command = ["bash", str(REPO_ROOT / "deploy" / "quickstart.sh"), "--bare", "--yes",
               "--source", str(source), "--http-port", "18080"]
    # Another processor is refused before anything is built or created.
    other = subprocess.run(command, capture_output=True, text=True, timeout=60,
                           env=dict(env, T_PLATFORM="linux/riscv64"))
    assert other.returncode == 11 and "Docker here is linux/riscv64. Autonomy was not installed." in other.stderr
    assert not code.exists()
    assert set(log.read_text().splitlines()) <= {
        "docker compose version", "docker ps", "docker version --format {{.Server.APIVersion}}",
        "docker version --format {{.Server.Os}}/{{.Server.Arch}}"}
    # So is a port in use, asked for with --port.
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        busy = holder.getsockname()[1]
        taken = subprocess.run([*command, "--port", str(busy)], capture_output=True, text=True, env=env, timeout=60)
    assert taken.returncode == 1 and f"Port {busy} is in use on this computer." in taken.stderr
    assert not code.exists() and " build " not in log.read_text()

    result = subprocess.run(command, capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    # Its last words are for a person, not about roles.
    assert result.stdout.splitlines()[-1] == "Next: open the address above and follow the page."

    calls = log.read_text().splitlines()
    builds = [c for c in calls if " build " in f" {c} "]
    assert len(builds) == 1 and builds[0].endswith(
        "--profile service-gateway build dashboard service-gateway"), builds
    for call in calls:
        if call in builds:
            continue
        assert "service-gateway" not in call, call
    # The node starts from the volume's recreate command with no profile, and
    # the .env it reads activates none.
    start = [c for c in calls if c.endswith("/app/deploy/recreate.sh")]
    assert len(start) == 1 and "--profile" not in start[0]
    assert "COMPOSE_PROFILES" not in (code / ".env").read_text()

    # Nothing in the node takes an organization's invitation from the installer. Whoever
    # gives one by an older guide is told twice: before the build and as the last word.
    invited = subprocess.run([command[0], command[1], "--org-invite", "SECRET", *command[3:]], capture_output=True, text=True,
                             timeout=60, env=dict(env, T_LOG=str(tmp_path / "invited.log")))
    lines = [n for n, line in enumerate(invited.stdout.splitlines()) if line.startswith("Set Autonomy up first.")]
    assert invited.returncode == 0 and len(lines) == 2 and lines[1] == len(invited.stdout.splitlines()) - 1, invited.stderr
    assert "SECRET" not in (tmp_path / "invited.log").read_text() + invited.stdout + (code / ".env").read_text()

    # A second run takes --port over what the first wrote down. Nothing answers this
    # time: it says so, how to look, and doesn't call it running.
    for dashboard, words in (("running 0", "doesn't answer yet"), ("restarting 4", "doesn't answer.")):
        silent = subprocess.run([*command, "--port", str(busy)], capture_output=True, text=True, timeout=60,
                                env=dict(env, T_CURL="7", T_DASHBOARD=dashboard))
        assert silent.returncode == 1 and words in silent.stderr and "docker logs --tail 50" in silent.stderr
        assert "is running" not in silent.stdout + silent.stderr and "Next:" not in silent.stdout
        assert re.findall(r"^DASHBOARD_PORT=.*", (code / ".env").read_text(), re.M) == [f"DASHBOARD_PORT={busy}"]


def test_certbot_job_is_digest_pinned_ephemeral_and_receives_only_acme_ramfs():
    compose = _compose()
    certbot = compose["services"]["service-certbot"]

    assert certbot["profiles"] == ["service-certbot"]
    assert certbot["image"] == (
        "docker.io/certbot/certbot:v5.7.0@"
        "sha256:34ee91d2f43008eb78a007d22f23ed4b2eaa9a454cb27ca2c042b49527a695b4"
    )
    assert certbot["restart"] == "no"
    assert certbot["read_only"] is True
    assert certbot["cap_drop"] == ["ALL"]
    assert certbot["security_opt"] == ["no-new-privileges:true"]
    assert certbot["user"] == "1000:1000"
    assert "ports" not in certbot
    assert "/var/run/docker.sock" not in _volume_sources(certbot)
    assert _volume_sources(certbot) == [
        "${AUTONOMY_KEYCACHE_HOST:-/run/autonomy-keycache}/service-acme",
        "autonomy-code",
    ]
    hook = next(v for v in certbot["volumes"] if isinstance(v, dict) and v.get("source") == "autonomy-code")
    assert hook == {"type": "volume", "source": "autonomy-code", "target": "/opt/autonomy-certbot",
                    "read_only": True, "volume": {"subpath": "deploy/service-certbot"}}
    assert set(certbot["tmpfs"]) == {
        "/tmp:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000,mode=0700",
    }


def test_every_required_compose_variable_reaches_the_dashboard_environment():
    """The dashboard runs Compose from /app for the gateway and the certbot
    job; a published node has no .env there, so each variable this file
    requires without a default must be in the dashboard's own environment
    (auto-8pohz: run 4 failed with 'AUTONOMY_SUBNET is missing a value')."""
    import re

    text = COMPOSE.read_text()
    required = set(re.findall(r"\$\{([A-Z0-9_]+):\?", text))
    assert "AUTONOMY_SUBNET" in required
    dashboard_env = _compose()["services"]["dashboard"]["environment"]
    for name in required:
        assert name in dashboard_env, name
