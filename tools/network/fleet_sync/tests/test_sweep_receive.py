"""Controls for the receiving half: grouping, durable state, and the ACK gate."""

from pathlib import Path
import sqlite3

import pytest

from tools.graph.db import GraphDB
from tools.network.fleet_sync.authored_sweep import read_live_authored_page
from tools.network.fleet_sync.catalog import MutationCatalog
from tools.network.fleet_sync.sweep_receive import (
    BootstrapAbsent,
    BootstrapPhaseError,
    Phase,
    apply_live_page,
    begin_bootstrap,
    may_advertise_frontier,
    read_bootstrap,
    record_pull_complete,
    record_sweep_complete,
    resume_cursor,
)

# Origin incarnations are 64 hex characters. A readable placeholder passes
# the merge, which never parses them, but fails wire validation -- so a
# fixture built on one exercises a different path than production does.
SOURCE_ORIGIN = "a1" * 32
TARGET_ORIGIN = "b2" * 32
WIDE = 1 << 40


def _insert_source(conn: sqlite3.Connection, identity: str, title: str) -> None:
    conn.execute(
        "INSERT INTO sources(id,type,title,metadata,created_at,ingested_at) "
        "VALUES(?,?,?,?,?,?)",
        (identity, "note", title, "{}", "2026-08-19T00:00:00Z",
         "2026-08-19T00:00:00Z"),
    )


def _anchored(db, frontier=None) -> None:
    """Record a bootstrap so swept rows may be applied.

    Every apply_live_page caller needs this now: a store may not hold swept
    rows without recording the frontier they were taken against.
    """
    begin_bootstrap(db.conn, frontier or {SOURCE_ORIGIN: WIDE})


def _store(path: Path, origin: str) -> tuple[GraphDB, MutationCatalog]:
    db = GraphDB(path)
    catalog = MutationCatalog(db.conn, origin)
    catalog.install()
    return db, catalog


def _seeded_source(path: Path, count: int = 5) -> tuple[GraphDB, MutationCatalog]:
    db, catalog = _store(path, SOURCE_ORIGIN)
    for index in range(count):
        with catalog.transaction(10 + index, f"tx-{index}"):
            _insert_source(db.conn, f"s-{index:02d}", f"title {index}")
    return db, catalog


# ── round trip ───────────────────────────────────────────────────────────

def test_swept_page_applies_through_the_existing_merge(tmp_path: Path) -> None:
    """No new admission path: swept records are ordinary AuthoredMutations and
    the existing merge accepts them, provenance intact."""
    source, _ = _seeded_source(tmp_path / "source.db")
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    _anchored(target)
    try:
        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        assert len(page.records) == 5

        result = apply_live_page(target_catalog, page.records)
        assert result.applied == 5
        assert result.groups == 5, "five distinct transactions, five batches"

        landed = [
            row[0] for row in target.conn.execute(
                "SELECT id FROM sources ORDER BY id"
            )
        ]
        assert landed == [f"s-{i:02d}" for i in range(5)]

        origins = {
            row[0] for row in target.conn.execute(
                "SELECT incarnation FROM fleet_sync_origins"
            )
        }
        assert SOURCE_ORIGIN in origins, "the source's authorship was preserved"
        assert TARGET_ORIGIN not in origins, "no local authorship was invented"
    finally:
        source.close()
        target.close()


def test_reapplying_a_page_is_inert(tmp_path: Path) -> None:
    """Resume re-delivers rows across a restart; they must merge inert."""
    source, _ = _seeded_source(tmp_path / "source.db", count=3)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    _anchored(target)
    try:
        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        first = apply_live_page(target_catalog, page.records)
        second = apply_live_page(target_catalog, page.records)
        assert first.applied == 3
        assert second.applied == 0 and second.ignored == 3
        assert target.conn.execute(
            "SELECT COUNT(*) FROM sources"
        ).fetchone()[0] == 3
    finally:
        source.close()
        target.close()


