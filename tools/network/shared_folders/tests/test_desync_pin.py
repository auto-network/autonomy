"""The pinned desync is in every image that runs it, at folderkit's version.

Kept apart from the tests that run desync: this one reads the Dockerfiles
and must run where no desync binary is installed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools.network.folderkit import desync


@pytest.mark.parametrize("image", ["agents/Dockerfile", "deploy/Dockerfile", "tools/fleet/hostsvc/Dockerfile"])
def test_the_session_node_and_host_service_images_pin_the_same_desync_as_folderkit(image):
    """The session builds the candidate and the host (the node image, or the
    host service for a microVM session) verifies and applies it: all need the
    one pinned desync."""
    dockerfile = (Path(__file__).resolve().parents[4] / image).read_text()
    assert f"ARG DESYNC_VERSION={desync.VERSION}" in dockerfile
    if image == "tools/fleet/hostsvc/Dockerfile":  # microVM hosts are amd64
        assert re.search(rf"ARG DESYNC_SHA256={desync.RELEASE_SHA256['linux_amd64']}\b", dockerfile)
        return
    for arch in ("amd64", "arm64"):
        assert re.search(rf"ARG DESYNC_SHA256_{arch.upper()}={desync.RELEASE_SHA256[f'linux_{arch}']}\b", dockerfile), arch
