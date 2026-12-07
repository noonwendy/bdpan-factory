# bdpan-factory (`bdx`)

A local Windows full-disk **Baidu Netdisk (SVIP)** indexing, inspection, and on-demand download micro-factory, exposing both a scriptable **CLI (`--json`)** and a **Stdio MCP Server** for automation workflows and AI agents.

---

## Key Features

- **Selective Full-Disk Scanning & Exclusions**: Fine-grained scope controls via `exclude_paths` (skip entire subtrees + `--purge` existing index rows), `shallow_paths` (preserve top-level folder visibility without descending into deep clutter), `exclude_names`, `exclude_globs`, and optional `include_only` whitelist mode. Built-in token-bucket rate limiting (default `2 req/s`) and SQLite checkpointed `--resume`.
- **Millisecond Local Search (Zero Network Calls)**: Single-file SQLite WAL catalog with `FTS5 trigram` CJK/ASCII substring indexing and automatic short-token (`< 3` chars) fallback. Phone backups and noise fragments are auto-tagged and folded out by default.
- **Zero-Download Remote `.zip` Peek & Single-Entry Extraction**: Reads only ~64 KB over HTTP `Range` to list all entries inside multi-GB `.zip` archives (supporting ZIP64 and legacy Windows GBK/CP936 Chinese filenames), indexes inner paths into SQLite, and extracts individual entries (`archive.zip::inner/file.pdf`) with CRC32 verification without downloading the whole archive.
- **SVIP On-Demand Downloads & Flat LRU Cache**: Resolves fresh direct download URLs immediately before fetching, injects `User-Agent: pan.baidu.com`, and dispatches to local `aria2c` JSON-RPC (with safe concurrency limits and automatic `httpx` streaming fallback). Temporary document previews use an MD5-addressed flat LRU cache (`cache/<hash>.<ext>`) to sidestep Windows 260-char path issues.
- **Read-Only Default & Reversible Write Guardrails**: Code-enforced `FROZEN` vs `ACTIVE` zone checks; every cloud write goes through `plan` (Dry-Run) -> `apply` -> `rollback`, and deletions map to soft moves into `/_AI_Trash/<YYYY-MM-DD>/`.
- **CLI-First + Thin MCP Wrapper**: All business logic lives in `PanFactory` (`src/bdpan_factory/factory.py`). Every CLI command supports `--json`, and `bdx mcp` exposes 8 high-signal MCP tools over Stdio.

---

## Architecture Overview

```mermaid
flowchart LR
    CALLER["AI Agents (MCP) / Automation Scripts (CLI --json)"] --> BDX["PanFactory Core (bdx)"]
    BDX -->|"Millisecond Search · Zero-Traffic Audit · Dry-Run Plans"| DB[("Local SQLite FTS5 + MD5 LRU Cache")]
    BDX -->|"Rate-Limited Resumable Scan · Fresh SVIP Links"| OL["Local OpenList (127.0.0.1:5244)"]
    BDX -->|"HTTP Range ~64KB .zip Peek & Single-File Extract"| PAN(("Baidu Netdisk Full Disk + SVIP"))
    BDX -->|"Bounded Concurrent Queue"| A2["Local aria2c RPC (127.0.0.1:6800)"]
    OL -->|Official OAuth Refresh Token| PAN
    A2 -->|UA: pan.baidu.com| PAN
```

---

## Quick Start (Windows)

> Full deployment instructions and troubleshooting: [docs/SETUP.md](docs/SETUP.md)

```powershell
# 1. Install dependencies, verify offline end-to-end tests, and initialize workspace
uv sync
uv run pytest -v
uv run bdx init

# 2. Place native Windows `openlist.exe` and `aria2c.exe` into bin/, then start loopback services
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1 -OpenListAdminPassword "YourPassword"

# 3. Mount Baidu Netdisk at /baidu in http://127.0.0.1:5244, set password in config/policy.yaml, and check health
uv run bdx doctor

# 4. Recommended initial indexing workflow: 2-level skeleton -> configure excludes/shallow -> full selective scan
uv run bdx scan --depth 2
uv run bdx search --dirs --limit 50
uv run bdx ignore add "/来自：iPhone" --purge
uv run bdx shallow set "/影视" 2
uv run bdx scan                 # Ctrl+C safe; resume anytime with --resume
```

