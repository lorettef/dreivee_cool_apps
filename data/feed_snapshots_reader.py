"""Streaming reader for the daily feed_snapshots Parquet files.

This module is the data-layer interface. It is not imported by the backend.

Dependencies on a Linux server:
- Python 3.11 or newer
- pyarrow (the experiments environment already pins pyarrow==26.0.1)
- sqlite3 from the standard library

No GPU, no extra service, and no multiprocessing. One worker thread:

- ARROW_NUM_THREADS=1
- pa.set_cpu_count(1)
- pa.set_io_thread_count(1)
- pa.default_memory_pool() (mimalloc in the Windows wheel, usually jemalloc
  on Linux wheels) and release_unused() after each finished query
- SQLite opened read-only, cache_size=-256 (256 KiB), mmap_size=0

The SQLite file is an optional row-group index. It is not loaded into RAM.
Parquet files stay closed except for a small LRU cache.

Time ranges and the last snapshot use Parquet statistics directly.
A driver or shift lookup asks the index how many row groups qualify.
At or below ``candidate_limit`` those groups are decoded in one pass per file.
Above the limit the reader scans the key column in file order and decodes
only the hits. The limit is the largest measured candidate count at which
the coalesced index read stayed faster (1344 of 1937 groups).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("ARROW_NUM_THREADS", "1")

COLUMNS = ("shift_id", "driver_id", "ts", "driver_zone", "radius_m", "order_ids", "pickup_m")
KEY_COLUMNS = ("driver_id", "ts", "radius_m")
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "processed" / "feed_snapshots"
INDEX_PATH = ROOT / "data" / "experiments" / "out" / "read_speed" / "rowgroups.sqlite"

# Largest candidate count where the coalesced index read beat a sequential
# key probe, including the densest driver (1344 groups, 12.04 s vs 13.35 s).
# Overridden by FeedSnapshots(candidate_limit=...).
DEFAULT_CANDIDATE_LIMIT = 1344
DEFAULT_FILE_CACHE = 1


def _configure_arrow():
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    # The system allocator on Windows keeps freed blocks in the process heap.
    # The wheel default (mimalloc here) can return them via release_unused().
    pool = pa.default_memory_pool()
    pa.set_memory_pool(pool)
    return pa, pc, pq, pool


def _close_parquet(handle) -> None:
    close = getattr(handle, "close", None)
    if close is not None:
        close()


class _FileCache:
    def __init__(self, pq, limit: int):
        self.pq = pq
        self.limit = limit
        self._files: OrderedDict[str, object] = OrderedDict()
        self.opens = 0
        self.touches = 0

    def get(self, path: Path):
        key = path.name
        cached = self._files.get(key)
        if cached is not None:
            self._files.move_to_end(key)
            self.touches += 1
            return cached
        handle = self.pq.ParquetFile(path, memory_map=False, pre_buffer=False, buffer_size=0)
        self.opens += 1
        self.touches += 1
        self._files[key] = handle
        while len(self._files) > self.limit:
            _, stale = self._files.popitem(last=False)
            _close_parquet(stale)
        return handle

    def clear(self) -> None:
        while self._files:
            _, handle = self._files.popitem(last=False)
            _close_parquet(handle)

    @property
    def open_count(self) -> int:
        return len(self._files)


class FeedSnapshots:
    def __init__(
        self,
        data_dir: Path | None = None,
        index_path: Path | None = None,
        *,
        file_cache: int = DEFAULT_FILE_CACHE,
        candidate_limit: int = DEFAULT_CANDIDATE_LIMIT,
        release_unused: bool = True,
    ):
        if file_cache < 1:
            raise ValueError("file_cache must be at least 1")
        self.data_dir = Path(data_dir or DATA_DIR)
        self.index_path = Path(index_path or INDEX_PATH)
        self.candidate_limit = candidate_limit
        self.release_unused = release_unused
        self.pa, self.pc, self.pq, self.pool = _configure_arrow()
        self.files = _FileCache(self.pq, file_cache)
        self.manifest_path = self.data_dir / "manifest.json"
        self._check_manifest()
        self._index = self._open_index()
        try:
            self.days = self._load_days()
            self.groups_per_day = self._load_group_counts()
        except Exception:
            self.close()
            raise
        self.stats = {
            "strategy": None,
            "candidates": 0,
            "groups_read": 0,
            "files_touched": 0,
            "files_open": 0,
        }

    def close(self) -> None:
        self.files.clear()
        if self._index is not None:
            self._index.close()
            self._index = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    @property
    def open_files(self) -> int:
        return self.files.open_count

    def driver(self, driver_id: int, days: list[str] | None = None, columns: tuple[str, ...] | None = None):
        yield from self._by_id("driver_group", "driver_id", int(driver_id), days, columns)

    def shift(self, shift_id: int, columns: tuple[str, ...] | None = None):
        yield from self._by_id("shift_group", "shift_id", int(shift_id), None, columns)

    def shift_window(self, shift_id: int, start: datetime, end: datetime):
        columns = ("shift_id", "ts", "order_ids", "pickup_m", "driver_zone")
        days = self._days_covering(start, end)
        if not days:
            return
        candidates = self._candidate_groups("shift_group", "shift_id", shift_id, days)
        touched = set()
        read = 0
        for day in days:
            groups = {group for name, group in candidates if name == day}
            if not groups:
                continue
            handle = self.files.get(self.data_dir / f"{day}.parquet")
            hits = sorted(groups.intersection(self._groups_overlapping(handle, start, end)))
            if not hits:
                continue
            touched.add(day)
            read += len(hits)
            for batch in handle.iter_batches(batch_size=8192, row_groups=hits, columns=list(columns), use_threads=False):
                timestamps = batch.column("ts")
                in_window = self.pc.and_(self.pc.greater_equal(timestamps, start), self.pc.less(timestamps, end))
                selected = batch.filter(self.pc.and_(in_window, self.pc.equal(batch.column("shift_id"), shift_id)))
                if selected.num_rows:
                    yield selected
                del selected, timestamps, in_window, batch
        self._finish("shift_window", len(candidates), read, touched)

    def between(self, start: datetime, end: datetime, columns: tuple[str, ...] | None = None):
        yield from self._time(start, end, columns)

    def last_shift_snapshot(self, shift_id: int, start: datetime, end: datetime):
        days = self._days_covering(start, end)
        candidates = self._candidate_groups("shift_group", "shift_id", shift_id, days)
        for day in reversed(days):
            groups = {group for name, group in candidates if name == day}
            if not groups:
                continue
            handle = self.files.get(self.data_dir / f"{day}.parquet")
            for group in sorted(groups.intersection(self._groups_overlapping(handle, start, end)), reverse=True):
                chosen = None
                for batch in handle.iter_batches(batch_size=8192, row_groups=[group],
                                                 columns=["shift_id", "ts", "order_ids", "pickup_m", "driver_zone"],
                                                 use_threads=False):
                    stamps = batch.column("ts")
                    mask = self.pc.and_(self.pc.greater_equal(stamps, start), self.pc.less(stamps, end))
                    kept = batch.filter(self.pc.and_(mask, self.pc.equal(batch.column("shift_id"), shift_id)))
                    if kept.num_rows:
                        chosen = kept.slice(kept.num_rows - 1, 1)
                if chosen is not None:
                    return chosen.to_pylist()[0]
        return None

    def last_snapshot(self, driver_id: int, start: datetime, end: datetime):
        """Return the last in-range row, or None. Scan groups from the end and stop."""
        touched: set[str] = set()
        read = 0
        for day in reversed(self._days_covering(start, end)):
            path = self.data_dir / f"{day}.parquet"
            handle = self.files.get(path)
            touched.add(day)
            groups = list(reversed(self._groups_overlapping(handle, start, end)))
            for group in groups:
                if not self._group_hits(handle, group, "last", driver_id, start, end):
                    continue
                chosen = None
                for batch in handle.iter_batches(
                    batch_size=8192, row_groups=[group], columns=list(COLUMNS), use_threads=False
                ):
                    kept = self._filter(batch, "last", driver_id, start, end)
                    if kept.num_rows:
                        chosen = kept.slice(kept.num_rows - 1, 1)
                    del batch
                read += 1
                self._finish("last", len(groups), read, touched)
                return chosen
        self._finish("last", 0, read, touched)
        return None

    def _by_id(self, table: str, column: str, value: int, days: list[str] | None, columns):
        selected = self._normalize_days(days)
        candidates = self._candidate_groups(table, column, value, selected)
        scope = sum(self.groups_per_day.get(day, 0) for day in selected)
        touched: set[str] = set()
        read = 0
        if not candidates:
            self._finish("empty", 0, 0, touched)
            return
        columns = list(columns or COLUMNS)
        if len(candidates) <= self.candidate_limit:
            grouped: dict[str, list[int]] = {}
            for day, group in candidates:
                grouped.setdefault(day, []).append(group)
            for day, groups in grouped.items():
                handle = self.files.get(self.data_dir / f"{day}.parquet")
                touched.add(day)
                groups.sort()
                for batch in handle.iter_batches(
                    batch_size=8192, row_groups=groups, columns=columns, use_threads=False
                ):
                    kept = self._filter(batch, column, value, None, None)
                    if kept.num_rows:
                        yield kept
                    del batch
                read += len(groups)
            self._finish("index", len(candidates), read, touched)
            return
        for day in selected:
            handle = self.files.get(self.data_dir / f"{day}.parquet")
            touched.add(day)
            hits = self._probe_file(handle, column, value)
            if not hits:
                continue
            for batch in handle.iter_batches(
                batch_size=8192, row_groups=hits, columns=columns, use_threads=False
            ):
                kept = self._filter(batch, column, value, None, None)
                if kept.num_rows:
                    yield kept
                del batch
            read += len(hits)
        self._finish("sequential", scope, read, touched)

    def _time(self, start: datetime, end: datetime, columns):
        columns = list(columns or COLUMNS)
        touched: set[str] = set()
        selected = 0
        read = 0
        for day in self._days_covering(start, end):
            handle = self.files.get(self.data_dir / f"{day}.parquet")
            touched.add(day)
            groups = self._groups_overlapping(handle, start, end)
            selected += len(groups)
            if not groups:
                continue
            for batch in handle.iter_batches(
                batch_size=8192, row_groups=groups, columns=columns, use_threads=False
            ):
                kept = self._filter(batch, "time", None, start, end)
                if kept.num_rows:
                    yield kept
                del batch
            read += len(groups)
        self._finish("time", selected, read, touched)

    def _candidate_groups(self, table: str, column: str, value: int, days: list[str]) -> list[tuple[str, int]]:
        names = [f"{day}.parquet" for day in days]
        marks = ",".join("?" * len(names))
        query = (
            f"SELECT files.name, {table}.group_id FROM {table} "
            f"JOIN files USING (file_id) WHERE {column}=? AND files.name IN ({marks}) "
            "ORDER BY file_id, group_id"
        )
        found = []
        for name, group in self._index.execute(query, (value, *names)):
            found.append((name[:10], int(group)))
        return found

    def _probe_file(self, handle, column: str, value: int) -> list[int]:
        hits = []
        group = 0
        total = handle.metadata.num_row_groups
        for batch in handle.iter_batches(batch_size=8192, columns=[column], use_threads=False):
            if self.pc.any(self._filter_mask(batch, column, value, None, None)).as_py():
                hits.append(group)
            group += 1
            del batch
        if group != total:
            raise RuntimeError(f"probe saw {group} batches for {total} row groups")
        return hits

    def _group_hits(self, handle, group: int, kind: str, value, start, end) -> bool:
        columns = ["driver_id", "ts"] if kind == "last" else ["ts"]
        for batch in handle.iter_batches(batch_size=8192, row_groups=[group], columns=columns, use_threads=False):
            mask = self._filter_mask(batch, "driver_id" if kind == "last" else "time", value, start, end)
            if kind == "last":
                mask = self.pc.and_(mask, self._filter_mask(batch, "time", None, start, end))
            hit = bool(self.pc.any(mask).as_py())
            del batch, mask
            if hit:
                return True
        return False

    def _groups_overlapping(self, handle, start: datetime, end: datetime) -> list[int]:
        index = handle.schema_arrow.get_field_index("ts")
        chosen = []
        start_ms = self._ts_ms(start)
        end_ms = self._ts_ms(end)
        for group in range(handle.metadata.num_row_groups):
            stats = handle.metadata.row_group(group).column(index).statistics
            if stats is None or not stats.has_min_max:
                chosen.append(group)
                continue
            if self._ts_ms(stats.max) < start_ms or self._ts_ms(stats.min) >= end_ms:
                continue
            chosen.append(group)
        return chosen

    def _filter(self, batch, kind: str, value, start, end):
        return batch.filter(self._filter_mask(batch, kind, value, start, end))

    def _filter_mask(self, batch, kind: str, value, start, end):
        if kind == "last":
            driver = self._filter_mask(batch, "driver_id", value, None, None)
            window = self._filter_mask(batch, "time", None, start, end)
            return self.pc.and_(driver, window)
        if kind in {"driver_id", "shift_id"}:
            field = batch.schema.field(kind)
            scalar = self.pa.scalar(value, type=field.type)
            return self.pc.equal(batch.column(kind), scalar)
        left = self.pa.scalar(start, type=batch.schema.field("ts").type)
        right = self.pa.scalar(end, type=batch.schema.field("ts").type)
        return self.pc.and_(
            self.pc.greater_equal(batch.column("ts"), left),
            self.pc.less(batch.column("ts"), right),
        )

    def _finish(self, strategy: str, candidates: int, read: int, touched: set[str]) -> None:
        if self.release_unused:
            self.pool.release_unused()
        self.stats = {
            "strategy": strategy,
            "candidates": candidates,
            "groups_read": read,
            "files_touched": len(touched),
            "files_open": self.files.open_count,
        }

    def _normalize_days(self, days: list[str] | None) -> list[str]:
        if not days:
            return list(self.days)
        unknown = [day for day in days if day not in self.groups_per_day]
        if unknown:
            raise ValueError(f"unknown day: {unknown[0]}")
        return list(days)

    def _days_covering(self, start: datetime, end: datetime) -> list[str]:
        # end is exclusive. A window ending at midnight does not include that date.
        last = end - timedelta(microseconds=1)
        return [day for day in self.days if start.date().isoformat() <= day <= last.date().isoformat()]

    def _ts_ms(self, value: datetime) -> int:
        return int(self.pa.scalar(value, type=self.pa.timestamp("ms")).value)

    def _check_manifest(self) -> None:
        digest = hashlib.blake2s(self.manifest_path.read_bytes()).hexdigest()
        connection = sqlite3.connect(f"{self.index_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA mmap_size=0")
            connection.execute("PRAGMA cache_size=-256")
            row = connection.execute("SELECT value FROM meta WHERE key='manifest_blake2s'").fetchone()
        finally:
            connection.close()
        if row is None or row[0] != digest:
            raise RuntimeError("SQLite index does not match manifest.json")

    def _open_index(self) -> sqlite3.Connection:
        connection = sqlite3.connect(f"{self.index_path.resolve().as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA mmap_size=0")
        connection.execute("PRAGMA cache_size=-256")
        connection.execute("PRAGMA temp_store=MEMORY")
        return connection

    def _load_days(self) -> list[str]:
        rows = self._index.execute("SELECT name FROM files ORDER BY file_id").fetchall()
        return [name[:10] for (name,) in rows]

    def _load_group_counts(self) -> dict[str, int]:
        rows = self._index.execute(
            "SELECT files.name, count(*) FROM row_groups JOIN files USING (file_id) GROUP BY files.file_id ORDER BY files.file_id"
        )
        return {name[:10]: int(count) for name, count in rows}
