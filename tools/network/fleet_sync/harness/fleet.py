"""N-machine fleet construction and scenario driving for sync acceptance.

Generalizes the two-process acceptance probe (process_dashboard_sync.py):
real scheduler processes with independent databases, every inter-machine
dial routed through a per-direction FaultyLink, and a declarative timeline
runner. The parent stays synchronous; evidence accumulates into one bounded
JSON-serializable record.
"""

from __future__ import annotations

import hashlib
import json
import os
import selectors
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from tools.graph.db import GraphDB
from tools.graph.models import Source
from tools.network.fleet_roster import enroll
from tools.network.idkit import KeyPair, canonical_json

from .proxy import ProxyHub

_WORKER_MODULE = "tools.network.fleet_sync.process_dashboard_sync"
_REPO_ROOT = Path(__file__).resolve().parents[4]


@dataclass
class Machine:
    index: int
    key: KeyPair
    db_path: Path
    config_path: Path
    process: subprocess.Popen | None = None
    port: int | None = None
    restarts: int = 0


@dataclass
class Step:
    """One timeline event: ``at`` seconds after timeline start."""

    at: float
    action: Callable[["HarnessFleet"], None]
    label: str = ""


class HarnessFleet:
    """Build, fault, and observe a local fleet of real sync processes."""

    def __init__(
        self, root_dir: Path, size: int, *, seed: int = 7,
        org_scopes: tuple[str, ...] = (),
        org_customize: "Callable[[int, str, Path], None] | None" = None,
        max_concurrent_pulls: int = 3,
        poll_interval: float = 0.06,
    ) -> None:
        if size < 2:
            raise ValueError("a fleet needs at least two machines")
        self.root_dir = Path(root_dir)
        self.size = size
        self.org_scopes = org_scopes
        self.org_customize = org_customize
        self.max_concurrent_pulls = max_concurrent_pulls
        #: Scenario tests poll fast to finish in seconds; production polls
        #: every 10s. The scale driver sets a realistic value so idle-poll
        #: protocol bytes do not swamp the payload-duplication measurement.
        self.poll_interval = poll_interval
        self.hub = ProxyHub(seed=seed)
        self.machines: list[Machine] = []
        self.evidence: dict = {"faults": [], "restarts": [], "writes": 0}
        self._root_key = KeyPair.generate()
        self._entries: list = []
        #: Optional hooks for a parent that composes fleets (harness/org.py):
        #: extra worker-config keys per machine, and extra environment.
        self.config_extra: "Callable[[Machine], dict] | None" = None
        self.worker_env: "Callable[[Machine], dict] | None" = None

    # -- construction -----------------------------------------------------

    def build(self) -> "HarnessFleet":
        self._acquire_fleet_slot()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.hub.start()
        for index in range(self.size):
            key = KeyPair.generate()
            self._entries.append(
                enroll(self._root_key, machine_pub=key.public_hex)
            )
            db_path = self.root_dir / f"machine-{index}.db"
            graph = GraphDB(db_path)
            try:
                graph.activate_fleet_sync_writers(key.public_hex)
            finally:
                graph.close()
            for slug in self.org_scopes:
                org_path = self.org_db_path(index, slug)
                GraphDB(org_path).close()
                # Customization runs before writer activation so a scenario
                # can diverge one machine's schema while leaving that
                # machine self-consistent (its capture triggers match its
                # own schema; only the cross-machine digest differs).
                if self.org_customize is not None:
                    self.org_customize(index, slug, org_path)
                org_graph = GraphDB(org_path)
                try:
                    org_graph.activate_fleet_sync_writers(key.public_hex)
                finally:
                    org_graph.close()
            self.machines.append(Machine(
                index, key, db_path, self.root_dir / f"machine-{index}.json",
            ))
        for dialer in range(self.size):
            for target in range(self.size):
                if dialer != target:
                    self.hub.create_link(self._link_name(dialer, target))
        return self

    @staticmethod
    def _link_name(dialer: int, target: int) -> str:
        return f"{dialer}->{target}"

    def _write_config(self, machine: Machine) -> None:
        peer_addresses = {}
        for other in self.machines:
            if other.index == machine.index:
                continue
            link = self.hub.link(self._link_name(machine.index, other.index))
            peer_addresses[other.key.public_hex] = [
                f"ws://{link.host}:{link.port}"
            ]
        payload = {
            "poll_interval": self.poll_interval,
            "max_concurrent_pulls": self.max_concurrent_pulls,
            "personal_root_pub": self._root_key.public_hex,
            "roster_entries": [entry.to_dict() for entry in self._entries],
            "machine_private": machine.key.private_hex,
            "personal_db_path": str(machine.db_path),
            "peer_addresses": peer_addresses,
            "sync_scopes": {
                slug: str(self.org_db_path(machine.index, slug))
                for slug in self.org_scopes
            },
        }
        if self.config_extra is not None:
            payload.update(self.config_extra(machine))
        # Written whole then renamed: a worker reloading on mtime never
        # reads a half-written file.
        temporary = machine.config_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True))
        os.replace(temporary, machine.config_path)

    # -- lifecycle --------------------------------------------------------

    def start(self, index: int) -> None:
        machine = self.machines[index]
        self._write_config(machine)
        process = subprocess.Popen(
            [sys.executable, "-m", _WORKER_MODULE, "--worker",
             str(machine.config_path)],
            cwd=_REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={
                **os.environ, "PYTHONUNBUFFERED": "1",
                "AUTONOMY_HARNESS_PULL_LOG": str(
                    self.root_dir / f"machine-{index}-pulls.jsonl"
                ),
                **(self.worker_env(machine) if self.worker_env is not None else {}),
            },
        )
        assert process.stdout is not None
        # selectors (epoll on Linux) instead of select(): select() is capped
        # at FD_SETSIZE=1024 regardless of RLIMIT_NOFILE, and a 50-machine
        # fleet's proxy listeners push the worker's stdout descriptor past
        # it ("filedescriptor out of range in select()", sjc-4 2026-09-06).
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            # 60 s: a 50-machine fleet's workers start while the previous
            # run's processes may still be tearing down on the same box.
            ready = selector.select(60.0)
        finally:
            selector.close()
        if not ready:
            process.kill()
            out, err = process.communicate()
            raise RuntimeError(
                f"machine {index} did not start within 60s "
                f"(pid {process.pid}); stdout={out[-500:]!r} stderr={err[-2000:]!r}"
            )
        message = json.loads(process.stdout.readline())
        if message.get("kind") != "ready":
            raise RuntimeError(f"machine {index} unexpected startup: {message}")
        machine.process = process
        machine.port = int(message["port"])
        for other in self.machines:
            if other.index != index:
                self.hub.set_target(
                    self._link_name(other.index, index),
                    "127.0.0.1", machine.port,
                )

    def start_all(self) -> None:
        for index in range(self.size):
            self.start(index)

    def stop(self, index: int, *, kill: bool = False) -> None:
        machine = self.machines[index]
        process = machine.process
        if process is None:
            return
        machine.process = None
        # Dials toward a stopped machine refuse instantly instead of
        # depending on dead-port timing — under load a slow dial from a
        # single-slot puller can otherwise burn whole rounds.
        for other in self.machines:
            if other.index != index:
                self.hub.clear_target(self._link_name(other.index, index))
        if kill:
            process.kill()
            process.communicate()
            return
        process.terminate()
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()

    def restart(self, index: int, *, kill: bool = True) -> None:
        self.stop(index, kill=kill)
        self.machines[index].restarts += 1
        self.evidence["restarts"].append(
            {"machine": index, "at": time.monotonic()}
        )
        self.start(index)

    def shutdown(self) -> None:
        try:
            for machine in self.machines:
                self.stop(machine.index, kill=True)
            self.hub.stop()
        finally:
            self._release_fleet_slot()

    # -- machine-wide fleet slots -----------------------------------------
    #
    # The engine's only observed hang class fires under multi-fleet CPU
    # starvation (several three-process fleets across parallel xdist
    # workers). Bounding CONCURRENT FLEETS — not tests — keeps the suite
    # fully xdist-parallel while removing the trigger: excess fleets wait
    # deterministically on a slot instead of stalling probabilistically
    # mid-scenario. Slots are machine-wide flock files so they compose
    # across worker processes; a crashed holder's lock dies with it.

    def _slot_dir(self):
        import tempfile

        path = Path(tempfile.gettempdir()) / "fleet-harness-slots"
        path.mkdir(exist_ok=True)
        return path

    def _acquire_fleet_slot(self, slots: int | None = None) -> None:
        import fcntl

        if slots is None:
            # Sized from the machine: the constant two was set when several
            # three-process fleets on a starved CPU hung the engine
            # (2026-09-02). On a 32-core box two slots serialized the
            # suite: in the 2026-09-20 full run the three slowest tests
            # did 0.8 to 4.7 s of work and waited 6.5 to 13.7 s for a
            # slot. One fleet per four cores keeps the starvation bound
            # and lets the rest of the machine work; the stall detector in
            # wait() names a hang in 45 s if the old one returns.
            configured = os.environ.get("AUTONOMY_HARNESS_FLEET_SLOTS")
            slots = int(configured) if configured else max(2, (os.cpu_count() or 8) // 4)
        deadline = time.monotonic() + 300.0
        while True:
            for index in range(slots):
                handle = open(self._slot_dir() / f"slot-{index}", "w")
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    handle.close()
                    continue
                self._slot_handle = handle
                return
            if time.monotonic() > deadline:
                raise TimeoutError("no harness fleet slot became free")
            time.sleep(0.2)

    def _release_fleet_slot(self) -> None:
        handle = getattr(self, "_slot_handle", None)
        if handle is not None:
            self._slot_handle = None
            handle.close()

    # -- faults -----------------------------------------------------------

    def set_link_faults(self, dialer: int, target: int, **changes) -> None:
        name = self._link_name(dialer, target)
        self.hub.set_faults(name, **changes)
        self.evidence["faults"].append({"link": name, **{
            key: value for key, value in changes.items()
        }})

    def set_pair_faults(self, a: int, b: int, **changes) -> None:
        self.set_link_faults(a, b, **changes)
        self.set_link_faults(b, a, **changes)

    def partition(self, a: int, b: int) -> None:
        self.set_pair_faults(a, b, partitioned=True)

    def heal(self, a: int, b: int) -> None:
        self.set_pair_faults(a, b, partitioned=False)

    # -- workload and observation ----------------------------------------

    def org_db_path(self, index: int, slug: str) -> Path:
        org_dir = self.root_dir / f"machine-{index}-orgs"
        org_dir.mkdir(parents=True, exist_ok=True)
        return org_dir / f"{slug}.db"

    def write_org(
        self, index: int, slug: str, source_id: str, title: str
    ) -> None:
        self._write_row(self.org_db_path(index, slug), source_id, title)

    def has_org(self, index: int, slug: str, source_id: str) -> bool:
        return bool(self._observe(self.org_db_path(index, slug),
                                  "SELECT 1 FROM sources WHERE id=?", (source_id,)))

    def write(self, index: int, source_id: str, title: str) -> None:
        self._write_row(self.machines[index].db_path, source_id, title)

    def _write_row(self, db_path: Path, source_id: str, title: str) -> None:
        # The parent writes cross-process while the machine's worker is
        # writing too — a race production does not have (its writer shares
        # the process and quiescence gate). A connection landing in a busy
        # window fails once and succeeds on a fresh connection.
        import sqlite3 as _sqlite3

        last: Exception | None = None
        for _ in range(5):
            try:
                graph = GraphDB(db_path)
                try:
                    graph.insert_source(
                        Source(id=source_id, type="note", title=title)
                    )
                    # Every harness observer reads with immutable=1 (see
                    # _read_only), which sees the main file only. A write
                    # left in the WAL is invisible to has()/digest(), so
                    # converged() could return true before the write had
                    # crossed to anyone; and a scenario that then drops the
                    # WAL (restore from backup) destroys the write outright
                    # (test_restored_backup_server_reconverges under xdist,
                    # 2026-09-07). Land it in the main file now.
                    for _attempt in range(10):
                        busy, _log, _done = graph.conn.execute(
                            "PRAGMA wal_checkpoint(TRUNCATE)"
                        ).fetchone()
                        if not busy:
                            break
                        time.sleep(0.05)
                finally:
                    graph.close()
                self.evidence["writes"] += 1
                return
            except _sqlite3.Error as exc:
                last = exc
                time.sleep(0.2)
        raise last

    def wait_pairwise_established(self, *, timeout: float = 120.0) -> None:
        """Every ordered pair has completed at least one direct pull.

        Content convergence can arrive indirectly through a third machine,
        leaving a pair that never pulled each other directly; that pair's
        first contact is trail-less and is legitimately served a bootstrap
        sweep. Scenarios asserting delta-only behavior (for example
        journal retention under a frozen acknowledgement) must start from
        an established fleet, which this waits for.
        """
        def established() -> bool:
            for machine in self.machines:
                try:
                    with self._read_only(machine.db_path) as conn:
                        rows = dict(conn.execute(
                            "SELECT machine_public_key,"
                            "COALESCE(SUM(deltas_received),0) "
                            "FROM fleet_sync_peer_state "
                            "GROUP BY machine_public_key"
                        ).fetchall())
                except sqlite3.Error:
                    return False
                for other in self.machines:
                    if other.index == machine.index:
                        continue
                    if rows.get(other.key.public_hex, 0) < 1:
                        return False
            return True

        self.wait(established, timeout=timeout, label="pairwise contact")

    def _read_only(self, path: Path) -> sqlite3.Connection:
        # immutable=1 takes no locks and maps no WAL shared memory: a plain
        # read-only WAL connection mmaps the -shm file, and a concurrent
        # writer replacing the database underneath that mapping is a SIGBUS
        # (observed as "Fatal Python error: Bus error" under
        # xdist). Immutable reads degrade a torn read into an
        # sqlite3.Error, which every caller already treats as
        # "not yet observable".
        return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)

    def _observe(self, path: Path, query: str, args: tuple = ()) -> list | None:
        """The rows of *query*, or None when *path* can't be read for 0.5 s.

        A machine that writes while this reads without locks tears the read
        ("malformed database schema ... invalid rootpage"): that says nothing
        about what is in the file, and the next read is right. Taken for "not
        there", it failed scenarios whose machines had converged (5 of 192,
        2026-12-23). A file being replaced, or absent, stays None: it is by
        definition not yet the observed state."""
        deadline = time.monotonic() + 0.5
        while True:
            conn = None
            try:
                conn = self._read_only(path)
                return conn.execute(query, args).fetchall()
            except sqlite3.Error:
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.01)
            finally:
                if conn is not None:
                    conn.close()

    def has(self, index: int, source_id: str) -> bool:
        return bool(self._observe(self.machines[index].db_path,
                                  "SELECT 1 FROM sources WHERE id=?", (source_id,)))

    def total_successful_pulls(self) -> int:
        total = 0
        for machine in self.machines:
            try:
                with self._read_only(machine.db_path) as conn:
                    total += int(conn.execute(
                        "SELECT COALESCE(SUM(deltas_received),0) "
                        "FROM fleet_sync_peer_state"
                    ).fetchone()[0])
            except sqlite3.Error:
                continue
        return total

    def digest(self, index: int) -> str:
        rows = self._observe(self.machines[index].db_path,
                             "SELECT id,type,title,metadata,created_at,ingested_at "
                             "FROM sources ORDER BY id")
        if rows is None:
            return f"mid-install:{index}"  # never equal across machines
        return hashlib.sha256(
            canonical_json([list(row) for row in rows])
        ).hexdigest()

    def converged(self) -> bool:
        digests = {self.digest(machine.index) for machine in self.machines}
        return len(digests) == 1

    def _progress_signal(self) -> tuple:
        """Everything that observably advances while the fleet works.

        Includes each database file's stat, which changes on every write
        — during write churn the digest observer legitimately fails
        constant and the counters are briefly unreadable, which must never
        read as a stall.
        """
        signal = []
        for machine in self.machines:
            try:
                stat = machine.db_path.stat()
                signal.append((stat.st_mtime_ns, stat.st_size, stat.st_ino))
            except OSError:
                signal.append(None)
            signal.append(self.digest(machine.index))
            try:
                with self._read_only(machine.db_path) as conn:
                    signal.append(conn.execute(
                        "SELECT COALESCE(SUM(transactions_applied),0),"
                        "COALESCE(SUM(bytes_received),0) "
                        "FROM fleet_sync_peer_state"
                    ).fetchone())
            except sqlite3.Error:
                signal.append(None)
        return tuple(signal)

    def wait(
        self, predicate: Callable[[], bool], *, timeout: float,
        interval: float = 0.05, label: str = "condition",
        stall_after: float = 45.0,
    ) -> float:
        """Poll until the predicate holds; fail on STALL, not on schedule.

        The primary failure signal is forward progress: if no machine's
        digest, applied-transaction count, or received-byte counter changes
        for ``stall_after`` seconds while the predicate stays false, the
        fleet is wedged and the wait fails fast with that diagnosis. The
        default sits ABOVE the engine's own 30s stream-silence recovery so
        one silence-failed-and-retried pull is never mistaken for a wedge. The
        absolute ``timeout`` is a distant backstop for pathological
        progress-without-convergence, so a loaded-but-working fleet is
        never mistaken for a broken one.
        """
        started = time.monotonic()
        deadline = started + timeout
        last_signal = self._progress_signal()
        last_advance = started
        longest_stall = 0.0
        while not predicate():
            now = time.monotonic()
            signal = self._progress_signal()
            if signal != last_signal:
                last_signal = signal
                last_advance = now
            stalled = now - last_advance
            longest_stall = max(longest_stall, stalled)
            if stalled >= stall_after:
                raise TimeoutError(
                    f"harness {label}: no forward progress for "
                    f"{stalled:.1f}s (stall threshold {stall_after:.0f}s, "
                    f"{now - started:.1f}s elapsed)"
                )
            if now >= deadline:
                raise TimeoutError(
                    f"harness {label} not met within {timeout:.1f}s "
                    "despite continuing progress"
                )
            time.sleep(interval)
        self.evidence["longest_stall_s"] = round(longest_stall, 2)
        return time.monotonic() - started

    def bootstraps_complete(self) -> bool:
        """Every machine's bootstrap is COMPLETE, or it never began one.

        Equal data is not a finished bootstrap: a joiner holds every row while
        its sweep is still pinned to the frontier F of the peer it began from.
        A test that then kills that peer leaves it waiting for a source that
        covers F (auto-hv2u5, the weighted_discovery gate failure)."""
        import sqlite3

        from tools.network.fleet_sync.sweep_receive import Phase, read_bootstrap

        for machine in self.machines:
            if not machine.db_path.exists():
                return False
            conn = sqlite3.connect(f"file:{machine.db_path}?mode=ro", uri=True)
            try:
                state = read_bootstrap(conn)
            except sqlite3.Error:
                return False
            finally:
                conn.close()
            if state is not None and state.phase is not Phase.COMPLETE:
                return False
        return True

    def wait_converged(self, *, timeout: float) -> float:
        elapsed = self.wait(
            lambda: self.converged() and self.bootstraps_complete(),
            timeout=timeout, label="convergence",
        )
        self.evidence["converged_after_s"] = round(elapsed, 3)
        self.evidence["final_digest"] = self.digest(0)
        return elapsed

    # -- timeline ---------------------------------------------------------

    def run_timeline(self, steps: list[Step]) -> None:
        """Execute actions at their offsets from now, in order."""
        origin = time.monotonic()
        for step in sorted(steps, key=lambda item: item.at):
            delay = origin + step.at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            step.action(self)
            if step.label:
                self.evidence.setdefault("timeline", []).append(
                    {"at": step.at, "label": step.label}
                )

    def write_evidence(self, path: Path) -> None:
        record = dict(self.evidence)
        record["machines"] = [
            {
                "index": machine.index,
                "restarts": machine.restarts,
                "digest": self.digest(machine.index),
            }
            for machine in self.machines
        ]
        path.write_text(json.dumps(record, indent=1, sort_keys=True))