def test_one_transaction_spanning_pages_groups_per_page(tmp_path: Path) -> None:
    """A transaction straddling a page boundary is applied in parts. That is
    permitted; what is forbidden is advertising a frontier while it is partial."""
    source, source_catalog = _store(tmp_path / "source.db", SOURCE_ORIGIN)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        with source_catalog.transaction(10, "tx-wide"):
            for index in range(6):
                _insert_source(source.conn, f"s-{index}", "x")

        begin_bootstrap(target.conn, {SOURCE_ORIGIN: WIDE})
        first = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=2, max_bytes=1 << 20,
        )
        applied = apply_live_page(target_catalog, first.records)
        assert applied.groups == 1 and applied.applied == 2

        # The transaction is now PARTIALLY present, so the frontier this store
        # would report does not satisfy the write-floor promise.
        assert may_advertise_frontier(target.conn) is False
        assert target.conn.execute(
            "SELECT COUNT(*) FROM sources"
        ).fetchone()[0] == 2
    finally:
        source.close()
        target.close()


# ── durable state and the ACK gate ───────────────────────────────────────

def test_frontier_and_phase_survive_a_restart(tmp_path: Path) -> None:
    """F is not derivable from the database, so it is persisted; a crash
    mid-sweep must not lose which frontier the sweep was anchored to."""
    path = tmp_path / "target.db"
    db, _ = _store(path, TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 42, "other": 7})
    finally:
        db.close()

    reopened = GraphDB(path)
    try:
        state = read_bootstrap(reopened.conn)
        assert state is not None
        assert state.phase is Phase.SWEEPING
        assert state.frontier == {SOURCE_ORIGIN: 42, "other": 7}
        assert may_advertise_frontier(reopened.conn) is False, (
            "a crash mid-sweep must still refuse to advertise after restart"
        )
    finally:
        reopened.close()


def test_advertisement_opens_only_after_the_pull_half(tmp_path: Path) -> None:
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        assert may_advertise_frontier(db.conn) is True, (
            "a store that never bootstrapped this way is unaffected"
        )
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10})
        assert may_advertise_frontier(db.conn) is False

        record_sweep_complete(db.conn)
        assert read_bootstrap(db.conn).phase is Phase.PULLING
        assert may_advertise_frontier(db.conn) is False, (
            "sweep-complete is NOT bootstrap-complete"
        )

        record_pull_complete(db.conn)
        assert read_bootstrap(db.conn).phase is Phase.COMPLETE
        assert may_advertise_frontier(db.conn) is True
    finally:
        db.close()


def test_phase_cannot_skip_the_pull_half(tmp_path: Path) -> None:
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10})
        with pytest.raises(BootstrapPhaseError):
            record_pull_complete(db.conn)
        assert may_advertise_frontier(db.conn) is False
    finally:
        db.close()


def test_completion_without_a_bootstrap_is_typed(tmp_path: Path) -> None:
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        with pytest.raises(BootstrapAbsent):
            record_sweep_complete(db.conn)
    finally:
        db.close()


def test_frontier_is_captured_once_and_never_advanced(tmp_path: Path) -> None:
    """F NEVER advances, whoever offers what.

    Re-anchoring mid-bootstrap would move the partition boundary and strand
    every key between the old and new F. A dominating source may continue the
    sweep (see the source-switch controls below) but even then F is kept; a
    source that cannot cover F is refused outright.
    """
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10})
        again = begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10})
        assert again.phase is Phase.SWEEPING, "idempotent for the same F"
        # Further along: allowed to continue, but F is unmoved.
        ahead = begin_bootstrap(db.conn, {SOURCE_ORIGIN: 99})
        assert ahead.frontier == {SOURCE_ORIGIN: 10}, "F must never advance"
        # Behind F: cannot serve the <= F half, refused.
        with pytest.raises(BootstrapPhaseError):
            begin_bootstrap(db.conn, {SOURCE_ORIGIN: 9})
        assert read_bootstrap(db.conn).frontier == {SOURCE_ORIGIN: 10}
    finally:
        db.close()


# ── the database as the cursor ───────────────────────────────────────────

def test_resume_cursor_is_derived_from_the_store(tmp_path: Path) -> None:
    """Sole writer plus canonical order means the store's own furthest row is
    the position; nothing separate is persisted, so nothing can disagree."""
    db, catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        assert resume_cursor(db.conn) is None, "empty store resumes from the start"
        for index in range(4):
            with catalog.transaction(10 + index, f"tx-{index}"):
                _insert_source(db.conn, f"s-{index:02d}", "x")
        cursor = resume_cursor(db.conn)
        assert cursor is not None
        table, address = cursor
        assert table == "sources"
        assert address == ("s-03",), "the furthest key in canonical order"
    finally:
        db.close()


