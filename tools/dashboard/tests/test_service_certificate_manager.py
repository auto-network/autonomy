from __future__ import annotations

import asyncio
import textwrap
from datetime import datetime, timezone

import pytest

from tools.dashboard import service_certificate as certs
from tools.dashboard import service_certificate_manager as manager
from tools.dashboard.event_bus import EventBus


def metadata(**changes):
    apex = "persona-abc.serve.auto.network"
    value = {
        "org": "anchore",
        "persona_label": "persona-abc",
        "apex": apex,
        "sans": [f"*.{apex}", apex],
        "not_before": 100,
        "not_after": 200,
        "serial": "abc123",
        "staging": False,
        "activated_at": 110,
    }
    value.update(changes)
    return value


def test_activation_writes_public_pointer_only_after_bundle_materializes(
    monkeypatch, tmp_path
):
    order = []
    candidate_cert = tmp_path / "candidate.crt"
    candidate_key = tmp_path / "candidate.key"
    candidate_cert.write_text("cert")
    candidate_key.write_text("key")
    monkeypatch.setattr(
        certs.settings_ops, "personal_delegate_audited_is_warm", lambda: True
    )
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    monkeypatch.setattr(
        certs.settings_ops, "read_set_key", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        certs,
        "_write_bundle",
        lambda *_args: order.append("seal") or "service.tls.bundle",
    )
    monkeypatch.setattr(
        certs,
        "_read_bundle",
        lambda _key: order.append("read") or {"bundle": True},
    )
    monkeypatch.setattr(
        certs,
        "_materialize_bundle",
        lambda *_args: order.append("materialize"),
    )
    monkeypatch.setattr(certs, "_retire_old_ramfs", lambda *_args: order.append("retire"))
    monkeypatch.setattr(
        certs.settings_ops,
        "write_by_key",
        lambda *_args, **_kwargs: order.append("metadata") or "setting-id",
    )

    activated = certs.activate_pair(
        "anchore", "persona-abc", candidate_cert, candidate_key, metadata()
    )

    assert activated["vault_key"] == "service.tls.bundle"
    assert order == ["seal", "read", "materialize", "metadata", "retire"]


def test_activation_reuses_matching_existing_bundle_without_another_write(
    monkeypatch, tmp_path
):
    candidate_cert = tmp_path / "candidate.crt"
    candidate_key = tmp_path / "candidate.key"
    candidate_cert.write_text("cert")
    candidate_key.write_text("key")
    value = metadata()
    expected = {
        "fullchain_pem": "cert",
        "private_key_pem": "key",
        "org": "anchore",
        "persona_label": "persona-abc",
        "serial": "abc123",
    }
    monkeypatch.setattr(
        certs.settings_ops, "personal_delegate_audited_is_warm", lambda: True
    )
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    monkeypatch.setattr(
        certs.settings_ops,
        "read_set_key",
        lambda *_args, **_kwargs: {"payload": {"value": "sealed"}},
    )
    monkeypatch.setattr(certs, "_read_bundle", lambda _key: expected)
    monkeypatch.setattr(
        certs, "_write_bundle", lambda *_args: pytest.fail("rewrote bundle")
    )
    monkeypatch.setattr(certs, "_materialize_bundle", lambda *_args: None)
    monkeypatch.setattr(certs, "_retire_old_ramfs", lambda *_args: None)
    monkeypatch.setattr(
        certs.settings_ops, "write_by_key", lambda *_args, **_kwargs: "id"
    )

    activated = certs.activate_pair(
        "anchore", "persona-abc", candidate_cert, candidate_key, value
    )

    assert activated["vault_key"] == "service.tls.anchore.persona-abc.abc123"


