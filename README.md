# nodebudget-vps-bench

Zero-dependency Python 3 (`>=3.9`) benchmark CLI built by [NodeBudget](https://nodebudget.dev/) to measure what **actually** matters for self-hosted **n8n**, **OpenClaw**, **LiteLLM**, **PostgreSQL 16**, and **24/7 AI Agents** on budget KVM VPS nodes and local mini PCs.

> Why? Because cached `dd if=/dev/zero` benchmarks measure RAM page cache, not durable PostgreSQL WAL commits, single-core SHA-256 headroom, or multi-tenant noisy-neighbor tail spikes.

## Install & Quick Run (Zero Dependencies)

Run instantly with `uvx` or install via `pip`:

```bash
uvx --from nodebudget-vps-bench nodebudget-bench --ops 500 --workers 12
```

```bash
pip install nodebudget-vps-bench
nodebudget-bench --ops 500 --workers 12
```

Or run the standalone single-file script directly with Python 3 (`>=3.9`):

```bash
curl -fsSL https://raw.githubusercontent.com/a895047059/nodebudget-vps-bench/main/nb_bench.py | python3 -
```

## v1.2.2 Output Modes & Zero-PII `--share`

| Flag | Output | Use Case |
| --- | --- | --- |
| `--json` | Machine-readable JSON (`fsync_4k`, `sha256`, `system`, `sqlite_delete`, `sqlite_wal`, `ts`) | CI checks & fleet audits |
| `--bbcode` | LowEndTalk / NodeSeek BBCode scorecard (`[b]` + `[code]`) | Hosting forum benchmarks |
| `--markdown` | GitHub-Flavored Markdown table vs Linux 6.8 baseline | GitHub issues, PRs, Reddit |
| `--svg-badge` | 3-segment flat SVG compatibility & IOPS badge XML | README embeds |
| `--share` | Client-side URL-hash link (`https://nodebudget.dev/tools/vps-bench-share/#d=<base64url>`) | Interactive share card (combinable with `--json`, `--bbcode`, `--markdown`; incompatible with `--svg-badge`) |
| `--sha256-iters N` | Configure 1 MiB single-core SHA-256 iterations (default: `100`) | Match `LAB_TELEMETRY` CPU probe |

Examples:

```bash
# Forum-ready BBCode + interactive share card URL
nodebudget-bench --bbcode --share

# Markdown comparison table + share link
nodebudget-bench --markdown --share

# Machine-readable JSON with embedded share_url
nodebudget-bench --json --share

# Pure SVG badge XML
nodebudget-bench --svg-badge > vps-badge.svg
```

### Zero-PII `--share` Guarantee

`--share` encodes only `{ v, cpu, cores, iops4k, avgMs, sha256MBs, oomMB, os, kernel, ts }` as unpadded URL-safe Base64 in the URL fragment (`#d=...`) decoded client-side at `https://nodebudget.dev/tools/vps-bench-share/`.

- Never collects or transmits hostnames, IPs (IPv4/IPv6), MAC addresses, UUIDs, emails, usernames, `os.getlogin()`, or working directory paths (`--dir`).
- Sanitizes `cpu`, `os`, and `kernel` strings before serialization to strip embedded IPs, host tokens, serial numbers, and user/temp paths while preserving generic CPU/OS names.

## Reference Measurements (Live 3-vCPU Xeon E5-2680 v4 · Linux 6.8 KVM)

| Metric | Quiet Window | Loaded Window | Engineering Takeaway |
| --- | --- | --- | --- |
| Non-cached 4K random `pwrite` + `fsync` (500 ops) | **2,502.5 IOPS · `0.40 ms` avg** | **1,429.1 IOPS · P50 `0.659 ms` · P99 `1.289 ms` · Max `7.692 ms`** | Noisy-neighbor tail spike is 11.7× median; harmless to Postgres WAL, fatal to SQLite locks |
| Single-core SHA-256 (`100 × 1 MiB`) | **`282.4 MB/s`** | — | Broadwell Xeon handles Docker/webhooks well, unsuitable for CPU LLM inference |
| 12-worker webhook burst — SQLite `DELETE` | — | **64 / 300 failed (`21.3%` `SQLITE_BUSY`)** | Silent webhook drops under modest concurrency |
| 12-worker webhook burst — SQLite `WAL` | — | **32 / 300 failed (`10.7%` `SQLITE_BUSY`)** | Even WAL fails >10% of concurrent 4 KB writes |
| Live PostgreSQL 16 (same node) | — | **0% lock failures · `31 MB` primary idle RSS** | Always use PostgreSQL 16 for self-hosted n8n & LiteLLM |

## Interactive Engineering Tools & Decision Specs (NodeBudget)

- **VPS Benchmark Interactive Share Viewer**: https://nodebudget.dev/tools/vps-bench-share/
- **First-Party Linux 6.8 Telemetry & Benchmarks**: https://nodebudget.dev/benchmarks/
- **First-Party Linux 6.8 Telemetry JSON Dataset**: https://nodebudget.dev/benchmarks/2026-11-telemetry.json
- **Full 4K fsync Tail Latency & SQLite Lock Study**: https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/
- **Claude Max ($100/$200) Worth-It Calculator**: https://nodebudget.dev/tools/claude-max-worth-it-calculator/
- **Local LLM VRAM & Mini PC Fit Checker**: https://nodebudget.dev/tools/local-llm-vram-mini-pc-checker/
- **MCP Token Overhead & LiteLLM VPS Payback Calculator**: https://nodebudget.dev/tools/mcp-token-overhead-calculator/
- **LLM API vs On-Demand GPU Cloud vs Local AI Box Calculator**: https://nodebudget.dev/tools/llm-api-vs-local-vs-gpu/
- **10 Hardware & Agent VPS Decision Spec Sheets**: https://nodebudget.dev/specs/

## License

MIT
