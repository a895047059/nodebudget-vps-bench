"""CLI entry point for nodebudget-vps-bench.

Zero-dependency Python 3 benchmark measuring:
1) Non-cached 4K random pwrite + fsync tail latency (P50 / P95 / P99 / Max / IOPS)
2) Concurrent multi-worker SQLite DELETE vs WAL webhook write failure rate (SQLITE_BUSY)

Reference Linux 6.8 telemetry & interactive calculators:
  https://nodebudget.dev/benchmarks/
  https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import sqlite3
import statistics
import tempfile
import threading
import time
from typing import Any, Dict

__version__ = "1.1.0"


def bench_4k_fsync(ops: int = 500, size_mb: int = 16, work_dir: str | None = None) -> Dict[str, Any]:
    if ops < 1:
        raise ValueError("ops must be >= 1")
    if size_mb < 1:
        raise ValueError("size_mb must be >= 1")
    target_dir = work_dir or tempfile.gettempdir()
    fd, probe_path = tempfile.mkstemp(prefix="nodebudget_4k_", suffix=".bin", dir=target_dir)
    size = size_mb * 1024 * 1024
    os.ftruncate(fd, size)
    block = os.urandom(4096)
    rng = random.Random(20261126)
    lats: list[float] = []
    try:
        for _ in range(ops):
            off = rng.randrange(0, size - 4096, 4096)
            t0 = time.perf_counter()
            os.pwrite(fd, block, off)
            os.fsync(fd)
            lats.append((time.perf_counter() - t0) * 1000.0)
    finally:
        os.close(fd)
        if os.path.exists(probe_path):
            os.unlink(probe_path)

    s = sorted(lats)
    pct = lambda p: round(s[min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))], 3)
    total_sec = max(sum(s) / 1000.0, 1e-6)
    return {
        "ops": ops,
        "avg_ms": round(statistics.mean(s), 3),
        "p50_ms": pct(50),
        "p95_ms": pct(95),
        "p99_ms": pct(99),
        "max_ms": round(s[-1], 3),
        "iops": round(ops / total_sec, 1),
    }


def bench_sqlite_burst(
    mode: str = "WAL",
    workers: int = 12,
    writes_per_worker: int = 25,
    work_dir: str | None = None,
) -> Dict[str, Any]:
    if mode not in ("DELETE", "WAL"):
        raise ValueError("mode must be DELETE or WAL")
    if workers < 1 or writes_per_worker < 1:
        raise ValueError("workers and writes_per_worker must be >= 1")

    target_dir = work_dir or tempfile.gettempdir()
    fd, db_path = tempfile.mkstemp(prefix=f"nodebudget_sq_{mode}_", suffix=".db", dir=target_dir)
    os.close(fd)
    con = sqlite3.connect(db_path)
    con.execute(f"PRAGMA journal_mode={mode}")
    con.execute("CREATE TABLE execs (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, ts REAL)")
    con.commit()
    con.close()

    ok = 0
    errors = 0
    lock = threading.Lock()
    t0 = time.perf_counter()

    def run() -> None:
        nonlocal ok, errors
        payload = "x" * 4096
        for _ in range(writes_per_worker):
            try:
                c = sqlite3.connect(db_path, timeout=0.05)
                c.execute("INSERT INTO execs(payload, ts) VALUES (?, ?)", (payload, time.time()))
                c.commit()
                c.close()
                with lock:
                    ok += 1
            except sqlite3.OperationalError:
                with lock:
                    errors += 1

    threads = [threading.Thread(target=run) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(db_path + ext):
            os.unlink(db_path + ext)

    total = workers * writes_per_worker
    return {
        "mode": mode,
        "attempted": total,
        "ok": ok,
        "sqlite_busy_errors": errors,
        "failure_pct": round(errors / total * 100.0, 1),
        "duration_ms": dur_ms,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="nodebudget-bench",
        description="NodeBudget Linux VPS & mini PC 4K fsync + SQLite contention probe",
    )
    ap.add_argument("--ops", type=int, default=500, help="4K random fsync ops (default: 500)")
    ap.add_argument("--size-mb", type=int, default=16, help="Probe file size in MiB (default: 16)")
    ap.add_argument("--workers", type=int, default=12, help="Concurrent SQLite webhook writers (default: 12)")
    ap.add_argument("--writes", type=int, default=25, help="Writes per worker (default: 25)")
    ap.add_argument("--dir", dest="work_dir", default=None, help="Directory for temporary probe files")
    ap.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args(argv)

    result = {
        "tool": "nodebudget-vps-bench",
        "version": __version__,
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "reference": "https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/",
        "fsync_4k": bench_4k_fsync(args.ops, args.size_mb, args.work_dir),
        "sqlite_delete": bench_sqlite_burst("DELETE", args.workers, args.writes, args.work_dir),
        "sqlite_wal": bench_sqlite_burst("WAL", args.workers, args.writes, args.work_dir),
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    f = result["fsync_4k"]
    print(
        f"[4K-fsync] ops={f['ops']} avg={f['avg_ms']}ms p50={f['p50_ms']}ms "
        f"p95={f['p95_ms']}ms p99={f['p99_ms']}ms max={f['max_ms']}ms iops={f['iops']}"
    )
    for k in ("sqlite_delete", "sqlite_wal"):
        sq = result[k]
        print(
            f"[sqlite:{sq['mode']}] attempted={sq['attempted']} ok={sq['ok']} "
            f"SQLITE_BUSY={sq['sqlite_busy_errors']} ({sq['failure_pct']}% failed) dur={sq['duration_ms']}ms"
        )
    print("Compare against live Linux 6.8 reference nodes & calculators -> https://nodebudget.dev/benchmarks/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
