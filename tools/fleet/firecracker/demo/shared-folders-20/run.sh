#!/bin/bash
# The shared-folder 20-member demo on SJC-4 (bead auto-laqyb), as one script.
# Run as root on the host:  run.sh <step>   (or: run.sh all)
#
# Steps, in order. Each prints what it did, saves its outputs under $E, and
# exits non-zero at the first failed check.
#   warm      re-warm every node's vault (the port-9410 override restarted its dashboard)
#   found     t1 founds org $ORG                        check: ok, setup.ready
#   role      t1 defines role "member" (admin-ack, 1)  check: ok
#   invite    t1 mints one 19-use invitation and publishes its join link   check: link
#   join      t2..t20 join through the link; t1 admits each pending claim  check: 19 ok
#   rows      t1 writes the workspace, folder and mount rows in $ORG       check: each 2xx
#   writer    launch a session on t1 in workspace $WS                      check: ACTIVE
#   commit1   the session takes the lease, writes a SQLite database and files,
#             commits; every reader reports the new generation             check: 19 at G, hashes equal
#   commit2   a ~150 MB commit: it waits for approval, which t1's operator grants
#   contend   sessions on t2 and t3 ask for the lease at once              check: exactly one held
#   ruleoff   remove the peer rule; probe every node; the verdicts must equal the
#             complete before-probes of 21:31:55Z (that pass took 7 min 22 s)
#   relay     with the rule off, a session on t1 commits again; every reader reports it
#   teardown  fc-testnode down --all; the host's rules, interfaces, VM disks and
#             firecracker processes compared with the baseline taken at 21:06Z
# TODO screenshots of Shared mounts on three nodes: the node dashboards are
# reachable only from the SJC-4 host, which has no browser. Needs a decision:
# agent-browser on the host, or the screen's data (GET /api/orgs/<org>/shared-folders) instead.
#
# Every step runs under a time limit (BUDGET below) and fails when it runs out.
# Steps over 5 minutes, and why: join (19 claims admitted one at a time),
# commit1/commit2/relay (each waits up to its limit for all 19 readers),
# ruleoff (the probe pass, measured at 7 min 22 s).
set -uo pipefail
D=/opt/firecracker/testnode-7377c6a1d
. "$D/demo-lib.sh"
ORG=sfdemo; WS=sfdemo-app; FOLDER=demo; MOUNT=/shared/demo
E=$D/evidence; mkdir -p "$E"
log() { echo "[$(date -u +%T)] $*" | tee -a "$E/run.log"; }
fail() { log "FAIL: $*"; exit 1; }
jget() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1]));
for k in sys.argv[2].split("."): d=d[k] if not k.isdigit() else d[int(k)]
print(d)' "$1" "$2"; }
# The last JSON object a command printed (fc-exec and docker may add lines).
lastjson() { grep '^{' | tail -1; }

# Python in node n's dashboard container with the node's password as PW.
node_py() {
  local n=$1 code=$2; shift 2
  python3 -c 'import json,sys; print(json.dumps({"PW": open(sys.argv[1]).read().rstrip("\n")}))' \
      "$STATE/t$n/password" \
    | fc-exec "$(idx "$n")" --timeout 1200 --env-stdin -- \
        docker exec -u autonomy -w /app -e PYTHONPATH=/app -e PW -e DASHBOARD_API=https://localhost:8080 "$DASH" \
        python3 -c "$code" "$@"
}
# tools/fleet/acceptance/node/central.py as node n's operator.
central() {
  local n=$1; shift
  python3 -c 'import json,sys; print(json.dumps({"ACC_PASSWORD": open(sys.argv[1]).read().rstrip("\n")}))' \
      "$STATE/t$n/password" \
    | fc-exec "$(idx "$n")" --timeout 600 --env-stdin -- \
        docker exec -u autonomy -w /app -e PYTHONPATH=/app -e ACC_PASSWORD "$DASH" \
        python3 tools/fleet/acceptance/node/central.py "$@"
}
# A command inside node n's session container $2.
in_session() { local n=$1 s=$2; shift 2; fc-exec "$(idx "$n")" --timeout 1200 -- docker exec "$s" bash -lc "$*"; }

