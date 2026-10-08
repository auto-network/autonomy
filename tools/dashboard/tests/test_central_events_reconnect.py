"""Wrapper for central_events_reconnect.test.mjs — the attention stream is
reopened after the browser gives up on it, and every reopen refetches."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
NODE_TEST = Path(__file__).with_name("central_events_reconnect.test.mjs")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_the_attention_stream_reconnects_and_catches_up():
    result = subprocess.run(
        ["node", "--test", str(NODE_TEST)], cwd=REPO_ROOT,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
