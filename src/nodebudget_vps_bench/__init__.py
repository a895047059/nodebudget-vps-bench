"""nodebudget-vps-bench: Zero-dependency VPS & mini PC 4K fsync, SHA-256 & SQLite contention probe."""

from __future__ import annotations

__version__ = "1.2.2"

from .cli import (
    bench_4k_fsync,
    bench_sha256,
    bench_sqlite_burst,
    main,
    probe_system_info,
    render_svg_badge,
    sanitize_text,
)

__all__ = [
    "__version__",
    "bench_4k_fsync",
    "bench_sha256",
    "bench_sqlite_burst",
    "probe_system_info",
    "render_svg_badge",
    "sanitize_text",
    "main",
]
