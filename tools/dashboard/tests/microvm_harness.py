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
* **The wire.** Every fleet call either side makes (Home's runtime routes and
  launch to the host; the host's session relay back to Home) runs through the
  real ``remote_api.dispatch`` of the other app, in bounded chunks, exactly as
  ``remote_loopback`` does for two dashboards.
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

    def boot(self) -> None:
        self.prepare()
        env = {**os.environ,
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
        if os.geteuid() != 0:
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


def guest_life(base: Path, connector):
    """The host service's lifecycle with a real guest agent as each VM."""
    from tools.fleet.hostsvc.tests.test_session_api import FakeLife

    class GuestLife(FakeLife):
        def __init__(self):
            super().__init__()
            self.guests: dict[str, GuestVM] = {}

        def guest(self, session: str) -> GuestVM:
            return self.guests.setdefault(session, GuestVM(base / session))

        def start(self, **kw):
            rec = super().start(**kw)
            if not rec.get("already_running"):
                vm = self.guest(kw["session"])
                vm.boot()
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


def install_wire(monkeypatch, home_app, host_app, calls: list) -> None:
    """Every fleet call routed to the other app's real dispatch: Home's to
    the host (as Home), the host's relay to Home (as the host)."""
    apps = {HOST_PUB: (host_app, HOME_PUB), HOME_PUB: (home_app, HOST_PUB)}

    async def fleet(machine, op, body=None, *, timeout=15.0, request_body=None):
        assert op == "api", op
        app, caller_pub = apps[machine]
        calls.append((machine, body["method"], body["path"]))
        caller = remote_api.RemoteCaller(remote_api.FLEET, machine_pub=caller_pub)
        return await remote_loopback.as_relayed(await remote_api.dispatch(
            app, body, caller, remote_loopback._chunks(request_body)))

    monkeypatch.setattr(scc, "request_streamed", fleet)
