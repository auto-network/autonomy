"""Measure desync deltas over a real-shaped SQLite folder, at two chunk sizes.

Usage::

    python3 -m tools.network.folderkit.measure --db /path/to/org.db \\
        --work /tmp/fk-measure --out /workspace/output/shared-folders

Without ``--db`` it builds a synthetic database of ``--synthetic-gb``
from the graph schema (``tools/graph/schema.sql``: sources, thoughts and
their FTS5 triggers). The source database is copied with SQLite's backup
API and set to ``journal_mode=DELETE``, so the folder is one file.

Generation 1 is the database plus 300 small files. Each scenario changes
a copy of generation 1 once (seeded, so reruns change the same rows) and
that same state is snapshotted at every chunk size:

- ``scattered``: 1,000 random thoughts edited (FTS triggers fire)
- ``clustered``: 2,000 new thoughts for one new source
- ``small_files``: 3 small files edited, 1 added, 1 renamed
- ``combined``: all three

For each: delta object bytes (``desync chop --ignore``, compressed, as
packed), the SQLite pages that actually changed, the generation's index
size, apply time and peak extra disk during ``desync extract --seed``.
Then catch-up: generations 2–5 of combined changes, and one jump 1→5
built from generation-1 and generation-5 files and indexes only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Dict, List, Sequence

from . import desync
from .folder import IndexStore, _snapshot, apply, build_delta, verify

CHUNK_SIZES = {"16:64:256": (16, 64, 256), "4:16:64": (4, 16, 64)}
SCHEMA = Path(__file__).resolve().parents[2] / "graph" / "schema.sql"
DB_NAME = "graph.db"

_WORDS = None


def _vocab(rng: random.Random) -> List[str]:
    global _WORDS
    if _WORDS is None:
        letters = "abcdefghijklmnopqrstuvwxyz"
        _WORDS = ["".join(rng.choice(letters) for _ in range(rng.randint(2, 10))) for _ in range(30000)]
    return _WORDS


def _text(rng: random.Random, words: int) -> str:
    vocab = _vocab(rng)
    # Zipf-ish: low indexes much more frequent, as in prose.
    return " ".join(vocab[min(int(rng.paretovariate(1.1)) - 1, len(vocab) - 1)] for _ in range(words))


def synthetic_db(path: Path, gigabytes: float, seed: int = 1) -> None:
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA.read_text())
    target = int(gigabytes * 1e9)
    source_n = 0
    batch: List[tuple] = []
    while True:
        source_n += 1
        sid = "%032x" % rng.getrandbits(128)
        con.execute(
            "INSERT INTO sources (id, type, platform, title, file_path, created_at) VALUES (?,?,?,?,?,?)",
            (sid, "session", "claude-code", _text(rng, 6), f"/sessions/{sid}.jsonl", "2026-10-01T00:00:00Z"),
        )
        for turn in range(rng.randint(20, 120)):
            batch.append(("%032x" % rng.getrandbits(128), sid, _text(rng, rng.randint(20, 220)), rng.choice(["user", "assistant"]), turn))
        if len(batch) > 20000:
            con.executemany("INSERT INTO thoughts (id, source_id, content, role, turn_number) VALUES (?,?,?,?,?)", batch)
            batch.clear()
            con.commit()
            if path.stat().st_size >= target:
                break
    con.commit()
    con.close()


def copy_db(src: Path, dst: Path) -> None:
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(dst)
    source.backup(target)
    source.close()
    target.execute("PRAGMA journal_mode=DELETE")
    target.close()


def small_files(root: Path, rng: random.Random) -> None:
    for i in range(300):
        sub = root / "files" / f"d{i % 12:02}"
        sub.mkdir(parents=True, exist_ok=True)
        (sub / f"f{i:03}.json").write_text(json.dumps({"i": i, "text": _text(rng, rng.randint(50, 1500))}, indent=1))


# ── changes ─────────────────────────────────────────────────────────────


def change_scattered(folder: Path, rng: random.Random, rows: int = 1000) -> None:
    con = sqlite3.connect(folder / DB_NAME)
    (lo, hi) = con.execute("SELECT min(rowid), max(rowid) FROM thoughts").fetchone()
    for rowid in rng.sample(range(lo, hi + 1), rows):
        con.execute("UPDATE thoughts SET content = content || ? WHERE rowid = ?", (" " + _text(rng, 8), rowid))
    con.commit()
    con.close()


def change_clustered(folder: Path, rng: random.Random, rows: int = 2000) -> None:
    con = sqlite3.connect(folder / DB_NAME)
    sid = "%032x" % rng.getrandbits(128)
    con.execute("INSERT INTO sources (id, type, title, file_path) VALUES (?,?,?,?)", (sid, "session", "new", f"/s/{sid}"))
    con.executemany(
        "INSERT INTO thoughts (id, source_id, content, role, turn_number) VALUES (?,?,?,?,?)",
        (("%032x" % rng.getrandbits(128), sid, _text(rng, rng.randint(20, 220)), "user", t) for t in range(rows)),
    )
    con.commit()
    con.close()


def change_small_files(folder: Path, rng: random.Random) -> None:
    files = sorted((folder / "files").rglob("*.json"))
    for path in rng.sample(files, 3):
        path.write_text(path.read_text() + _text(rng, 40))
    (folder / "files" / f"added-{rng.getrandbits(32):08x}.json").write_text(_text(rng, 300))
    victim = rng.choice([f for f in files if f.exists()])
    victim.rename(victim.parent.parent / f"renamed-{victim.name}")


def change_combined(folder: Path, rng: random.Random) -> None:
    change_scattered(folder, rng)
    change_clustered(folder, rng)
    change_small_files(folder, rng)


SCENARIOS = {
    "scattered": change_scattered,
    "clustered": change_clustered,
    "small_files": change_small_files,
    "combined": change_combined,
}


# ── helpers ─────────────────────────────────────────────────────────────


def changed_pages(old: Path, new: Path) -> Dict[str, int]:
    with sqlite3.connect(f"file:{new}?mode=ro", uri=True) as con:
        (page,) = con.execute("PRAGMA page_size").fetchone()
    changed = 0
    with open(old, "rb") as a, open(new, "rb") as b:
        while True:
            pa, pb = a.read(page), b.read(page)
            if not pa and not pb:
                break
            if pa != pb:
                changed += 1
    return {"page_size": page, "pages": changed, "bytes": changed * page}


def disk_bytes(*roots: Path) -> int:
    total = 0
    for root in roots:
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                try:
                    total += os.lstat(os.path.join(dirpath, name)).st_blocks * 512
                except FileNotFoundError:
                    pass
    return total


class PeakDisk:
    """Sample disk use under some roots until stopped; keep the peak."""

    def __init__(self, *roots: Path, interval: float = 0.05):
        self.roots, self.interval = roots, interval
        self.baseline = disk_bytes(*roots)
        self.peak = self.baseline
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            self.peak = max(self.peak, disk_bytes(*self.roots))
            time.sleep(self.interval)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, disk_bytes(*self.roots))

    @property
    def extra(self) -> int:
        return self.peak - self.baseline


def tree_hashes(root: Path) -> Dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.name.startswith(".folderkit-"):
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, symlinks=True)


# ── the run ─────────────────────────────────────────────────────────────


def measure(db: Path, work: Path, out: Path, sizes: Sequence[str], catch_up_steps: int = 4) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"desync": desync.VERSION, "chunk_sizes": {}, "scenarios": {}, "catch_up": {}}

    gen1 = work / "gen1"
    if gen1.exists():
        shutil.rmtree(gen1)
    gen1.mkdir()
    copy_db(db, gen1 / DB_NAME)
    small_files(gen1, random.Random(7))
    report["folder"] = {
        "db_bytes": (gen1 / DB_NAME).stat().st_size,
        "small_files": 300,
        "total_bytes": disk_bytes(gen1),
    }

    stores: Dict[str, IndexStore] = {}
    g1_index: Dict[str, str] = {}
    for label in sizes:
        kib = CHUNK_SIZES[label]
        stores[label] = IndexStore(work / f"idx-{label.replace(':', '-')}")
        t = time.monotonic()
        snap = _snapshot(gen1, None, stores[label], work / f"g1-{label}.obj", kib)
        g1_index[label] = snap.index
        db_entry = next(e for e in stores[label].manifest(snap.index)["entries"] if e["path"] == DB_NAME)
        report["chunk_sizes"][label] = {
            "snapshot_seconds": round(time.monotonic() - t, 2),
            "index_bytes": stores[label].index_bytes(snap.index),
            "db_index_bytes": stores[label].file_index_path(db_entry["index"]).stat().st_size,
            "db_chunks": len(stores[label].blob_index(db_entry["index"]).chunks),
            "whole_folder_object_bytes": snap.delta_bytes,
        }
        (work / f"g1-{label}.obj").unlink()
        print(f"[gen1 {label}] {report['chunk_sizes'][label]}", flush=True)

    for name, change in SCENARIOS.items():
        folder = work / f"s-{name}"
        if folder.exists():
            shutil.rmtree(folder)
        copy_tree(gen1, folder)
        change(folder, random.Random(zlib.crc32(name.encode())))
        pages = changed_pages(gen1 / DB_NAME, folder / DB_NAME)
        row = {"changed_pages": pages, "db_growth_bytes": (folder / DB_NAME).stat().st_size - report["folder"]["db_bytes"]}
        for label in sizes:
            idx = stores[label]
            t = time.monotonic()
            snap = _snapshot(folder, g1_index[label], idx, work / f"d-{name}-{label}.obj", CHUNK_SIZES[label])
            snap_s = time.monotonic() - t
            d = snap.delta
            reader = work / "reader"
            if reader.exists():
                shutil.rmtree(reader)
            copy_tree(gen1, reader)
            ridx = IndexStore(work / f"ridx-{label.replace(':', '-')}")
            for p in idx.root.rglob("*"):  # the reader holds the gen-1 index
                if p.is_file():
                    target = ridx.root / p.relative_to(idx.root)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        shutil.copy2(p, target)
            t = time.monotonic()
            with PeakDisk(reader) as peak:
                apply(d.object.path, reader, g1_index[label], ridx)
            apply_s = time.monotonic() - t
            ok = verify(reader, snap.index, ridx) == []
            base_names = {e.get("index") for e in idx.manifest(g1_index[label])["entries"]}
            carried = sum(
                idx.file_index_path(n).stat().st_size
                for n in {e["index"] for e in idx.manifest(snap.index)["entries"] if e["type"] == "file"} - base_names
            )
            row[label] = {
                "delta_object_bytes": d.bytes,
                "delta_chunks": d.chunks,
                "delta_chunk_bytes_uncompressed": d.chunk_bytes,
                "delta_chunk_bytes_compressed": d.stored_bytes,
                "manifest_bytes": idx.manifest_path(snap.index).stat().st_size,
                "blob_index_bytes_in_delta": carried,
                "pack_framing_bytes": d.bytes - d.stored_bytes - carried - idx.manifest_path(snap.index).stat().st_size,
                "blob_indexes_in_delta": d.index_files,
                "amplification_vs_changed_pages": round(d.bytes / pages["bytes"], 2) if pages["bytes"] else None,
                "generation_index_bytes": idx.index_bytes(snap.index),
                "snapshot_seconds": round(snap_s, 2),
                "apply_seconds": round(apply_s, 2),
                "apply_peak_extra_disk_bytes": peak.extra,
                "applied_matches": ok,
            }
            (work / f"d-{name}-{label}.obj").unlink()
            shutil.rmtree(reader)
            print(f"[{name} {label}] {row[label]}", flush=True)
        report["scenarios"][name] = row
        shutil.rmtree(folder)

    # Catch-up: generations 2..5 by successive commits, then one jump 1→5.
    for label in sizes:
        idx = stores[label]
        writer = work / "writer"
        if writer.exists():
            shutil.rmtree(writer)
        copy_tree(gen1, writer)
        head, steps = g1_index[label], []
        for g in range(2, 2 + catch_up_steps):
            change_combined(writer, random.Random(1000 + g))
            snap = _snapshot(writer, head, idx, work / f"step-{g}.obj", CHUNK_SIZES[label])
            steps.append(snap.delta_bytes)
            (work / f"step-{g}.obj").unlink()
            head = snap.index
        # The lagger: generation-1 files plus the generation-1 index only.
        lagger = work / "lagger"
        if lagger.exists():
            shutil.rmtree(lagger)
        copy_tree(gen1, lagger)
        lidx = IndexStore(work / f"lidx-{label.replace(':', '-')}")
        bundle = idx.bundle(g1_index[label], work / "g1-index.obj")
        lidx.import_bundle(bundle.path)
        t = time.monotonic()
        jump = build_delta(writer, head, g1_index[label], idx, work / "jump.obj")
        build_s = time.monotonic() - t
        t = time.monotonic()
        with PeakDisk(lagger) as peak:
            apply(jump.object.path, lagger, g1_index[label], lidx)
        apply_s = time.monotonic() - t
        match = tree_hashes(lagger) == tree_hashes(writer)
        report["catch_up"][label] = {
            "generations": f"1→{1 + catch_up_steps}",
            "step_delta_bytes": steps,
            "sum_of_steps_bytes": sum(steps),
            "jump_delta_bytes": jump.bytes,
            "jump_chunks": jump.chunks,
            "index_offered_bytes": bundle.size,
            "build_seconds": round(build_s, 2),
            "apply_seconds": round(apply_s, 2),
            "apply_peak_extra_disk_bytes": peak.extra,
            "rebuilt_matches_head_by_sha256": match,
            "verify_clean": verify(lagger, head, lidx) == [],
        }
        print(f"[catch-up {label}] {report['catch_up'][label]}", flush=True)
        for p in (work / "jump.obj", work / "g1-index.obj"):
            p.unlink()
        shutil.rmtree(lagger)
        shutil.rmtree(writer)

    (out / "desync-measurements.json").write_text(json.dumps(report, indent=2))
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, help="SQLite database to copy (default: build a synthetic one)")
    parser.add_argument("--synthetic-gb", type=float, default=1.1)
    parser.add_argument("--work", type=Path, default=Path("/tmp/fk-measure"))
    parser.add_argument("--out", type=Path, default=Path("/workspace/output/shared-folders"))
    parser.add_argument("--sizes", nargs="+", default=list(CHUNK_SIZES), choices=list(CHUNK_SIZES))
    args = parser.parse_args(argv)
    db = args.db
    if db is None:
        db = args.work / "synthetic.db"
        if not db.exists():
            args.work.mkdir(parents=True, exist_ok=True)
            t = time.monotonic()
            synthetic_db(db, args.synthetic_gb)
            print(f"synthetic db {db.stat().st_size} bytes in {time.monotonic() - t:.0f}s", flush=True)
    report = measure(db, args.work, args.out, args.sizes)
    report["source_db"] = str(args.db) if args.db else f"synthetic ({args.synthetic_gb} GB, graph schema)"
    (args.out / "desync-measurements.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
