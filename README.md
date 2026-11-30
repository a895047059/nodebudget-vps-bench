# nodebudget-vps-bench

Zero-dependency Python 3 benchmark CLI built by [NodeBudget](https://nodebudget.dev/) to measure what **actually** matters for self-hosted **n8n**, **OpenClaw**, **PostgreSQL 16**, and **24/7 AI Agents** on budget KVM VPS nodes and local mini PCs.

> Why? Because cached `dd if=/dev/zero` benchmarks measure RAM page cache, not durable PostgreSQL WAL commits or multi-tenant noisy-neighbor tail spikes.

## Quick Run (15 Seconds, Zero Dependencies)

```bash
curl -fsSL https://raw.githubusercontent.com/a895047059/nodebudget-vps-bench/main/nb_bench.py | python3 -
```

Or output machine-readable JSON:

```bash
python3 nb_bench.py --ops 500 --workers 12 --json
```

## Reference Measurements (Live 3-vCPU Xeon E5-2680 v4 · Linux 6.8 KVM)

| Metric | Measured Result | Engineering Takeaway |
| --- | --- | --- |
| Non-cached 4K random `pwrite` + `fsync` (500 ops) | **P50 `0.659 ms` · P99 `1.289 ms` · Max `7.692 ms`** | Noisy-neighbor tail spike is 11.7× median; harmless to Postgres WAL, fatal to SQLite locks |
| 12-worker webhook burst — SQLite `DELETE` | **64 / 300 failed (`21.3%` `SQLITE_BUSY`)** | Silent webhook drops under modest concurrency |
| 12-worker webhook burst — SQLite `WAL` | **32 / 300 failed (`10.7%` `SQLITE_BUSY`)** | Even WAL fails >10% of concurrent 4 KB writes |
| Live PostgreSQL 16 (same node) | **0% lock failures · `31 MB` primary idle RSS** | Always use PostgreSQL 16 for self-hosted n8n |

## Full Interactive Tools & Deep Engineering Studies (NodeBudget)

- **LLM API vs On-Demand GPU Cloud vs Local AI Box Calculator**: https://nodebudget.dev/tools/llm-api-vs-local-vs-gpu/
- **Interactive 6-Way VPS Cost & 1-Click Docker Compose Builder**: https://nodebudget.dev/
- **Full 4K fsync Tail Latency & SQLite Lock Study**: https://nodebudget.dev/guides/why-cheap-vps-benchmarks-lie/
- **First-Party Linux 6.8 Telemetry JSON Dataset**: https://nodebudget.dev/benchmarks/2026-11-telemetry.json
- **Cut Agent Token Bills 80%: LiteLLM Proxy + Progressive MCP Gateway VPS**: https://nodebudget.dev/guides/litellm-mcp-gateway-vps-cut-agent-token-bills/
- **DGX Spark $6,950 vs AMD Strix Halo 128GB vs Mac Studio M4 Max**: https://nodebudget.dev/guides/dgx-spark-6950-vs-strix-halo-vs-mac-studio-2026/
- **Beelink EQ14 (Intel N150) vs Raspberry Pi 5 DRAM-Crisis BOM Audit**: https://nodebudget.dev/guides/beelink-eq14-n150-vs-raspberry-pi-5-homelab-bom/
- **All 14 Curated Engineering Studies & Runbooks**: https://nodebudget.dev/guides/

## License

MIT
