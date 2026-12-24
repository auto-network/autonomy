"""An installation made from a release, and the release it is offered next.

``deploy/install-published.sh`` names the node's image by digest in ``.env``.
Such a node builds no image of its own: its update takes the images the next
release's file names (``deploy/releases/<tag>.env``), from the code it is about
to install. It is offered releases only: the newest file on its branch, and
the code up to the commit that brought it. That file is written after the
images are built, so a commit id never says whether image and code belong
together; the digests do.

The digest is as trustworthy as the code it comes with, and no more: neither
is signed on this way. The installer checks the images' signatures.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

RELEASES = "deploy/releases"
NODE_IMAGE = "AUTONOMY_IMAGE"
#: What a release's file calls an image, and what .env does.
_IN_ENV = {"AUTONOMY_NODE_IMAGE": NODE_IMAGE,
           "AUTONOMY_SERVICE_GATEWAY_IMAGE": "AUTONOMY_SERVICE_GATEWAY_IMAGE"}
_DIGEST = re.compile(r"[A-Za-z0-9._:/-]+@sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Release:
    tag: str
    commit: str                 # the commit that brought its file
    platforms: tuple[str, ...]
    images: dict[str, str] = field(default_factory=dict)      # by the name in .env
    text: str = ""              # the file as it is
    #: The releases that were SEEN to run on data this one has touched.
    way_back: tuple[str, ...] = ()


def env_values(root: Path) -> dict[str, str]:
    """The node's settings (``.env`` beside the code); empty without one."""
    try:
        lines = (root / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.lstrip().startswith("#"))


def from_a_release(root: Path) -> bool:
    """Whether this node's image is named by digest: it can't be built here."""
    return "@sha256:" in env_values(root).get(NODE_IMAGE, "")


def _read(tag: str, commit: str, text: str) -> Release | None:
    """The release a file names, or None for one from before a file said which
    processors it is for, or with an image that is not a digest."""
    values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    images = {ours: values[theirs] for theirs, ours in _IN_ENV.items() if theirs in values}
    if not values.get("AUTONOMY_PLATFORMS") or NODE_IMAGE not in images \
            or not all(_DIGEST.fullmatch(image) for image in images.values()):
        return None
    return Release(tag, commit, tuple(values["AUTONOMY_PLATFORMS"].split()), images, text,
                   tuple(values.get("AUTONOMY_WAY_BACK", "").split()))


def newest(ref: str, git: Callable[..., str]) -> Release | None:
    """The release that came onto *ref* last. By when its file came, not by
    its name: a tag can end in .2."""
    log = git("log", "--format=%x00%H", "--name-only", "--diff-filter=AM", ref, "--", f"{RELEASES}/*.env", check=False)
    for entry in log.split("\0")[1:]:
        commit, *names = entry.split()
        for name in reversed(names):
            found = _read(Path(name).stem, commit, git("show", f"{commit}:{name}", check=False))
            if found:
                return found
    return None


def fits(root: Path, release: Release, running: str | None) -> bool:
    """Whether the node has *release*'s images: its settings name them, and
    its dashboard was made from it (*running*; None when that can't be told).
    An update cut off in between has written the one and not made the other."""
    have = env_values(root)
    return all(have.get(name) == image for name, image in release.images.items()) \
        and running in (None, release.images[NODE_IMAGE])


def set_images(root: Path, images: dict[str, str]) -> dict[str, str]:
    """Write *images* into ``.env``, whole or not at all. Returns what they
    were, for the way back."""
    path = root / ".env"
    lines, before = path.read_text(encoding="utf-8").splitlines(), env_values(root)
    for name, image in images.items():
        places = [n for n, line in enumerate(lines) if line.startswith(f"{name}=")]
        if places:
            lines[places[-1]] = f"{name}={image}"
        else:
            lines.append(f"{name}={image}")
    fresh = path.with_name(".env.update")
    fresh.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(fresh, path.stat().st_mode & 0o7777)
    os.replace(fresh, path)
    return {name: before[name] for name in images if name in before}


def installed_tag(data_root: Path) -> str:
    """The release this node says it runs (``release/installed.env``); empty when it doesn't."""
    try:
        text = (data_root / "release" / "installed.env").read_text(encoding="utf-8")
    except OSError:
        return ""
    return next((line.split("=", 1)[1] for line in text.splitlines() if line.startswith("AUTONOMY_RELEASE_TAG=")), "")


#: How a node gets back to the release that last answered, as README says it.
#: Its file stays the installed one until a new version has answered.
WAY_BACK_LINES = """\
docker run --rm -v autonomy-data:/data alpine cat /data/release/installed.env > before.env
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/install-published.sh
bash install-published.sh --lock before.env --allow-downgrade"""


def record_installed(data_root: Path, release: Release, at: str) -> None:
    """Note the release the node runs now, as the installer does
    (``release/installed.env``, the ones before it under ``history``)."""
    folder = data_root / "release"
    (folder / "history").mkdir(parents=True, exist_ok=True)
    now = folder / "installed.env"
    if now.exists():
        was = re.search(r"^AUTONOMY_INSTALLED_AT=(.*)$", now.read_text(encoding="utf-8"), re.M)
        now.replace(folder / "history" / f"{(was[1] if was else 'unknown-' + at).replace(':', '')}.env")
    fresh = now.with_suffix(".env.tmp")
    fresh.write_text(f"{release.text.rstrip()}\nAUTONOMY_INSTALLED_AT={at}\n", encoding="utf-8")
    fresh.replace(now)
