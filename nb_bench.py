#!/usr/bin/env python3
"""nodebudget-vps-bench — Zero-dependency Linux VPS & mini PC benchmark script.

Measures:
1) Non-cached 4K random pwrite + fsync tail latency (P50 / P95 / P99 / Max / IOPS)
2) Single-core SHA-256 throughput (MB/s)
3) Concurrent multi-worker SQLite DELETE vs WAL webhook write failure rate (SQLITE_BUSY)

Full methodology, live Linux 6.8 charts & interactive calculator:
  https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/
  https://nodebudget.dev/benchmarks/
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import platform
import random
import re
import socket
import sqlite3
import statistics
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict
from xml.sax.saxutils import escape as xml_escape

__version__ = "1.2.2"

REF_IOPS_4K = 2502.5
REF_AVG_MS = 0.40
REF_SHA256_MBS = 282.4
REF_BENCHMARKS_URL = "https://nodebudget.dev/benchmarks/"
REF_GUIDE_URL = "https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/"
SHARE_BASE_URL = "https://nodebudget.dev/tools/vps-bench-share/#d="

_GENERIC_SAFE_TOKENS = {
    "localhost",
    "linux",
    "darwin",
    "macos",
    "windows",
    "ubuntu",
    "debian",
    "alpine",
    "fedora",
    "centos",
    "rocky",
    "alma",
    "intel",
    "xeon",
    "ryzen",
    "epyc",
    "apple",
    "arm64",
    "aarch64",
    "x86_64",
    "amd64",
    "generic",
    "server",
    "cloud",
    "docker",
    "container",
    "root",
    "user",
    "admin",
    "core",
    "unknown",
}

_IPV6_EMBEDDED_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9:])"
    r"(?:"
    r"(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,7}:"
    r"|(?:[0-9a-f]{1,4}:){1,6}:[0-9a-f]{1,4}"
    r"|::(?:[0-9a-f]{1,4}:){0,6}[0-9a-f]{0,4}"
    r"|(?:[0-9a-f]{1,4}:){1,5}:(?:[0-9a-f]{1,4}:){0,5}[0-9a-f]{1,4}"
    r")"
    r"(?:%[a-z0-9._-]+)?(?:/\d{1,3})?(?![A-Za-z0-9:])"
)


def sanitize_text(text: str, max_len: int = 80, fallback: str = "Unknown") -> str:
    """Strip PII, hostnames, IPs, MACs, UUIDs, emails, and user paths from text."""
    if not text:
        return fallback
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(text))
    s = re.sub(r"(?:/Users|/home|/root|/var/home|/tmp|/private/tmp)/[^\s,;'\")\]]*", "", s)
    s = re.sub(r"(?:/Users|/home|/root)(?=\s|$)", "", s)
    s = re.sub(r"[A-Za-z]:\\(?:Users|Documents and Settings)\\[^\s,;'\")\]]*", "", s)
    s = re.sub(r"(?i)\b(?:serial|sn|uuid|mac|host|hostname|node|ip)\s*[:=]\s*[^\s,;]+", "", s)
    s = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "", s)
    s = re.sub(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b", "", s)
    s = re.sub(r"\b[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\b", "", s)
    s = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "", s)
    s = re.sub(
        r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)(?:/\d{1,2})?\b",
        "",
        s,
    )
    s = _IPV6_EMBEDDED_RE.sub("", s)

    cleaned_tokens: list[str] = []
    for tok in s.split():
        cand = tok.strip("[](),;'\"")
        cand_no_cidr = cand.split("/", 1)[0]
        cand_no_zone = cand_no_cidr.split("%", 1)[0]
        is_ip = False
        for c in (cand, cand_no_cidr, cand_no_zone):
            if not c:
                continue
            try:
                ipaddress.ip_address(c)
                is_ip = True
                break
            except ValueError:
                pass
        if not is_ip:
            cleaned_tokens.append(tok)
    s = " ".join(cleaned_tokens)

    raw_identities: list[str] = []
    for fn in (platform.node, socket.gethostname):
        try:
            val = fn()
            if val:
                raw_identities.append(val)
                raw_identities.append(val.split(".")[0])
        except Exception:
            pass
    for env_key in ("USER", "LOGNAME", "USERNAME"):
        val = os.environ.get(env_key)
        if val:
            raw_identities.append(val)

    seen_tokens: set[str] = set()
    for raw_tok in raw_identities:
        tok = raw_tok.strip()
        low = tok.lower()
        if len(tok) < 4 or low in _GENERIC_SAFE_TOKENS or low in seen_tokens:
            continue
        seen_tokens.add(low)
        s = re.sub(rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])", "", s, flags=re.IGNORECASE)

    s = re.sub(r"\s+", " ", s).strip()
    s = s[:max_len].rstrip()
    return s if s else fallback


def _parse_linux_cpu() -> str:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        for key_prefix in ("model name", "hardware", "processor"):
            for line in lines:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                val = v.strip()
                if k.strip().lower() == key_prefix and val:
                    if key_prefix == "processor" and val.isdigit():
                        continue
                    return val
    except Exception:
        pass
    return ""


def _parse_linux_os_release() -> str:
    try:
        kv: Dict[str, str] = {}
        with open("/etc/os-release", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                kv[k.strip()] = v
        if kv.get("PRETTY_NAME"):
            return kv["PRETTY_NAME"]
        if kv.get("NAME"):
            return f"{kv['NAME']} {kv.get('VERSION_ID', '')}".strip()
    except Exception:
        pass
    return ""


def probe_system_info() -> Dict[str, Any]:
    """Collect sanitized CPU, core count, total physical RAM (MiB), OS, and kernel."""
    sys_name = platform.system()

    raw_cpu = ""
    if sys_name == "Linux":
        raw_cpu = _parse_linux_cpu()
    elif sys_name == "Darwin":
        try:
            raw_cpu = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                text=True,
                timeout=2,
            ).strip()
        except Exception:
            raw_cpu = ""
    if not raw_cpu:
        raw_cpu = platform.processor() or platform.machine() or "Unknown CPU"

    cpu = sanitize_text(
        raw_cpu,
        max_len=80,
        fallback=sanitize_text(platform.machine(), max_len=40, fallback="Unknown CPU"),
    )
    cores = max(1, int(os.cpu_count() or 1))

    oom_mb = 0
    if sys_name == "Linux":
        try:
            with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as fh:
                meminfo = fh.read()
            m = re.search(r"^MemTotal:\s*(\d+)\s*kB", meminfo, re.MULTILINE | re.IGNORECASE)
            if m:
                oom_mb = int(m.group(1)) // 1024
        except Exception:
            oom_mb = 0
    elif sys_name == "Darwin":
        try:
            raw_mem = subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"],
                text=True,
                timeout=2,
            ).strip()
            oom_mb = int(raw_mem) // (1024 * 1024)
        except Exception:
            oom_mb = 0

    if sys_name == "Linux":
        raw_os = _parse_linux_os_release() or sys_name or "Linux"
    elif sys_name == "Darwin":
        mac_ver = platform.mac_ver()[0]
        raw_os = f"macOS {mac_ver}" if mac_ver else "Darwin"
    else:
        raw_os = sys_name or "Unknown OS"
    os_label = sanitize_text(raw_os, max_len=40, fallback="Unknown OS")
    kernel = sanitize_text(platform.release(), max_len=48, fallback="Unknown")

    return {
        "cpu": cpu,
        "cores": cores,
        "oomMB": max(0, int(oom_mb)),
        "os": os_label,
        "kernel": kernel,
    }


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


def bench_sha256(iterations: int = 100, chunk_mb: int = 1) -> Dict[str, Any]:
    """Measure single-core SHA-256 throughput matching LAB_TELEMETRY loop."""
    if iterations < 1:
        raise ValueError("iterations must be >= 1")
    if chunk_mb < 1:
        raise ValueError("chunk_mb must be >= 1")
    buf = os.urandom(chunk_mb * 1024 * 1024)
    t0 = time.perf_counter()
    for _ in range(iterations):
        hashlib.sha256(buf).digest()
    elapsed_sec = max(time.perf_counter() - t0, 1e-6)
    return {
        "iterations": iterations,
        "chunk_mb": chunk_mb,
        "mb_per_sec": round((iterations * chunk_mb) / elapsed_sec, 1),
        "duration_ms": round(elapsed_sec * 1000.0, 1),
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
            c = None
            try:
                c = sqlite3.connect(db_path, timeout=0.05)
                c.execute("INSERT INTO execs(payload, ts) VALUES (?, ?)", (payload, time.time()))
                c.commit()
                with lock:
                    ok += 1
            except sqlite3.OperationalError:
                with lock:
                    errors += 1
            finally:
                if c is not None:
                    c.close()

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


def _build_share_url(
    fsync_4k: Dict[str, Any],
    sha256: Dict[str, Any],
    sys_info: Dict[str, Any],
    ts: int,
) -> str:
    share_payload = {
        "v": 1,
        "cpu": sanitize_text(str(sys_info.get("cpu", "")), max_len=80, fallback="Unknown CPU"),
        "cores": max(1, int(sys_info.get("cores", 1))),
        "iops4k": max(0.1, round(float(fsync_4k["iops"]), 1)),
        "avgMs": round(float(fsync_4k["avg_ms"]), 3),
        "sha256MBs": max(0.1, round(float(sha256["mb_per_sec"]), 1)),
        "oomMB": max(0, int(sys_info.get("oomMB", 0))),
        "os": sanitize_text(str(sys_info.get("os", "")), max_len=40, fallback="Unknown OS"),
        "kernel": sanitize_text(str(sys_info.get("kernel", "")), max_len=48, fallback="Unknown"),
        "ts": int(ts),
    }
    raw = json.dumps(share_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{SHARE_BASE_URL}{encoded}"


def _ram_tier_badge(oom_mb: int) -> str:
    if oom_mb >= 15360:
        return "16GB+ AI ready"
    if oom_mb >= 7680:
        return "8GB+ ready"
    if oom_mb >= 3584:
        return "4GB+ ready"
    if oom_mb >= 2048:
        return "2.5GB+ light"
    if oom_mb > 0:
        return "1GB+ relay"
    return "RAM unknown"


def render_svg_badge(fsync_4k: Dict[str, Any], sys_info: Dict[str, Any]) -> str:
    """Render a 3-segment flat Shields-style SVG badge with strict XML escaping."""
    iops = float(fsync_4k.get("iops", 0.0))
    avg_ms = float(fsync_4k.get("avg_ms", 0.0))
    oom_mb = max(0, int(sys_info.get("oomMB", 0)))

    left_txt = "nodebudget vps"
    mid_txt = f"{iops:,.0f} IOPS · {avg_ms:.2f}ms"
    right_txt = _ram_tier_badge(oom_mb)

    mid_color = "#2ea44f" if iops >= 1500 else ("#d29922" if iops >= 500 else "#cf222e")
    w1 = max(60, int(round(len(left_txt) * 6.8 + 16)))
    w2 = max(60, int(round(len(mid_txt) * 6.8 + 16)))
    w3 = max(60, int(round(len(right_txt) * 6.8 + 16)))
    total_w = w1 + w2 + w3

    x1_mid = round(w1 / 2.0, 1)
    x2_mid = round(w1 + w2 / 2.0, 1)
    x3_mid = round(w1 + w2 + w3 / 2.0, 1)

    cpu_label = sanitize_text(str(sys_info.get("cpu", "")), max_len=80, fallback="Unknown CPU")
    os_label = sanitize_text(str(sys_info.get("os", "")), max_len=40, fallback="Unknown OS")
    aria_raw = f"{left_txt}: {mid_txt} | {right_txt} | {cpu_label} ({os_label})"

    esc_map = {'"': "&quot;", "'": "&#39;"}
    aria_esc = xml_escape(aria_raw, esc_map)
    left_esc = xml_escape(left_txt, esc_map)
    mid_esc = xml_escape(mid_txt, esc_map)
    right_esc = xml_escape(right_txt, esc_map)

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="20" '
        f'role="img" aria-label="{aria_esc}">'
        f'<title>{aria_esc}</title>'
        f'<linearGradient id="s" x2="0" y2="100%">'
        f'<stop offset="0" stop-color="#bbb" stop-opacity=".1"/>'
        f'<stop offset="1" stop-opacity=".1"/>'
        f'</linearGradient>'
        f'<clipPath id="r"><rect width="{total_w}" height="20" rx="3" fill="#fff"/></clipPath>'
        f'<g clip-path="url(#r)">'
        f'<rect width="{w1}" height="20" fill="#24292f"/>'
        f'<rect x="{w1}" width="{w2}" height="20" fill="{mid_color}"/>'
        f'<rect x="{w1 + w2}" width="{w3}" height="20" fill="#0969da"/>'
        f'<rect width="{total_w}" height="20" fill="url(#s)"/>'
        f'</g>'
        f'<g fill="#fff" text-anchor="middle" '
        f'font-family="Verdana,Geneva,DejaVu Sans,sans-serif" '
        f'text-rendering="geometricPrecision" font-size="11">'
        f'<text x="{x1_mid}" y="14">{left_esc}</text>'
        f'<text x="{x2_mid}" y="14">{mid_esc}</text>'
        f'<text x="{x3_mid}" y="14">{right_esc}</text>'
        f'</g>'
        f'</svg>'
    )


def _format_bbcode(result: Dict[str, Any], share_url: str | None = None) -> str:
    f = result["fsync_4k"]
    sh = result["sha256"]
    sys_info = result["system"]
    sd = result["sqlite_delete"]
    sw = result["sqlite_wal"]
    ram_str = f"{sys_info['oomMB']} MiB" if sys_info["oomMB"] > 0 else "Unknown"

    lines = [
        f"[b]NodeBudget VPS Benchmark v{__version__}[/b]",
        "[code]",
        f"System        : {sys_info['cpu']} ({sys_info['cores']} vCPU, {ram_str} RAM)",
        f"OS / Kernel   : {sys_info['os']} / {sys_info['kernel']}",
        f"4K Random Fsync: {f['iops']:,.1f} IOPS | avg {f['avg_ms']:.3f} ms "
        f"(P50 {f['p50_ms']:.3f} / P95 {f['p95_ms']:.3f} / P99 {f['p99_ms']:.3f} / Max {f['max_ms']:.3f} ms)",
        f"Linux 6.8 Ref : {REF_IOPS_4K:,.1f} IOPS | avg {REF_AVG_MS:.2f} ms",
        f"SHA-256 (1C)  : {sh['mb_per_sec']:.1f} MB/s (Ref: {REF_SHA256_MBS:.1f} MB/s)",
        f"SQLite DELETE : {sd['sqlite_busy_errors']}/{sd['attempted']} SQLITE_BUSY ({sd['failure_pct']}% failed)",
        f"SQLite WAL    : {sw['sqlite_busy_errors']}/{sw['attempted']} SQLITE_BUSY ({sw['failure_pct']}% failed)",
        "[/code]",
        f"[url={REF_BENCHMARKS_URL}]Reference Linux 6.8 Telemetry[/url]",
    ]
    if share_url:
        lines.append(f"[url={share_url}]Interactive Share Card[/url]")
    return "\n".join(lines)


def _format_markdown(result: Dict[str, Any], share_url: str | None = None) -> str:
    f = result["fsync_4k"]
    sh = result["sha256"]
    sys_info = result["system"]
    sd = result["sqlite_delete"]
    sw = result["sqlite_wal"]
    ram_str = f"{sys_info['oomMB']} MiB" if sys_info["oomMB"] > 0 else "Unknown"
    takeaway = (
        "Healthy NVMe/SSD 4K fsync headroom (>=1,500 IOPS); prefer PostgreSQL 16 over SQLite for concurrent n8n/agent webhooks."
        if f["iops"] >= 1500
        else "Watch 4K fsync tail latency under noisy neighbors; always back n8n/LiteLLM with PostgreSQL 16 instead of SQLite."
    )

    lines = [
        f"### NodeBudget VPS Benchmark v{__version__}",
        "",
        f"- **Node**: `{sys_info['cpu']}` · `{sys_info['cores']}` vCPU · `{ram_str}` RAM · `{sys_info['os']}` (`{sys_info['kernel']}`)",
        "",
        "| Metric | Measured | Linux 6.8 Ref |",
        "| --- | --- | --- |",
        f"| 4K Random fsync IOPS | **{f['iops']:,.1f} IOPS** (`{f['avg_ms']:.3f} ms` avg) | {REF_IOPS_4K:,.1f} IOPS (`{REF_AVG_MS:.2f} ms` avg) |",
        f"| 4K Tail Latency (P50 / P95 / P99 / Max) | `{f['p50_ms']:.3f}` / `{f['p95_ms']:.3f}` / `{f['p99_ms']:.3f}` / `{f['max_ms']:.3f} ms` | `0.659` / `0.964` / `1.289` / `7.692 ms` (loaded) |",
        f"| Single-Core SHA-256 | **{sh['mb_per_sec']:.1f} MB/s** | {REF_SHA256_MBS:.1f} MB/s |",
        f"| SQLite DELETE Burst (`SQLITE_BUSY`) | {sd['sqlite_busy_errors']}/{sd['attempted']} ({sd['failure_pct']}%) | 21.3% failed (loaded) |",
        f"| SQLite WAL Burst (`SQLITE_BUSY`) | {sw['sqlite_busy_errors']}/{sw['attempted']} ({sw['failure_pct']}%) | 10.7% failed (loaded) |",
        "",
        f"**Engineering takeaway:** {takeaway}",
        "",
        f"- [NodeBudget Reference Benchmarks]({REF_BENCHMARKS_URL})",
    ]
    if share_url:
        lines.append(f"- [Interactive Share Card]({share_url})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="nodebudget-bench",
        description="NodeBudget Linux VPS & mini PC 4K fsync, SHA-256 + SQLite contention probe",
    )
    ap.add_argument("--ops", type=int, default=500, help="4K random fsync ops (default: 500)")
    ap.add_argument("--size-mb", type=int, default=16, help="Probe file size in MiB (default: 16)")
    ap.add_argument("--workers", type=int, default=12, help="Concurrent SQLite webhook writers (default: 12)")
    ap.add_argument("--writes", type=int, default=25, help="Writes per worker (default: 25)")
    ap.add_argument("--sha256-iters", type=int, default=100, help="1 MiB SHA-256 iterations (default: 100)")
    ap.add_argument("--dir", dest="work_dir", default=None, help="Directory for temporary probe files")

    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    fmt.add_argument("--bbcode", action="store_true", help="Output LowEndTalk / NodeSeek BBCode scorecard")
    fmt.add_argument("--markdown", action="store_true", help="Output GitHub / Reddit Markdown scorecard")
    fmt.add_argument("--svg-badge", action="store_true", help="Output Shields-style SVG badge XML")

    ap.add_argument(
        "--share",
        action="store_true",
        help="Include zero-PII NodeBudget share link (https://nodebudget.dev/tools/vps-bench-share/#d=...)",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args(argv)

    if args.svg_badge and args.share:
        ap.error("--svg-badge cannot be combined with --share")
    if args.ops < 1:
        ap.error("--ops must be >= 1")
    if args.size_mb < 1:
        ap.error("--size-mb must be >= 1")
    if args.workers < 1:
        ap.error("--workers must be >= 1")
    if args.writes < 1:
        ap.error("--writes must be >= 1")
    if args.sha256_iters < 1:
        ap.error("--sha256-iters must be >= 1")

    sys_info = probe_system_info()
    fsync_res = bench_4k_fsync(args.ops, args.size_mb, args.work_dir)
    sha256_res = bench_sha256(args.sha256_iters)
    sq_delete = bench_sqlite_burst("DELETE", args.workers, args.writes, args.work_dir)
    sq_wal = bench_sqlite_burst("WAL", args.workers, args.writes, args.work_dir)
    ts = int(time.time())

    share_url = _build_share_url(fsync_res, sha256_res, sys_info, ts) if args.share else None

    if args.svg_badge:
        print(render_svg_badge(fsync_res, sys_info))
        return 0

    if args.share and not (args.json or args.bbcode or args.markdown):
        print(share_url)
        return 0

    plat_str = (
        f"{sanitize_text(platform.system(), max_len=24, fallback='Unknown')} "
        f"{sys_info['kernel']} "
        f"({sanitize_text(platform.machine(), max_len=24, fallback='unknown')})"
    )
    result: Dict[str, Any] = {
        "tool": "nodebudget-vps-bench",
        "version": __version__,
        "platform": plat_str,
        "reference": REF_GUIDE_URL,
        "fsync_4k": fsync_res,
        "sqlite_delete": sq_delete,
        "sqlite_wal": sq_wal,
        "sha256": sha256_res,
        "system": sys_info,
        "ts": ts,
    }
    if share_url:
        result["share_url"] = share_url

    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    if args.bbcode:
        print(_format_bbcode(result, share_url))
        return 0
    if args.markdown:
        print(_format_markdown(result, share_url))
        return 0

    f = result["fsync_4k"]
    print(
        f"[4K-fsync] ops={f['ops']} avg={f['avg_ms']}ms p50={f['p50_ms']}ms "
        f"p95={f['p95_ms']}ms p99={f['p99_ms']}ms max={f['max_ms']}ms iops={f['iops']}"
    )
    print(
        f"[sha256] iters={sha256_res['iterations']} chunk_mb={sha256_res['chunk_mb']} "
        f"throughput={sha256_res['mb_per_sec']}MB/s dur={sha256_res['duration_ms']}ms"
    )
    print(
        f"[system] cpu=\"{sys_info['cpu']}\" cores={sys_info['cores']} "
        f"ram={sys_info['oomMB']}MiB os=\"{sys_info['os']}\" kernel=\"{sys_info['kernel']}\""
    )
    for k in ("sqlite_delete", "sqlite_wal"):
        sq = result[k]
        print(
            f"[sqlite:{sq['mode']}] attempted={sq['attempted']} ok={sq['ok']} "
            f"SQLITE_BUSY={sq['sqlite_busy_errors']} ({sq['failure_pct']}% failed) dur={sq['duration_ms']}ms"
        )
    print(f"Compare against live Linux 6.8 reference nodes & calculators -> {REF_BENCHMARKS_URL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
