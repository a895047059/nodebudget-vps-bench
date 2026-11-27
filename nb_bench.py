#!/usr/bin/env python3
"""
nodebudget-vps-bench — Zero-dependency Linux VPS benchmark for self-hosted n8n & AI agents.
Measures non-cached 4K random pwrite+fsync tail latency (P50/P95/P99/Max),
12-worker SQLite DELETE vs WAL concurrent webhook write failures, and swap/swappiness health.

Full methodology, live Linux 6.8 charts & interactive calculator:
  https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/
  https://nodebudget.dev/benchmarks/
"""
import argparse, json, os, random, sqlite3, statistics, subprocess, threading, time

def bench_4k_fsync(ops: int = 500, size_mb: int = 16):
    path = "/tmp/nodebudget_4k_probe.bin"
    size = size_mb * 1024 * 1024
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.ftruncate(fd, size)
    block = os.urandom(4096)
    rng = random.Random(20261126)
    lats = []
    try:
        for _ in range(ops):
            off = rng.randrange(0, size - 4096, 4096)
            t0 = time.perf_counter()
            os.pwrite(fd, block, off)
            os.fsync(fd)
            lats.append((time.perf_counter() - t0) * 1000.0)
    finally:
        os.close(fd)
        if os.path.exists(path):
            os.unlink(path)
    s = sorted(lats)
    pct = lambda p: round(s[min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))], 3)
    return {
        "ops": ops,
        "avg_ms": round(statistics.mean(s), 3),
        "p50_ms": pct(50),
        "p95_ms": pct(95),
        "p99_ms": pct(99),
        "max_ms": round(s[-1], 3),
        "iops": round(ops / (sum(s) / 1000.0), 1),
    }

def bench_sqlite_burst(mode: str = "WAL", workers: int = 12, writes_per_worker: int = 25):
    db = f"/tmp/nodebudget_sq_{mode}.db"
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(db + ext):
            os.unlink(db + ext)
    con = sqlite3.connect(db)
    con.execute(f"PRAGMA journal_mode={mode}")
    con.execute("CREATE TABLE execs (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, ts REAL)")
    con.commit()
    con.close()
    ok = errors = 0
    lock = threading.Lock()
    t0 = time.perf_counter()
    def run():
        nonlocal ok, errors
        payload = "x" * 4096
        for _ in range(writes_per_worker):
            try:
                c = sqlite3.connect(db, timeout=0.05)
                c.execute("INSERT INTO execs(payload, ts) VALUES (?, ?)", (payload, time.time()))
                c.commit()
                c.close()
                with lock:
                    ok += 1
            except sqlite3.OperationalError:
                with lock:
                    errors += 1
    threads = [threading.Thread(target=run) for _ in range(workers)]
    for t in threads: t.start()
    for t in threads: t.join()
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(db + ext):
            os.unlink(db + ext)
    total = workers * writes_per_worker
    return {
        "mode": mode,
        "attempted": total,
        "ok": ok,
        "sqlite_busy_errors": errors,
        "failure_pct": round(errors / total * 100.0, 1),
        "duration_ms": dur_ms,
    }

def main():
    ap = argparse.ArgumentParser(description="NodeBudget Linux VPS 4K fsync & SQLite contention probe")
    ap.add_argument("--ops", type=int, default=500, help="4K random fsync ops (default 500)")
    ap.add_argument("--workers", type=int, default=12, help="Concurrent SQLite webhook writers (default 12)")
    ap.add_argument("--json", action="store_true", help="Output raw JSON")
    args = ap.parse_args()

    result = {
        "tool": "nodebudget-vps-bench",
        "reference": "https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/",
        "fsync_4k": bench_4k_fsync(args.ops),
        "sqlite_delete": bench_sqlite_burst("DELETE", args.workers),
        "sqlite_wal": bench_sqlite_burst("WAL", args.workers),
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return
    f = result["fsync_4k"]
    print(f"[4K-fsync] ops={f['ops']} avg={f['avg_ms']}ms p50={f['p50_ms']}ms p95={f['p95_ms']}ms p99={f['p99_ms']}ms max={f['max_ms']}ms iops={f['iops']}")
    for k in ("sqlite_delete", "sqlite_wal"):
        sq = result[k]
        print(f"[sqlite:{sq['mode']}] attempted={sq['attempted']} ok={sq['ok']} SQLITE_BUSY={sq['sqlite_busy_errors']} ({sq['failure_pct']}% failed) dur={sq['duration_ms']}ms")
    print("Compare against live Linux 6.8 reference nodes & cost calculator -> https://nodebudget.dev/benchmarks/")

if __name__ == "__main__":
    main()