def test_a_quarantined_row_does_not_move_the_resume_cursor(
    tmp_path: Path,
) -> None:
    """A row the receiver could not realize is not progress through the keyspace.

    The cursor is the store's own furthest LIVE row. A quarantined row never
    became one -- it is parked with its reason for the drain to retry. If it
    advanced the cursor anyway, the sweep would resume past a key this store
    never stored and every key between would be skipped permanently, which is
    the silent hole the database-as-cursor rule exists to make impossible.
    """
    from tools.network.fleet_sync.catalog import quarantine_unrealized

    db, catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        for index in range(3):
            with catalog.transaction(10 + index, f"tx-{index}"):
                _insert_source(db.conn, f"s-{index:02d}", "x")
        before = resume_cursor(db.conn)
        assert before == ("sources", ("s-02",))

        # A row FURTHER along the keyspace than every live row, deferred
        # rather than applied. If quarantine counted as progress this would
        # move the cursor to s-99 and strand s-03..s-98 forever.
        quarantine_unrealized(
            db.conn,
            [("sources", ("s-99",), "fk_orphan")],
            watermark=99,
        )

        assert resume_cursor(db.conn) == before, (
            "a quarantined row advanced the cursor; the sweep would resume "
            "past rows it never stored"
        )
    finally:
        db.close()


def test_resume_cursor_round_trips_into_the_reader(tmp_path: Path) -> None:
    """The derived cursor must be exactly what the producer accepts, so a
    restart continues without duplicating or skipping a row."""
    source, _ = _seeded_source(tmp_path / "source.db", count=6)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        frontier = {SOURCE_ORIGIN: WIDE}
        begin_bootstrap(target.conn, frontier)

        first = read_live_authored_page(
            source.conn, frontier=frontier, max_records=2, max_bytes=1 << 20,
        )
        apply_live_page(target_catalog, first.records)

        # Simulate a restart: the cursor is read back out of the store.
        cursor = resume_cursor(target.conn)
        rest = read_live_authored_page(
            source.conn, frontier=frontier, start_after=cursor,
            max_records=100, max_bytes=1 << 20,
        )
        apply_live_page(target_catalog, rest.records)

        landed = [
            row[0] for row in target.conn.execute(
                "SELECT id FROM sources ORDER BY id"
            )
        ]
        assert landed == [f"s-{i:02d}" for i in range(6)]
        assert len(landed) == len(set(landed)), "resume duplicated a row"
    finally:
        source.close()
        target.close()


def test_commits_are_contiguous_address_prefixes_not_transaction_major(
    tmp_path: Path,
) -> None:
    """Regrouping a page by transaction breaks the database-as-cursor
    invariant. With addresses a(tx1) b(tx2) c(tx1), a transaction-major split
    commits a and c before b; a crash there leaves c as the furthest row, so
    resume continues past b and b is lost forever. Every commit must instead be
    a contiguous prefix, so the furthest row implies all earlier ones."""
    source, source_catalog = _store(tmp_path / "source.db", SOURCE_ORIGIN)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    _anchored(target)
    try:
        # Interleave two transactions across canonical address order: tx1
        # owns the outer addresses, tx2 the middle one. Local writes must
        # advance in time, so tx1 writes both of its rows at once.
        with source_catalog.transaction(10, "tx1"):
            _insert_source(source.conn, "s-a", "a")
            _insert_source(source.conn, "s-c", "c")
        with source_catalog.transaction(11, "tx2"):
            _insert_source(source.conn, "s-b", "b")

        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        assert [i.mutation.address[0] for i in page.records] == [
            "s-a", "s-b", "s-c"
        ], "producer must emit canonical address order"

        result = apply_live_page(target_catalog, page.records)
        assert result.groups == 3, (
            "three identity changes across the address order means three "
            "prefix commits, not two transaction-major batches"
        )

        landed = [
            row[0] for row in target.conn.execute(
                "SELECT id FROM sources ORDER BY id"
            )
        ]
        assert landed == ["s-a", "s-b", "s-c"]
        assert resume_cursor(target.conn) == ("sources", ("s-c",))
    finally:
        source.close()
        target.close()


