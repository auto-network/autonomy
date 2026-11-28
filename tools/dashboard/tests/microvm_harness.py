"""S1 (auto-c08ol): Home's real microVM code against the REAL host service and
the REAL guest agent, in one process.

No fake of either component: the contracts of graph://11b8d0f1-4b0 §10 are
whatever the real code does. Only what a test machine lacks is stood in for:

* **The VM.** The host service's lifecycle (``FakeLife`` from its own tests)
  starts the real guest agent for a session instead of booting Firecracker,
  with its vsock ports as Unix sockets (the agent's ``FC_GUEST_VSOCK_DIR``
  test double, §10.3) and its session disk, ramfs and bundle root as
  directories (``FC_OUTPUT_DIR`` ...). The host reaches it through
  ``guest_link.UnixDirConnector``, as the host service's own tests do.
* **The wire.** Every call either side makes (Home's runtime routes and
  launch to the host; the host's session relay back to Home) runs in the
  organization's scope through the other app's real entry (the host's
  ``remote_api.dispatch`` as Home's member persona; Home's ``remote_api.
  org_op`` as the host), in bounded chunks, as ``remote_loopback`` does for
  two dashboards. The organization's channel and fold are what is stood in
  for; a personal-fleet call fails the test.
* **The host's measurements**, injectable for admission
  (``FakeMeasures``, the capacity rule's own test stand-in).

Home runs its real launch (``microvm_launch.launch_on_host``: preparation,
bundle, grant, record, create), lifecycle (``microvm_lifecycle.reconcile``),
secrets (sealed to the guest's boot key and delivered through the host) and
transcript receiver. A run that launches a session must reach a signed-in
harness in a checkout of its repository, with its transcript copied home.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from tools.dashboard import remote_api
from tools.dashboard import session_control_client as scc
from tools.dashboard.tests import remote_loopback

REPO = Path(__file__).resolve().parents[3]
AGENT = REPO / "tools/fleet/firecracker/guest/fc-guest-agent"

HOME_PUB, HOME_ID = "b0" * 32, "machine-home"
HOST_PUB, HOST_ID = "a3" * 32, "machine-sjc3"


#: A user and mount namespace that keeps this uid and its capabilities: what
#: lets the unprivileged guest mount its ramfs.
USERNS = ["unshare", "--user", "--map-current-user", "--keep-caps", "--mount"]


def can_mount_ramfs() -> bool:
    """Whether the guest's ramfs can be mounted here (root, or user
    namespaces): the S1 tests skip otherwise, as the host's own do."""
    if os.geteuid() == 0:
        return True
    probe = subprocess.run([*USERNS, "sh", "-c",
                            "d=$(mktemp -d) && mount -t ramfs ramfs \"$d\" && umount \"$d\"; "
                            "rc=$?; rmdir \"$d\"; exit $rc"], capture_output=True)
    return probe.returncode == 0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class GuestVM:
    """One session's "VM": the real guest agent and its directories."""

    def __init__(self, root: Path):
        self.root = root
        self.vsock = root / "vsock"
        self.dirs = {name: root / name for name in ("output", "transcripts", "secrets",
                                                    "bundle", "home")}
        self.proc: subprocess.Popen | None = None

    def prepare(self) -> None:
        self.vsock.mkdir(parents=True, exist_ok=True)
        for d in self.dirs.values():
            d.mkdir(parents=True, exist_ok=True)

    def boot(self, extra_env: dict | None = None, namespace: bool = True) -> None:
        """*extra_env* is added to the agent's environment (the parity
        board's tmux recorder, auto-6r4x0). *namespace* False runs the agent
        without its own user and mount namespace: for a caller that delivers
        no secrets (the agent mounts its ramfs only to write one), so it runs
        where user namespaces are not allowed (Home's gate, auto-6r4x0)."""
        self.prepare()
        env = {**os.environ, **(extra_env or {}),
               "FC_GUEST_VSOCK_DIR": str(self.vsock),
               "FC_TMUX_SOCKET": str(self.root / "tmux" / "tmux.sock"),
               "FC_OUTPUT_DIR": str(self.dirs["output"]),
               "FC_TRANSCRIPT_ROOT": str(self.dirs["transcripts"]),
               "FC_SECRETS_DIR": str(self.dirs["secrets"]),
               "FC_WRITABLE_ROOTS": ":".join(str(d) for d in self.dirs.values()),
               "FC_RELAY_BIND": "127.0.0.1", "FC_RELAY_PORT": str(_free_port()),
               "FC_IDKIT_DIR": str(REPO / "tools/network/idkit"),
               "FC_HEARTBEAT_S": "0.3", "FC_BUNDLE_ROOT": str(self.dirs["bundle"])}
        # Its own mount namespace, as the VM has its own kernel: the guest
        # mounts its secrets ramfs there (the agent refuses anything else),
        # unprivileged, keeping this uid for the session user it chowns to.
        argv = [sys.executable, str(AGENT)]
        if os.geteuid() != 0 and namespace:
            argv = [*USERNS, *argv]
        self.proc = subprocess.Popen(argv, env=env)
        deadline = time.time() + 10
        while not (self.vsock / "ready").exists():
            assert self.proc.poll() is None, "the guest agent exited at start"
            assert time.time() < deadline, "the guest agent did not become ready"
            time.sleep(0.02)

    def halt(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGCONT)
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        subprocess.run(["tmux", "-S", str(self.root / "tmux" / "tmux.sock"), "kill-server"],
                       capture_output=True)