def test_legacy_import_refuses_cold_vault_before_writing(monkeypatch, tmp_path):
    status = tmp_path / "tls-status.json"
    cert_path = tmp_path / "tls.crt"
    key_path = tmp_path / "tls.key"
    status.write_text(
        '{"org":"anchore","apex":"persona-abc.serve.auto.network"}'
    )
    cert_path.write_text("cert")
    key_path.write_text("key")
    monkeypatch.setattr(certs, "STATUS_PATH", status)
    monkeypatch.setattr(certs, "GATEWAY_CERT", cert_path)
    monkeypatch.setattr(certs, "GATEWAY_KEY", key_path)
    monkeypatch.setattr(
        certs.settings_ops, "personal_delegate_audited_is_warm", lambda: False
    )
    writes = []
    monkeypatch.setattr(certs, "activate_pair", lambda *_args: writes.append(True))

    # The message deliberately stopped saying "the vault is locked" in
    # 2eb363f9 (2026-09-08): this tests a per-PROCESS key, not the operator's
    # vault, and the old wording sent a live diagnosis down the wrong path.
    # This assertion kept the old wording and has been red since. Assert the
    # PROPERTY — it refuses before writing — and match the part of the message
    # that carries the meaning.
    with pytest.raises(
        certs.ServiceCertificateError, match="no warm audited delegate key"
    ):
        manager._import_legacy_pair("anchore", "persona-abc")

    assert writes == []


@pytest.mark.asyncio
async def test_manager_first_issuance_uses_only_production(monkeypatch):
    calls = []
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    monkeypatch.setattr(manager, "_import_legacy_pair", lambda *_args: None)

    async def issue(org, persona, *, staging):
        calls.append(("issue", org, persona, staging))
        return metadata(not_after=10_000)

    monkeypatch.setattr(certs, "issue", issue)
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 1000,
        desired_fn=lambda: {("anchore", "persona-abc")},
    )

    healthy = await lifecycle.reconcile_once()

    assert calls == [("issue", "anchore", "persona-abc", False)]
    assert healthy is True


@pytest.mark.asyncio
async def test_manager_isolates_one_personas_failure(monkeypatch):
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    monkeypatch.setattr(manager, "_import_legacy_pair", lambda *_args: None)

    async def issue(org, persona, *, staging):
        if persona == "persona-bad":
            raise RuntimeError("CA unavailable")
        return metadata(org=org, persona_label=persona, not_after=10_000)

    monkeypatch.setattr(certs, "issue", issue)
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 1000,
        desired_fn=lambda: {
            ("anchore", "persona-bad"),
            ("anchore", "persona-good"),
        },
    )

    healthy = await lifecycle.reconcile_once()

    assert ("anchore", "persona-bad") in lifecycle.errors
    assert ("anchore", "persona-good") not in lifecycle.errors
    assert healthy is False


def test_worker_reconcile_requests_coalesce():
    worker = manager.ServiceCertificateWorker()

    worker.request_reconcile()
    worker.request_reconcile()

    assert worker._wake.is_set()


@pytest.mark.asyncio
async def test_failed_worker_retry_is_not_starved_by_unrelated_events():
    class FailingManager:
        def __init__(self):
            self.calls = 0

        async def reconcile_once(self):
            self.calls += 1
            return False

    lifecycle = FailingManager()
    worker = manager.ServiceCertificateWorker(
        lifecycle, retry_interval=0.03, check_interval=60,
    )
    bus = EventBus()
    await worker.start(bus)
    try:
        # Keep irrelevant traffic arriving faster than the retry interval. The
        # old loop reset its timeout on every event and never called again.
        for sequence in range(12):
            await asyncio.sleep(0.006)
            await bus.broadcast("unrelated", {"sequence": sequence})
        await asyncio.sleep(0.02)
        assert lifecycle.calls >= 3
    finally:
        await worker.stop()


@pytest.mark.parametrize(
    ("metadata_value", "progress", "error", "expected"),
    [
        (None, False, None, "missing"),
        (None, True, None, "issuing"),
        (metadata(not_after=10_000_000), False, None, "current"),
        (metadata(not_after=200), False, None, "renewal_due"),
        (metadata(not_after=99), False, None, "expired"),
        (None, False, "ServiceCertificateError: refused", "issuance_failed"),
    ],
)
def test_manager_reports_each_certificate_state(
    monkeypatch, metadata_value, progress, error, expected
):
    identity = ("anchore", "persona-abc")
    monkeypatch.setattr(
        certs, "certificate_metadata", lambda *_args: metadata_value
    )
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 100,
        desired_fn=lambda: {identity},
    )
    if progress:
        lifecycle.in_progress.add(identity)
    if error:
        lifecycle.errors[identity] = error

    state = lifecycle.certificate_states()[0]

    assert state["state"] == expected
    assert state["reason"]


