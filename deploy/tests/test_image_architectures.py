"""The published and the session images build for amd64 and for arm64.

Reads the Dockerfiles; whether an image runs is shown by building it.
"""

import re
import shutil
import subprocess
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


PROGRAMS = {"TAILWIND": "tailwindcss", "DOCKER_CLI": "docker", "BD": "bd", "GH": "gh", "DOLT": "dolt",
            "DESYNC": "desync", "DOCKER_COMPOSE": "/usr/local/lib/docker/cli-plugins/docker-compose"}


def _processor_check(rel: str) -> str:
    return re.search(r"^RUN (own=.*?\n    done)$", (ROOT / rel).read_text(encoding="utf-8"), re.M | re.S)[1]


@pytest.mark.parametrize("rel", [rel for rel in DOCKERFILES if _pins(rel)])
def test_the_build_checks_the_processor_of_every_pinned_program(rel):
    checked = re.search(r"for program in (.*?); do", _processor_check(rel))[1].split()
    assert set(checked) == {PROGRAMS[name.split("_SHA256")[0]] for name in _pins(rel)}


@pytest.mark.parametrize("wrong", [None, "bd", "dolt", "desync"])
def test_a_program_for_another_processor_ends_the_build(tmp_path, wrong):
    for name in ("bd", "dolt", "desync"):
        shutil.copy(shutil.which("true"), tmp_path / name)
    if wrong:
        with (tmp_path / wrong).open("r+b") as program:
            program.seek(18)
            program.write(b"\x08\x00")  # MIPS: no computer these images are built on
    run = subprocess.run(["sh", "-c", _processor_check("agents/Dockerfile")], capture_output=True, text=True,
                         env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert (run.returncode, run.stderr) == (
        (1, f"{wrong} is not for this image's processor\n") if wrong else (0, ""))


def test_the_node_images_programs_are_started_while_it_is_built():
    """Also under emulation, where the finished image can't be run."""
    started = re.search(r'^RUN export HOME="\$\(mktemp -d\)" && cd "\$HOME" .*?rm -rf "\$HOME"$', _instructions("deploy/Dockerfile"), re.M | re.S)[0]
    assert re.findall(r'"([a-z]+) (?:--)?version"', started) == ["bd", "dolt", "desync", "gh", "docker"]
    assert '"docker compose version"' in started and "import raptorq, cryptography" in started


def test_the_step_that_builds_python_packages_leaves_no_toolchain_behind():
    """SEEN in the release images: 1.4 of 2.6 GB were a Rust that pip had fetched.
    Only the same RUN can take it out: a later one hides it, and everybody still downloads it."""
    text = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    step = next(s for s in re.split(r"(?<!\\)\n", text) if "pip install" in s and "requirements.txt" in s)
    assert step.startswith("RUN ") and "/root/.cache" in step[step.rindex("rm -rf"):]
