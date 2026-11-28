"""The host's base images and session builder, current (auto-ioidh; design
graph://11b8d0f1-4b0 §6.7): the first phase of the golden refresh, the part
that needs the host's own Docker.

The host service's container has no Docker socket, so it copies this file
into its state directory (the same path on the host) and runs it on the host
as root, as software.py runs the software update:

    nsenter --target 1 --mount -- systemd-run --quiet --wait --pipe --collect \
        --unit <unique> python3 /var/lib/autonomy-hostsvc/golden-base.py

Standard library only (the host's python3). It mirrors the dashboard's
image_builder.build_base, reading that module's own BASE_INPUTS,
BASE_IMAGES and BASE_BUILD_COMMAND from the host's checkout:

1. the base session images are rebuilt with BASE_BUILD_COMMAND when the
   base Dockerfiles at the deployed commit differ from what they were last
   built from, or one is absent; a failed build of the same inputs is not
   retried until they change;
2. the session builder golden is made current with fc-golden-builder, which
   names it from the base images' ids and the guest files (agent, libraries,
   init) and skips a name that exists.

The last line printed is JSON: ``{"ok": true, "builder": NAME}`` or
``{"ok": false, "error": ..., "log_tail": ...}``. The record of the last
base build is ``golden-base.json`` in the state directory.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys

STATE_DIR = "/var/lib/autonomy-hostsvc"
CHECKOUT = "/opt/firecracker/checkout"
BUILDER = "/opt/firecracker/bin/fc-golden-builder"
RECORD = "golden-base.json"
TAIL = 3000


def _constants(checkout: str) -> dict:
    """agents/image_builder.py's BASE_INPUTS, BASE_IMAGES and
    BASE_BUILD_COMMAND, read from the checkout's source."""
    want = {"BASE_INPUTS", "BASE_IMAGES", "BASE_BUILD_COMMAND"}
    with open(os.path.join(checkout, "agents", "image_builder.py")) as f:
        tree = ast.parse(f.read())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and getattr(node.targets[0], "id", None) in want:
            out[node.targets[0].id] = ast.literal_eval(node.value)
    return out


def inputs_hash(checkout: str, paths) -> str:
    h = hashlib.sha256()
    for rel in paths:
        with open(os.path.join(checkout, rel), "rb") as f:
            h.update(rel.encode() + b"\0" + f.read() + b"\0")
    return h.hexdigest()


def identity(images, run=subprocess.run) -> "str | None":
    p = run(["docker", "image", "inspect", "--format", "{{.Id}}", *images],
            capture_output=True, text=True)
    return hashlib.sha256(p.stdout.encode()).hexdigest() if p.returncode == 0 else None


def builder_name(output: str) -> "str | None":
    """The builder golden fc-golden-builder made or found."""
    found = re.findall(r"(?:exists|golden): data/fc/golden/([^@\s]+)@base", output)
    return found[-1] if found else None


def main(state_dir: str = STATE_DIR, checkout: str = CHECKOUT, run=subprocess.run) -> dict:
    record_path = os.path.join(state_dir, RECORD)
    try:
        with open(record_path) as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    c = _constants(checkout)
    content = inputs_hash(checkout, c["BASE_INPUTS"])
    if last.get("error") and last.get("content_hash") == content:
        return {"ok": False, "error": "the base images' last build failed and is not retried "
                                      "until their inputs change",
                "log_tail": last["error"]}
    if last.get("content_hash") != content or not last.get("digest") \
            or identity(c["BASE_IMAGES"], run) is None:
        p = run(c["BASE_BUILD_COMMAND"], cwd=checkout, capture_output=True, text=True)
        digest = identity(c["BASE_IMAGES"], run) if p.returncode == 0 else None
        if digest is None:
            tail = (p.stderr or p.stdout or "").strip()[-TAIL:]
            _write(record_path, {"content_hash": content, "error": tail or "the base build failed"})
            return {"ok": False, "error": "the base images did not build", "log_tail": tail}
        _write(record_path, {"content_hash": content, "digest": digest})
    p = run([BUILDER], capture_output=True, text=True)
    name = builder_name(p.stdout) if p.returncode == 0 else None
    if name is None:
        return {"ok": False, "error": "the session builder did not build",
                "log_tail": (p.stderr or p.stdout or "").strip()[-TAIL:]}
    return {"ok": True, "builder": name}


def _write(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


if __name__ == "__main__":
    print(json.dumps(main()), flush=True)
    sys.exit(0)
