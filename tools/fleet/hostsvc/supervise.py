"""The host service's supervision of its running sessions (design
graph://11b8d0f1-4b0 v19 §5.2, §7, §10.3; bead auto-is2mz, C1's host side).

* **The harness exits** (``harness.exited``): the host service stops the VM,
  as a container is removed when its harness exits (§5.2 ENDED), and
  publishes ``vm.state STOPPED`` with the exit as its reason. A replayed
  ``harness.exited`` after a host-service restart stops it the same way.
  The stop waits for the transcript to drain to the member's dashboard,
  as a container's is read to its end (auto-aqp3g, L5): it happens once a
  transcript stream of the session is open and has carried nothing for
  :data:`DRAIN_QUIET_S`, or once :data:`DRAIN_NO_STREAM_S` have passed
  with none open (the dashboard unreachable).
* **The VM process dies** (its unit is no longer active): the session is
  FAILED with ``reason=vm-exited``, the exit status and the console's tail
  (§7 "VM process dies"), kept in its record so ``/vm`` reports it, and
  published as ``vm.state FAILED``.
* **The guest stops answering** (three missed heartbeats, §10.3): published
  as ``vm.state`` in the session's current state (its state does not
  change) with ``responsive: false``, ``since`` (epoch seconds it was last
  heard) and the reason ``guest-unresponsive: no heartbeat since <t>`` (§7
  "Guest stops answering"); and with ``responsive: true`` and no reason when
  it answers once more (auto-2uxol.7). Its runtime calls are refused
  ``guest-unreachable`` meanwhile (``GuestLinks.request``).

One :meth:`Supervisor.tick` looks at every session once; the app runs it
every :data:`TICK_S` while served.
"""

from __future__ import annotations

import logging
import threading
import time

from tools.fleet.hostsvc.session_api import RecordUnreadable

logger = logging.getLogger(__name__)

TICK_S = 2.0
#: A transcript stream quiet this long has carried all the guest wrote (its
#: follow sends new bytes within its own poll period).
DRAIN_QUIET_S = 2.0
#: How long a stop waits for a transcript stream when none is open.
DRAIN_NO_STREAM_S = 60.0
DRAIN_POLL_S = 0.2


