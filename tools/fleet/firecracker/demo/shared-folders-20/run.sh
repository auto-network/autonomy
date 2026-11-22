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
#   rejoin    nodes admitted but not installed join again (resume)   check: 19 installed
#   setupall  the set-up phases on every member; reported (commit1 is the test)
#   rows      t1 writes the workspace, folder and mount rows in $ORG       check: each 2xx
#   commit1   a fresh session on t1 takes the lease, writes a SQLite database and
#             files, commits; every reader reports the new generation    check: 19 at G, 19 hashes equal
#   commit2   ~150 MB of random data; over 100 MB, so it waits for t1's approval,
#             which t1's operator grants                               check: 19 at G, 19 hashes equal
#   bigdirect ~2 GB of random data, so transfer time dominates the ~10 s sync round
#             (approval as commit2)                                     check: 19 at G, 19 hashes equal
#   screens   GET /api/orgs/$ORG/shared-folders saved from t1, t2 and t20
#   contend   sessions on t2 and t3 ask for the lease at once; the winner
#             releases it                              check: exactly one held, release ok
#   ruleoff   remove the peer rule; probe every node; the verdicts must equal the
#             complete before-probes of 21:31:55Z (that pass took 7 min 22 s)
#   relay     with the rule off, a fresh session on t1 commits ~150 MB (as commit2);
#             every reader reports it                                   check: 19 at G, 19 hashes equal
#   teardown  fc-testnode down --all; the host's rules, interfaces, VM disks and
#             firecracker processes compared with the baseline taken at 21:06Z
#
# Which path carried each commit's transfer: the folder service records none
# (fleet_transfer.py has no telemetry). The host's own counters do: every
# VM-to-VM packet passes the marked fc-testnode-peer ACCEPT in FC-FWD, and
# traffic to the relay leaves by FC-FWD's -i fctn+ -o eno1 ACCEPT (with any
# other internet traffic of the nodes). Each commit step records both
# counters before the commit and after the last reader converges.
# Times: commit_s is from the commit command to its return; each reader's
# seconds are from the commit's return to that reader reporting the generation.
#
# Every step runs under a time limit (BUDGET below) and fails when it runs out.
# Steps over 5 minutes, and why: join (19 claims admitted one at a time),
# commit1/commit2/bigdirect/relay (each launches a session, then waits up to
# its limit for all 19 readers; bigdirect moves ~2 GB),
# ruleoff (the probe pass, measured at 7 min 22 s).
set -uo pipefail
D=/opt/firecracker/testnode-7377c6a1d
. "$D/demo-lib.sh"
# The org under test. Its slug must be what its name derives to (the founder's
# convention, org_ops.local_slug_for_org), or joiners hold it under another
# slug and the founder refuses their pulls (auto-j1n2k).
ORG=${DEMO_ORG:-sfdemo}; ORG_NAME=${DEMO_ORG_NAME:-Shared folders demo}
WS=${DEMO_WS:-sfdemo-app}; FOLDER=demo; MOUNT=/shared/demo
E=${DEMO_EVIDENCE:-$D/evidence}; mkdir -p "$E"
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

# fleetdirect: the machine-local fleet-direct row on every node: listen on
# 9410, advertise only the node's VM address (advertise_auto off: in a
# container it adds bridge addresses that answer as another machine and
# advance the org hello rotation, auto-071xk); then restart and re-warm.
PY_FLEET_DIRECT='
import sys, json
from tools.network import fleet_direct_config as f
addr = sys.argv[1]
f.store(f.FleetDirectConfig(listen_host="0.0.0.0", listen_port=9410, advertise_addrs=(addr,),
                            advertise_auto=False, serve_in="connector", pull_direct=True))
