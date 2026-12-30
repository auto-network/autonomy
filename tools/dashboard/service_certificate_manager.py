"""Unattended lifecycle for persona Service TLS certificates."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as _dt
import json
import logging
import random
import re
import time

from tools.dashboard import service_certificate, service_publication
from tools.graph.schemas.namespace_reservation import NAMESPACE_RESERVATION_SET_ID
from tools.graph.schemas.service_target import SERVICE_TARGET_SET_ID
from tools.network.registry.domains import PLATFORM_ZONES


logger = logging.getLogger(__name__)
RETRY_INTERVAL_SECONDS = 60.0
#: A first issuance usually starts seconds before the serving connector it
#: needs for DNS-01 is up ("serving connector is unavailable"). That is not
#: a failure to back off from: retry this soon, without a hold (the macOS
#: run, 2026-12-03, sat out a full minute for an 8-second wait).
CONNECTOR_RETRY_SECONDS = 5.0
CONNECTOR_NOT_READY_MARKERS = (
    "serving connector is unavailable", "serving connector is not running",
)
#: The registry refuses DNS-01 for a persona whose connector has not yet
#: registered the address, seconds after the connector itself is up (macOS
#: run, 2026-12-03: refused at +6 s, attached at +31 s). Treated as "not ready"
#: for this long after the first not-ready attempt; past it, a refusal is real
#: and backs off normally.
NOT_READY_WINDOW_SECONDS = 180.0
REGISTRATION_NOT_READY_MARKERS = ("dns-01 operation refused",)
CHECK_INTERVAL_SECONDS = 6 * 60 * 60.0


def desired_personas() -> set[tuple[str, str]]:
    """Return unique org/identity pairs with an active or paused publication
    whose target names THIS machine.

    The rows are copied to every member's computer. Only the one that serves an
    address needs its certificate; one each would use up the few that are given
    a week for the same name. An address that moves here is wanted from then on.

    An identity is the persona serving label (``<persona>.serve.auto.network``)
    or an organization-owned zone (``<app>.<zone>`` Services share one
    wildcard certificate for the zone).
    """
    from tools.dashboard.web_gateway_supervisor import PUBLISHING_ORG_TYPES, _local_reservation_ids
    from tools.graph import org_ops

    desired: set[tuple[str, str]] = set()
    for ref in org_ops.list_orgs():
        if ref.type not in PUBLISHING_ORG_TYPES:
            continue
        targets = _local_reservation_ids(ref.slug)
        for row in service_publication.list_reservations(ref.slug):
            if not isinstance(row, dict):
                continue
            identity = service_publication.certificate_identity_for_payload(row)
            if (
                isinstance(identity, str)
                and row.get("state") in {"active", "paused"}
                and row.get("reservation_id") in targets
            ):
                desired.add((ref.slug, identity))
    return desired


_RETRY_AFTER_RE = re.compile(r"retry after (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC")
#: The limit all new people share: so many new certificates a week for one
#: registered domain. Not the one for "this exact set of identifiers", nor the
#: one for failed tries: those concern this computer alone, although all of
#: them are called rateLimited.
_WEEKLY_LIMIT_RE = re.compile(
    r"too many certificates \(\d+\) already issued for [\"\\']+([a-z0-9.-]+)", re.IGNORECASE)
WEEKLY_LIMIT = "weekly_limit"
SPREAD_SECONDS = 10 * 60.0
MAX_BACKOFF_SECONDS = 15 * 60.0
# Conditions the operator resolves (an unlock, a restore): no hold, so the
# next minute's retry picks the fix up. The bundle read forwards the vault's
# own refusal; "no_key_holder" is its reason code for a cold process.
NO_BACKOFF_MARKERS = (
    "vault is locked", "vault cold", "key holder", "no_key_holder",
)


def _one_line(error: str | None) -> str:
    """The text without its line breaks: a program may wrap what it prints."""
    return " ".join((error or "").split())


def at_weekly_limit(error: str) -> bool:
    """Was this refused only because this week's new certificates for the
    domain everybody shares are used up? A domain of somebody's own has a
    limit of its own, worded the same, that nobody else has a part in."""
    match = _WEEKLY_LIMIT_RE.search(_one_line(error))
    if match is None:
        return False
    named = match.group(1).lower().strip(".")
    return any(f".{shared}".endswith(f".{named}") for shared in PLATFORM_ZONES)


def failure_hold_seconds(error: str, consecutive: int, now: float) -> float:
    """How long to leave an identity alone after a failed issuance.

    An ACME rate limit names its own retry time; honour it (plus a margin)
    instead of hammering a 1-hour limit every 60 s. At the weekly limit many
    computers wait for the same few certificates, so each adds a random part of
    SPREAD_SECONDS and they don't all ask in the same minute. Other failures back off
    exponentially from one minute to fifteen. A locked vault is the operator's
    next action, not ours: no hold, so the unlock is picked up within a minute.
    """
    match = _RETRY_AFTER_RE.search(_one_line(error))
    if match:
        when = _dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=_dt.timezone.utc
        ).timestamp()
        spread = random.random() * SPREAD_SECONDS if at_weekly_limit(error) else 0.0
        return max(0.0, when - now) + 30.0 + spread
    lowered = (error or "").lower()
    if any(marker in lowered for marker in NO_BACKOFF_MARKERS + CONNECTOR_NOT_READY_MARKERS):
        return 0.0
    return min(MAX_BACKOFF_SECONDS, 60.0 * (2 ** max(0, consecutive - 1)))


def _import_legacy_pair(org: str, persona_label: str) -> dict | None:
    """Persist the live-launch pair once, without contacting ACME again."""
    try:
        metadata = json.loads(service_certificate.STATUS_PATH.read_text())
    except Exception:
        return None
    apex = service_certificate.apex_for_identity(persona_label)
    if metadata.get("org") != org or metadata.get("apex") != apex:
        return None
    if not all(
        path.is_file()
        for path in (service_certificate.GATEWAY_CERT, service_certificate.GATEWAY_KEY)
    ):
        return None
    if not service_certificate.settings_ops.personal_delegate_audited_is_warm():
        # A personal audited write is intentionally possible while cold, but
        # this migration immediately reads it back before publishing metadata.
        # Refuse before the write so periodic retries cannot accumulate sealed
        # sibling rows while waiting for an operator unlock.
        raise service_certificate.ServiceCertificateError(
            "this process holds no warm audited delegate key, so it cannot "
            "read the imported pair back. A property of THIS PROCESS, not "
            "of the operator's vault."
        )
    verified = service_certificate._verify_pair(
        service_certificate.GATEWAY_CERT,
        service_certificate.GATEWAY_KEY,
        apex,
    )
    verified.update(
        {
            "org": org,
            "staging": bool(metadata.get("staging")),
            "activated_at": int(metadata.get("activated_at") or time.time()),
        }
    )
    return service_certificate.activate_pair(
        org,
        persona_label,
        service_certificate.GATEWAY_CERT,
        service_certificate.GATEWAY_KEY,
        verified,
    )


class ServiceCertificateManager:
    """Serialize issuance and converge every desired persona independently."""

    def __init__(self, *, now=None, desired_fn=None) -> None:
        self._now = now or time.time
        self._desired = desired_fn or desired_personas
        self._lock = asyncio.Lock()
        self._materialized: dict[tuple[str, str], str] = {}
        self.errors: dict[tuple[str, str], str] = {}
        self.in_progress: set[tuple[str, str]] = set()
        self.hold_until: dict[tuple[str, str], float] = {}
        self.failures: dict[tuple[str, str], int] = {}
        #: When each identity's current run of not-ready attempts began.
        self.not_ready_since: dict[tuple[str, str], float] = {}
        #: Attempts made for each identity since it last succeeded.
        self.attempts: dict[tuple[str, str], int] = {}
        #: Whether each identity's last attempt was only "not ready".
        self.last_not_ready: dict[tuple[str, str], bool] = {}

    def _not_ready(self, identity: tuple[str, str], error: str) -> bool:
        """The attempt failed only because the tunnel is still coming up: the
        connector is not running yet, or (inside NOT_READY_WINDOW_SECONDS of
        the first such attempt) the registry has not yet seen its address."""
        lowered = (error or "").lower()
        if any(m in lowered for m in CONNECTOR_NOT_READY_MARKERS):
            return True
        if any(m in lowered for m in REGISTRATION_NOT_READY_MARKERS):
            since = self.not_ready_since.get(identity)
            return since is None or float(self._now()) - since < NOT_READY_WINDOW_SECONDS
        return False

    def waiting_for(self, identity: tuple[str, str]) -> str | None:
        """What *identity* waits for, for a screen that says it instead of
        showing a bare spinner: ``"tunnel"`` while its last attempt found the
        tunnel not ready, ``"weekly_limit"`` while the certificates all new
        people share are used up for now (it can take hours; the next try is
        in ``next_attempt_at``), else None."""
        error = self.errors.get(identity)
        if error is None:
            return None
        if self.last_not_ready.get(identity):
            return "tunnel"
        return WEEKLY_LIMIT if at_weekly_limit(error) else None

    @property
    def waiting_for_connector(self) -> bool:
        """Some identity is waiting for its tunnel: the worker retries in
        CONNECTOR_RETRY_SECONDS, not a minute."""
        return any(self.waiting_for(identity) == "tunnel" for identity in list(self.errors))

    async def reconcile_once(self) -> bool:
        async with self._lock:
            # _desired() folds every shared org's Settings (org-store opens +
            # reservation/target reads) — off the loop thread (auto-gwdqq).
            desired = sorted(await asyncio.to_thread(self._desired))
            for org, persona in desired:
                identity = (org, persona)
                if self.hold_until.get(identity, 0.0) > float(self._now()):
                    continue  # rate-limited or backing off; the state says until when
                self.in_progress.add(identity)
                try:
                    metadata = await asyncio.to_thread(
                        service_certificate.certificate_metadata, org, persona
                    )
                    if metadata is None:
                        metadata = await asyncio.to_thread(
                            _import_legacy_pair, org, persona
                        )
                    if metadata is None:
                        # Staging is an explicit acceptance operation, not a
                        # prerequisite for every first production issuance.
                        # Running it here would create disposable staging
                        # accounts at production cardinality.
                        metadata = await service_certificate.issue(
                            org, persona, staging=False
                        )
                    elif int(metadata["not_after"]) - int(self._now()) <= (
                        service_certificate.RENEWAL_WINDOW_SECONDS
                    ):
                        metadata = await service_certificate.issue(
                            org, persona, staging=False
                        )
                    elif self._materialized.get(identity) != metadata["serial"]:
                        # A sealed-settings read: it rebuilds KeyControl
                        # (seconds of crypto), so never on the loop (auto-lcsqr).
                        bundle = await asyncio.to_thread(
                            service_certificate._read_bundle, metadata["vault_key"]
                        )
                        await asyncio.to_thread(
                            service_certificate._materialize_bundle,
                            metadata,
                            bundle,
                        )
                        await asyncio.to_thread(
                            service_certificate._retire_old_ramfs, metadata
                        )
                    self._materialized[identity] = metadata["serial"]
                    self.errors.pop(identity, None)
                    self.hold_until.pop(identity, None)
                    self.failures.pop(identity, None)
                    self.not_ready_since.pop(identity, None)
                    self.attempts.pop(identity, None)
                    self.last_not_ready.pop(identity, None)
                except service_certificate.ServiceCertificateError as exc:
                    self._note_failure(identity, f"{type(exc).__name__}: {exc}")
                    # Expected, self-describing refusals (vault still locked or
                    # its bundle not yet restored on a fresh worker, no gateway
                    # pair to import): one line, no traceback. The retry
                    # interval handles them; the traceback added nothing but
                    # a page of noise per worker startup.
                    self.errors[identity] = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "Service certificate reconciliation deferred for %s/%s: %s",
                        org, persona, exc,
                    )
                except Exception as exc:
                    self._note_failure(identity, f"{type(exc).__name__}: {exc}")
                    if self.last_not_ready.get(identity):
                        # A new address waits a little for its tunnel and its
                        # registration: normal, and asked again in seconds.
                        logger.info(
                            "Service certificate for %s/%s waits for its connection: %s",
                            org, persona, exc,
                        )
                    else:
                        logger.warning(
                            "Service certificate reconciliation failed for %s/%s",
                            org, persona, exc_info=True,
                        )
                finally:
                    self.in_progress.discard(identity)
            return not any(identity in self.errors for identity in desired)

    def _note_failure(self, identity: tuple[str, str], error: str) -> None:
        self.errors[identity] = error
        self.attempts[identity] = self.attempts.get(identity, 0) + 1
        not_ready = self._not_ready(identity, error)
        self.last_not_ready[identity] = not_ready
        if not_ready:
            # Not a failure: no hold, no escalation of the backoff; the worker
            # retries in CONNECTOR_RETRY_SECONDS. The window's start is kept
            # until a success, so it opens once per run of refusals: a refusal
            # that never clears backs off normally from then on.
            self.not_ready_since.setdefault(identity, float(self._now()))
            self.hold_until.pop(identity, None)
            return
        self.failures[identity] = self.failures.get(identity, 0) + 1
        hold = failure_hold_seconds(error, self.failures[identity], float(self._now()))
        if hold > 0:
            self.hold_until[identity] = float(self._now()) + hold
            logger.warning(
                "Service certificate: holding %s/%s for %.0f s after failure %d",
                identity[0], identity[1], hold, self.failures[identity],
            )
        else:
            self.hold_until.pop(identity, None)

    def certificate_states(self) -> list[dict]:
        """Return the operator-facing state of every desired persona pair."""
        now = int(self._now())
        states = []
        for org, persona in sorted(self._desired()):
            identity = (org, persona)
            metadata = service_certificate.certificate_metadata(org, persona)
            error = self.errors.get(identity)
            next_attempt_at = None
            if error:
                state = "issuance_failed"
                # Certbot states the CAUSE last (the hook's stderr, the ACME
                # error, the 'attempt kept at' pointer); the first line is its
                # 'Requesting a certificate for …' preamble. Show the tail.
                lines = [line.strip() for line in error.splitlines() if line.strip()]
                summary = " · ".join(lines[-3:])[-600:] if lines else error[:600]
                reason = f"Certificate issuance failed: {summary}"
                held = self.hold_until.get(identity, 0.0)
                next_attempt_at = held if held > now else None
                if held > now:
                    at = _dt.datetime.fromtimestamp(held, _dt.timezone.utc).strftime("%H:%M:%S UTC")
                    reason += f" · next attempt at {at}"
            elif identity in self.in_progress:
                state = "issuing"
                reason = "Certificate issuance or renewal is in progress."
            elif metadata is None:
                state = "missing"
                reason = "No persona Service TLS certificate has been issued yet."
            else:
                remaining = int(metadata.get("not_after") or 0) - now
                if remaining <= 0:
                    state = "expired"
                    reason = "The persona Service TLS certificate has expired."
                elif remaining <= service_certificate.RENEWAL_WINDOW_SECONDS:
                    state = "renewal_due"
                    reason = "The persona Service TLS certificate is inside its renewal window."
                else:
                    state = "current"
                    reason = "The persona Service TLS certificate is current."
            states.append(
                {
                    "detail": error if error else None,
                    "org": org,
                    "persona_label": persona,
                    "apex": service_certificate.apex_for_identity(persona),
                    "state": state,
                    "reason": reason,
                    "next_attempt_at": next_attempt_at,
                    # For a screen that shows progress, not a bare spinner:
                    # how many attempts so far, and whether the last one was
                    # only waiting for the tunnel.
                    "attempts": self.attempts.get(identity, 0),
                    "waiting_for": self.waiting_for(identity),
                }
            )
        return states


class ServiceCertificateWorker:
    def __init__(self, manager=None, *, retry_interval=None,
                 check_interval=None) -> None:
        self._manager = manager or ServiceCertificateManager()
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._retry_interval = (
            RETRY_INTERVAL_SECONDS if retry_interval is None else retry_interval
        )
        self._check_interval = (
            CHECK_INTERVAL_SECONDS if check_interval is None else check_interval
        )

    def _next_interval(self, healthy: bool) -> float:
        if healthy:
            return self._check_interval
        if getattr(self._manager, "waiting_for_connector", False):
            return min(self._retry_interval, CONNECTOR_RETRY_SECONDS)
        return self._retry_interval

    def request_reconcile(self) -> None:
        """Wake the single worker; concurrent requests coalesce."""
        self._wake.set()

    async def _run(self, event_bus) -> None:
        queue = event_bus.subscribe(client_id="service-certificate-manager")
        try:
            healthy = await self._manager.reconcile_once()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._next_interval(healthy)
            while True:
                # Unrelated EventBus traffic must not restart this deadline.
                # A busy Dashboard otherwise starves a failed certificate
                # forever even though RETRY_INTERVAL_SECONDS says one minute.
                timeout = max(0.0, deadline - loop.time())
                event_task = asyncio.create_task(queue.get())
                wake_task = asyncio.create_task(self._wake.wait())
                try:
                    done, pending = await asyncio.wait(
                        {event_task, wake_task},
                        timeout=timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    reconcile = False
                    if wake_task in done:
                        self._wake.clear()
                        reconcile = True
                    elif event_task in done:
                        topic, data, _sequence = event_task.result()
                        if topic == "network:serving" or (
                            topic == "setting.changed"
                            and isinstance(data, dict)
                            and data.get("set_id")
                            in {NAMESPACE_RESERVATION_SET_ID, SERVICE_TARGET_SET_ID}
                        ):
                            reconcile = True
                    else:
                        reconcile = True
                    if reconcile:
                        healthy = await self._manager.reconcile_once()
                        deadline = loop.time() + self._next_interval(healthy)
                finally:
                    for task in (event_task, wake_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(event_task, wake_task, return_exceptions=True)
        finally:
            event_bus.unsubscribe(queue)

    async def start(self, event_bus) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._run(event_bus), name="service-certificate-manager"
            )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None


_worker: ServiceCertificateWorker | None = None


def certificate_states() -> list[dict]:
    """Snapshot the live manager state without starting another manager."""
    if _worker is None:
        manager = ServiceCertificateManager()
    else:
        manager = _worker._manager
    return manager.certificate_states()


async def start_worker(event_bus) -> None:
    global _worker
    if _worker is None:
        _worker = ServiceCertificateWorker()
    await _worker.start(event_bus)


async def stop_worker() -> None:
    global _worker
    if _worker is not None:
        await _worker.stop()
    _worker = None


def request_reconcile() -> None:
    """Wake certificate convergence after a successful root-unlock ceremony."""
    if _worker is None:
        return
    _worker.request_reconcile()