def test_crash_mid_page_leaves_a_resumable_prefix(tmp_path: Path) -> None:
    """Hand apply_live_page the WHOLE interleaved page and fail the second real
    commit, so the prefix property is proven by the implementation's own commit
    ordering rather than by a pre-sliced input.

    With a(tx1) b(tx2) c(tx1), the transaction-major split this replaced would
    have committed a and c first; the crash would then leave c as the furthest
    row and resume would skip b forever.
    """
    source, source_catalog = _store(tmp_path / "source.db", SOURCE_ORIGIN)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    _anchored(target)
    try:
        # Interleave two transactions across canonical address order: tx1
        # owns the outer addresses, tx2 the middle one. Local writes must
        # advance in time, so tx1 writes both of its rows at once.
        with source_catalog.transaction(10, "tx1"):
            _insert_source(source.conn, "s-a", "a")
            _insert_source(source.conn, "s-c", "c")
        with source_catalog.transaction(11, "tx2"):
            _insert_source(source.conn, "s-b", "b")

        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        assert [i.mutation.address[0] for i in page.records] == [
            "s-a", "s-b", "s-c"
        ]

        real_apply = target_catalog.apply_remote_batch
        calls = {"n": 0}

        def failing(batch, **how):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("simulated crash after the first commit")
            return real_apply(batch, **how)

        target_catalog.apply_remote_batch = failing
        with pytest.raises(RuntimeError, match="simulated crash"):
            apply_live_page(target_catalog, page.records)
        target_catalog.apply_remote_batch = real_apply

        landed = [
            row[0] for row in target.conn.execute(
                "SELECT id FROM sources ORDER BY id"
            )
        ]
        assert landed == ["s-a"], (
            "the crash must leave a contiguous prefix; a transaction-major "
            f"split would have left ['s-a', 's-c'], got {landed}"
        )

        cursor = resume_cursor(target.conn)
        assert cursor == ("sources", ("s-a",))
        rest = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            start_after=cursor, max_records=100, max_bytes=1 << 20,
        )
        assert [i.mutation.address[0] for i in rest.records] == ["s-b", "s-c"], (
            "resume must recover s-b, the row a transaction-major commit "
            "would have stranded"
        )
        apply_live_page(target_catalog, rest.records)
        assert [
            row[0] for row in target.conn.execute(
                "SELECT id FROM sources ORDER BY id"
            )
        ] == ["s-a", "s-b", "s-c"]
    finally:
        source.close()
        target.close()


def test_state_writers_refuse_an_active_caller_transaction(tmp_path: Path) -> None:
    """These writers commit, so an open caller transaction would be stolen.
    Refusal must leave the caller's pending work neither committed nor rolled
    back."""
    from tools.network.fleet_sync.sweep_receive import CallerTransactionActive

    db, catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        db.conn.execute("BEGIN")
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS caller_scratch(x INTEGER)"
        )
        db.conn.execute("INSERT INTO caller_scratch(x) VALUES(1)")

        with pytest.raises(CallerTransactionActive):
            begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10})
        assert db.conn.in_transaction, "the caller's transaction was disturbed"
        assert db.conn.execute(
            "SELECT COUNT(*) FROM caller_scratch"
        ).fetchone()[0] == 1, "pending write was neither kept nor discarded"
        db.conn.rollback()

        # And the refusal wrote nothing.
        assert read_bootstrap(db.conn) is None
    finally:
        db.close()