class Supervisor:
    def __init__(self, service, guests, hub=None, relay=None, *, flow=None,
                 sleep=time.sleep, clock=time.monotonic):
        self.service = service
        #: runtime_api.TranscriptFlow: what the transcript route relayed.
        self.flow = flow
        self.sleep, self.clock = sleep, clock
        self.guests = guests
        self.hub = hub
        self.relay = relay
        #: Sessions published unresponsive, and when they were last heard.
        self.silent: dict[str, float] = {}
        self.lock = threading.Lock()

    # ---- the harness exits --------------------------------------------------
    def on_event(self, session: str, name: str, body: dict) -> None:
        """A guest event (GuestLinks' on_event): ``harness.exited`` stops
        the VM, off the guest's reader thread."""
        if name == "harness.exited":
            threading.Thread(target=self.harness_exited, args=(session, body.get("code")),
                             name=f"harness-exit-{session}", daemon=True).start()

    def harness_exited(self, session: str, code) -> None:
        try:
            record = self.service.session(session)
        except RecordUnreadable as exc:
            logger.error("hostsvc %s: harness exited with %s; not stopped: %s", session, code, exc)
            return
        if record is None or record.get("stopped") or record.get("stopping"):
            return
        grant_id = (record.get("grant") or {}).get("grant_id")
        self.drain(session)
        record = self.service.session(session)
        if record is None or record.get("stopped") or record.get("stopping"):
            # Stopped meanwhile, or a kill is stopping it: its shutdown is
            # what ended the harness, and the kill records the stop (a second
            # stop here overwrote the kill's record, SJC-4 2026-11-30).
            return
        if (record.get("grant") or {}).get("grant_id") != grant_id:
            # The session was restarted or resumed while its transcript
            # drained: a new VM runs under its name and a new grant, and the
            # exit was the old VM's (auto-b3fke: SJC-3 2026-11-30 08:51:02, a
            # restart's old harness exit stopped the new VM).
            logger.info("hostsvc %s: harness exit of the VM it replaced; not stopped", session)
            return
        reason = f"harness exited with {code}"
        # The host's one whole stop (session_api.stop_session); the harness
        # has exited, so the guest is not asked to shut down first.
        from tools.fleet.hostsvc.session_api import stop_session

        status, body = stop_session(self.service, session, record, guests=self.guests,
                                    relay=self.relay, hub=self.hub, reason=reason,
                                    shutdown=False)
        if status != 200:
            logger.warning("hostsvc %s: the VM was not stopped after its harness exited: %s",
                           session, body)
            return
        logger.info("hostsvc %s: %s; VM stopped", session, reason)
        with self.lock:
            self.silent.pop(session, None)

    def drain(self, session: str) -> str:
        """Wait until *session*'s transcript has drained (see the module):
        ``"quiet"`` or ``"no-stream"``."""
        if self.flow is None:
            return "no-stream"
        exited = self.clock()
        while True:
            open_, last = self.flow.state(session)
            now = self.clock()
            if open_ > 0 and now - max(last or exited, exited) >= DRAIN_QUIET_S:
                return "quiet"
            if open_ == 0 and now - exited >= DRAIN_NO_STREAM_S:
                logger.warning("hostsvc %s: no transcript stream in %.0fs after the harness "
                               "exited; stopping", session, DRAIN_NO_STREAM_S)
                return "no-stream"
            self.sleep(DRAIN_POLL_S)

    # ---- the VM and its guest -------------------------------------------------
    def tick(self) -> None:
        from tools.fleet.hostsvc.session_api import unresponsive_reason, vm_state, wall_clock

        vms = {v["session"]: v for v in self.service.life.status()}
        for name in self.service.sessions():
            try:
                record = self.service.session(name)
            except RecordUnreadable as exc:
                logger.error("hostsvc: not supervising %s: %s", name, exc)   # only this session
                continue
            if record is None or record.get("stopped") or record.get("stopping") \
                    or record.get("failed") or record.get("phase", "started") != "started":
                continue
            vm = vms.get(name)
            if vm is None:
                continue
            if not vm.get("running"):
                self._vm_exited(name, record)
                continue
            silent = self.guests.silent_since(name)
            with self.lock:
                was = self.silent.get(name)
                if silent is not None:
                    self.silent[name] = silent
                else:
                    self.silent.pop(name, None)
            if (silent is None) == (was is None):
                continue
            state = vm_state(vm, self.guests.peek(name))
            if self.hub is not None:
                if silent is None:
                    self.hub.vm_state(name, state, responsive=True, since=None)
                else:
                    self.hub.vm_state(name, state, reason=unresponsive_reason(silent),
                                      responsive=False, since=round(wall_clock(silent), 3))

    def _vm_exited(self, name: str, record: dict) -> None:
        detail = "the VM's unit is not active"
        exit_detail = getattr(self.service.life, "exit_detail", None)
        if exit_detail is not None:
            try:
                detail = exit_detail(name) or detail
            except Exception as exc:     # the reason stays typed without it
                detail = f"{detail} (exit status unreadable: {exc})"
        boot_id = ((self.guests.peek(name) or _NoControl).events.get("hello") or {}).get("boot_id")
        reason = f"vm-exited: {detail}"[:1000]
        record["failed"] = {"phase": "running" if boot_id else "booting",
                            "reason": reason, "boot_id": boot_id}
        self.service.save_session(name, record)
        logger.warning("hostsvc %s: %s", name, reason)
        self.guests.forget(name)
        with self.lock:
            self.silent.pop(name, None)
        if self.hub is not None:
            self.hub.vm_state(name, "FAILED", reason=reason[:300], boot_id=boot_id)


class _NoControl:
    events: dict = {}