step_warm() {
  local n; for n in $(seq 1 20); do ( warm "$n" > "$E/warm-t$n.txt" 2>&1 ) & done; wait
  local ok; ok=$(grep -l "vault up: True" "$E"/warm-t*.txt | wc -l)
  log "warm: $ok/20 vaults up"; [ "$ok" = 20 ] || fail "warm: see $E/warm-t*.txt"
}

step_found() {
  member 1 found --slug "$ORG" --name "Shared folders demo" 2>"$E/found.err" | lastjson > "$E/found.json"
  log "found: $(cat "$E/found.json")"
  [ "$(jget "$E/found.json" ok)" = True ] || fail "found (setup.ready must be true; stderr in $E/found.err)"
}

step_role() {
  member 1 define-role --org "$ORG" --name member --threshold 1 2>"$E/role.err" | lastjson > "$E/role.json"
  [ "$(jget "$E/role.json" ok)" = True ] || fail "define-role: $(cat "$E/role.json")"; log "role: member defined"
}

step_invite() {
  member 1 invite --org "$ORG" --role member --max-uses 19 --ttl-seconds 86400 --publish-link \
      --org-uuid "$(jget "$E/found.json" org_id)" 2>"$E/invite.err" | lastjson > "$E/invite.json"
  [ "$(jget "$E/invite.json" ok)" = True ] || fail "invite: $(cat "$E/invite.json") $(tail -3 "$E/invite.err")"
  log "invite: $(jget "$E/invite.json" invite_ref) link published"
}

step_join() {
  local link ref n t0; link=$(jget "$E/invite.json" link); ref=$(jget "$E/invite.json" invite_ref); t0=$(date +%s)
  for n in $(seq 2 20); do
    ( member "$n" join --link "$link" --wait-seconds 1800 >"$E/join-t$n.out" 2>"$E/join-t$n.err"; echo $? >"$E/join-t$n.exit" ) &
  done
  # Admit each claim as it goes pending, one at a time (each admission is a
  # ledger append on t1), until every join has exited.
  local admitted=" " p
  while [ "$(ls "$E"/join-t*.exit 2>/dev/null | wc -l)" -lt 19 ]; do
    for p in $(cat "$E"/join-t*.err 2>/dev/null | grep -o '"event":"pending","persona_pub":"[0-9a-f]*"' | grep -o '[0-9a-f]\{64\}'); do
      case "$admitted" in *" $p "*) continue ;; esac
      member 1 admit --org "$ORG" --invite-ref "$ref" --persona "$p" 2>>"$E/admit.err" | lastjson >> "$E/admit.jsonl"
      admitted="$admitted$p "; log "admitted ${p:0:12} ($(echo $admitted | wc -w)/19)"
    done
    sleep 3
  done
  wait
  local ok=0; for n in $(seq 2 20); do
    lastjson < "$E/join-t$n.out" > "$E/join-t$n.json"; [ "$(jget "$E/join-t$n.json" ok 2>/dev/null)" = True ] && ok=$((ok+1))
  done
  log "join: $ok/19 joined and set up in $(( $(date +%s) - t0 )) s"; [ "$ok" = 19 ] || fail "join: see $E/join-t*.{json,err}"
}

PY_ROWS='
import json, os, sys
from tools.vault import warm_client as w
w.unlock(os.environ["PW"])
org, ws, folder, mount = sys.argv[1:5]
rows = [
  ("autonomy.workspace", 2, ws, {"name": "Shared folders demo", "image": "autonomy-session-platform",
      "harness": "codex", "working_dir": "/workspace/sandbox-app",
      "repos": [{"host": "github.com", "repo": "autonomy-sandbox/sandbox-app",
                 "mount": "/workspace/sandbox-app", "writable": True}]}),
  ("autonomy.org.shared-folder", 1, folder, {"name": "Demo folder",
      "description": "Shared-folder demo across 20 test members"}),
  ("autonomy.workspace.mount", 3, ws + ":" + folder, {"container_path": mount, "kind": "dir", "mode": "ro",
      "visibility": "organization", "shared_folder": folder, "name": "Demo folder"}),
]
out = []
for set_id, rev, key, payload in rows:
    r = w.call("/api/graph/setting", {"set_id": set_id, "schema_revision": rev, "key": key, "payload": payload}, org=org)
    out.append({"set_id": set_id, "key": key, "ok": not r.get("_status"), "response": r})