def test_oversize_page_applies_nothing(tmp_path: Path) -> None:
    """Bounds run while collecting, so an over-limit iterable cannot commit a
    prefix and then fail."""
    from tools.network.fleet_sync.catalog import MAX_TRANSACTION_OPERATIONS
    from tools.network.fleet_sync.sweep_receive import PageTooLarge

    source, _ = _seeded_source(tmp_path / "source.db", count=3)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    _anchored(target)
    try:
        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        oversize = list(page.records) * (MAX_TRANSACTION_OPERATIONS // 3 + 2)
        with pytest.raises(PageTooLarge):
            apply_live_page(target_catalog, oversize)
        assert target.conn.execute(
            "SELECT COUNT(*) FROM sources"
        ).fetchone()[0] == 0, "an over-limit page applied a partial prefix"
    finally:
        source.close()
        target.close()


def test_resume_cursor_returns_the_composite_maximum(tmp_path: Path) -> None:
    """`ORDER BY a,b,c DESC` reverses only the last term and would return a row
    that is not the composite maximum. Every key expression needs its own DESC."""
    db, catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        # note_versions has a composite logical key (source_id, created_at, hash).
        with catalog.transaction(10, "tx-1"):
            _insert_source(db.conn, "s-a", "a")
            _insert_source(db.conn, "s-b", "b")
            db.conn.execute(
                "INSERT INTO note_versions(source_id,version,content,created_at)"
                " VALUES(?,?,?,?)", ("s-b", 1, "later", "2026-01-02T00:00:00Z"),
            )
            db.conn.execute(
                "INSERT INTO note_versions(source_id,version,content,created_at)"
                " VALUES(?,?,?,?)", ("s-a", 1, "earlier", "2026-01-03T00:00:00Z"),
            )
        table, address = resume_cursor(db.conn)
        assert table == "note_versions"
        assert address[0] == "s-b", (
            "composite maximum is the greatest source_id, not the greatest "
            "created_at -- a single trailing DESC returns the wrong row"
        )
    finally:
        db.close()


def test_bootstrap_table_is_classified_local_and_survives_reopen(
    tmp_path: Path,
) -> None:
    """An unclassified fleet_sync_* table fails the schema audit, and the
    catalog must reopen cleanly over a store that has begun bootstrapping."""
    from tools.network.fleet_sync.policies import (
        LOCAL_SYNC_TABLES, PolicyKind, audit_schema, classify_table,
    )

    assert "fleet_sync_bootstrap" in LOCAL_SYNC_TABLES
    assert classify_table("fleet_sync_bootstrap") is PolicyKind.LOCAL

    path = tmp_path / "target.db"
    db, _ = _store(path, TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10})
        audit_schema(db.conn)
    finally:
        db.close()

    reopened = GraphDB(path)
    try:
        reopened_catalog = MutationCatalog(reopened.conn, TARGET_ORIGIN)
        reopened_catalog.install()
        audit_schema(reopened.conn)
        assert read_bootstrap(reopened.conn).phase is Phase.SWEEPING
    finally:
        reopened.close()


# ── sweep.begin: the shared validator, and applying without it ───────────

def _begin_record(frontier, *, scope="personal", source=SOURCE_ORIGIN, v=None):
    from tools.network.fleet_sync.sweep_receive import (
        SWEEP_BEGIN_KIND, FLEET_SYNC_PROTOCOL_VERSION,
    )
    return {
        "v": FLEET_SYNC_PROTOCOL_VERSION if v is None else v,
        "kind": SWEEP_BEGIN_KIND,
        "scope": scope,
        "source_machine_pub": source,
        "frontier": frontier,
    }


def test_applying_before_the_frontier_is_recorded_is_refused(
    tmp_path: Path,
) -> None:
    """A store must not hold swept rows without recording where they came from.
    F is not derivable from the receiving database, so a crash would leave it
    unable to know which frontier its partial copy was taken against."""
    from tools.network.fleet_sync.sweep_receive import BootstrapNotRecorded

    source, _ = _seeded_source(tmp_path / "source.db", count=3)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        assert page.records
        with pytest.raises(BootstrapNotRecorded):
            apply_live_page(target_catalog, page.records)
        assert target.conn.execute(
            "SELECT COUNT(*) FROM sources"
        ).fetchone()[0] == 0, "rows landed without a recorded frontier"
    finally:
        source.close()
        target.close()


def test_sweep_begin_persists_the_frontier_before_any_apply(
    tmp_path: Path,
) -> None:
    from tools.network.fleet_sync.sweep_receive import handle_sweep_begin

    source, _ = _seeded_source(tmp_path / "source.db", count=3)
    target, target_catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        state = handle_sweep_begin(
            target.conn, _begin_record({SOURCE_ORIGIN: 10}),
            expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
        )
        assert state.phase is Phase.SWEEPING
        assert state.frontier == {SOURCE_ORIGIN: 10}

        page = read_live_authored_page(
            source.conn, frontier={SOURCE_ORIGIN: WIDE},
            max_records=100, max_bytes=1 << 20,
        )
        assert apply_live_page(target_catalog, page.records).applied == 3
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize("mutate,why", [
    ({"kind": "sweep.end"}, "wrong kind"),
    ({"v": 5}, "a record at any other version anchors nothing"),
    ({"source_machine_pub": "c3" * 32}, "source is not the authenticated peer"),
    ({"scope": "other"}, "scope is not the requested one"),
    ({"frontier": []}, "frontier is not a mapping"),
    ({"frontier": {"not-hex": 10}}, "origin malformed"),
    ({"frontier": {SOURCE_ORIGIN: -1}}, "negative timestamp"),
    ({"frontier": {SOURCE_ORIGIN: "10"}}, "non-integer timestamp"),
    ({"frontier": {SOURCE_ORIGIN: True}}, "bool is not a timestamp"),
])
def test_malformed_sweep_begin_anchors_nothing(
    tmp_path: Path, mutate: dict, why: str
) -> None:
    """Every check runs before anything is written: a rejected record must
    leave no bootstrap row, so a later valid one still anchors correctly."""
    from tools.network.fleet_sync.sweep_receive import (
        SweepBeginInvalid, handle_sweep_begin,
    )

    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        record = _begin_record({SOURCE_ORIGIN: 10})
        record.update(mutate)
        with pytest.raises(SweepBeginInvalid):
            handle_sweep_begin(
                db.conn, record,
                expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
            )
        assert read_bootstrap(db.conn) is None, f"{why}: it anchored anyway"
    finally:
        db.close()


