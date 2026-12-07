"""Thin MCP Stdio Server exposing 8 high-signal tools over PanFactory (supports mcp 2.x & 1.x)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ModuleNotFoundError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]

from .factory import PanFactory

mcp = _MCPServer(
    "bdpan-factory",
    instructions=(
        "Local Windows Baidu Netdisk AI Micro-Factory. "
        "Searches run locally on SQLite FTS5 in milliseconds with zero cloud calls. "
        "Use pan_peek for documents or remote .zip directory inspection (no full download needed). "
        "Use pan_fetch to download specific files or 'archive.zip::inner/file.pdf' entries via SVIP. "
        "All cloud writes require two-step Dry-Run (pan_plan_organize) then confirmation (pan_apply_or_rollback)."
    ),
)

_CONFIG_PATH: Path | None = None


def _factory() -> PanFactory:
    return PanFactory(config_path=_CONFIG_PATH)


@mcp.tool()
def pan_search(
    query: str = "",
    prefix: str | None = None,
    ext: str | None = None,
    tier: str | None = None,
    only_files: bool = False,
    include_noise: bool = False,
    include_zip: bool = True,
    limit: int = 30,
) -> dict[str, Any]:
    """Search the local SQLite FTS5 index (milliseconds, zero Baidu API calls).

    Args:
        query: Keywords (supports Chinese substrings, 2-char terms, multi-word AND).
        prefix: Optional netdisk directory prefix, e.g. '/工作资料'.
        ext: Optional extension filter, e.g. '.pdf' or 'docx'.
        tier: Optional asset tier filter: A_DOC, B_ARCHIVE, C_MEDIA, D_NOISE, OTHER.
        only_files: Exclude directories from results.
        include_noise: Include phone backups / noise files normally folded out.
        include_zip: Also search previously peeked .zip archive internal filenames.
        limit: Max results (default 30).
    """
    with _factory() as f:
        return f.search(
            query=query,
            prefix=prefix,
            ext=ext,
            tier=tier,
            only_files=only_files,
            include_noise=include_noise,
            include_zip=include_zip,
            limit=limit,
        )


@mcp.tool()
def pan_scan(
    path: str = "/",
    max_depth: int = 2,
    resume: bool = False,
    refresh: bool = False,
    max_dirs: int = 50,
) -> dict[str, Any]:
    """Incrementally scan a netdisk subtree into local SQLite while honoring exclude/shallow policies.

    Defaults to max_depth=2 and max_dirs=50 for safe interactive skeleton/incremental refresh.
    """
    with _factory() as f:
        return f.scan(
            start_path=path,
            max_depth=max_depth,
            resume=resume,
            refresh=refresh,
            max_dirs=max_dirs,
        )


@mcp.tool()
def pan_manage_scope(
    action: str,
    path: str = "",
    depth: int = 1,
    purge_index: bool = False,
    include_paths: list[str] | None = None,
) -> dict[str, Any]:
    """View or update selective scanning rules (excluded directories, shallow directories, include_only whitelist).

    Args:
        action: One of 'show', 'add_exclude', 'remove_exclude', 'add_glob', 'set_shallow', 'remove_shallow', 'set_include_only'.
        path: Netdisk path (or glob pattern for 'add_glob').
        depth: Max relative depth for 'set_shallow' (0 = record dir only, 1 = direct children only).
        purge_index: When action='add_exclude', also delete already-indexed rows under path from SQLite.
        include_paths: List of root subtrees when action='set_include_only' (empty list restores full-disk mode).
    """
    with _factory() as f:
        if action == "show":
            return f.get_scan_scope()
        if action == "add_exclude":
            return f.add_exclude_path(path, purge_index=purge_index)
        if action == "remove_exclude":
            return f.remove_exclude_path(path)
        if action == "add_glob":
            return f.add_exclude_glob(path)
        if action == "set_shallow":
            return f.set_shallow_path(path, depth)
        if action == "remove_shallow":
            return f.remove_shallow_path(path)
        if action == "set_include_only":
            return f.set_include_only(include_paths or [])
        raise ValueError(f"Unknown scope action: {action}")


@mcp.tool()
def pan_audit(top_dirs: int = 15, top_duplicates: int = 20) -> dict[str, Any]:
    """Run a 0-network-request full-disk health & duplicate-file audit on the local SQLite catalog."""
    with _factory() as f:
        return f.audit(top_dirs=top_dirs, top_duplicates=top_duplicates)


@mcp.tool()
def pan_peek(path: str, max_chars: int = 6000, refresh: bool = False) -> dict[str, Any]:
    """Inspect a document or remote .zip archive cheaply.

    - For .zip files: uses HTTP Range (~64KB) to list ALL internal filenames and indexes them in SQLite.
    - For documents (.pdf/.docx/.md/.txt/code): pulls into local LRU cache and returns bounded text preview.
    """
    with _factory() as f:
        return f.peek(path, max_chars=max_chars, refresh=refresh)


@mcp.tool()
def pan_fetch(
    specs: list[str],
    dest_dir: str | None = None,
    via: str = "auto",
    wait: bool = True,
) -> dict[str, Any]:
    """Download specified files via SVIP direct link + aria2c (or direct fallback) and return local Windows paths.

    Args:
        specs: List of netdisk paths (e.g. '/工作/方案.pdf') OR partial ZIP specs ('/资料/全集.zip::docs/方案.pdf').
        dest_dir: Optional local Windows target directory. Defaults to configured downloads dir.
        via: 'auto' (aria2c if running else direct), 'aria2', or 'direct'.
        wait: Wait for completion and return final local paths (default True).
    """
    with _factory() as f:
        target = Path(dest_dir) if dest_dir else None
        return f.fetch_many(specs, dest_dir=target, via=via, wait=wait)


@mcp.tool()
def pan_plan_organize(
    target_prefix: str | None = None,
    actions: list[dict[str, Any]] | None = None,
    summary: str = "AI organize plan",
) -> dict[str, Any]:
    """Generate a Dry-Run organization plan (never touches cloud files).

    Enforces FROZEN/ACTIVE zone safety. If actions is omitted, evaluates deterministic YAML rules.
    Each custom action dict supports: {"op": "move"|"rename"|"trash", "src": "/...", "dst": "/..." or "new_name": "..."}.
    """
    with _factory() as f:
        return f.plan_organize(target_prefix=target_prefix, actions=actions, summary=summary)


@mcp.tool()
def pan_apply_or_rollback(
    mode: str,
    plan_id: str,
    skip_conflicts: bool = True,
) -> dict[str, Any]:
    """Apply a reviewed Dry-Run plan or rollback an applied plan.

    Args:
        mode: 'apply' or 'rollback'.
        plan_id: Plan ID returned by pan_plan_organize.
        skip_conflicts: When applying, skip actions whose destination already exists (default True).
    """
    with _factory() as f:
        if mode == "apply":
            return f.apply_plan(plan_id, skip_conflicts=skip_conflicts)
        if mode == "rollback":
            return f.rollback_plan(plan_id)
        raise ValueError(f"mode must be 'apply' or 'rollback', got {mode!r}")


def run_mcp_server(config_path: Path | None = None) -> None:
    global _CONFIG_PATH
    _CONFIG_PATH = config_path
    mcp.run(transport="stdio")
