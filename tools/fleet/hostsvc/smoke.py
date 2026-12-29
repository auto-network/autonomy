"""The host-service image's build check (run by its Dockerfile): the whole
session app wires with the real VM layer and vsock connector, and a request
dispatched through the remote API as an organization member answers. The
image runs Ubuntu 22.04's Python 3.10 (its ZFS userland must match the
hosts'), so this is what fails the build when shared tools/ code stops
importing there. It also imports the relay connections the host opens (the
join channel's viewer, each organization's connector), so a third-party
module missing from the image fails the build, not the first join. And it
founds a ledger in a temporary store, so every module an append writes
through (the graph database) is in the image too. Last, a row that another
member's computer delivers is taken in the way the host's own scheduler does.

    python3 -m tools.fleet.hostsvc.smoke
"""

import asyncio
import json
import sys
import tempfile


def takes_from_a_member(tmp: str) -> int:
    """How many rows of one another member's computer delivers land here."""
    import time
    from pathlib import Path
    from types import SimpleNamespace

    from tools.fleet.hostsvc.fleet_runtime import HostFleetRuntime
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync.codec import Mutation
    from tools.network.fleet_sync.compaction import AuthoredMutation
    from tools.network.fleet_sync_scheduler import FleetSyncScheduler, SQLiteFleetSyncStore

    path = Path(tmp) / "member.db"
    db = GraphDB.create_org_db("member", path=path)
    db.activate_fleet_sync_writers("44" * 32)
    db.close()
    runtime = HostFleetRuntime(SimpleNamespace(served={}), None, orgs_dir=tmp, folders_root=f"{tmp}/folders")
    scheduler = FleetSyncScheduler(runtime.config())
    ended = Mutation("settings", ("autonomy.workspace", 1, "smoke", "raw", "base"), time.time_ns(), True)
    applied, _ignored = SQLiteFleetSyncStore(path).apply_many(
        [([AuthoredMutation("55" * 32, "smoke", 0, ended)], True)],
        from_member=scheduler.from_member(SimpleNamespace(org="33" * 32), "55" * 32))[0]
    return applied


def main() -> int:
    from tools.dashboard import remote_api
    from tools.fleet.hostsvc import guest_link, session_api, vmlife
    # hostsvc join's transport and serve's organization channel (websockets).
    import tools.network.relaykit.connector  # noqa: F401
    import tools.network.relaykit.viewer  # noqa: F401

    with tempfile.TemporaryDirectory() as tmp:
        life = vmlife.Lifecycle(state_dir=f"{tmp}/vms", lock_file=f"{tmp}/lock")
        app = session_api.build(life, host_machine_pub="00" * 32,
                                connector=guest_link.VsockConnector(life), state_dir=f"{tmp}/state")
        routes = sorted(route.path for route in app.routes)

        async def ask():
            reply = await remote_api.dispatch(
                app, {"method": "GET", "path": "/api/session/auto-smoke/vm", "query": "",
                      "headers": {}},
                # The session routes take an organization member only
                # (session_api.HOST_CALLERS); stand-in keys and organization.
                remote_api.RemoteCaller(remote_api.ORG, machine_pub="11" * 32,
                                        persona="22" * 32, org="33" * 32), None)
            messages = [m async for m in reply]
            return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

        status, body = asyncio.run(ask())

        # hostsvc join's install appends the organization's events:
        # LedgerStore -> settings_bridge -> tools.graph.db.
        import os
        import time
        import uuid

        from tools.network.idkit import KeyPair
        from tools.network.ledger import LedgerStore
        from tools.network.ledger.found import found_org_ledger

        with LedgerStore(f"{tmp}/ledger.db") as store:
            found_org_ledger(store, org_id=str(uuid.uuid4()), org_root=KeyPair.generate(),
                             personal_root_seed=os.urandom(32), now=int(time.time() * 1000))
            events = len(list(store.events()))
        taken = takes_from_a_member(tmp)
    if (status, body.get("refusal")) != (404, "no-such-session"):
        print(f"hostsvc smoke: unexpected answer {status} {body}", file=sys.stderr)
        return 1
    if taken != 1:
        print("hostsvc smoke: a member's row wasn't taken in", file=sys.stderr)
        return 1
    print(f"hostsvc smoke: Python {sys.version.split()[0]}, {len(routes)} routes, dispatch answers, "
          f"ledger appends ({events} events)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