def test_issuance_failure_reason_shows_the_cause_not_the_preamble(monkeypatch):
    """Certbot's first line is 'Requesting a certificate for …'; the cause is
    last. The operator-facing reason must show the tail and the state must
    carry the whole detail (auto-0iwrd)."""
    identity = ("autonomy", "dana-0a1b2c3d4e5f60718293")
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 100, desired_fn=lambda: {identity},
    )
    lifecycle.errors[identity] = (
        "Certbot failed (1): Requesting a certificate for x.serve.auto.network\n"
        "Hook '--manual-auth-hook' for x reported error code 1\n"
        "Hook '--manual-auth-hook' ran with error output:\n"
        " autonomy DNS-01 hook unavailable: FileNotFoundError: [Errno 2] (socket '/run/autonomy-acme/dns01.sock', action present)\n"
        " [attempt kept at /app/data/service-certs/attempts/20260907T053700Z-x]"
    )
    state = lifecycle.certificate_states()[0]
    assert state["state"] == "issuance_failed"
    assert "hook unavailable: FileNotFoundError" in state["reason"]
    assert "attempt kept at" in state["reason"]
    assert "Requesting a certificate" not in state["reason"]
    assert state["detail"].startswith("Certbot failed (1)")


def test_rate_limited_failure_holds_until_the_named_retry_time(monkeypatch):
    """An ACME 429 names its retry time; the manager must honour it instead of
    retrying every 60 s into the limit, and say so in the reason (auto-0iwrd)."""
    import asyncio
    identity = ("autonomy", "dana-0a1b2c3d4e5f60718293")
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    monkeypatch.setattr(manager, "_import_legacy_pair", lambda *_args: None)
    calls = []

    async def issue(org, persona, *, staging=False):
        calls.append((org, persona))
        raise certs.ServiceCertificateError(
            "Certbot failed (1): urn:ietf:params:acme:error:rateLimited: too many failed "
            "authorizations (5) for x.serve.auto.network in the last 1h, "
            "retry after 2026-09-07 05:48:01 UTC"
        )

    monkeypatch.setattr(certs, "issue", issue)
    import datetime as dt
    utc = lambda s: dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
    clock = {"now": utc("2026-09-07 05:38:00")}
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: clock["now"], desired_fn=lambda: {identity},
    )
    assert asyncio.run(lifecycle.reconcile_once()) is False
    assert len(calls) == 1
    hold = lifecycle.hold_until[identity]
    assert hold == utc("2026-09-07 05:48:01") + 30.0  # named retry time + margin
    assert "next attempt at 05:48:31 UTC" in lifecycle.certificate_states()[0]["reason"]
    clock["now"] += 60
    asyncio.run(lifecycle.reconcile_once())
    assert len(calls) == 1  # held: no second call one minute later
    clock["now"] = hold + 1
    asyncio.run(lifecycle.reconcile_once())
    assert len(calls) == 2  # released after the named time


#: Let's Encrypt's own wording (boulder, ratelimits/limiter.go).
#: What certbot printed when a server refused with this answer.
PRINTED = """Certbot failed (1): Requesting a certificate for x.serve.auto.network and *.x.serve.auto.network
An unexpected error occurred:
too many certificates (50) already issued for "auto.network" in the last 168h0m0s, retry after 2027-01-01 21:22:00 UTC: see https://letsencrypt.org/docs/rate-limits/#new-certificates-per-registered-domain"""
WEEKLY = ("Certbot failed (1): urn:ietf:params:acme:error:rateLimited :: There were too many requests "
          "of a given type :: too many certificates (50) already issued for \"auto.network\" in the "
          "last 168h0m0s, retry after 2027-01-01 21:22:00 UTC: see https://letsencrypt.org/docs/")