print(json.dumps({"ok": all(x["ok"] for x in out), "rows": out}))
'
step_rows() {
  node_py 1 "$PY_ROWS" "$ORG" "$WS" "$FOLDER" "$MOUNT" | lastjson > "$E/rows.json"
  [ "$(jget "$E/rows.json" ok)" = True ] || fail "rows: $(cat "$E/rows.json")"; log "rows: workspace, folder and mount written in $ORG"
}

# session <n> <file>: launch a session on node n in $WS (the acceptance launcher).
session() {
  local n=$1 f=$2
  python3 -c 'import json,sys; print(json.dumps({"ACC_PASSWORD": open(sys.argv[1]).read().rstrip("\n")}))' \
      "$STATE/t$n/password" \
    | fc-exec "$(idx "$n")" --timeout 600 --env-stdin -- \
        docker exec -u autonomy -w /app -e PYTHONPATH=/app -e ACC_PASSWORD "$DASH" \
        python3 tools/fleet/acceptance/node/session.py "$WS" 300 | lastjson > "$f"
}
step_writer() {
  session 1 "$E/writer.json"
  local s; s=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("session") or d.get("tmux_name") or "")' "$E/writer.json")
  [ -n "$s" ] || fail "writer: $(cat "$E/writer.json")"; echo "$s" > "$E/writer.name"; log "writer: session $s on t1"
}

# Every reader polls its own folder service until it reports generation $1,
# then hashes its copy; prints one JSON line per node.
PY_WAIT='
import hashlib, json, os, sys, time
from pathlib import Path
from tools.vault import warm_client as w
from tools.network.shared_folders import paths
w.unlock(os.environ["PW"])
org, folder, gen, t0 = sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
deadline = time.time() + 1800; last = None
while time.time() < deadline:
    view = w.call(f"/api/orgs/{org}/shared-folders")
    f = next((x for x in view.get("folders") or [] if x.get("id") == folder), None)
    last = (f or {}).get("local")
    if last and last.get("generation", 0) >= gen and last.get("state") == "current":
        break
    time.sleep(0.5)
seen = time.time() - t0
root = paths.read_path(org, folder)
hashes = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
          for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {}
print(json.dumps({"ok": bool(last and last.get("generation", 0) >= gen), "seconds": round(seen, 1),
                  "local": last, "head": (f or {}).get("head"), "hashes": hashes}))