c = f.load()
print(json.dumps({"ok": list(c.advertise_addrs) == [addr] and not c.advertise_auto, "advertise_addrs": list(c.advertise_addrs)}))
'
step_fleetdirect() {
  local n; for n in $(seq 1 20); do
    ( fc-exec "$(idx "$n")" --timeout 120 -- docker exec -u autonomy -w /app -e PYTHONPATH=/app "$DASH" \
        python3 -c "$PY_FLEET_DIRECT" "ws://$(ip_of "$n"):9410" | lastjson > "$E/fleetdirect-t$n.json"
      fc-exec "$(idx "$n")" --timeout 120 -- docker restart "$DASH" >/dev/null ) &
  done; wait
  local ok; ok=$(cat "$E"/fleetdirect-t*.json | grep -c '"ok": true'); log "fleetdirect: row set on $ok/20"
  [ "$ok" = 20 ] || fail "fleetdirect: see $E/fleetdirect-t*.json"
  local i up; for i in $(seq 1 60); do up=0
    for n in $(seq 1 20); do [ "$(healthy "$n")" != 000 ] && up=$((up+1)); done; [ "$up" = 20 ] && break; sleep 2; done
  log "fleetdirect: $up/20 dashboards answering after restart"; [ "$up" = 20 ] || fail "fleetdirect: dashboards did not come back"
  step_warm
}

step_warm() {
  local n; for n in $(seq 1 20); do ( warm "$n" > "$E/warm-t$n.txt" 2>&1 ) & done; wait
  local ok; ok=$(grep -l "vault up: True" "$E"/warm-t*.txt | wc -l)
  log "warm: $ok/20 vaults up"; [ "$ok" = 20 ] || fail "warm: see $E/warm-t*.txt"
}

step_found() {
  member 1 found --slug "$ORG" --name "$ORG_NAME" 2>"$E/found.err" | lastjson > "$E/found.json"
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
  # ledger append on t1), until every join has exited. The pending lines are
  # in .out: fc-exec returns the guest's stderr on stdout.
  local admitted=" " p
  while [ "$(ls "$E"/join-t*.exit 2>/dev/null | wc -l)" -lt 19 ]; do
    for p in $(cat "$E"/join-t*.out 2>/dev/null | grep -o '"event":"pending","persona_pub":"[0-9a-f]*"' | grep -o '[0-9a-f]\{64\}'); do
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

# slug_of <n>: the organization's slug on node n. A joining node installs it
# under a slug of its own (from the org name), so it differs from t1's.
slug_of() {
  [ "$1" = 1 ] && { echo "$ORG"; return; }
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("org") or "")' "$E/join-t$1.json" 2>/dev/null
}

# rejoin: nodes that were admitted but never installed the org (their channel
# dropped while waiting) join again; member.mjs resumes an exhausted invitation.
step_rejoin() {
  local link n todo=(); link=$(jget "$E/invite.json" link)
  for n in $(seq 2 20); do [ -n "$(slug_of "$n")" ] || todo+=("$n"); done
  log "rejoin: ${#todo[@]} nodes: ${todo[*]}"
  for n in "${todo[@]}"; do
    ( cp "$E/join-t$n.out" "$E/join-t$n.first.out"
      member "$n" join --link "$link" --wait-seconds 300 >"$E/join-t$n.out" 2>&1
      lastjson < "$E/join-t$n.out" > "$E/join-t$n.json" ) &
  done; wait
  local miss=0; for n in $(seq 2 20); do [ -n "$(slug_of "$n")" ] || miss=$((miss+1)); done
  log "rejoin: $((19-miss))/19 nodes have the org installed"; [ "$miss" = 0 ] || fail "rejoin: see $E/join-t*.out"
}

# setupall: the set-up phases again on every member, for its own slug.
# Reported, not required: commit1 shows whether sync works.
step_setupall() {
  local n; for n in $(seq 2 20); do
    ( member "$n" setup --org "$(slug_of "$n")" 2>&1 | lastjson > "$E/setup-t$n.json" ) &
  done; wait
  log "setupall: $(python3 - "$E" <<'PY'
import json, glob, sys, collections
rows = [json.load(open(f)) for f in sorted(glob.glob(sys.argv[1] + "/setup-t[0-9]*.json"))]
steps = collections.Counter(f"{x.get('step')}: {x.get('error')}" for r in rows for x in (r.get("setup") or {}).get("failed") or [])
print(f"{sum(1 for r in rows if r.get('ok'))}/{len(rows)} ok; failing steps: " + "; ".join(f"{n}x {k}" for k, n in steps.items()))
PY
)"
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
# Waits on node n until its own store holds the folder row (org sync), up to $3 s.
PY_ROW_SEEN='
import json, sys, time
from tools.graph import ops
slug, folder, limit, t0 = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
row = None
while time.time() - t0 < limit:
    try:
        row = ops.read_set_key("autonomy.org.shared-folder", folder, org=slug, peers=[])
    except Exception as e:
        row = None
    if row:
        break
    time.sleep(1)