OTHER_LIMITS = [
    'too many certificates (50) already issued for "example.org" in the last 168h0m0s, retry after 2027-01-01 21:22:00 UTC',
    'too many certificates (50) already issued for "notauto.network" in the last 168h0m0s, retry after 2027-01-01 21:22:00 UTC',
    'too many certificates (5) already issued for this exact set of identifiers in the last 168h0m0s, retry after 2027-01-01 21:22:00 UTC',
    'too many failed authorizations (5) for "x.serve.auto.network" in the last 1h0m0s, retry after 2027-01-01 21:22:00 UTC',
    'too many new orders (300) from this account in the last 3h0m0s, retry after 2027-01-01 21:22:00 UTC',
    "hook unavailable",
]


def test_waiting_for_the_weekly_limit_is_said_and_nothing_else_is(monkeypatch):
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    identity = ("personal", "anna-0123456789abcdef0123")
    now = 1_798_750_000.0
    lifecycle = manager.ServiceCertificateManager(now=lambda: now, desired_fn=lambda: {identity})
    lifecycle._note_failure(identity, WEEKLY)
    state = lifecycle.certificate_states()[0]
    assert (state["state"], state["waiting_for"]) == ("issuance_failed", "weekly_limit")
    assert state["next_attempt_at"] == lifecycle.hold_until[identity] > now
    # The worker doesn't take it for a tunnel that is about to come up.
    assert not lifecycle.waiting_for_connector
    for error in OTHER_LIMITS:
        lifecycle._note_failure(identity, error)
        assert lifecycle.certificate_states()[0]["waiting_for"] is None, error


def test_at_the_weekly_limit_the_waiting_ones_spread_their_tries(monkeypatch):
    named, now = 1_798_838_520.0, 1_798_830_000.0       # 2027-01-01 21:22:00 UTC
    waits = [manager.failure_hold_seconds(WEEKLY, 1, now) for _ in range(200)]
    early, late = named - now + 30.0, named - now + 30.0 + manager.SPREAD_SECONDS
    assert all(early <= wait <= late for wait in waits)
    assert max(waits) - min(waits) > manager.SPREAD_SECONDS / 2
    # One computer's own limit is not shared, so its time stays exact.
    assert {manager.failure_hold_seconds(OTHER_LIMITS[1], 1, now) for _ in range(20)} == {early}


@pytest.mark.parametrize("width", [None, 80, 40])
def test_the_weekly_limit_is_read_as_certbot_prints_it_wrapped_or_not(width):
    now = datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc).timestamp()
    text = PRINTED if width is None else textwrap.fill(PRINTED, width, break_on_hyphens=False)
    assert manager.at_weekly_limit(text)
    assert manager.at_weekly_limit(text.replace("auto.network", "uni.lat"))
    assert not manager.at_weekly_limit(text.replace("auto.network", "example.com"))
    named = 82 * 60 + 30.0
    assert named <= manager.failure_hold_seconds(text, 1, now) <= named + manager.SPREAD_SECONDS


def test_failure_hold_policy():
    now = 1_000_000.0
    assert manager.failure_hold_seconds("vault is locked; unlock", 3, now) == 0.0
    assert manager.failure_hold_seconds("Certbot failed (1): hook unavailable", 1, now) == 60.0
    assert manager.failure_hold_seconds("Certbot failed (1): hook unavailable", 3, now) == 240.0
    assert manager.failure_hold_seconds("Certbot failed (1): hook unavailable", 9, now) == 900.0


# ── A shared certificate must not be re-ordered (auto-7jhm3) ────────────


