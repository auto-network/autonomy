"""The host service's entry point (milestone 1: one process in a root container).

    python3 -m tools.fleet.hostsvc serve      container main: identity, network rules, the session app
                                         served to each organization joined (org_serving)
    python3 -m tools.fleet.hostsvc start --session S --golden G --session-disk-id UUID
                                         [--vcpu N] [--mem-mib M] [--session-gib G] [--scratch-gib G]
    python3 -m tools.fleet.hostsvc stop --session S
    python3 -m tools.fleet.hostsvc list
    python3 -m tools.fleet.hostsvc golden --image-ref REF [--name N] [--builder B] < recipe
                                         build a workspace's session golden inside a builder VM
    python3 -m tools.fleet.hostsvc identity --org <genesis id>
                                         the host's identity in that organization (the key an
                                         administrator invites, and its serving key); the seed
                                         is made on first use (identity.py)
    python3 -m tools.fleet.hostsvc join --invitation <code>
                                         claim an administrator's key-bound invite to the host
                                         role with that identity, and record the organization
                                         (join.py)

start/stop/list print one JSON object; a refusal prints {"ok": false, "refusal", "detail"}
and exits 1. The session API (work breakdown C1) calls the same Lifecycle.
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys

from tools.fleet.hostsvc.vmlife import HostError, Lifecycle


def _print(obj):
    print(json.dumps(obj, sort_keys=True), flush=True)


def configure_logging() -> None:
    """INFO and above to stderr, the container's log (auto-byylv): the
    serving, proof and connector lines are info, and with no configuration
    only warnings printed."""
    import logging

    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def raise_file_limit() -> None:
    """Take every open file the system allows this process. A container is
    often given 1,024 to begin with, and each viewer, session and store
    holds some."""
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    except (OSError, ValueError) as e:
        print(f"hostsvc: open files: {soft}, not raised to {hard}: {e}", flush=True)
        return
    print(f"hostsvc: open files: {soft} -> {hard}", flush=True)


def serve(life: Lifecycle) -> int:
    configure_logging()
    raise_file_limit()
    # The host's own identity, made at first start (auto-yhsbs, A4).
    from tools.fleet.hostsvc import identity

    try:
        host = identity.ensure()
    except identity.IdentityError as e:
        print(f"hostsvc: identity {e.code}: {e.detail}", flush=True)
        return 1
    print(f"hostsvc: identity machine_id={host.machine_id}", flush=True)
    r = subprocess.run(["fc-net-up"], capture_output=True, text=True)
    print(f"hostsvc: fc-net-up rc={r.returncode} {r.stdout.strip()} {r.stderr.strip()}", flush=True)
    if r.returncode != 0:
        return 1
    for v in life.status():
        print(f"hostsvc: found {v['vmid']} session={v['session']} running={v['running']} "
              f"pid={v['firecracker_pid']}", flush=True)
    return asyncio.run(serve_organizations(life, host))


async def serve_organizations(life: Lifecycle, host, *, orgs_dir=None, connector_factory=None,
                              stop: "asyncio.Event | None" = None, measures=None,
                              state_dir: str | None = None, fleet_dirs: dict | None = None) -> int:
    """The session app (session_api.build), its lifespan run here, answering
    each organization the host joined over that organization's member channel
    (org_serving): no listener and no port (auto-yhsbs.3)."""
    from tools.fleet.hostsvc import fleet_runtime, guest_link, org_serving, session_api

    serving = None

    def host_pubs():
        # The key each joined organization's grants name this host by.
        return {host.serving(g).public_hex for g in serving.served} if serving else set()

    def host_key_for(genesis):
        # This host's key in the calling organization, only if it joined it.
        return host.serving(genesis).public_hex if serving and genesis in serving.served else None

    async def forward(grant, payload, request_body=None):
        # The session relay's calls to members' dashboards, over the
        # organization's channel (auto-yhsbs.5).
        return await serving.forward(grant, payload, request_body)

    from tools.fleet.hostsvc import collect, golden_build

    sessions_dir = state_dir or session_api.STATE_DIR
    collectors = collect.Collectors(
        life, state_dir=os.path.dirname(sessions_dir), sessions_dir=sessions_dir,
        reap=lambda: golden_build.reap_orphans(life, say=lambda m: print(f"hostsvc: {m}", flush=True)))
    app = session_api.build(life, host_machine_pub=host_pubs, host_key_for=host_key_for,
                            connector=guest_link.VsockConnector(life), measures=measures,
                            forward=forward, collectors=collectors,
                            **({"state_dir": state_dir} if state_dir else {}))
    serving = org_serving.HostOrgServing(app, host, orgs_dir=orgs_dir,
                                         connector_factory=connector_factory)
    # The reclaim's owner check: who added this host to the caller's organization.
    app.state.service.host_owner = serving.owner
    # POST /api/host/ledger hands a delivered ledger to it (auto-lndht).
    app.state.serving = serving
    # The organizations' fleet sync and shared-folder copies (auto-grlu2).
    serving.fleet = fleet = fleet_runtime.HostFleetRuntime(serving, host, life=life,
                                                           **(fleet_dirs or {}))
    # The shared-folder routes use its folder service and volumes (auto-z766l).
    app.state.folders.bind(fleet)
    if stop is None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
    async with app.router.lifespan_context(app):
        await fleet.start()
        task = asyncio.get_running_loop().create_task(serving.run_forever())
        await asyncio.sleep(0)
        print(f"hostsvc: ready; organizations: {', '.join(serving.load()) or 'none joined'}",
              flush=True)
        await stop.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await serving.stop()
        await fleet.stop()
    # VMs are deliberately left running: they are not ours to stop on an update.
    print("hostsvc: exiting; VMs keep running", flush=True)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="hostsvc")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    s = sub.add_parser("start")
    s.add_argument("--session", required=True)
    s.add_argument("--golden", required=True)
    s.add_argument("--session-disk-id", required=True)
    s.add_argument("--vcpu", type=int, default=16)
    s.add_argument("--mem-mib", type=int, default=16384)
    s.add_argument("--session-gib", type=int, default=16)
    s.add_argument("--scratch-gib", type=int, default=64)
    t = sub.add_parser("stop")
    t.add_argument("--session", required=True)
    sub.add_parser("list")
    g = sub.add_parser("golden", help="build a workspace's session golden in a VM; the recipe on stdin")
    g.add_argument("--image-ref", required=True, help="the workspace's image reference, e.g. autonomy/autonomy-developer")
    g.add_argument("--name", help="the golden's name (default: the reference's last path component)")
    g.add_argument("--builder", help="the session builder golden (default: the newest)")
    sub.add_parser("golden-refresh",
                   help="rebuild every served workspace's golden whose inputs changed (auto-ioidh)")
    c = sub.add_parser("collect", help="collect the host's cruft by tier, or preview it (auto-tvqio)")
    c.add_argument("--tier", choices=("safe", "standard", "aggressive"), default="safe",
                   help="collect this tier and the ones below it (default safe)")
    c.add_argument("--plan", action="store_true", help="only print what would be collected")
    c.add_argument("--trigger", default="command", help="recorded with the run (update, ...)")
    i = sub.add_parser("identity")
    i.add_argument("--org", required=True, help="the organization's 64-hex genesis id")
    j = sub.add_parser("join")
    j.add_argument("--invitation", required=True,
                   help="the invitation code the administrator's invite screen shows")
    a = p.parse_args(argv)
    if a.cmd == "join":
        from tools.fleet.hostsvc import join

        rc, out = join.run(a.invitation)
        _print(out)
        return rc
    if a.cmd == "identity":
        from tools.fleet.hostsvc import identity

        try:
            _print({"ok": True, **identity.ensure().for_org(a.org).as_dict()})
        except identity.IdentityError as e:
            _print({"ok": False, "refusal": e.code, "detail": e.detail})
            return 1
        return 0
    life = Lifecycle()
    try:
        if a.cmd == "serve":
            return serve(life)
        if a.cmd == "start":
            _print({"ok": True, **life.start(
                session=a.session, golden=a.golden, vcpu=a.vcpu, mem_mib=a.mem_mib,
                session_gib=a.session_gib, session_disk_id=a.session_disk_id,
                scratch_gib=a.scratch_gib)})
        elif a.cmd == "stop":
            _print({"ok": True, **life.stop(a.session)})
        elif a.cmd == "list":
            _print({"ok": True, "vms": life.status()})
        elif a.cmd == "collect":
            from tools.fleet.hostsvc import collect, golden_build

            tiers = collect.TIERS[:collect.TIERS.index(a.tier) + 1]
            collectors = collect.Collectors(
                life, reap=lambda: golden_build.reap_orphans(
                    life, say=lambda m: print(f"hostsvc: {m}", file=sys.stderr, flush=True)))
            if a.plan:
                _print({"plan": collectors.plan(tiers)})
                return 0
            record = collectors.run(tiers, trigger=a.trigger)
            _print(record)
            return 0 if not record["errors"] else 1
        elif a.cmd == "golden-refresh":
            from tools.fleet.hostsvc import golden_refresh
            from tools.fleet.hostsvc.fleet_runtime import FLEET_ORGS_DIR

            from tools.fleet.hostsvc import collect, golden_build

            say = lambda m: print(f"hostsvc: {m}", file=sys.stderr, flush=True)  # noqa: E731
            collectors = collect.Collectors(life, reap=lambda: golden_build.reap_orphans(life, say=say))
            refresh = golden_refresh.GoldenRefresh(
                life, say=say, after=lambda: collectors.run(("safe",), trigger="golden-refresh"))
            state = refresh.refresh(golden_refresh.served_orgs(FLEET_ORGS_DIR))
            while state.get("phase") == "done" and state.get("carried"):
                state = refresh.refresh(state["carried"])     # one build per org per pass
            _print({"ok": state.get("phase") == "done", **state})
            return 0 if state.get("phase") == "done" else 1
        elif a.cmd == "golden":
            from tools.fleet.hostsvc import golden_build
            recipe = sys.stdin.buffer.read()
            try:
                _print({"ok": True, **golden_build.build(
                    life, recipe, a.image_ref, name=a.name, builder=a.builder,
                    say=lambda m: print(f"hostsvc: {m}", file=sys.stderr, flush=True))})
            except golden_build.BuildFailed as e:
                if e.log_tail:
                    print(f"hostsvc: the build's last lines:\n{e.log_tail}", file=sys.stderr, flush=True)
                _print({"ok": False, "refusal": "golden-build-failed", "detail": e.detail})
                return 1
    except HostError as e:
        _print({"ok": False, "refusal": e.code, "detail": e.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
