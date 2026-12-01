import base64
import io
import json
import os
import platform
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import nodebudget_vps_bench.cli as cli
from nodebudget_vps_bench import (
    __version__,
    bench_4k_fsync,
    bench_sha256,
    bench_sqlite_burst,
    main,
    probe_system_info,
    render_svg_badge,
    sanitize_text,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
NB_BENCH_PATH = REPO_ROOT / "nb_bench.py"


def _decode_share_url(url: str) -> dict:
    prefix = "https://nodebudget.dev/tools/vps-bench-share/#d="
    assert url.startswith(prefix)
    token = url[len(prefix) :]
    assert "=" not in token
    assert re.fullmatch(r"[A-Za-z0-9_-]+", token)
    padded = token + "=" * ((4 - len(token) % 4) % 4)
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    return json.loads(raw.decode("utf-8"))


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
        [
            sys.executable,
            "-m",
            "nodebudget_vps_bench.cli",
            "--ops",
            "15",
            "--size-mb",
            "2",
            "--workers",
            "3",
            "--writes",
            "5",
            "--sha256-iters",
            "3",
            "--dir",
            str(tmp_path),
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    data = json.loads(proc.stdout)
    assert data["tool"] == "nodebudget-vps-bench"
    assert data["version"] == __version__
    assert data["fsync_4k"]["ops"] == 15
    assert data["sqlite_wal"]["attempted"] == 15


def test_bench_sha256_and_timing_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    res = bench_sha256(iterations=5, chunk_mb=1)
    assert res["iterations"] == 5
    assert res["chunk_mb"] == 1
    assert res["mb_per_sec"] > 0
    assert res["duration_ms"] >= 0

    monkeypatch.setattr(time, "perf_counter", lambda: 100.0)
    frozen = bench_sha256(iterations=2, chunk_mb=1)
    assert frozen["mb_per_sec"] > 0
    assert frozen["duration_ms"] >= 0

    with pytest.raises(ValueError):
        bench_sha256(iterations=0)
    with pytest.raises(ValueError):
        bench_sha256(iterations=1, chunk_mb=0)


def test_probe_system_info_and_oom_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    info = probe_system_info()
    assert set(info.keys()) == {"cpu", "cores", "oomMB", "os", "kernel"}
    assert isinstance(info["cpu"], str) and len(info["cpu"]) > 0
    assert isinstance(info["cores"], int) and info["cores"] >= 1
    assert isinstance(info["oomMB"], int) and info["oomMB"] >= 0
    assert isinstance(info["os"], str) and len(info["os"]) > 0
    assert isinstance(info["kernel"], str) and len(info["kernel"]) > 0

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    real_open = open

    def broken_open(file, *args, **kwargs):
        if str(file) in ("/proc/meminfo", "/proc/cpuinfo", "/etc/os-release"):
            raise OSError("missing proc")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", broken_open)
    fallback_info = probe_system_info()
    assert fallback_info["oomMB"] == 0
    assert fallback_info["cores"] >= 1


def test_sanitize_text_zero_pii_and_generic_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "node", lambda: "secret-host-99.internal")
    monkeypatch.setattr(socket, "gethostname", lambda: "secret-host-99.internal")
    monkeypatch.setenv("USER", "alice_operator")

    dirty = (
        "Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz "
        "secret-host-99.internal secret-host-99 alice_operator "
        "192.168.10.25 10.0.0.1/24 fe80::1%eth0 [2001:db8::1] "
        "aa:bb:cc:dd:ee:ff 123e4567-e89b-12d3-a456-426614174000 "
        "alice@example.com serial=SN998877 host=mybox.local ip=fe80::1 "
        "/Users/alice/work /home/ubuntu/.ssh /root/keys /tmp/secret "
        "C:\\Users\\Alice\\Desktop"
    )
    cleaned = sanitize_text(dirty, max_len=200)
    assert "Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz" in cleaned
    for forbidden in (
        "secret-host-99",
        "alice_operator",
        "192.168.10.25",
        "10.0.0.1",
        "fe80::1",
        "2001:db8::1",
        "aa:bb:cc:dd:ee:ff",
        "123e4567-e89b-12d3-a456-426614174000",
        "alice@example.com",
        "SN998877",
        "mybox.local",
        "/Users/alice",
        "/home/ubuntu",
        "/root/keys",
        "/tmp/secret",
        "C:\\Users",
    ):
        assert forbidden not in cleaned

    monkeypatch.setattr(platform, "node", lambda: "linux")
    monkeypatch.setattr(socket, "gethostname", lambda: "xeon")
    preserved = sanitize_text("Linux Xeon E5-2680 v4 Ubuntu 24.04", max_len=80)
    assert preserved == "Linux Xeon E5-2680 v4 Ubuntu 24.04"


def test_cli_share_roundtrip_and_zero_pii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platform, "node", lambda: "private-vps-node.internal")
    monkeypatch.setattr(socket, "gethostname", lambda: "private-vps-node.internal")

    rc = main(
        [
            "--ops",
            "10",
            "--size-mb",
            "2",
            "--workers",
            "2",
            "--writes",
            "4",
            "--sha256-iters",
            "3",
            "--dir",
            str(tmp_path),
            "--share",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out.strip()
    payload = _decode_share_url(out)

    assert set(payload.keys()) == {
        "v",
        "cpu",
        "cores",
        "iops4k",
        "avgMs",
        "sha256MBs",
        "oomMB",
        "os",
        "kernel",
        "ts",
    }
    assert payload["v"] == 1
    assert isinstance(payload["cpu"], str) and len(payload["cpu"]) > 0
    assert isinstance(payload["cores"], int) and payload["cores"] >= 1
    assert isinstance(payload["iops4k"], (int, float)) and payload["iops4k"] > 0
    assert isinstance(payload["avgMs"], (int, float)) and payload["avgMs"] >= 0
    assert isinstance(payload["sha256MBs"], (int, float)) and payload["sha256MBs"] > 0
    assert isinstance(payload["oomMB"], int) and payload["oomMB"] >= 0
    assert isinstance(payload["os"], str) and len(payload["os"]) > 0
    assert isinstance(payload["kernel"], str) and len(payload["kernel"]) > 0
    assert isinstance(payload["ts"], int) and payload["ts"] > 1_700_000_000

    serialized = json.dumps(payload)
    assert "private-vps-node" not in serialized
    assert not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", serialized)
    assert not re.search(r"(?:/Users/|/home/|/root/)", serialized)


def test_cli_bbcode_and_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(platform, "node", lambda: "hidden-node-77")
    monkeypatch.setattr(socket, "gethostname", lambda: "hidden-node-77")

    common = [
        "--ops",
        "10",
        "--size-mb",
        "2",
        "--workers",
        "2",
        "--writes",
        "4",
        "--sha256-iters",
        "3",
        "--dir",
        str(tmp_path),
    ]

    assert main([*common, "--bbcode"]) == 0
    bb = capsys.readouterr().out
    assert "[b]NodeBudget VPS Benchmark" in bb
    assert "[code]" in bb and "[/code]" in bb
    assert "https://nodebudget.dev/benchmarks/" in bb
    assert "https://nodebudget.dev/tools/vps-bench-share/#d=" not in bb
    assert "/go/" not in bb and 'rel="sponsored"' not in bb and "hidden-node-77" not in bb

    assert main([*common, "--bbcode", "--share"]) == 0
    bb_share = capsys.readouterr().out
    assert "https://nodebudget.dev/tools/vps-bench-share/#d=" in bb_share

    assert main([*common, "--markdown"]) == 0
    md = capsys.readouterr().out
    assert "| Metric | Measured | Linux 6.8 Ref |" in md
    assert "https://nodebudget.dev/benchmarks/" in md
    assert "https://nodebudget.dev/tools/vps-bench-share/#d=" not in md
    assert "/go/" not in md and 'rel="sponsored"' not in md and "hidden-node-77" not in md

    assert main([*common, "--markdown", "--share"]) == 0
    md_share = capsys.readouterr().out
    assert "https://nodebudget.dev/tools/vps-bench-share/#d=" in md_share


def test_cli_svg_badge_xml_and_escaping(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "--ops",
            "10",
            "--size-mb",
            "2",
            "--workers",
            "2",
            "--writes",
            "4",
            "--sha256-iters",
            "3",
            "--dir",
            str(tmp_path),
            "--svg-badge",
        ]
    )
    assert rc == 0
    svg_out = capsys.readouterr().out.strip()
    root = ET.fromstring(svg_out)
    assert root.tag.endswith("svg")
    assert "IOPS" in svg_out
    assert ("GB+" in svg_out) or ("RAM unknown" in svg_out)

    injected_svg = render_svg_badge(
        {"iops": 2502.5, "avg_ms": 0.4},
        {"oomMB": 4096, "cpu": '<script>&"\'Xeon', "os": 'Linux"<>'},
    )
    ET.fromstring(injected_svg)
    assert "&lt;script&gt;&amp;&quot;&#39;Xeon" in injected_svg

    with pytest.raises(SystemExit) as exc_info:
        main(["--svg-badge", "--share"])
    assert exc_info.value.code == 2


def test_cli_json_backward_compatibility(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    common = [
        "--ops",
        "10",
        "--size-mb",
        "2",
        "--workers",
        "2",
        "--writes",
        "4",
        "--sha256-iters",
        "3",
        "--dir",
        str(tmp_path),
        "--json",
    ]
    assert main(common) == 0
    d1 = json.loads(capsys.readouterr().out)
    for key in (
        "tool",
        "version",
        "platform",
        "reference",
        "fsync_4k",
        "sqlite_delete",
        "sqlite_wal",
        "sha256",
        "system",
        "ts",
    ):
        assert key in d1
    assert "share_url" not in d1
    assert d1["version"] == __version__

    assert main([*common, "--share"]) == 0
    d2 = json.loads(capsys.readouterr().out)
    assert "share_url" in d2
    payload = _decode_share_url(d2["share_url"])
    assert payload["v"] == 1


def test_nb_bench_script_parity(tmp_path: Path) -> None:
    ver_proc = subprocess.run(
        [sys.executable, str(NB_BENCH_PATH), "--version"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert __version__ in ver_proc.stdout

    json_proc = subprocess.run(
        [
            sys.executable,
            str(NB_BENCH_PATH),
            "--ops",
            "10",
            "--size-mb",
            "2",
            "--workers",
            "2",
            "--writes",
            "4",
            "--sha256-iters",
            "3",
            "--dir",
            str(tmp_path),
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    nb_json = json.loads(json_proc.stdout)
    assert set(nb_json.keys()) == {
        "tool",
        "version",
        "platform",
        "reference",
        "fsync_4k",
        "sqlite_delete",
        "sqlite_wal",
        "sha256",
        "system",
        "ts",
    }
    assert nb_json["version"] == __version__

    share_proc = subprocess.run(
        [
            sys.executable,
            str(NB_BENCH_PATH),
            "--ops",
            "10",
            "--size-mb",
            "2",
            "--workers",
            "2",
            "--writes",
            "4",
            "--sha256-iters",
            "3",
            "--dir",
            str(tmp_path),
            "--share",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = _decode_share_url(share_proc.stdout.strip())
    assert payload["v"] == 1

    svg_proc = subprocess.run(
        [
            sys.executable,
            str(NB_BENCH_PATH),
            "--ops",
            "10",
            "--size-mb",
            "2",
            "--workers",
            "2",
            "--writes",
            "4",
            "--sha256-iters",
            "3",
            "--dir",
            str(tmp_path),
            "--svg-badge",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    root = ET.fromstring(svg_proc.stdout.strip())
    assert root.tag.endswith("svg")

    cli_text = (REPO_ROOT / "src" / "nodebudget_vps_bench" / "cli.py").read_text(encoding="utf-8")
    nb_text = NB_BENCH_PATH.read_text(encoding="utf-8")
    cli_body = cli_text[cli_text.index("from __future__ import annotations") :]
    nb_body = nb_text[nb_text.index("from __future__ import annotations") :]
    assert cli_body == nb_body


def test_probe_linux_arm64_and_armv7_cpuinfo(monkeypatch: pytest.MonkeyPatch) -> None:
    real_open = open

    def make_fake_open(cpuinfo_text: str):
        def fake_open(file, *args, **kwargs):
            path_str = str(file)
            if path_str == "/proc/cpuinfo":
                return io.StringIO(cpuinfo_text)
            if path_str == "/etc/os-release":
                return io.StringIO('PRETTY_NAME="Ubuntu 24.04 LTS"\n')
            if path_str == "/proc/meminfo":
                return io.StringIO("MemTotal: 4008960 kB\n")
            return real_open(file, *args, **kwargs)

        return fake_open

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "processor", lambda: "")
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")

    # Mainline ARM64 Linux /proc/cpuinfo omits model name & Hardware, listing processor : 0 first
    arm64_cpuinfo = "processor\t: 0\nCPU implementer\t: 0x41\nCPU part\t: 0xd0c\n"
    monkeypatch.setattr("builtins.open", make_fake_open(arm64_cpuinfo))
    arm64_info = probe_system_info()
    assert arm64_info["cpu"] == "aarch64"
    assert arm64_info["cpu"] != "0"
    assert arm64_info["oomMB"] == 3915
    assert arm64_info["os"] == "Ubuntu 24.04 LTS"

    # Descriptive 32-bit ARM Processor line must still be parsed
    armv7_cpuinfo = "processor\t: 0\nProcessor\t: ARMv7 Processor rev 4 (v7l)\nBogoMIPS\t: 38.40\n"
    monkeypatch.setattr("builtins.open", make_fake_open(armv7_cpuinfo))
    armv7_info = probe_system_info()
    assert armv7_info["cpu"] == "ARMv7 Processor rev 4 (v7l)"


def test_t5_14_share_url_low_floor_and_sqlite_close_on_operational_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Positive values < 0.05 must clamp to >= 0.1 so vps-share-client.js never rejects them as out_of_range
    share_url = cli._build_share_url(
        {"iops": 0.04, "avg_ms": 25000.0},
        {"mb_per_sec": 0.04},
        {"cpu": "Test CPU", "cores": 1, "oomMB": 1024, "os": "Ubuntu 24.04", "kernel": "6.8.0"},
        1764547200,
    )
    payload = _decode_share_url(share_url)
    assert payload["iops4k"] >= 0.1
    assert payload["sha256MBs"] >= 0.1

    # 2) sqlite3 connection must be closed in finally even when execute() raises OperationalError
    real_connect = cli.sqlite3.connect
    close_calls = {"closed": 0}

    class FailingConn:
        def execute(self, *_args, **_kwargs):
            raise cli.sqlite3.OperationalError("simulated database is locked")

        def commit(self):
            pass

        def close(self):
            close_calls["closed"] += 1

    def fake_connect(path, *args, **kwargs):
        if "timeout" in kwargs:
            return FailingConn()
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(cli.sqlite3, "connect", fake_connect)
    res = bench_sqlite_burst(mode="WAL", workers=2, writes_per_worker=3, work_dir=str(tmp_path))
    assert res["attempted"] == 6
    assert res["ok"] == 0
    assert res["sqlite_busy_errors"] == 6
    assert close_calls["closed"] == 6