def test_frontier_is_bounded(tmp_path: Path) -> None:
    """A hostile or corrupt record must not make the receiver allocate."""
    from tools.network.fleet_sync.sweep_receive import (
        MAX_FRONTIER_ORIGINS, SweepBeginInvalid, handle_sweep_begin,
    )

    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        huge = {f"{i:064x}": 1 for i in range(MAX_FRONTIER_ORIGINS + 1)}
        with pytest.raises(SweepBeginInvalid):
            handle_sweep_begin(
                db.conn, _begin_record(huge),
                expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
            )
        assert read_bootstrap(db.conn) is None
    finally:
        db.close()


def test_a_dominating_source_may_continue_the_sweep_keeping_f(
    tmp_path: Path,
) -> None:
    """A joiner interrupted mid-sweep may resume against a DIFFERENT machine.

    The new source announces its own frontier. If it covers every origin at or
    above the original F it can still serve the whole `<= F` half, so the
    switch is allowed -- but F is KEPT. Adopting the new, higher frontier would
    move the partition boundary and strand every key between the two.
    """
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10, TARGET_ORIGIN: 5})
        # Source B is further along on every origin in F.
        state = begin_bootstrap(db.conn, {SOURCE_ORIGIN: 40, TARGET_ORIGIN: 5})
        assert state.frontier == {SOURCE_ORIGIN: 10, TARGET_ORIGIN: 5}, (
            "the switch must keep the ORIGINAL F, not adopt the new one"
        )
        assert read_bootstrap(db.conn).frontier == {
            SOURCE_ORIGIN: 10, TARGET_ORIGIN: 5,
        }
    finally:
        db.close()


def test_a_source_behind_f_on_any_origin_cannot_continue(
    tmp_path: Path,
) -> None:
    """Dominance is per-origin and total: ahead on one origin does not buy
    being behind on another. Such a source cannot serve the whole `<= F` half,
    so it is refused rather than silently leaving a hole."""
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10, TARGET_ORIGIN: 20})
        with pytest.raises(BootstrapPhaseError):
            begin_bootstrap(db.conn, {SOURCE_ORIGIN: 99, TARGET_ORIGIN: 19})
        assert read_bootstrap(db.conn).frontier == {
            SOURCE_ORIGIN: 10, TARGET_ORIGIN: 20,
        }
    finally:
        db.close()


def test_a_source_missing_an_origin_entirely_cannot_continue(
    tmp_path: Path,
) -> None:
    """An origin absent from the offered frontier is a source that cannot
    serve that origin at all -- not one at position zero. Treating absence as
    zero would admit a source guaranteed to leave that origin's keys missing.
    """
    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        begin_bootstrap(db.conn, {SOURCE_ORIGIN: 10, TARGET_ORIGIN: 5})
        with pytest.raises(BootstrapPhaseError):
            begin_bootstrap(db.conn, {SOURCE_ORIGIN: 99})
        assert read_bootstrap(db.conn).frontier == {
            SOURCE_ORIGIN: 10, TARGET_ORIGIN: 5,
        }
    finally:
        db.close()