print(json.dumps({"ok": bool(row), "seconds": round(time.time() - t0, 1), "payload": (row or {}).get("payload")}))
'
step_rows() {
  local t0; t0=$(date +%s.%N)
  node_py 1 "$PY_ROWS" "$ORG" "$WS" "$FOLDER" "$MOUNT" | lastjson > "$E/rows.json"
  [ "$(jget "$E/rows.json" ok)" = True ] || fail "rows: $(cat "$E/rows.json")"; log "rows: workspace, folder and mount written in $ORG"
  # The proof org sync works: every member reads the folder row from its own store.
  local n; for n in $(seq 2 20); do
    ( fc-exec "$(idx "$n")" --timeout 400 -- docker exec -u autonomy -w /app -e PYTHONPATH=/app "$DASH" \
        python3 -c "$PY_ROW_SEEN" "$(slug_of "$n")" "$FOLDER" 300 "$t0" | lastjson > "$E/rows-seen-t$n.json" ) &
  done; wait
  local seen; seen=$(cat "$E"/rows-seen-t*.json | grep -c '"ok": true')
  log "rows: $seen/19 members hold the folder row; seconds $(for n in $(seq 2 20); do python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["seconds"] if d["ok"] else "-")' "$E/rows-seen-t$n.json"; done | sort -n | tr '\n' ' ')"
  [ "$seen" = 19 ] || fail "rows: the folder row did not reach every member within 300 s; see $E/rows-seen-t*.json"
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
sess_name() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("session") or d.get("tmux_name") or "")' "$1"; }
# fresh_writer <tag>: a new session on t1 for one commit step (codex sessions
# on these credential-less nodes end after about five minutes).
fresh_writer() {
  session 1 "$E/$1-session.json"; local s; s=$(sess_name "$E/$1-session.json")
  [ -n "$s" ] || fail "$1: no session: $(cat "$E/$1-session.json")"; log "$1: writer session $s on t1" >&2; echo "$s"
}
# fwd_bytes: the byte counters of the peer rule and of the nodes' uplink rule.
fwd_bytes() {
  iptables -L FC-FWD -v -x -n | awk '/fc-testnode-peer/ {p=$2} $6=="fctn+" && $7=="eno1" && $3=="ACCEPT" {u=$2} END {printf "{\"peer_rule_bytes\": %d, \"uplink_bytes\": %d}\n", p, u}'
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
# The writer: write the content, start the commit (accepting up to $3 bytes)
# in the background, and set COMMIT_PID. Called directly, never in $(...), so
# the caller can wait for the commit.
write_and_commit() {
  local s=$1 script=$2 max=$3
  in_session 1 "$s" "graph folder acquire $FOLDER --wait 60" > "$E/$4-acquire.txt" 2>&1
  local wp; wp=$(grep -o 'write in: .*' "$E/$4-acquire.txt" | cut -d' ' -f3)
  [ -n "$wp" ] || fail "$4: no working path: $(cat "$E/$4-acquire.txt")"
  in_session 1 "$s" "cd '$wp' && $script && python3 -c 'import hashlib,json,pathlib; r=pathlib.Path(\".\"); print(json.dumps({str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(r.rglob(\"*\")) if p.is_file()}))'" \
    | lastjson > "$E/$4-writer-hashes.json"
  fwd_bytes > "$E/$4-fwd-before.json"
  date +%s.%N > "$E/$4-t0"
  ( in_session 1 "$s" "graph folder commit $FOLDER --max-bytes $max" > "$E/$4-commit.txt" 2>&1; date +%s.%N > "$E/$4-t1" ) &
  COMMIT_PID=$!
}
measure() {   # measure <tag> <generation>
  local tag=$1 gen=$2 t1 n; t1=$(cat "$E/$tag-t1")
  for n in $(seq 2 20); do ( node_py "$n" "$PY_WAIT" "$(slug_of "$n")" "$FOLDER" "$gen" "$t1" | lastjson > "$E/$tag-t$n.json" ) & done; wait
  fwd_bytes > "$E/$tag-fwd-after.json"
  python3 - "$E" "$tag" <<'PY'
import json, sys, glob
E, tag = sys.argv[1:3]
commit_s = float(open(f"{E}/{tag}-t1").read()) - float(open(f"{E}/{tag}-t0").read())
fb, fa = (json.load(open(f"{E}/{tag}-fwd-{x}.json")) for x in ("before", "after"))
w = json.load(open(f"{E}/{tag}-writer-hashes.json"))
rows = [json.load(open(f)) for f in sorted(glob.glob(f"{E}/{tag}-t[0-9]*.json"))]
secs = sorted(r["seconds"] for r in rows if r["ok"])
same = sum(1 for r in rows if r["ok"] and r["hashes"] == w)
head = next((r["head"] for r in rows if r.get("head")), {})
delta = head.get("delta_bytes") or 0
rates = sorted(round(delta / 2**20 / r["seconds"], 1) for r in rows if r["ok"] and r["seconds"] > 0)
s = {"readers_at_generation": len(secs), "hashes_equal": same, "files": len(w),
     "commit_s": round(commit_s, 1),
     "first_s": secs[0] if secs else None, "median_s": secs[len(secs)//2] if secs else None,
     "last_s": secs[-1] if secs else None, "delta_bytes": delta,
     "folder_bytes": head.get("folder_bytes"), "generation": head.get("generation"),
     "reader_MiB_per_s": {"min": rates[0], "median": rates[len(rates)//2], "max": rates[-1]} if rates else None,
     "peer_rule_bytes": fa["peer_rule_bytes"] - fb["peer_rule_bytes"],
     "uplink_bytes": fa["uplink_bytes"] - fb["uplink_bytes"]}
json.dump(s, open(f"{E}/{tag}-summary.json", "w")); print(json.dumps(s))
PY
}

# commit_step <tag> <write-script> <max-bytes> <needs-approval: 0|1>: a fresh
# writer on t1 takes the lease, writes, commits (granting t1's approval when
# the commit is over 100 MB), and the 19 readers are measured.
commit_step() {
  local tag=$1 script=$2 max=$3 approval=$4 s pid
  s=$(fresh_writer "$tag") || exit 1
  write_and_commit "$s" "$script" "$max" "$tag"; pid=$COMMIT_PID
  if [ "$approval" = 1 ]; then
    local id="" i
    for i in $(seq 1 120); do
      central 1 pending shared_folder_commit | lastjson > "$E/$tag-pending.json"
      id=$(python3 -c 'import json,sys; it=json.load(open(sys.argv[1])).get("items") or []; print(it[0]["id"] if it else "")' "$E/$tag-pending.json")
      [ -n "$id" ] && break; sleep 5
    done
    [ -n "$id" ] || fail "$tag: no approval appeared in t1's Central; $(tail -3 "$E/$tag-commit.txt")"
    log "$tag: approval $id waiting in t1's Central; granting as t1's operator"
    central 1 decide "$id" granted | lastjson > "$E/$tag-decide.json"
  fi
  wait "$pid"; log "$tag: $(tail -3 "$E/$tag-commit.txt" | tr '\n' ' ')"
  local gen; gen=$(grep -o 'generation [0-9]*' "$E/$tag-commit.txt" | tail -1 | grep -o '[0-9]*')
  [ -n "$gen" ] || fail "$tag: no generation in $E/$tag-commit.txt"
  in_session 1 "$s" "graph folder release $FOLDER" > "$E/$tag-release.txt" 2>&1
  log "$tag: summary $(measure "$tag" "$gen")"
  [ "$(jget "$E/$tag-summary.json" readers_at_generation)" = 19 ] && [ "$(jget "$E/$tag-summary.json" hashes_equal)" = 19 ] \
    || fail "$tag: not all 19 readers converged with equal hashes; see $E/$tag-t*.json"
}

SQLITE_AND_FILES="python3 -c \"import sqlite3,os; c=sqlite3.connect('notes.db'); c.execute('create table if not exists t(id integer primary key, body text)'); c.executemany('insert into t(body) values (?)', [(os.urandom(256).hex(),) for _ in range(20000)]); c.commit()\" && mkdir -p docs && for i in 1 2 3 4 5; do head -c 200000 /dev/urandom | base64 > docs/file\$i.txt; done"
step_commit1()   { commit_step commit1 "$SQLITE_AND_FILES" 100000000 0; }
step_commit2()   { commit_step commit2 "head -c 150000000 /dev/urandom > big150.bin" 300000000 1; }
step_bigdirect() { commit_step bigdirect "head -c 2000000000 /dev/urandom > big2g.bin" 4000000000 1; }
step_relay()     { commit_step relay "head -c 150000000 /dev/urandom > relay150.bin" 300000000 1; }

PY_VIEW='
import json, os, sys
from tools.vault import warm_client as w
w.unlock(os.environ["PW"])
print(json.dumps(w.call("/api/orgs/" + sys.argv[1] + "/shared-folders")))
'
step_screens() {
  local n; for n in 1 2 20; do node_py "$n" "$PY_VIEW" "$(slug_of "$n")" | lastjson > "$E/screen-t$n.json"; done
  log "screens: $(for n in 1 2 20; do python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); f=(d.get("folders") or [{}])[0]; print(sys.argv[2], (f.get("head") or {}).get("generation"), (f.get("local") or {}).get("state"))' "$E/screen-t$n.json" "t$n"; done | tr '\n' ' ')"
}

step_contend() {
  local a b; session 2 "$E/contend-t2.json"; session 3 "$E/contend-t3.json"
  a=$(sess_name "$E/contend-t2.json"); b=$(sess_name "$E/contend-t3.json")
  [ -n "$a" ] && [ -n "$b" ] || fail "contend: sessions did not start"
  ( in_session 2 "$a" "graph folder acquire $FOLDER --wait 60" > "$E/contend-t2.txt" 2>&1 ) &
  ( in_session 3 "$b" "graph folder acquire $FOLDER --wait 60" > "$E/contend-t3.txt" 2>&1 ) &
  wait
  local held; held=$(grep -l 'write in:' "$E/contend-t2.txt" "$E/contend-t3.txt" | wc -l)
  log "contend: $held of 2 got the lease; t2: $(head -1 "$E/contend-t2.txt"); t3: $(head -1 "$E/contend-t3.txt")"
  [ "$held" = 1 ] || fail "contend: expected exactly one holder"
  # The winner releases, so the relay step's writer on t1 can take the lease.
  local wn ws; if grep -q 'write in:' "$E/contend-t2.txt"; then wn=2 ws=$a; else wn=3 ws=$b; fi
  in_session "$wn" "$ws" "graph folder release $FOLDER --discard-uncommitted && graph folder status $FOLDER" > "$E/contend-release.txt" 2>&1 \
    || fail "contend: t$wn could not release: $(cat "$E/contend-release.txt")"
  log "contend: t$wn released: $(tail -1 "$E/contend-release.txt")"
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

declare -A BUDGET=([fleetdirect]=300 [warm]=120 [found]=300 [role]=120 [invite]=300 [join]=1500 [rejoin]=600 [setupall]=600 [rows]=420
                   [commit1]=900 [commit2]=1200 [bigdirect]=2400 [screens]=180 [contend]=600
                   [ruleoff]=720 [relay]=1500 [teardown]=300)
STEPS="fleetdirect warm found role invite join rejoin setupall rows commit1 commit2 bigdirect screens contend ruleoff relay teardown"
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
