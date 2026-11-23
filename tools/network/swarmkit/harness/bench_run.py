"""Orchestrate ``swarmkit.bench`` holders and pullers, local or over ssh.

A scenario file is JSON::

    {"name": "home-to-sjc3-50M", "size": "50M", "seed": "a",
     "holders": [{"name": "h1", "host": "sjc3", "stripe": 0,
                  "bind": "0.0.0.0", "advertise": "100.101.102.103",
                  "port": 9711}],
     "pullers": [{"name": "p1", "host": "local"}]}

``host`` names an entry of ``--hosts`` (a JSON map ``name -> command
prefix``); ``"local"`` runs here. The prefix is prepended to the bench
command, e.g. an ``ssh ... docker run ...`` that ends where a
``python3 -m tools.network.swarmkit.harness.bench`` argv can follow. Holders
start first (their ready lines carry node key and artifact id), then
every puller fetches concurrently; one JSON result line per scenario.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import threading
import time

BENCH = ["python3", "-m", "tools.network.swarmkit.harness.bench"]


def _cmd(prefix: str, argv: list) -> list:
    if prefix in ("", "local"):
        return BENCH + argv
    return shlex.split(prefix) + [shlex.join(BENCH + argv)]


def run(scenario: dict, hosts: dict, secret: str) -> dict:
    procs, ready = [], []
    try:
        for h in scenario["holders"]:
            argv = ["serve", "--size", scenario["size"],
                    "--seed", scenario.get("seed", "0"), "--secret", secret,
                    "--name", h["name"], "--stripe", str(h.get("stripe", 0)),
                    "--bind", h.get("bind", "127.0.0.1"),
                    "--port", str(h.get("port", 0)),
                    "--max-seconds", str(scenario.get("max_seconds", 1800))]
            if scenario.get("file_dir"):
                argv += ["--file-dir", h.get("file_dir", scenario["file_dir"]),
                         "--segment-size", scenario.get("segment_size", "8M")]
            if h.get("park"):
                argv += ["--park", h["park"]]
            if h.get("advertise"):
                argv += ["--advertise", h["advertise"]]
            if scenario.get("symbol_size"):
                argv += ["--symbol-size", str(scenario["symbol_size"])]
            p = subprocess.Popen(_cmd(hosts.get(h["host"], h["host"]), argv),
                                 stdout=subprocess.PIPE, text=True)
            procs.append(p)
        for p in procs:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError("holder exited before ready")
            ready.append(json.loads(line))
        artifacts = {r["artifact"] for r in ready}
        if len(artifacts) != 1:
            raise RuntimeError(f"holders disagree on artifact: {artifacts}")
        artifact = artifacts.pop()
        peers = [
            f"{r['node']}@relay={h.get('relay_dial', h['park'])}" if h.get("via_relay")
            else f"{r['node']}={r['addr']}"
            for r, h in zip(ready, scenario["holders"])
        ]

        results: dict = {}

        def pull(pl: dict, quit_servers: bool) -> None:
            argv = ["fetch", "--secret", secret, "--artifact", artifact,
                    "--timeout", str(scenario.get("timeout", 1800))]
            for peer in peers:
                argv += ["--peer", peer]
            if quit_servers:
                argv.append("--quit-servers")
            if scenario.get("file_dir"):
                argv += ["--file-dest", pl.get("dest", "/tmp/bench-fetch.obj"),
                         "--window", str(scenario.get("window", 4))]
            if scenario.get("batch"):
                argv += ["--batch", str(scenario["batch"])]
            out = subprocess.run(_cmd(hosts.get(pl["host"], pl["host"]), argv),
                                 stdout=subprocess.PIPE, text=True)
            lines = [l for l in out.stdout.splitlines() if l.startswith("{")]
            results[pl["name"]] = (json.loads(lines[-1]) if lines
                                   else {"ok": False, "rc": out.returncode})

        started = time.time()
        pullers = scenario["pullers"]
        threads = [threading.Thread(target=pull, args=(pl, False))
                   for pl in pullers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # Final holder stats and stop, from the first puller's host
        # (it can reach every holder; this one cannot always).
        argv = ["control", "--secret", secret, "--op", "bench.quit"]
        for peer in peers:
            argv += ["--peer", peer]
        subprocess.run(_cmd(hosts.get(pullers[0]["host"], pullers[0]["host"]),
                            argv), stdout=subprocess.DEVNULL)
        stopped = []
        for p in procs:
            try:
                rest = p.communicate(timeout=60)[0]
            except subprocess.TimeoutExpired:
                p.kill()
                rest = ""
            for l in (rest or "").splitlines():
                if l.startswith("{"):
                    stopped.append(json.loads(l))
        return {"scenario": scenario["name"], "size": scenario["size"],
                "artifact": artifact, "holders": ready, "holders_final": stopped,
                "pullers": results, "wall_s": round(time.time() - started, 2)}
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="swarmkit.bench_run")
    ap.add_argument("scenario", help="scenario JSON file, or - for stdin")
    ap.add_argument("--hosts", default="{}", help="JSON map name -> prefix")
    ap.add_argument("--secret", default=f"bench-{int(time.time())}")
    args = ap.parse_args(argv)
    raw = sys.stdin.read() if args.scenario == "-" else open(args.scenario).read()
    scenarios = json.loads(raw)
    for sc in scenarios if isinstance(scenarios, list) else [scenarios]:
        try:
            result = run(sc, json.loads(args.hosts), args.secret)
        except Exception as exc:
            result = {"scenario": sc["name"], "error": repr(exc)}
        print(json.dumps(result, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
