"""The pinned desync binary and the one way this package runs it.

desync (https://github.com/folbricht/desync, BSD-3) is used as it is, as
a subprocess. It is not in the images yet, so :func:`desync_path` finds
it in this order: ``$AUTONOMY_DESYNC``, ``desync`` on ``PATH``, then the
download cache ``/tmp/desync-bin/desync`` that :func:`fetch_pinned`
fills. Whatever is found must report :data:`VERSION`: chunk bytes are
zstd output, and two holders only build identical objects when they run
the same encoder.

Every call passes ``--digest sha256``. desync's default is SHA-512/256,
and an index made with one digest is a hard error under the other.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Optional, Sequence

VERSION = "1.1.5"

# sha256 of the release tarballs, from the release's checksums.txt.
RELEASE_SHA256 = {
    "linux_amd64": "19da8689aff8e85b90c5cafd5999087e390bc5b12982a8a9cea79c9c72c8a412",
    "linux_arm64": "e11e922c24d3232144d68c74a9d62ebd057533ec7d6c082dcb1c68337b2fe8b2",
}

RELEASE_URL = (
    "https://github.com/folbricht/desync/releases/download/"
    "v{version}/desync_{version}_{platform}.tar.gz"
)

CACHE_DIR = Path("/tmp/desync-bin")

DIGEST_ARGS = ("--digest", "sha256")


class DesyncError(RuntimeError):
    """desync is missing, the wrong version, or a call failed."""


def _platform_key() -> str:
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return f"{platform.system().lower()}_{arch}"


def _version_of(binary: str) -> Optional[str]:
    try:
        out = subprocess.run([binary, "version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    # First line: "desync version v1.1.5"; build details follow.
    first = (out.stdout or out.stderr).strip().splitlines()[:1]
    return first[0].split()[-1].lstrip("v") if first else None


def desync_path() -> str:
    """Return the path of a desync binary at :data:`VERSION`."""
    candidates = [os.environ.get("AUTONOMY_DESYNC"), shutil.which("desync"), str(CACHE_DIR / "desync")]
    seen = []
    for candidate in candidates:
        if not candidate or not os.access(candidate, os.X_OK):
            continue
        version = _version_of(candidate)
        if version == VERSION:
            return candidate
        seen.append(f"{candidate} reports {version}")
    detail = "; ".join(seen) or "none found"
    raise DesyncError(f"desync {VERSION} is required ({detail}); run fetch_pinned()")


def fetch_pinned(dest: Path = CACHE_DIR) -> str:
    """Download the pinned release for this platform, verify it, unpack it."""
    key = _platform_key()
    expected = RELEASE_SHA256.get(key)
    if expected is None:
        raise DesyncError(f"no pinned desync {VERSION} checksum for {key}")
    url = RELEASE_URL.format(version=VERSION, platform=key)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as scratch:
        archive = Path(scratch) / "desync.tar.gz"
        with urllib.request.urlopen(url, timeout=120) as response, open(archive, "wb") as out:
            shutil.copyfileobj(response, out)
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
        if actual != expected:
            raise DesyncError(f"desync download {url} has sha256 {actual}, expected {expected}")
        with tarfile.open(archive) as tar:
            member = tar.getmember("desync")
            if not member.isfile():
                raise DesyncError("desync archive entry is not a regular file")
            source = tar.extractfile(member)
            assert source is not None
            target = Path(scratch) / "desync"
            with open(target, "wb") as out:
                shutil.copyfileobj(source, out)
        target.chmod(0o755)
        os.replace(target, dest / "desync")
    return str(dest / "desync")


def run(args: Sequence[str], *, binary: Optional[str] = None) -> str:
    """Run one desync command with the sha256 digest; return its stdout."""
    command = [binary or desync_path(), *DIGEST_ARGS, *args]
    proc = subprocess.run(command, capture_output=True, text=True)
    if proc.returncode != 0:
        raise DesyncError(f"desync {args[0]} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout
