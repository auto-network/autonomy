#!/usr/bin/env python3
"""Board B's in-session probe (design graph://5fcef92a-617 §7 "Probe"; bead
auto-atn3m, E0.2).

Run inside a session (a Home container, an SJC-2 container or a microVM). It
runs one command per capability an agent in the session has, with the
session's own identity, and writes /workspace/output/parity/board-b.json:

    {"v": 1, "run_id": ..., "session": ..., "rows": [
        {"row", "ok", "value", "rc", "stderr", "ms"}, ...]}

Every command has a timeout (60 s); a row that fails records ok: false with
the exit status and the first 400 bytes of stderr, and the remaining rows
still run (D5). The default rows change no shared state; --live adds the
rows that need the operator present (landing a commit, a signed push and an
audited vault release). Stdlib only.

    probe.py --run <id> --driver <session>     # the rows; writes the file
    probe.py --token <value>                   # the crosstalk_in row, after
                                               # the driver's board-b-token
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
import zlib
from pathlib import Path

OUT = Path("/workspace/output/parity/board-b.json")
REPO = Path("/workspace/repo")
TIMEOUT_S = 60.0
STDERR_BYTES = 400
#: The bead the bd row shows, and the start of its title.
BD_BEAD = "auto-aj2uo"
BD_TITLE = "Session microVMs M2 E0: parity harness"
#: primer_facts: the environment a session's machine context comes from.
FACT_ENV = ("AUTONOMY_MACHINE", "AUTONOMY_HOME_MACHINE", "AUTONOMY_LAUNCHED_BY", "GRAPH_API")
PRIMER_LINE = "This session runs on"
TOKEN_PENDING = "waiting for the driver's board-b-token"

DEFAULT_ROWS = ("primer_facts", "graph_api", "crosstalk_out", "crosstalk_in", "share", "bd",
                "browser", "gh", "docker", "agent_test", "vault", "worktree")
LIVE_ROWS = ("land", "push_signed", "vault_release")


def first_bytes(text, limit: int = STDERR_BYTES) -> str:
    """The first *limit* bytes of *text* (bytes or str), as text: cut as
    bytes, then decoded, a character the cut splits replaced."""
    data = text if isinstance(text, bytes) else (text or "").encode("utf-8", "replace")
    return data[:limit].decode("utf-8", "replace")


def row(name, ok, value=None, rc=None, stderr="", ms=0):
    return {"row": name, "ok": bool(ok), "value": value, "rc": rc,
            "stderr": first_bytes(stderr), "ms": int(ms)}


def run(cmd, *, timeout, cwd=None):
    """``(rc, stdout, stderr)`` of *cmd*: rc 127 when it is not on PATH, 124
    when it outlives *timeout*. Output is read as bytes; stdout is decoded
    with replacement, stderr kept as bytes (the row cuts it as bytes)."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd,
                           stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: command not found"
    except subprocess.TimeoutExpired as exc:
        err = exc.stderr if isinstance(exc.stderr, bytes) else b""
        return 124, "", f"{' '.join(cmd)}: timed out after {timeout:g}s\n".encode() + err
    except OSError as exc:
        return 126, "", f"{cmd[0]}: {exc}"
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr


def commands(name, cmds, *, timeout, cwd=None, check=None):
    """Run *cmds* in order; the row fails at the first non-zero exit. *check*
    (the last command's stdout) returns ``(ok, value, why)``."""
    start = time.monotonic()
    out = ""
    for cmd in cmds:
        rc, out, err = run(cmd, timeout=timeout, cwd=cwd)
        if rc != 0:
            return row(name, False, None, rc, err, (time.monotonic() - start) * 1000)
    ok, value, why = check(out) if check else (True, None, "")
    return row(name, ok, value, 0, why, (time.monotonic() - start) * 1000)


# ---- the rows ---------------------------------------------------------------

def primer_facts(args):
    missing = [k for k in FACT_ENV if not os.environ.get(k)]
    primer = Path(os.path.expanduser(args.primer))
    try:
        has_line = any(PRIMER_LINE in line for line in primer.read_text().splitlines())
    except OSError:
        has_line = False
    if not has_line:
        missing.append(f"the {PRIMER_LINE!r} line of {primer}")
    return row("primer_facts", not missing,
               {"home_machine": os.environ.get("AUTONOMY_HOME_MACHINE"),
                "launched_by": os.environ.get("AUTONOMY_LAUNCHED_BY")},
               0 if not missing else 1, "missing: " + ", ".join(missing) if missing else "")


def graph_api(args):
    return commands("graph_api", [["graph", "sessions", "--status"],
                                  ["graph", "search", "parity", "--limit", "1"]],
                    timeout=args.timeout)


def crosstalk_out(args):
    if not args.driver:
        return row("crosstalk_out", False, None, None, "no --driver to send to")
    return commands("crosstalk_out", [["graph", "crosstalk", "send", args.driver,
                                       f"board-b {args.run} {args.session}"]],
                    timeout=args.timeout)


def crosstalk_in(args):
    # Filled by `probe.py --token <value>` when the driver's token arrives.
    return row("crosstalk_in", False, None, None, TOKEN_PENDING)


def _png(path: Path) -> None:
    """A 1x1 PNG."""
    def chunk(kind, data):
        return (len(data).to_bytes(4, "big") + kind + data
                + zlib.crc32(kind + data).to_bytes(4, "big"))
    ihdr = (1).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0])
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                     + chunk(b"IDAT", zlib.compress(b"\x00\x00\x80\xff"))
                     + chunk(b"IEND", b""))


def share(args):
    png = args.out.parent / "board-b-share.png"
    try:
        png.parent.mkdir(parents=True, exist_ok=True)
        _png(png)
    except OSError as exc:
        return row("share", False, None, None, f"cannot write {png}: {exc}")
    return commands("share", [["graph", "share", str(png), "--alt", "Board B probe",
                               "--caption", f"board-b {args.run}"]], timeout=args.timeout)


def bd(args):
    def check(out):
        try:
            rows = json.loads(out)
            title = (rows[0] if isinstance(rows, list) else rows).get("title") or ""
        except (ValueError, IndexError, AttributeError):
            return False, None, "bd show --json did not answer a bead"
        ok = title.startswith(BD_TITLE)
        return ok, None, "" if ok else f"title is {title!r}"
    return commands("bd", [["bd", "show", BD_BEAD, "--json"]], timeout=args.timeout, check=check)


def browser(args):
    return commands("browser", [["agent-browser", "open", "about:blank"],
                                ["agent-browser", "eval", "document.title"]],
                    timeout=args.timeout)


def gh(args):
    def check(out):
        try:
            name = json.loads(out).get("name")
        except (ValueError, AttributeError):
            name = None
        return bool(name), name, "" if name else "gh repo view gave no name"
    return commands("gh", [["gh", "repo", "view", "--json", "name"]], timeout=args.timeout,
                    cwd=args.repo, check=check)


def docker(args):
    return commands("docker", [["docker", "info", "--format", "{{.ServerVersion}}"],
                               ["docker", "ps"]], timeout=args.timeout)


def agent_test(args):
    return commands("agent_test", [["agent-test", "doctor"]], timeout=args.timeout)


def vault(args):
    return commands("vault", [["graph", "vault", "list"]], timeout=args.timeout)


def worktree(args):
    def check(out):
        fields = {line.split(":", 1)[0].strip() for line in out.splitlines() if ":" in line}
        ok = {"Branch", "Target"} <= fields
        return ok, None, "" if ok else "graph worktree status gave no branch and base"
    return commands("worktree", [["graph", "worktree", "status"]], timeout=args.timeout,
                    cwd=args.repo, check=check)


# --live: shared state, only with the operator present (§5, §7).

def land(args):
    return commands("land", [["git", "commit", "--allow-empty", "-q", "-m",
                              f"board-b {args.run} probe commit"],
                             ["graph", "worktree", "merge"]], timeout=args.timeout,
                    cwd=args.repo)


def push_signed(args):
    rc, out, err = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], timeout=args.timeout,
                       cwd=args.repo)
    if rc != 0:
        return row("push_signed", False, None, rc, err)
    return commands("push_signed", [["push-signed", out.strip()]], timeout=args.timeout,
                    cwd=args.repo)


def vault_release(args):
    if not args.vault_item:
        return row("vault_release", False, None, None, "no --vault-item to release")
    return commands("vault_release", [["graph", "vault", "read", args.vault_item]],
                    timeout=args.timeout)


ROW_FNS = {fn.__name__: fn for fn in (
    primer_facts, graph_api, crosstalk_out, crosstalk_in, share, bd, browser, gh, docker,
    agent_test, vault, worktree, land, push_signed, vault_release)}


# ---- the result file -----------------------------------------------------------

def write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".board-b-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, path)


def probe(args) -> dict:
    names = DEFAULT_ROWS + (LIVE_ROWS if args.live else ())
    rows = []
    for name in names:
        try:
            rows.append(ROW_FNS[name](args))
        except Exception as exc:  # noqa: BLE001 - a row's own failure never stops the rest (D5)
            rows.append(row(name, False, None, None, f"{type(exc).__name__}: {exc}"))
    return {"v": 1, "run_id": args.run, "session": args.session, "rows": rows}


def record_token(path: Path, token: str) -> dict:
    """The crosstalk_in row, from the token the driver sent: the other rows
    are kept as the probe wrote them."""
    doc = json.loads(path.read_text())
    doc["rows"] = [row("crosstalk_in", True, token, 0, "") if r.get("row") == "crosstalk_in"
                   else r for r in doc.get("rows") or []]
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--run", default=None, help="the driver's run id")
    ap.add_argument("--driver", default=None, help="the session crosstalk_out writes to")
    ap.add_argument("--token", default=None, help="record the driver's token and exit")
    ap.add_argument("--live", action="store_true",
                    help="add the rows that change shared state (operator present)")
    ap.add_argument("--vault-item", default=None, help="the audited test item --live releases")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--repo", default=str(REPO), help="the workspace repository")
    ap.add_argument("--primer", default="~/.claude/CLAUDE.md")
    ap.add_argument("--timeout", type=float, default=TIMEOUT_S, help="per command, seconds")
    args = ap.parse_args(argv)
    if args.token is not None:
        try:
            doc = record_token(args.out, args.token)
        except (OSError, ValueError) as exc:
            print(f"probe: no result to record the token in ({args.out}): {exc}", file=sys.stderr)
            return 2
        write(args.out, doc)
        return 0
    args.run = args.run or uuid.uuid4().hex[:12]
    args.session = os.environ.get("AUTONOMY_SESSION", "")
    doc = probe(args)
    write(args.out, doc)
    failed = [r["row"] for r in doc["rows"] if not r["ok"] and r["row"] != "crosstalk_in"]
    print(f"board-b {args.run}: {len(doc['rows']) - len(failed)}/{len(doc['rows'])} rows ok"
          + (f"; failed: {', '.join(failed)}" if failed else "") + f" -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