---

## CLI Reference (All Commands Support `--json`)

```powershell
# Instant local search (includes previously peeked .zip internal paths)
uv run bdx search "architecture" --ext pdf --json

# Zero-network full-disk audit (asset tiers, top folders, MD5 duplicate groups)
uv run bdx audit

# Remote ~64KB .zip directory peek & cached document text preview (.pdf/.docx/.md/code)
uv run bdx peek-zip "/archives/pack-2025.zip"
uv run bdx peek "/work/proposal.pdf"

# On-demand SVIP fetch (whole files or partial ZIP single-entry Range extraction)
uv run bdx fetch "/work/proposal.pdf" "/archives/pack-2025.zip::docs/spec.pdf" --to D:\refs --json

# Safe cloud organization (Dry-Run -> Apply -> Rollback)
uv run bdx plan --target "/AI_Inbox"
uv run bdx apply <plan_id>
uv run bdx rollback <plan_id>
```

---

## MCP Server Configuration

Add to your MCP client configuration (adjust path to your local clone):

```json
{
  "mcpServers": {
    "bdpan-factory": {
      "command": "uv",
      "args": [
        "--directory",
        "D:/bdpan-factory",
        "run",
        "bdx",
        "mcp"
      ],
      "env": {
        "BDX_OPENLIST_PASSWORD": "your-openlist-password"
      }
    }
  }
}
```

Exposed tools: `pan_search`, `pan_scan`, `pan_manage_scope`, `pan_audit`, `pan_peek`, `pan_fetch`, `pan_plan_organize`, `pan_apply_or_rollback`.

---

## Latency & Resource Footprint

- **Local search (`pan_search` via persistent MCP)**: `< 10 ms` across 100k+ indexed entries (zero network I/O). For high-frequency shell loops, call `.venv\Scripts\bdx.exe` directly (~120 ms) instead of `uv run` (~300–600 ms).
- **Remote `.zip` peek**: ~0.3–1.2 s transferring ~64 KB once, then cached in SQLite (`zip_entries`).
- **Resident memory**: ~50–90 MB combined (`openlist.exe` ~30–50 MB + `aria2c.exe` ~10–20 MB + `bdx mcp` ~25 MB), ~0% idle CPU.
- **Disk usage**: ~25–40 MB SQLite catalog per 100k files; local `cache/` is automatically capped by `cache.max_gb` (LRU eviction).

---

## Documentation

| Document | Description |
| :--- | :--- |
| [docs/SETUP.md](docs/SETUP.md) | Windows setup guide, OpenList full-disk mount, and FAQ (ZH) |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System architecture, Mermaid diagrams, Windows trade-offs, and latency budget (ZH) |
| [docs/DATAFLOW_AND_SCHEMA.md](docs/DATAFLOW_AND_SCHEMA.md) | SQLite ER schema, hybrid CJK FTS5 search flow, OpenList/aria2c/MCP contracts (ZH) |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Module layout, offline mock test standards, and roadmap ideas (ZH) |
| [AGENTS.md](AGENTS.md) | Codebase summary and engineering invariants (ZH) |

---

## Compliance & License

- This project is a local indexing and workflow wrapper around your own **Baidu Netdisk SVIP** account and open-source tools (**OpenList** / **aria2c**). It does not bypass rate limits, crack memberships, or circumvent access controls.
- All credentials and runtime artifacts (`config/policy.yaml`, `data/`, `cache/`, `downloads/`, `bin/*.exe`) are excluded via `.gitignore`.

[MIT License](LICENSE)