def test_resume_keeps_the_original_frontier(tmp_path: Path) -> None:
    """F is immutable across a resume. Re-anchoring would move the partition
    boundary and strand every key between the old frontier and the new."""
    from tools.network.fleet_sync.sweep_receive import (
        BootstrapPhaseError, handle_sweep_begin,
    )

    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        handle_sweep_begin(
            db.conn, _begin_record({SOURCE_ORIGIN: 10}),
            expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
        )
        # Same F on resume is idempotent.
        again = handle_sweep_begin(
            db.conn, _begin_record({SOURCE_ORIGIN: 10}),
            expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
        )
        assert again.frontier == {SOURCE_ORIGIN: 10}
        # A frontier that cannot cover F is refused outright.
        with pytest.raises(BootstrapPhaseError):
            handle_sweep_begin(
                db.conn, _begin_record({SOURCE_ORIGIN: 9}),
                expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
            )
        # One that dominates may continue, and still does not move F.
        ahead = handle_sweep_begin(
            db.conn, _begin_record({SOURCE_ORIGIN: 99}),
            expected_scope="personal", expected_source_pub=SOURCE_ORIGIN,
        )
        assert ahead.frontier == {SOURCE_ORIGIN: 10}
        assert read_bootstrap(db.conn).frontier == {SOURCE_ORIGIN: 10}
    finally:
        db.close()


# ── how much there is in all ─────────────────────────────────────────────

def _begin(db, total=None):
    from tools.network.fleet_sync.sweep_receive import record_total

    record_total(db.conn, total)
    return begin_bootstrap(db.conn, {SOURCE_ORIGIN: WIDE})


def test_a_copy_holds_as_many_rows_as_its_source_said(tmp_path: Path) -> None:
    """Both sides count with one function, so a finished copy is the whole."""
    from tools.network.fleet_sync.authored_sweep import count_live_rows
    from tools.network.fleet_sync.sweep_receive import first_copy_counts

    source, _ = _seeded_source(tmp_path / "source.db", count=8)
    target, catalog = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        total = count_live_rows(source.conn)
        assert total == 8
        _begin(target, total=total)
        assert first_copy_counts(target.conn) == {"total": 8, "here": 0}
        cursor, seen = None, []
        while True:
            page = read_live_authored_page(source.conn, frontier={SOURCE_ORIGIN: WIDE},
                                           start_after=cursor, max_records=3, max_bytes=1 << 20)
            apply_live_page(catalog, page.records)
            seen.append(first_copy_counts(target.conn)["here"])
            cursor = page.examined_through
            if page.exhausted:
                break
        assert seen == [3, 6, 8]
        # Broken off and sent again from the start: nothing is taken back.
        again = read_live_authored_page(source.conn, frontier={SOURCE_ORIGIN: WIDE},
                                        max_records=3, max_bytes=1 << 20)
        apply_live_page(catalog, again.records)
        assert first_copy_counts(target.conn)["here"] == 8
    finally:
        source.close()
        target.close()


def test_the_largest_total_counts(tmp_path: Path) -> None:
    """Broken off and told again: more was written meanwhile, or the other
    source has less."""
    from tools.network.fleet_sync.sweep_receive import first_copy_counts

    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        _begin(db)                                          # an older sender
        assert first_copy_counts(db.conn) is None
        _begin(db, total=100)                               # broken off, and a newer one goes on
        _begin(db, total=900)
        _begin(db, total=400)
        assert first_copy_counts(db.conn)["total"] == 900
        assert read_bootstrap(db.conn).phase is Phase.SWEEPING
    finally:
        db.close()


@pytest.mark.parametrize("total", [None, True, -1, 0, "12", 1.5, 1 << 60])
def test_a_total_that_is_none_is_passed_over_and_the_copy_goes_on(tmp_path: Path, total) -> None:
    from tools.network.fleet_sync.sweep_receive import first_copy_counts

    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        assert _begin(db, total=total).phase is Phase.SWEEPING
        assert first_copy_counts(db.conn) is None
    finally:
        db.close()


def test_attachments_are_counted_apart(tmp_path: Path) -> None:
    """Their bytes come after the rows: left in, no copy would ever be whole."""
    from tools.network.fleet_sync.catalog import quarantine_unrealized
    from tools.network.fleet_sync.sweep_receive import attachments_to_come, first_copy_counts

    db, _ = _store(tmp_path / "target.db", TARGET_ORIGIN)
    try:
        assert attachments_to_come(db.conn) == 0
        _begin(db, total=7)
        quarantine_unrealized(db.conn, [
            ("attachments", ("a1",), "attachment_bytes_unavailable"),
            ("attachments", ("a2",), "attachment_bytes_unavailable"),
            ("edges", ("e1",), "fk_orphan"),                # here, and waiting for what it belongs to
        ], watermark=1)
        assert first_copy_counts(db.conn) == {"total": 7, "here": 1} and attachments_to_come(db.conn) == 2
    finally:
        db.close()
