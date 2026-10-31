"""Launch a session in a workspace, wait for it, and report its resolved launch spec.

The one session launch-and-wait of the test nodes: fc-testnode session and
tools/fleet/acceptance/run both run it. Runs inside a test node's dashboard
container (ACC_PASSWORD in the environment). argv: workspace-id
timeout-seconds [planted-sha256...].

Launches through POST /api/session/create and waits for the lifecycle to
reach ACTIVE (read through the dashboard's DAO, read-only; the API exposes
only is_live). Launched = ACTIVE, the session container running, and the
workspace repository checked out inside it. When it is not, the session's
persisted startup trace (GET /api/session/<name>/startup-trace) says why.
Without a harness sign-in a codex session ENDs after about five minutes; that
is expected on a node that holds no credential.

It then reports the launch spec as it resolved: what the workspace declares
(env credential references, vault links) and what Docker actually started
(docker inspect: environment, mounts). Values are reported only as a sha256
prefix and whether they match a planted value.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

os.environ["DASHBOARD_API"] = "https://localhost:8080"
from tools.vault import warm_client as w  # noqa: E402
from tools.dashboard.dao import dashboard_db  # noqa: E402

ws, limit, planted = sys.argv[1], float(sys.argv[2]), set(sys.argv[3:])
NAMES = re.compile(r"^(GH_.*|.*GITHUB.*|SSH_AUTH_SOCK|GIT_ASKPASS)$", re.I)
TOKEN = re.compile(r"(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")


def h(v):
    d = hashlib.sha256(v.encode()).hexdigest()
    return d[:12], d in planted


w.unlock(os.environ["ACC_PASSWORD"])
t0 = time.time()
r = w.call("/api/session/create", {"project": ws})
if "tmux_name" not in r:
    print(json.dumps({"ok": False, "create": r}))
    sys.exit(1)
name = r["tmux_name"]
state = None
while time.time() - t0 < limit:
    state = (dashboard_db.get_session(name) or {}).get("state")
    if state in ("ACTIVE", "ENDED", "FAILED"):
        break
    time.sleep(0.5)
active_s = round(time.time() - t0, 1)

findings = []
from agents.workspace_settings import get_workspace  # noqa: E402
spec = get_workspace(ws)
for k, v in (spec.env or {}).items():
    if v.startswith("credential:") and (NAMES.search(k) or "github" in v.lower()):
        findings.append({"where": "launch_spec.workspace_env", "kind": "credential_reference",
                         "name": k, "ref": v})
for link in spec.vault_links or []:
    findings.append({"where": "launch_spec.vault_link", "kind": "vault_link",
                     "name": link.path, "ref": link.key})

insp = json.loads(subprocess.run(["docker", "inspect", name], capture_output=True, text=True).stdout or "[{}]")[0]
env_names = []
for item in (insp.get("Config") or {}).get("Env") or []:
    k, _, v = item.partition("=")
    env_names.append(k)
    m = TOKEN.search(v)
    if (NAMES.search(k) and v) or m:
        d, p = h(m.group(0) if m else v)
        findings.append({"where": "launch_spec.docker_env", "kind": "github_token" if m else "credential_variable",
                         "name": k, "value_sha256_12": d, "planted": p})
mounts = [{"source": m.get("Source"), "destination": m.get("Destination"), "type": m.get("Type"),
           "rw": m.get("RW")} for m in insp.get("Mounts") or []]
for m in mounts:  # /dev/null sources are masks that hide a path, not secrets
    if m["source"] != "/dev/null" and re.search(r"/run/secrets|/\.ssh|\.config/gh|git-credentials|/etc/autonomy/artifacts",
                                                (m["destination"] or "") + (m["source"] or ""), re.I):
        findings.append({"where": "launch_spec.mount", "kind": "secret_mount", "name": m["destination"],
                         "ref": m["source"]})


def sh(*a):
    p = subprocess.run(a, capture_output=True, text=True)
    return p.stdout.strip() or p.stderr.strip()


mount = next((r.mount for r in spec.repos if r.mount), None) or spec.working_dir or "/workspace"
head = sh("docker", "exec", name, "git", "-C", mount, "log", "-1", "--format=%h %s")
origin = sh("docker", "exec", name, "git", "-C", mount, "remote", "get-url", "origin")
running = (insp.get("State") or {}).get("Running") is True
ok = state == "ACTIVE" and running and bool(head) and "fatal" not in head
why = None
if not ok:
    row = dashboard_db.get_session(name) or {}
    why = {k: v for k, v in row.items() if v and any(t in k for t in ("fail", "reason", "error", "startup", "last_message"))}
    trace = w.call(f"/api/session/{name}/startup-trace")
    why["startup_trace"] = {"outcome": trace.get("outcome"), "events": (trace.get("events") or [])[-8:]}
print(json.dumps({"ok": ok, "why": why, "tmux_name": name, "workspace": ws, "state": state,
                  "active_after_s": active_s, "container_running": running, "repo_head": head,
                  "repo_origin": origin, "is_live_api": w.call("/api/session/" + name).get("is_live"),
                  "image": (insp.get("Config") or {}).get("Image"), "env_names": sorted(env_names),
                  "mounts": mounts, "findings": findings}))
sys.exit(0 if ok else 1)
