"""Compose and supply-chain contract for the optional `comfyui` GPU service."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "docker-compose.yml"
DOCKERFILE = REPO_ROOT / "deploy/Dockerfile.comfyui"
LOCK = REPO_ROOT / "deploy/comfyui/requirements.lock"
SHA256SUMS = REPO_ROOT / "deploy/comfyui/SHA256SUMS"
LEDGER = REPO_ROOT / "deploy/comfyui/LEDGER.md"


def _service() -> dict:
    return yaml.safe_load(COMPOSE.read_text())["services"]["comfyui"]


def _mounts(service: dict) -> dict[str, dict]:
    return {m["target"]: m for m in service["volumes"]}


def test_comfyui_is_an_optional_profile_service_with_its_own_image():
    service = _service()

    assert service["profiles"] == ["comfyui"]
    assert service["build"] == {
        "context": ".",
        "dockerfile": "deploy/Dockerfile.comfyui",
    }
    assert service["image"] == "${AUTONOMY_COMFYUI_IMAGE:-autonomy-comfyui:local}"
    assert service["restart"] == "unless-stopped"
    # Without an init, python is PID 1, ignores SIGTERM and is SIGKILLed on stop.
    assert service["init"] is True
    assert service["logging"]["options"] == {"max-size": "20m", "max-file": "5"}


def test_comfyui_publishes_nothing_to_the_host():
    service = _service()

    assert "ports" not in service
    assert "network_mode" not in service


def test_models_are_read_only_and_only_their_own_subdirectory():
    mounts = _mounts(_service())

    models = mounts["/models"]
    assert models["source"] == "autonomy-data"
    assert models["read_only"] is True
    assert models["volume"] == {"subpath": "models/comfyui"}

    output = mounts["/output"]
    assert output["source"] == "autonomy-data"
    assert output.get("read_only") is not True
    assert output["volume"] == {"subpath": "comfyui/output"}

    assert set(mounts) == {"/models", "/output"}


def test_no_docker_socket_and_no_privilege_escalation():
    service = _service()
    rendered = yaml.safe_dump(service)

    assert "docker.sock" not in rendered
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert not service.get("privileged")
    assert service["read_only"] is True


def test_healthcheck_allocates_on_the_gpu_not_just_nvidia_smi():
    probe = " ".join(_service()["healthcheck"]["test"])

    assert "torch.zeros(1, device='cuda')" in probe
    assert "/system_stats" in probe


def test_gpu_reservation_matches_whisper():
    devices = _service()["deploy"]["resources"]["reservations"]["devices"]

    assert devices == [{"driver": "nvidia", "count": "all", "capabilities": ["gpu"]}]


def test_base_image_is_pinned_by_digest():
    match = re.search(r"^ARG BASE_IMAGE=(\S+)$", DOCKERFILE.read_text(), re.M)

    assert match, "BASE_IMAGE must have a default"
    assert re.search(r"@sha256:[0-9a-f]{64}$", match.group(1))


def test_comfyui_source_is_a_commit_checked_by_sha256():
    dockerfile = DOCKERFILE.read_text()

    assert re.search(r"^ARG COMFYUI_COMMIT=[0-9a-f]{40}$", dockerfile, re.M)
    assert re.search(r"^ADD --checksum=sha256:[0-9a-f]{64} ", dockerfile, re.M)
    assert "git clone" not in dockerfile


def test_python_packages_install_from_hashed_wheels_only():
    dockerfile = DOCKERFILE.read_text()

    install = next(
        line for line in dockerfile.replace("\\\n", " ").splitlines()
        if "pip install" in line
    )
    for flag in ("--no-deps", "--only-binary :all:", "--require-hashes"):
        assert flag in install


def test_lock_pins_every_package_by_version_and_hash_and_excludes_torch():
    requirements = []
    current = ""
    for line in LOCK.read_text().splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped:
            continue
        current += " " + stripped.rstrip("\\")
        if not stripped.endswith("\\"):
            requirements.append(current.strip())
            current = ""

    assert requirements
    for requirement in requirements:
        name = re.split(r"[=<>~! \[]", requirement, maxsplit=1)[0].lower()
        assert re.match(r"^[A-Za-z0-9_.\-\[\],]+==[^\s]+", requirement), requirement
        assert "--hash=sha256:" in requirement, requirement
        assert name != "torch", "torch comes from the base image"


def test_launch_disables_remote_code_paths():
    dockerfile = DOCKERFILE.read_text()

    for flag in (
        "--offline",
        "--disable-all-custom-nodes",
        "--models-directory /models",
        "--output-directory /output",
        "--database-url sqlite:///:memory:",
    ):
        assert flag in dockerfile
    assert "--enable-manager" not in dockerfile
    assert "trust_remote_code" not in dockerfile


def test_model_hashes_are_safetensors_and_recorded_in_the_ledger():
    ledger = LEDGER.read_text()
    entries = [line.split() for line in SHA256SUMS.read_text().splitlines() if line]

    assert entries
    for digest, path in entries:
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert path.endswith(".safetensors"), path
        assert digest in ledger, path
        assert Path(path).name in ledger, path


def test_security_overlay_is_hash_pinned_and_uv_is_removed():
    dockerfile = DOCKERFILE.read_text()
    overlay = (REPO_ROOT / "deploy/comfyui/security-overlay.lock").read_text()

    assert "-r /tmp/security-overlay.lock" in dockerfile
    assert "pip uninstall --break-system-packages -y uv" in dockerfile
    assert dockerfile.count("pip check") >= 2
    for name in ("pillow", "certifi", "filelock", "dnspython"):
        assert re.search(rf"^{name}==\S+ \\\n\s+--hash=sha256:[0-9a-f]{{64}}$", overlay, re.M), name


def test_workflows_use_only_pinned_models_and_built_in_loaders():
    pinned = {Path(line.split()[1]).name for line in SHA256SUMS.read_text().splitlines() if line}
    model_inputs = {"unet_name", "clip_name", "vae_name", "lora_name", "ckpt_name"}

    workflows = sorted((REPO_ROOT / "deploy/comfyui/workflows").glob("*.api.json"))
    assert workflows
    for workflow in workflows:
        graph = json.loads(workflow.read_text())
        for node in graph.values():
            for key, value in node.get("inputs", {}).items():
                if key in model_inputs:
                    assert value in pinned, (workflow.name, value)


def test_runtime_user_is_the_asserted_uid_1000_account():
    dockerfile = DOCKERFILE.read_text()

    # The base image already owns uid 1000; a second useradd collides, and an
    # `|| true` on it once hid that the container ran as the base's account.
    assert "useradd" not in dockerfile
    assert "|| true" not in dockerfile
    assert 'getent passwd 1000 | cut -d: -f1,3,4,6)" = "ubuntu:1000:1000:/home/ubuntu"' in dockerfile
    assert "usermod -l autonomy -d /home/autonomy -m ubuntu" in dockerfile
    assert re.search(r"^USER 1000:1000$", dockerfile, re.M)