@pytest.mark.asyncio
async def test_a_shared_record_prevents_any_acme_order(monkeypatch):
    """THE ONE THE OPERATOR SET AS A PRECONDITION. Once a second machine can
    SEE the fleet's certificate record, it must materialize the shared bundle
    and never place an ACME order. Let's Encrypt allows five duplicate
    certificates per identical name set per week, so two machines racing the
    same wildcard zone burns the quota quickly.

    Asserted as an absence, deliberately: the property is that `issue` is
    NEVER called, which no amount of checking the happy path would establish.
    """
    ordered = []

    async def issue(org, persona, *, staging):
        ordered.append((org, persona))
        return metadata(not_after=10_000)

    monkeypatch.setattr(certs, "issue", issue)
    # What another machine already published, found through the fleet store.
    monkeypatch.setattr(
        certs, "certificate_metadata",
        # vault_key is REQUIRED here: it is the locator the materialize path
        # reads the shared bundle by, and it is the whole point of the record
        # being fleet-visible. The shared helper omits it.
        lambda *_args: metadata(not_after=10_000_000, vault_key="vault/k"))
    monkeypatch.setattr(certs, "_read_bundle", lambda _key: {"pem": "x"})
    monkeypatch.setattr(certs, "_materialize_bundle", lambda *_a: None)
    monkeypatch.setattr(
        manager, "_import_legacy_pair",
        lambda *_a: pytest.fail("a shared record must not trigger a legacy import"))

    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 1000,
        desired_fn=lambda: {("autonomy", "autonomy.toolroom.example")},
    )

    healthy = await lifecycle.reconcile_once()

    assert ordered == [], (
        "a certificate another machine already holds was re-ordered from ACME "
        "— this is the rate-limit burn auto-7jhm3 exists to prevent")
    assert healthy is True


@pytest.mark.asyncio
async def test_an_expiring_shared_record_is_still_renewed(monkeypatch):
    """NEGATIVE CONTROL. Sharing must not become a reason never to renew: a
    record inside the renewal window is still re-issued, or the fleet would
    coast on a certificate until it expired."""
    ordered = []

    async def issue(org, persona, *, staging):
        ordered.append((org, persona))
        return metadata(not_after=10_000_000)

    monkeypatch.setattr(certs, "issue", issue)
    monkeypatch.setattr(
        certs, "certificate_metadata", lambda *_args: metadata(not_after=1100))
    monkeypatch.setattr(manager, "_import_legacy_pair", lambda *_a: None)

    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 1000,
        desired_fn=lambda: {("autonomy", "autonomy.toolroom.example")},
    )

    await lifecycle.reconcile_once()

    assert ordered == [("autonomy", "autonomy.toolroom.example")]


@pytest.mark.asyncio
async def test_vault_reads_in_reconcile_run_off_the_event_loop(monkeypatch):
    """auto-lcsqr: certificate_metadata and _read_bundle are sealed-settings
    reads that rebuild KeyControl (seconds of crypto). Both must run in a
    worker thread, never on the loop thread."""
    import threading

    loop_thread = threading.current_thread()
    seen = {}

    def fake_metadata(*_args):
        seen["metadata"] = threading.current_thread()
        return metadata(not_after=10_000_000, vault_key="k")

    def fake_read_bundle(_key):
        seen["bundle"] = threading.current_thread()
        return {"cert": "c", "key": "k"}

    monkeypatch.setattr(certs, "certificate_metadata", fake_metadata)
    monkeypatch.setattr(certs, "_read_bundle", fake_read_bundle)
    monkeypatch.setattr(certs, "_materialize_bundle", lambda *_a: None)
    monkeypatch.setattr(certs, "_retire_old_ramfs", lambda *_a: None)
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 1000,
        desired_fn=lambda: {("anchore", "persona-abc")},
    )

    assert await lifecycle.reconcile_once() is True
    assert seen["metadata"] is not loop_thread
    assert seen["bundle"] is not loop_thread


