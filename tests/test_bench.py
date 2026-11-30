import json
import subprocess
import sys
from pathlib import Path

from nodebudget_vps_bench import __version__, bench_4k_fsync, bench_sqlite_burst


def test_4k_fsync_probe(tmp_path: Path) -> None:
    res = bench_4k_fsync(ops=25, size_mb=2, work_dir=str(tmp_path))
    assert res["ops"] == 25
    assert res["p50_ms"] >= 0
    assert res["p99_ms"] >= res["p50_ms"]
    assert res["max_ms"] >= res["p99_ms"]
    assert res["iops"] > 0


def test_sqlite_burst_modes(tmp_path: Path) -> None:
    for mode in ("DELETE", "WAL"):
        res = bench_sqlite_burst(mode=mode, workers=4, writes_per_worker=10, work_dir=str(tmp_path))
        assert res["mode"] == mode
        assert res["attempted"] == 40
        assert res["ok"] + res["sqlite_busy_errors"] == 40


def test_cli_json_output(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "nodebudget_vps_bench.cli", "--ops", "15", "--size-mb", "2", "--workers", "3", "--writes", "5", "--dir", str(tmp_path), "--json"],
        check=True,
        capture_output=True,
        text=True,
    )
    data = json.loads(proc.stdout)
    assert data["tool"] == "nodebudget-vps-bench"
    assert data["version"] == __version__
    assert data["fsync_4k"]["ops"] == 15
    assert data["sqlite_wal"]["attempted"] == 15
