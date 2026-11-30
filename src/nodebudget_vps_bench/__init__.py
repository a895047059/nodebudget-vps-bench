"""nodebudget-vps-bench: Zero-dependency VPS & mini PC 4K fsync + SQLite contention probe."""

__version__ = "1.1.0"

from .cli import bench_4k_fsync, bench_sqlite_burst, main

__all__ = ["__version__", "bench_4k_fsync", "bench_sqlite_burst", "main"]
