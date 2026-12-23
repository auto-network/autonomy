"""The published and the session images build for amd64 and for arm64.

Reads the Dockerfiles; whether an image runs is shown by building it.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = ["deploy/Dockerfile", "agents/Dockerfile", "agents/Dockerfile.platform",
               "agents/Dockerfile.host-terminal", "agents/Dockerfile.dind"]


def _instructions(rel: str) -> str:
    return "\n".join(line for line in (ROOT / rel).read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("#"))


def _pins(rel: str) -> dict[str, str]:
    return dict(re.findall(r"^ARG (\w+_SHA256\w*)=([0-9a-f]{64})$", _instructions(rel), re.M))


@pytest.mark.parametrize("rel", DOCKERFILES)
def test_no_download_is_tied_to_one_processor(rel):
    tied = re.findall(r"\S*(?:[-_/](?:linux[-_])?(?:amd64|x86_64|x64|arm64|aarch64))\S*", _instructions(rel))
    assert tied == []


@pytest.mark.parametrize("rel", DOCKERFILES)
def test_every_pinned_download_has_a_checksum_for_both_processors(rel):
    pins = _pins(rel)
    for name in pins:
        tool, arch = name.rsplit("_", 1)
        assert arch in ("AMD64", "ARM64"), name
        other = f"{tool}_{'ARM64' if arch == 'AMD64' else 'AMD64'}"
        assert other in pins and pins[other] != pins[name], name
        assert f'{arch.lower()}) sha="${name}"' in _instructions(rel), name


def test_the_same_tool_has_the_same_checksum_in_every_image():
    seen: dict[str, str] = {}
    for rel in DOCKERFILES:
        for name, value in _pins(rel).items():
            assert seen.setdefault(name, value) == value, (rel, name)
    assert len(seen) == 14


@pytest.mark.parametrize("rel", DOCKERFILES)
def test_every_program_downloaded_as_a_file_is_checked(rel):
    """What a maker's own installer or package source fetches is theirs to check."""
    steps = re.split(r"^(?=[A-Z]+ )", _instructions(rel).replace("\\\n", " "), flags=re.M)
    for step in steps:
        fetched = re.findall(r"curl [^|&]*?-o (/\S+)", step)
        for path in fetched:
            assert f'echo "$sha  {path}" | sha256sum -c -' in step, (rel, path)