def guest_life(base: Path, connector, extra_env: dict | None = None, namespace: bool = True):
    """The host service's lifecycle with a real guest agent as each VM
    (*extra_env* added to each agent's environment; *namespace* as
    GuestVM.boot's)."""
    from tools.fleet.hostsvc.tests.test_session_api import FakeLife

    class GuestLife(FakeLife):
        def __init__(self):
            super().__init__()
            self.guests: dict[str, GuestVM] = {}
            # What /api/machine/resources reads of a VM (auto-bspiu): its
            # cgroup's cpu.stat under cgroup_parent, and `zfs used` of its
            # three disks through run(), as the host's own route test has
            # them (test_session_api.ResLife).
            self.cgroup_parent = str(base / "cgroup")

        def run(self, argv, check=True):
            import subprocess

            if argv[:2] == ["zfs", "list"]:
                # No versioned golden here (golden_refresh.current_golden,
                # auto-ioidh): a start clones the golden its image names.
                return subprocess.CompletedProcess(argv, 1, "", "dataset does not exist")
            assert argv[:6] == ["zfs", "get", "-Hp", "-o", "name,value", "used"], argv
            return subprocess.CompletedProcess(
                argv, 0, "".join(f"{ds}\t{1 << 20}\n" for ds in argv[6:]), "")

        def guest(self, session: str) -> GuestVM:
            return self.guests.setdefault(session, GuestVM(base / session))

        def start(self, **kw):
            rec = super().start(**kw)
            if not rec.get("already_running"):
                vmid = rec["vmid"]
                rec["disks"] = {"root": f"data/fc/session/run/{vmid}/root",
                                "session": f"data/fc/session/disk/{kw['session']}",
                                "scratch": f"data/fc/session/run/{vmid}/scratch"}
                cgroup = Path(self.cgroup_parent) / vmid
                cgroup.mkdir(parents=True, exist_ok=True)
                (cgroup / "cpu.stat").write_text("usage_usec 1000000\n")
                vm = self.guest(kw["session"])
                vm.boot(extra_env, namespace)
                connector.dirs[kw["session"]] = str(vm.vsock)
            return rec

        def stop(self, session):
            out = super().stop(session)
            vm = self.guests.get(session)
            if vm is not None:
                vm.halt()
            connector.dirs.pop(session, None)
            return out

        def halt_all(self) -> None:
            for vm in self.guests.values():
                vm.halt()

    return GuestLife()


#: The host's persona in the organization (its claim's; its fold role host).
HOST_PERSONA = "a4" * 32
#: The organization's slug on Home.
SLUG = "autonomy"


def install_wire(monkeypatch, home_app, host_app, calls: list, *, genesis: str,
                 home_persona: str, home_serving: str) -> None:
    """Every call between Home and the host in the organization's scope, each
    through the other app's real dispatch (auto-yhsbs.5/.7):

    * Home's calls to the host are member-message calls at the host's
      organization target (fleet_machines.org_hosts lists it, as the fold
      would from its claim's profile); the host sees Home's member persona on
      its serving key, as the org hello proves them;
    * the host's relay forwards to Home's real org op as the host caller
      (the fold holds HOST_PERSONA a host);
    * the personal-fleet transport fails the test: no microvm call uses it.
    """
    from tools.dashboard import fleet_machines, org_authority
    from tools.dashboard import member_message_client as mmc

    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [{
        "org": SLUG, "persona_pub": HOST_PERSONA, "machine_pub": HOST_PUB,
        "machine_id": "e3" * 32}])
    monkeypatch.setattr(mmc, "slug_of", lambda g: SLUG if g == genesis else None)
    monkeypatch.setattr(org_authority, "is_host",
                        lambda slug, persona, at_head=None: (slug, persona) == (SLUG, HOST_PERSONA))

    async def to_host(target, op, body=None, *, timeout=15.0, request_body=None):
        assert op == "api", op
        assert target == {"org": SLUG, "persona_pub": HOST_PERSONA, "machine_pub": HOST_PUB}
        calls.append((HOST_PUB, body["method"], body["path"]))
        caller = remote_api.RemoteCaller(remote_api.ORG, machine_pub=home_serving,
                                         persona=home_persona, org=genesis)
        return await remote_loopback.as_relayed(await remote_api.dispatch(
            host_app, body, caller, remote_loopback._chunks(request_body)))

    async def to_home(grant, payload, request_body=None):
        assert (grant["org"], grant["persona_pub"], grant["dashboard_machine_pub"]) == (
            genesis, home_persona, home_serving)
        calls.append((home_serving, payload["method"], payload["path"]))
        return await remote_loopback.as_relayed(await remote_api.org_op(home_app)(
            payload, {"org": genesis, "persona_pub": HOST_PERSONA,
                      "peer_machine_pub": HOST_PUB},
            remote_loopback._chunks(request_body)))

    async def no_fleet(machine, op, body=None, **_kw):
        raise AssertionError(f"a fleet call to {machine[:12]}: {(body or {}).get('path')}")

    monkeypatch.setattr(mmc, "request_streamed", to_host)
    monkeypatch.setattr(scc, "request_streamed", no_fleet)
    host_app.state.relay.forward = to_home