'
# The writer: write the content, commit (accepting up to $3 bytes), print the result and the writer-side hashes.
write_and_commit() {
  local s=$1 script=$2 max=$3
  in_session 1 "$s" "graph folder acquire $FOLDER --wait 60" > "$E/$4-acquire.txt" 2>&1
  local wp; wp=$(grep -o 'write in: .*' "$E/$4-acquire.txt" | cut -d' ' -f3)
  [ -n "$wp" ] || fail "$4: no working path: $(cat "$E/$4-acquire.txt")"
  in_session 1 "$s" "cd '$wp' && $script && python3 -c 'import hashlib,json,pathlib; r=pathlib.Path(\".\"); print(json.dumps({str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(r.rglob(\"*\")) if p.is_file()}))'" \
    | lastjson > "$E/$4-writer-hashes.json"
  date +%s.%N > "$E/$4-t0"
  in_session 1 "$s" "graph folder commit $FOLDER --max-bytes $max" > "$E/$4-commit.txt" 2>&1 &
  echo $!
}
measure() {   # measure <tag> <generation>
  local tag=$1 gen=$2 t0 n; t0=$(cat "$E/$tag-t0")
  for n in $(seq 2 20); do ( node_py "$n" "$PY_WAIT" "$ORG" "$FOLDER" "$gen" "$t0" | lastjson > "$E/$tag-t$n.json" ) & done; wait
  python3 - "$E" "$tag" <<'PY'
import json, sys, glob
E, tag = sys.argv[1:3]
w = json.load(open(f"{E}/{tag}-writer-hashes.json"))
rows = [json.load(open(f)) for f in sorted(glob.glob(f"{E}/{tag}-t*.json"))]
secs = sorted(r["seconds"] for r in rows if r["ok"])
same = sum(1 for r in rows if r["ok"] and r["hashes"] == w)
head = next((r["head"] for r in rows if r.get("head")), {})
s = {"readers_at_generation": len(secs), "hashes_equal": same, "files": len(w),
     "first_s": secs[0] if secs else None, "median_s": secs[len(secs)//2] if secs else None,
     "last_s": secs[-1] if secs else None, "delta_bytes": head.get("delta_bytes"),
     "folder_bytes": head.get("folder_bytes"), "generation": head.get("generation")}
json.dump(s, open(f"{E}/{tag}-summary.json", "w")); print(json.dumps(s))
PY
}

step_commit1() {
  local s; s=$(cat "$E/writer.name")
  local pid; pid=$(write_and_commit "$s" \
    "python3 -c \"import sqlite3,os; c=sqlite3.connect('notes.db'); c.execute('create table if not exists t(id integer primary key, body text)'); c.executemany('insert into t(body) values (?)', [(os.urandom(256).hex(),) for _ in range(20000)]); c.commit()\" && mkdir -p docs && for i in 1 2 3 4 5; do head -c 200000 /dev/urandom | base64 > docs/file\$i.txt; done" \
    100000000 commit1)
  wait "$pid"; log "commit1: $(tail -3 "$E/commit1-commit.txt" | tr '\n' ' ')"
  local gen; gen=$(grep -o 'generation [0-9]*' "$E/commit1-commit.txt" | tail -1 | grep -o '[0-9]*')
  [ -n "$gen" ] || fail "commit1: no generation in $E/commit1-commit.txt"
  log "commit1: summary $(measure commit1 "$gen")"
  [ "$(jget "$E/commit1-summary.json" readers_at_generation)" = 19 ] && [ "$(jget "$E/commit1-summary.json" hashes_equal)" = 19 ] \
    || fail "commit1: not all readers converged; see $E/commit1-t*.json"
}

step_commit2() {
  local s; s=$(cat "$E/writer.name")
  local pid; pid=$(write_and_commit "$s" "head -c 150000000 /dev/urandom > big.bin" 300000000 commit2)
  # The commit waits for t1's operator; find the item and grant it.
  local id="" i
  for i in $(seq 1 60); do
    central 1 pending shared_folder_commit | lastjson > "$E/commit2-pending.json"
    id=$(python3 -c 'import json,sys; it=json.load(open(sys.argv[1])).get("items") or []; print(it[0]["id"] if it else "")' "$E/commit2-pending.json")
    [ -n "$id" ] && break; sleep 5
  done
  [ -n "$id" ] || fail "commit2: no approval appeared in t1's Central; $(tail -3 "$E/commit2-commit.txt")"
  log "commit2: approval $id waiting in t1's Central; granting as t1's operator"
  central 1 decide "$id" granted | lastjson > "$E/commit2-decide.json"
  wait "$pid"; log "commit2: $(tail -3 "$E/commit2-commit.txt" | tr '\n' ' ')"
  local gen; gen=$(grep -o 'generation [0-9]*' "$E/commit2-commit.txt" | tail -1 | grep -o '[0-9]*')
  [ -n "$gen" ] || fail "commit2: no generation in $E/commit2-commit.txt"
  log "commit2: summary $(measure commit2 "$gen")"
  [ "$(jget "$E/commit2-summary.json" readers_at_generation)" = 19 ] || fail "commit2: not all readers converged"
}

step_contend() {
  local a b; session 2 "$E/contend-t2.json"; session 3 "$E/contend-t3.json"
  a=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("session") or d.get("tmux_name") or "")' "$E/contend-t2.json")
  b=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("session") or d.get("tmux_name") or "")' "$E/contend-t3.json")
  [ -n "$a" ] && [ -n "$b" ] || fail "contend: sessions did not start"
  # The writer on t1 releases first so the lease is free.
  in_session 1 "$(cat "$E/writer.name")" "graph folder release $FOLDER --discard-uncommitted" > "$E/contend-release.txt" 2>&1
  ( in_session 2 "$a" "graph folder acquire $FOLDER --wait 60" > "$E/contend-t2.txt" 2>&1 ) &
  ( in_session 3 "$b" "graph folder acquire $FOLDER --wait 60" > "$E/contend-t3.txt" 2>&1 ) &
  wait
  local held; held=$(grep -l 'write in:' "$E/contend-t2.txt" "$E/contend-t3.txt" | wc -l)
  log "contend: $held of 2 got the lease; t2: $(head -1 "$E/contend-t2.txt"); t3: $(head -1 "$E/contend-t3.txt")"
  [ "$held" = 1 ] || fail "contend: expected exactly one holder"
}

