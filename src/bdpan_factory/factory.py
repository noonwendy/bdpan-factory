"""High-level PanFactory facade shared identically by CLI and MCP Server."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .catalog import CatalogDB
from .config import (
    FactoryConfig,
    load_config,
    normalize_pan_path,
    resolve_rel_path,
    save_config,
)
from .downloader import Aria2RPC, DownloadManager, sanitize_windows_filename
from .openlist import OpenListClient
from .organizer import SafeOrganizer
from .scanner import SelectiveScanner
from .zip_peek import extract_remote_zip_entry, peek_remote_zip


class PanFactory:
    """Unified orchestration facade for bdpan-factory."""

    def __init__(
        self,
        config_path: Path | None = None,
        openlist_client: OpenListClient | None = None,
    ) -> None:
        self.cfg, self.cfg_path, self.project_root = load_config(config_path)
        self.db_path = resolve_rel_path(self.project_root, self.cfg.db_path)
        self.catalog = CatalogDB(self.db_path)
        self._openlist = openlist_client
        self._owns_openlist = openlist_client is None

    @property
    def openlist(self) -> OpenListClient:
        if self._openlist is None:
            self._openlist = OpenListClient(self.cfg.openlist)
        return self._openlist

    @property
    def downloader(self) -> DownloadManager:
        return DownloadManager(
            openlist=self.openlist,
            catalog=self.catalog,
            aria2_cfg=self.cfg.aria2,
            cache_cfg=self.cfg.cache,
            project_root=self.project_root,
        )

    @property
    def organizer(self) -> SafeOrganizer:
        return SafeOrganizer(
            catalog=self.catalog,
            zones=self.cfg.zones,
            rules=self.cfg.rules,
        )

    def close(self) -> None:
        self.catalog.close()
        if self._owns_openlist and self._openlist is not None:
            self._openlist.close()

    def __enter__(self) -> PanFactory:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    # ---------- Doctor / Diagnostics ----------

    def doctor(self) -> dict[str, Any]:
        ol_health = self.openlist.health()
        a2_health = Aria2RPC(self.cfg.aria2).health()
        audit = self.catalog.audit(top_dirs=5, top_duplicates=0)
        return {
            "config_path": str(self.cfg_path),
            "config_exists": self.cfg_path.exists(),
            "db_path": str(self.db_path),
            "openlist": ol_health,
            "aria2": a2_health,
            "index": {
                "files": audit["files"],
                "dirs": audit["dirs"],
                "total_bytes": audit["total_bytes"],
                "scan_queue": audit["scan_queue"],
            },
            "scan_scope": self.get_scan_scope(),
            "zones": self.cfg.zones.model_dump(),
        }

    # ---------- Selective Scan Scope Management ----------

    def get_scan_scope(self) -> dict[str, Any]:
        return {
            "root": self.cfg.scan.root,
            "qps": self.cfg.scan.qps,
            "include_only": self.cfg.scan.include_only,
            "exclude_paths": self.cfg.scan.exclude_paths,
            "exclude_names": self.cfg.scan.exclude_names,
            "exclude_globs": self.cfg.scan.exclude_globs,
            "shallow_paths": self.cfg.scan.shallow_paths,
        }

    def add_exclude_path(self, pan_path: str, purge_index: bool = False) -> dict[str, Any]:
        p = normalize_pan_path(pan_path)
        existing = [normalize_pan_path(x) for x in self.cfg.scan.exclude_paths]
        added = False
        if p not in existing:
            self.cfg.scan.exclude_paths.append(p)
            save_config(self.cfg, self.cfg_path)
            added = True
        purged = self.catalog.purge_subtree(p) if purge_index else None
        return {
            "path": p,
            "added": added,
            "exclude_paths": self.cfg.scan.exclude_paths,
            "purged": purged,
        }

    def remove_exclude_path(self, pan_path: str) -> dict[str, Any]:
        p = normalize_pan_path(pan_path)
        before = len(self.cfg.scan.exclude_paths)
        self.cfg.scan.exclude_paths = [
            x for x in self.cfg.scan.exclude_paths if normalize_pan_path(x) != p
        ]
        removed = len(self.cfg.scan.exclude_paths) < before
        if removed:
            save_config(self.cfg, self.cfg_path)
        return {"path": p, "removed": removed, "exclude_paths": self.cfg.scan.exclude_paths}

    def add_exclude_glob(self, pattern: str) -> dict[str, Any]:
        pat = pattern.strip()
        added = False
        if pat and pat not in self.cfg.scan.exclude_globs:
            self.cfg.scan.exclude_globs.append(pat)
            save_config(self.cfg, self.cfg_path)
            added = True
        return {"pattern": pat, "added": added, "exclude_globs": self.cfg.scan.exclude_globs}

    def set_shallow_path(self, pan_path: str, max_rel_depth: int) -> dict[str, Any]:
        p = normalize_pan_path(pan_path)
        self.cfg.scan.shallow_paths[p] = max(0, int(max_rel_depth))
        save_config(self.cfg, self.cfg_path)
        return {"path": p, "max_rel_depth": self.cfg.scan.shallow_paths[p], "shallow_paths": self.cfg.scan.shallow_paths}

    def remove_shallow_path(self, pan_path: str) -> dict[str, Any]:
        p = normalize_pan_path(pan_path)
        removed = False
        for k in list(self.cfg.scan.shallow_paths.keys()):
            if normalize_pan_path(k) == p:
                del self.cfg.scan.shallow_paths[k]
                removed = True
        if removed:
            save_config(self.cfg, self.cfg_path)
        return {"path": p, "removed": removed, "shallow_paths": self.cfg.scan.shallow_paths}

    def set_include_only(self, paths: list[str]) -> dict[str, Any]:
        self.cfg.scan.include_only = [normalize_pan_path(p) for p in paths if p.strip()]
        save_config(self.cfg, self.cfg_path)
        return {"include_only": self.cfg.scan.include_only}

    # ---------- Scan / Search / Audit ----------

    def scan(
        self,
        start_path: str | None = None,
        max_depth: int | None = None,
        resume: bool = False,
        refresh: bool = False,
        qps: float | None = None,
        max_dirs: int | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        scanner = SelectiveScanner(
            driver=self.openlist,
            catalog=self.catalog,
            policy=self.cfg.scan,
            qps=qps,
        )
        return scanner.scan(
            start_path=start_path,
            max_depth=max_depth,
            resume=resume,
            refresh=refresh,
            max_dirs=max_dirs,
            on_progress=on_progress,
        )

    def search(
        self,
        query: str = "",
        prefix: str | None = None,
        ext: str | None = None,
        tier: str | None = None,
        only_files: bool = False,
        only_dirs: bool = False,
        min_size: int | None = None,
        max_size: int | None = None,
        include_noise: bool = False,
        include_zip: bool = True,
        limit: int = 30,
    ) -> dict[str, Any]:
        return self.catalog.search(
            query=query,
            prefix=prefix,
            ext=ext,
            tier=tier,
            only_files=only_files,
            only_dirs=only_dirs,
            min_size=min_size,
            max_size=max_size,
            include_noise=include_noise,
            include_zip=include_zip,
            limit=limit,
        )

    def audit(self, top_dirs: int = 15, top_duplicates: int = 20) -> dict[str, Any]:
        return self.catalog.audit(top_dirs=top_dirs, top_duplicates=top_duplicates)

    # ---------- Peek & Remote ZIP ----------

    def peek_zip(self, archive_path: str, refresh: bool = False, limit: int = 200) -> dict[str, Any]:
        arch = normalize_pan_path(archive_path)
        if not refresh:
            cached = self.catalog.get_zip_entries(arch)
            if cached:
                return {
                    "archive_path": arch,
                    "cache_hit": True,
                    "entry_count": len(cached),
                    "entries": cached[:limit],
                    "truncated": len(cached) > limit,
                }
        meta = self.openlist.get_file(arch)
        raw_url = str(meta.get("raw_url") or "")
        if not raw_url:
            raise RuntimeError(f"OpenList returned empty raw_url for {arch}")
        res = peek_remote_zip(
            raw_url,
            headers=meta.get("download_headers") or {},
            known_size=int(meta.get("size") or 0),
        )
        self.catalog.save_zip_entries(arch, res["entries"])
        return {
            "archive_path": arch,
            "cache_hit": False,
            "total_size": res["total_size"],
            "bytes_transferred": res["bytes_transferred"],
            "entry_count": res["entry_count"],
            "entries": res["entries"][:limit],
            "truncated": res["entry_count"] > limit,
        }

    def peek(self, pan_path: str, max_chars: int = 6000, refresh: bool = False) -> dict[str, Any]:
        p = normalize_pan_path(pan_path)
        if p.lower().endswith(".zip"):
            return self.peek_zip(p, refresh=refresh)
        return self.downloader.peek_document(p, max_chars=max_chars)

    # ---------- Fetch (Whole file or archive::inner_path) ----------

    def fetch_zip_entry(
        self,
        archive_path: str,
        inner_path: str,
        dest_dir: Path | None = None,
    ) -> dict[str, Any]:
        arch = normalize_pan_path(archive_path)
        entry = self.catalog.get_zip_entry(arch, inner_path)
        if not entry:
            self.peek_zip(arch, refresh=True)
            entry = self.catalog.get_zip_entry(arch, inner_path)
        if not entry:
            raise FileNotFoundError(f"Entry {inner_path!r} not found inside {arch}")

        meta = self.openlist.get_file(arch)
        raw_url = str(meta.get("raw_url") or "")
        target_dir = (dest_dir or resolve_rel_path(self.project_root, self.cfg.aria2.default_download_dir)).resolve()
        out_name = sanitize_windows_filename(entry["inner_path"].rsplit("/", 1)[-1])
        dest_file = target_dir / out_name
        return extract_remote_zip_entry(
            raw_url,
            entry=entry,
            dest_file=dest_file,
            headers=meta.get("download_headers") or {},
        )

    def fetch_many(
        self,
        specs: list[str],
        dest_dir: Path | None = None,
        via: str = "auto",
        wait: bool = True,
    ) -> dict[str, Any]:
        """Download files or `archive.zip::inner/path.pdf` specs."""
        dm = self.downloader
        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for spec in specs:
            try:
                if "::" in spec:
                    arch, inner = spec.split("::", 1)
                    res = self.fetch_zip_entry(arch, inner, dest_dir=dest_dir)
                    results.append({"spec": spec, "mode": "zip_range_extract", **res})
                else:
                    res = dm.fetch_file(spec, dest_dir=dest_dir, via=via, wait=wait)
                    results.append({"spec": spec, "mode": "file_fetch", **res})
            except Exception as exc:
                errors.append({"spec": spec, "error": str(exc)})
        return {
            "requested": len(specs),
            "succeeded": len(results),
            "failed": len(errors),
            "results": results,
            "errors": errors,
        }

    # ---------- Organize (Dry-Run -> Apply -> Rollback) ----------

    def plan_organize(
        self,
        target_prefix: str | None = None,
        actions: list[dict[str, Any]] | None = None,
        summary: str = "custom plan",
    ) -> dict[str, Any]:
        if actions is not None:
            return self.organizer.plan_from_spec(actions, summary=summary)
        return self.organizer.plan_from_rules(target_prefix=target_prefix)

    def apply_plan(self, plan_id: str, skip_conflicts: bool = True) -> dict[str, Any]:
        return self.organizer.apply_plan(plan_id, self.openlist, skip_conflicts=skip_conflicts)

    def rollback_plan(self, plan_id: str) -> dict[str, Any]:
        return self.organizer.rollback_plan(plan_id, self.openlist)
