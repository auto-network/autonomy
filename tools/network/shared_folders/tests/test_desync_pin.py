"""The pinned desync is in both images, at folderkit's version.

Kept apart from the tests that run desync: this one reads two Dockerfiles
and must run where no desync binary is installed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools.network.folderkit import desync


@pytest.mark.parametrize("image", ["agents/Dockerfile", "deploy/Dockerfile"])
def test_the_session_and_node_images_pin_the_same_desync_as_folderkit(image):
    """The session builds the candidate and the host (the node image)
    verifies and applies it: both need the one pinned desync."""
    dockerfile = (Path(__file__).resolve().parents[4] / image).read_text()
    assert f"ARG DESYNC_VERSION={desync.VERSION}" in dockerfile
    assert re.search(rf"ARG DESYNC_SHA256={desync.RELEASE_SHA256['linux_amd64']}\b", dockerfile)