step_ruleoff() {
  # The pass stopped at 23:2xZ is incomplete; it is kept, renamed, so that
  # peer-rule off compares with the complete pass of 21:31:55Z.
  local P=$STATE/probes
  [ -d "$P/before-20261121T231826Z" ] && mv "$P/before-20261121T231826Z" "$P/aborted-20261121T231826Z"
  "$D/fc-testnode" peer-rule off > "$E/ruleoff.txt" 2>&1; local rc=$?
  log "ruleoff: $(tail -2 "$E/ruleoff.txt" | tr '\n' ' ')"
  [ $rc = 0 ] || fail "ruleoff: see $E/ruleoff.txt"
}

step_relay() {
  local s; s=$(cat "$E/writer.name")
  local pid; pid=$(write_and_commit "$s" "mkdir -p relay && for i in 1 2 3; do head -c 300000 /dev/urandom | base64 > relay/r\$i.txt; done" 100000000 relay)
  wait "$pid"; log "relay: $(tail -3 "$E/relay-commit.txt" | tr '\n' ' ')"
  local gen; gen=$(grep -o 'generation [0-9]*' "$E/relay-commit.txt" | tail -1 | grep -o '[0-9]*')
  [ -n "$gen" ] || fail "relay: no generation in $E/relay-commit.txt"
  log "relay: summary $(measure relay "$gen")"
  [ "$(jget "$E/relay-summary.json" readers_at_generation)" = 19 ] || fail "relay: not all readers converged"
}

host_state() {   # the comparable parts of the host, without counters
  iptables-save | grep -v '^#' | sed 's/\[[0-9]*:[0-9]*\]//'
  ip -o link show | awk -F': ' '{print $2}' | grep -E '^(fctn|fcs|fctap)' | sort
  zfs list -H -o name | grep '^data/fc/vm/' | sort
  pgrep -a -x firecracker | grep -o -- '--id [^ ]*' | sort
}
step_teardown() {
  "$D/fc-testnode" down --all > "$E/teardown.txt" 2>&1 || fail "teardown: see $E/teardown.txt"
  host_state > "$E/host-after.txt"
  if diff "$D/host-before.txt" "$E/host-after.txt" > "$E/host-diff.txt"; then
    log "teardown: host state equals the 21:06Z baseline"
  else
    fail "teardown: host differs from the baseline; see $E/host-diff.txt"
  fi
}

declare -A BUDGET=([warm]=120 [found]=300 [role]=120 [invite]=300 [join]=1500 [rows]=120 [writer]=420
                   [commit1]=900 [commit2]=1200 [contend]=600 [ruleoff]=720 [relay]=1200 [teardown]=300)
STEPS="warm found role invite join rows writer commit1 commit2 contend ruleoff relay teardown"
one() {   # one step under its time limit
  local s=$1 b=${BUDGET[$1]}; log "== $s (limit ${b}s)"; local t0; t0=$(date +%s)
  timeout --kill-after=10 "$b" "$0" --inner "$s"; local rc=$?
  [ $rc = 124 ] && log "FAIL: $s exceeded its ${b}s limit"
  log "== $s rc=$rc in $(( $(date +%s) - t0 ))s"; return $rc
}
case "${1:-}" in
  --inner) "step_$2" ;;
  all) for s in $STEPS; do one "$s" || exit 1; done ;;
  *) [ -n "${1:-}" ] && declare -F "step_$1" >/dev/null || { echo "usage: run.sh all | $STEPS"; exit 2; }
     one "$1" ;;
esac