def test_desired_personas_include_the_personal_publisher(monkeypatch):
    """Personal is the default publisher of the dashboard's relay route
    (auto-4urxx): its persona label needs the wildcard certificate exactly like
    an organization's; a followed mirror publishes nothing."""
    from types import SimpleNamespace

    from tools.dashboard import service_publication
    from tools.graph import org_ops

    monkeypatch.setattr(org_ops, "list_orgs", lambda: [
        SimpleNamespace(slug="personal", type="personal"),
        SimpleNamespace(slug="anchore", type="shared"),
        SimpleNamespace(slug="mirror", type="followed"),
    ])
    reservations = {
        "personal": [{"reservation_id": "p1", "state": "active", "persona_label": "persona-a5b4c3d2e1f00f1e2d3c"}],
        "anchore": [{"reservation_id": "a1", "state": "paused", "persona_label": "persona-0f1e2d3c4b5a69788796"}],
        "mirror": [{"reservation_id": "m1", "state": "active", "persona_label": "persona-0000000000000000dead"}],
    }
    targets = {org: [{"reservation_id": key, "machine_id": HERE}]
               for org, key in (("personal", "p1"), ("anchore", "a1"), ("mirror", "m1"))}
    monkeypatch.setattr(service_publication, "_read_local_machine_id", lambda: HERE)
    monkeypatch.setattr(service_publication, "list_reservations", lambda org: reservations[org])
    monkeypatch.setattr(service_publication, "list_service_targets", lambda org: targets[org])

    assert manager.desired_personas() == {
        ("personal", "persona-a5b4c3d2e1f00f1e2d3c"),
        ("anchore", "persona-0f1e2d3c4b5a69788796"),
    }


def test_a_connector_that_is_not_up_yet_is_retried_in_seconds_without_a_hold():
    """The macOS run (2026-12-03): the first issuance found the serving
    connector 8 s from up ("serving connector is unavailable"), held the
    persona 60 s, and the person watched "Setting up" for a dead minute."""
    now = 1_000_000.0
    error = "Dns01Unavailable: serving connector is unavailable"
    assert manager.failure_hold_seconds(error, 1, now) == 0.0
    lifecycle = manager.ServiceCertificateManager(now=lambda: now, desired_fn=lambda: [])
    lifecycle._note_failure(("personal", "alex-0123"), error)
    assert lifecycle.hold_until == {}
    assert lifecycle.waiting_for_connector is True
    worker = manager.ServiceCertificateWorker(lifecycle, retry_interval=60, check_interval=3600)
    assert worker._next_interval(False) == manager.CONNECTOR_RETRY_SECONDS
    lifecycle.errors.clear()
    assert worker._next_interval(False) == 60
    assert worker._next_interval(True) == 3600


def test_not_ready_attempts_never_escalate_the_backoff():
    """The macOS run's second attempt got "DNS-01 operation refused" (the
    registry had not yet seen the new address) and was held 240 s as failure
    3, its earlier not-ready retries counted as failures."""
    clock = {"t": 1_000_000.0}
    lifecycle = manager.ServiceCertificateManager(now=lambda: clock["t"], desired_fn=lambda: [])
    ident = ("personal", "alex-0123")
    lifecycle._note_failure(ident, "Dns01Unavailable: serving connector is unavailable")
    clock["t"] += 5
    lifecycle._note_failure(ident, "Dns01Refused: DNS-01 operation refused")
    assert lifecycle.hold_until == {} and lifecycle.failures == {}
    assert lifecycle.waiting_for(ident) == "tunnel" and lifecycle.attempts[ident] == 2
    states = {s["persona_label"]: s for s in []}
    assert states == {}
    # Past the window a refusal is real: normal backoff from failure 1.
    clock["t"] += manager.NOT_READY_WINDOW_SECONDS + 1
    lifecycle._note_failure(ident, "Dns01Refused: DNS-01 operation refused")
    assert lifecycle.failures[ident] == 1
    assert lifecycle.hold_until[ident] == clock["t"] + 60.0
    assert lifecycle.waiting_for(ident) is None


def test_the_state_reports_attempts_and_what_it_waits_for(monkeypatch):
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: 1_000_000.0, desired_fn=lambda: [("personal", "alex-0123")])
    monkeypatch.setattr(certs, "certificate_metadata", lambda org, persona: None)
    lifecycle._note_failure(("personal", "alex-0123"), "Dns01Unavailable: serving connector is unavailable")
    [state] = lifecycle.certificate_states()
    assert state["attempts"] == 1 and state["waiting_for"] == "tunnel"


