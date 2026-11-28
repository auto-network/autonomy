"""golden_base.py, the golden refresh's host-side phase (auto-ioidh): the
base images rebuilt when the base Dockerfiles at the checkout change (read
from agents/image_builder.py itself), not retried after a failure until
they change, then the session builder made current."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.fleet.hostsvc import golden_base

REPO = Path(__file__).resolve().parents[4]


@pytest.fixture
def checkout(tmp_path):
    """A checkout holding image_builder.py and the base inputs it names."""
    root = tmp_path / "checkout"
    (root / "agents").mkdir(parents=True)
    shutil.copy(REPO / "agents" / "image_builder.py", root / "agents" / "image_builder.py")
    for rel in golden_base._constants(str(root))["BASE_INPUTS"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"{rel} v1\n")
    return root


class Host:
    def __init__(self):
        self.calls, self.base_ok, self.images = [], True, False

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0 if self.images else 1, "sha256:x\n", "")
        if argv[-2:] == ["build.sh", "--core-only"] or "agents/build.sh" in argv:
            self.images = self.base_ok
            return subprocess.CompletedProcess(argv, 0 if self.base_ok else 1, "",
                                               "" if self.base_ok else "base build boom")
        if argv == [golden_base.BUILDER]:
            return subprocess.CompletedProcess(
                argv, 0, "golden: data/fc/golden/session-builder-abc123abc123@base, the session "
                         "builder for:\n  autonomy-session sha256:x\n", "")
        raise AssertionError(argv)


def test_the_base_is_built_when_its_inputs_change_then_the_builder_named(checkout, tmp_path):
    host = Host()
    out = golden_base.main(state_dir=str(tmp_path), checkout=str(checkout), run=host)
    assert out == {"ok": True, "builder": "session-builder-abc123abc123"}
    builds = [c for c in host.calls if "agents/build.sh" in c]
    assert builds == [["bash", "agents/build.sh", "--core-only"]]       # the checkout's own command
    host.calls.clear()
    golden_base.main(state_dir=str(tmp_path), checkout=str(checkout), run=host)
    assert not [c for c in host.calls if "agents/build.sh" in c]        # unchanged: not rebuilt
    (checkout / "agents" / "Dockerfile").write_text("agents/Dockerfile v2\n")
    golden_base.main(state_dir=str(tmp_path), checkout=str(checkout), run=host)
    assert [c for c in host.calls if "agents/build.sh" in c]


def test_a_failed_base_build_is_not_retried_until_its_inputs_change(checkout, tmp_path):
    host = Host()
    host.base_ok = False
    out = golden_base.main(state_dir=str(tmp_path), checkout=str(checkout), run=host)
    assert out["ok"] is False and out["log_tail"] == "base build boom"
    host.calls.clear()
    out = golden_base.main(state_dir=str(tmp_path), checkout=str(checkout), run=host)
    assert out["ok"] is False and host.calls == []
    host.base_ok = True
    (checkout / "agents" / "Dockerfile").write_text("agents/Dockerfile fixed\n")
    out = golden_base.main(state_dir=str(tmp_path), checkout=str(checkout), run=host)
    assert out["ok"] is True
    assert json.loads((tmp_path / golden_base.RECORD).read_text())["digest"]


def test_the_builders_name_is_read_whether_it_was_built_or_found():
    assert golden_base.builder_name("exists: data/fc/golden/session-builder-0123456789ab@base\n") \
        == "session-builder-0123456789ab"
    assert golden_base.builder_name("no golden here") is None
