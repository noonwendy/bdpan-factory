"""Rate-limited, resumable, selective full-disk scanner respecting exclude & shallow policies."""

from __future__ import annotations

import time
from typing import Any, Callable, Protocol

from .catalog import CatalogDB
from .config import ScanPolicy, join_pan_path, normalize_pan_path, path_depth


class ListDriver(Protocol):
    def list_dir(self, pan_path: str, refresh: bool = False) -> list[dict[str, Any]]: ...


class TokenBucket:
    """Simple synchronous rate limiter to protect Baidu Netdisk QPS."""

    def __init__(self, qps: float) -> None:
        self.min_interval = 0.0 if qps <= 0 else 1.0 / qps
        self._last = 0.0

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last = time.monotonic()


class SelectiveScanner:
    """Checkpointed BFS scanner supporting exclude_paths, exclude_names, exclude_globs,
    shallow_paths, include_only whitelist, and depth-capped skeleton scans.
    """

    def __init__(
        self,
        driver: ListDriver,
        catalog: CatalogDB,
        policy: ScanPolicy,
        qps: float | None = None,
    ) -> None:
        self.driver = driver
        self.catalog = catalog
        self.policy = policy
        self.limiter = TokenBucket(policy.qps if qps is None else qps)

    def scan(
        self,
        start_path: str | None = None,
        max_depth: int | None = None,
        resume: bool = False,
        refresh: bool = False,
        max_dirs: int | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        root = normalize_pan_path(start_path or self.policy.root)
        depth_cap = self.policy.default_max_depth if max_depth is None else max_depth
        root_depth = path_depth(root)

        if not resume:
            self.catalog.clear_scan_queue()
            self.catalog.enqueue_scan(root, depth=0, priority=10, reset_if_exists=True)
        else:
            summary = self.catalog.scan_queue_summary()
            if summary.get("pending", 0) == 0:
                self.catalog.enqueue_scan(root, depth=0, priority=10, reset_if_exists=True)

        dirs_scanned = 0
        files_indexed = 0
        dirs_indexed = 0
        skipped_excluded = 0
        skipped_shallow = 0
        skipped_not_included = 0
        errors: list[dict[str, str]] = []
        started = time.monotonic()

        while True:
            if max_dirs is not None and dirs_scanned >= max_dirs:
                break

            task = self.catalog.pop_next_pending_scan()
            if not task:
                break

            cur_path = str(task["path"])
            cur_rel_depth = int(task["depth"])

            # Double-check exclusion at dequeue time (in case user added ignores mid-resume)
            excluded, ex_reason = self.policy.is_excluded(cur_path)
            if excluded:
                self.catalog.mark_scan_status(cur_path, "skipped_excluded", ex_reason or "")
                skipped_excluded += 1
                continue

            inc_decision = self.policy.include_decision(cur_path, is_dir=True)
            if inc_decision == "skip":
                self.catalog.mark_scan_status(cur_path, "skipped_not_included", "include_only")
                skipped_not_included += 1
                continue

            self.limiter.wait()
            try:
                raw_items = self.driver.list_dir(cur_path, refresh=refresh)
            except Exception as exc:
                self.catalog.mark_scan_status(cur_path, "failed", str(exc))
                errors.append({"path": cur_path, "error": str(exc)})
                continue

            dirs_scanned += 1
            to_store: list[dict[str, Any]] = []

            for raw in raw_items:
                name = str(raw.get("name") or "").strip()
                if not name:
                    continue
                is_dir = bool(raw.get("is_dir"))
                child_path = join_pan_path(cur_path, name)

                child_excluded, child_ex_reason = self.policy.is_excluded(child_path, name=name)
                if child_excluded:
                    skipped_excluded += 1
                    continue

                child_inc = self.policy.include_decision(child_path, is_dir=is_dir)
                if child_inc == "skip":
                    skipped_not_included += 1
                    continue

                # Only store entries inside the include_only scope (not unrelated siblings in ancestor dirs)
                if child_inc == "index":
                    hash_info = raw.get("hash_info") or {}
                    to_store.append(
                        {
                            "path": child_path,
                            "name": name,
                            "is_dir": is_dir,
                            "size": int(raw.get("size") or 0),
                            "modified": str(raw.get("modified") or ""),
                            "created": str(raw.get("created") or ""),
                            "hash_md5": str(raw.get("hash_md5") or hash_info.get("md5") or ""),
                            "hash_sha1": str(raw.get("hash_sha1") or hash_info.get("sha1") or ""),
                        }
                    )
                    if is_dir:
                        dirs_indexed += 1
                    else:
                        files_indexed += 1

                # Decide whether to enqueue subdirectory for descent
                if is_dir:
                    next_rel_depth = cur_rel_depth + 1
                    if next_rel_depth >= depth_cap:
                        skipped_shallow += 1
                        continue
                    shallow_stop, _ = self.policy.shallow_blocks_descend(child_path)
                    if shallow_stop and child_inc == "index":
                        skipped_shallow += 1
                        continue
                    # Slightly prioritize shallower dirs and non-noise dirs
                    prio = 20 if child_inc == "traverse_only" else 50 + min(next_rel_depth, 40)
                    self.catalog.enqueue_scan(
                        child_path,
                        depth=next_rel_depth,
                        priority=prio,
                        reset_if_exists=not resume,
                    )

            # Commit directory snapshot atomically
            if inc_decision == "index":
                self.catalog.upsert_directory_children(
                    cur_path,
                    to_store,
                    mark_missing_deleted=True,
                )
            elif to_store:
                self.catalog.upsert_directory_children(
                    cur_path,
                    to_store,
                    mark_missing_deleted=False,
                )

            self.catalog.mark_scan_status(cur_path, "done")

            if on_progress:
                on_progress(
                    {
                        "current_path": cur_path,
                        "dirs_scanned": dirs_scanned,
                        "files_indexed": files_indexed,
                        "dirs_indexed": dirs_indexed,
                        "skipped_excluded": skipped_excluded,
                        "skipped_shallow": skipped_shallow,
                    }
                )

        elapsed = round(time.monotonic() - started, 3)
        queue_stats = self.catalog.scan_queue_summary()
        return {
            "start_path": root,
            "root_depth": root_depth,
            "max_depth": depth_cap,
            "resume": resume,
            "dirs_scanned": dirs_scanned,
            "dirs_indexed": dirs_indexed,
            "files_indexed": files_indexed,
            "skipped_excluded": skipped_excluded,
            "skipped_shallow": skipped_shallow,
            "skipped_not_included": skipped_not_included,
            "pending_remaining": queue_stats.get("pending", 0),
            "errors": errors,
            "elapsed_seconds": elapsed,
        }
