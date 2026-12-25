"""Compose and supply-chain contract for the optional `speech` GPU service."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _service() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]["speech"]


def test_it_is_off_unless_asked_for_and_reachable_only_inside():
    s = _service()
    assert s["profiles"] == ["speech"]
    assert "ports" not in s and "network_mode" not in s
    assert s["build"] == {"context": ".", "dockerfile": "deploy/Dockerfile.speech"}


def test_it_can_write_nowhere_that_lasts_and_has_a_limit():
    s = _service()
    [models] = s["volumes"]
    assert models["read_only"] is True and models["volume"] == {"subpath": "models/speech"}
    assert s["read_only"] is True and s["cap_drop"] == ["ALL"] and s["security_opt"] == ["no-new-privileges:true"]
    assert s["mem_limit"] == s["memswap_limit"] == "10g"
    assert "docker.sock" not in yaml.safe_dump(s)


def test_nothing_waits_for_it():
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    assert not [n for n, s in services.items() if "speech" in (s.get("depends_on") or {})]


def test_every_input_is_pinned():
    docker = (ROOT / "deploy/Dockerfile.speech").read_text()
    assert re.search(r"^FROM python:3\.12-slim@sha256:[0-9a-f]{64}$", docker, re.M)
    assert "--require-hashes" in docker and "--no-deps" in docker and "torch==2.8.0" in docker
    assert re.search(r"^USER autonomy$", docker, re.M)
    lock = (ROOT / "deploy/speech/requirements.lock").read_text()
    packages = re.findall(r"^([A-Za-z0-9_.-]+)==\S+ \\\n((?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", lock, re.M)
    assert len(packages) == len(re.findall(r"^[A-Za-z0-9].*==", lock, re.M)) > 40
    names = {n.lower() for n, _ in packages}
    assert {"faster-qwen3-tts", "transformers", "starlette", "uvicorn"} <= names and "gradio" not in names
    assert "transformers==5.15.1 " in lock            # 5.24.1 can't load the model


def test_the_model_is_checked_file_by_file():
    sums = (ROOT / "deploy/speech/SHA256SUMS").read_text().splitlines()
    assert all(re.fullmatch(r"[0-9a-f]{64}  \S+", x) for x in sums)
    assert {"model.safetensors", "speech_tokenizer/model.safetensors"} <= {x.split()[1] for x in sums}