def test_a_permanent_refusal_opens_the_fast_retry_window_once():
    """Merge-coordinator review of 70038351d: popping the window's start on a
    real refusal reopened it after every backoff, cycling forever."""
    clock = {"t": 1_000_000.0}
    lifecycle = manager.ServiceCertificateManager(now=lambda: clock["t"], desired_fn=lambda: [])
    ident = ("personal", "alex-0123")
    refused = "Dns01Refused: DNS-01 operation refused"
    lifecycle._note_failure(ident, refused)          # opens the window
    assert lifecycle.failures == {}
    clock["t"] += manager.NOT_READY_WINDOW_SECONDS + 1
    holds = []
    for n in range(1, 4):                            # every later refusal is real
        lifecycle._note_failure(ident, refused)
        assert lifecycle.failures[ident] == n
        assert lifecycle.waiting_for(ident) is None
        holds.append(lifecycle.hold_until[ident] - clock["t"])
        clock["t"] = lifecycle.hold_until[ident] + 1
    assert holds == [60.0, 120.0, 240.0]             # normal backoff, no fast-retry cycle


def test_the_wait_for_a_new_address_is_one_line_and_a_real_refusal_keeps_its_traceback(
    monkeypatch, caplog
):
    from tools.dashboard.acme_dns01 import Dns01Refused

    async def refused(*_args, **_kwargs):
        raise Dns01Refused("DNS-01 operation refused")

    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(certs, "certificate_metadata", lambda *_args: None)
    monkeypatch.setattr(manager, "_import_legacy_pair", lambda *_args: None)
    monkeypatch.setattr(certs, "issue", refused)
    lifecycle = manager.ServiceCertificateManager(
        now=lambda: clock["t"], desired_fn=lambda: {("personal", "alex-0123")})
    caplog.set_level("INFO", logger=manager.logger.name)
    assert asyncio.run(lifecycle.reconcile_once()) is False
    [waiting] = caplog.records
    assert (waiting.levelname, waiting.exc_info) == ("INFO", None)
    assert "waits for its connection" in waiting.getMessage()
    caplog.clear()
    clock["t"] += manager.NOT_READY_WINDOW_SECONDS + 1
    asyncio.run(lifecycle.reconcile_once())
    [_hold, failed] = caplog.records
    assert failed.levelname == "WARNING" and failed.exc_info


HERE, THERE = "aa" * 32, "bb" * 32


@pytest.fixture
def published(monkeypatch):
    """An organization's address and one under its own domain; ``serve`` says
    which computer their targets name."""
    from types import SimpleNamespace

    from tools.dashboard import service_publication
    from tools.graph import org_ops

    monkeypatch.setattr(org_ops, "list_orgs", lambda: [SimpleNamespace(slug="club", type="shared")])
    monkeypatch.setattr(service_publication, "list_reservations", lambda org: [
        {"reservation_id": "r1", "state": "active", "persona_label": "persona-0f1e2d3c4b5a69788796"},
        {"reservation_id": "r2", "state": "active", "persona_label": "persona-0f1e2d3c4b5a69788796",
         "zone": "club.example"},
    ])

    def serve(here, **machines):
        monkeypatch.setattr(service_publication, "_read_local_machine_id", lambda: here)
        monkeypatch.setattr(service_publication, "list_service_targets", lambda org: [
            {"reservation_id": key, "machine_id": machine} for key, machine in machines.items()])
        return manager.desired_personas()
    return serve


def test_a_computer_wants_no_certificate_for_what_another_one_serves(published):
    """The entries of an organization are copied to every member's computer. A
    certificate each would use up the few there are a week for one name."""
    assert published(HERE, r1=THERE, r2=THERE) == set()
    assert published(HERE, r1=THERE, r2=HERE) == {("club", "club.example")}


def test_the_serving_computer_and_one_that_takes_over_want_theirs(published):
    both = {("club", "persona-0f1e2d3c4b5a69788796"), ("club", "club.example")}
    assert published(HERE, r1=HERE, r2=HERE) == both
    assert published(THERE, r1=HERE, r2=HERE) == set()
    assert published(THERE, r1=THERE, r2=THERE) == both       # moved to the second one


def test_a_computer_that_cannot_say_who_it_is_wants_none(published):
    assert published(None, r1=HERE, r2=HERE) == set()
