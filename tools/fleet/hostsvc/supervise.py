"""The host service's supervision of its running sessions (design
graph://11b8d0f1-4b0 v19 §5.2, §7, §10.3; bead auto-is2mz, C1's host side).

* **The harness exits** (``harness.exited``): the host service stops the VM,
  as a container is removed when its harness exits (§5.2 ENDED), and
  publishes ``vm.state STOPPED`` with the exit as its reason. A replayed
  ``harness.exited`` after a host-service restart stops it the same way.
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

logger = logging.getLogger(__name__)

TICK_S = 2.0


class Supervisor:
    def __init__(self, service, guests, hub=None, relay=None):
        self.service = service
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
        record = self.service.session(session)
        if record is None or record.get("stopped"):
            return
        reason = f"harness exited with {code}"
        status, body = self.service.kill(session, reason=reason)
        if status != 200:
            logger.warning("hostsvc %s: the VM was not stopped after its harness exited: %s",
                           session, body)
            return
        logger.info("hostsvc %s: %s; VM stopped", session, reason)
        self.guests.forget(session)
        if self.relay is not None:
            self.relay.close_soon(session)
        with self.lock:
            self.silent.pop(session, None)
        if self.hub is not None:
            self.hub.vm_state(session, "STOPPED", reason=reason, owner=record["caller"])

    # ---- the VM and its guest -------------------------------------------------
    def tick(self) -> None:
        from tools.fleet.hostsvc.session_api import unresponsive_reason, vm_state, wall_clock

        vms = {v["session"]: v for v in self.service.life.status()}
        for name in self.service.sessions():
            record = self.service.session(name)
            if record is None or record.get("stopped") or record.get("failed") \
                    or record.get("phase", "started") != "started":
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
