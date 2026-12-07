"""SQLite local catalog with FTS5 trigram search, asset tiering, ZIP inner index, LRU cache, and audit."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import normalize_pan_path, parent_pan_path

# Asset tiering classification sets
DOC_EXTS = {
    ".pdf", ".md", ".markdown", ".txt", ".rst", ".org",
    ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".tsv",
    ".epub", ".mobi", ".azw3", ".rtf",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt",
    ".c", ".cpp", ".h", ".hpp", ".cs", ".sql", ".sh", ".ps1", ".bat",
    ".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".html", ".htm", ".css",
}
ARCHIVE_EXTS = {
    ".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".cab",
}
MEDIA_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".ts", ".rmvb",
    ".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".wma", ".ape",
    ".iso", ".img", ".dmg", ".exe", ".msi", ".apk", ".ipa", ".deb", ".rpm",
}
IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".raw", ".dng", ".tiff", ".svg",
}
NOISE_EXTS = {
    ".tmp", ".bak", ".log", ".cache", ".ds_store", ".lnk", ".part", ".crdownload", ".aria2",
}
NOISE_PATH_KEYWORDS = (
    "/手机备份/", "/照片备份/", "/相册/", "/来自：", "/wechat", "/weixin", "/node_modules/", "/.git/",
)


def extract_ext(name: str, is_dir: bool) -> str:
    if is_dir:
        return ""
    idx = name.rfind(".")
    if idx <= 0:
        return ""
    return name[idx:].lower()


def classify_asset(path: str, name: str, is_dir: bool, size: int) -> tuple[str, int]:
    """Return (tier, is_noise) for an item."""
    if is_dir:
        p_lower = (normalize_pan_path(path) + "/").lower()
        is_noise = 1 if any(k in p_lower for k in NOISE_PATH_KEYWORDS) else 0
        return "DIR", is_noise

    ext = extract_ext(name, False)
    p_lower = normalize_pan_path(path).lower()
    in_noise_path = any(k in p_lower for k in NOISE_PATH_KEYWORDS)

    if ext in NOISE_EXTS or name.lower() in {"thumbs.db", "desktop.ini", ".ds_store"}:
        return "D_NOISE", 1
    if ext in IMAGE_EXTS and (in_noise_path or name.upper().startswith(("IMG_", "DSC_", "PANO_", "WX_CAMERA_", "MMEXPORT"))):
        return "D_NOISE", 1
    if ext in DOC_EXTS and size <= 100 * 1024 * 1024:
        return "A_DOC", 1 if in_noise_path else 0
    if ext in ARCHIVE_EXTS:
        return "B_ARCHIVE", 1 if in_noise_path else 0
    if ext in MEDIA_EXTS or (ext in IMAGE_EXTS and not in_noise_path):
        return "C_MEDIA", 1 if in_noise_path else 0
    return ("D_NOISE", 1) if in_noise_path else ("OTHER", 0)


def _fts5_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    parent_path TEXT NOT NULL,
    name TEXT NOT NULL,
    ext TEXT NOT NULL DEFAULT '',
    is_dir INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    modified TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL DEFAULT '',
    hash_md5 TEXT NOT NULL DEFAULT '',
    hash_sha1 TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT 'OTHER',
    is_noise INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    synced_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_entries_parent ON entries(parent_path, deleted);
CREATE INDEX IF NOT EXISTS idx_entries_tier ON entries(tier, deleted, is_noise);
CREATE INDEX IF NOT EXISTS idx_entries_ext ON entries(ext, deleted);
CREATE INDEX IF NOT EXISTS idx_entries_md5_size ON entries(hash_md5, size) WHERE hash_md5 != '' AND deleted = 0;

CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    path,
    name,
    summary,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS doc_cache (
    path TEXT PRIMARY KEY,
    hash_key TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    preview_text TEXT NOT NULL DEFAULT '',
    cached_at REAL NOT NULL DEFAULT 0,
    last_accessed_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS zip_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    archive_path TEXT NOT NULL,
    inner_path TEXT NOT NULL,
    compressed_size INTEGER NOT NULL DEFAULT 0,
    uncompressed_size INTEGER NOT NULL DEFAULT 0,
    header_offset INTEGER NOT NULL DEFAULT 0,
    compress_type INTEGER NOT NULL DEFAULT 0,
    crc32 INTEGER NOT NULL DEFAULT 0,
    is_dir INTEGER NOT NULL DEFAULT 0,
    peeked_at REAL NOT NULL DEFAULT 0,
    UNIQUE(archive_path, inner_path)
);

CREATE INDEX IF NOT EXISTS idx_zip_archive ON zip_entries(archive_path);

CREATE VIRTUAL TABLE IF NOT EXISTS zip_entries_fts USING fts5(
    archive_path,
    inner_path,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS scan_queue (
    path TEXT PRIMARY KEY,
    depth INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 100,
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_scan_queue_status ON scan_queue(status, priority, depth);

CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    summary TEXT NOT NULL DEFAULT '',
    actions_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS op_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    op_type TEXT NOT NULL,
    src_path TEXT NOT NULL,
    dst_path TEXT NOT NULL,
    executed_at REAL NOT NULL,
    reverted INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_oplog_plan ON op_log(plan_id, seq);
"""


@dataclass
class EntryRow:
    id: int
    path: str
    parent_path: str
    name: str
    ext: str
    is_dir: bool
    size: int
    modified: str
    created: str
    hash_md5: str
    hash_sha1: str
    tier: str
    is_noise: bool
    synced_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "parent_path": self.parent_path,
            "name": self.name,
            "ext": self.ext,
            "is_dir": self.is_dir,
            "size": self.size,
            "modified": self.modified,
            "created": self.created,
            "hash_md5": self.hash_md5,
            "hash_sha1": self.hash_sha1,
            "tier": self.tier,
            "is_noise": self.is_noise,
            "synced_at": self.synced_at,
        }


class CatalogDB:
    """Thread-safe local SQLite catalog for full-disk netdisk indexing and search."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> CatalogDB:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    # ---------- Entries & FTS Sync ----------

    def upsert_directory_children(
        self,
        parent_path: str,
        items: list[dict[str, Any]],
        mark_missing_deleted: bool = True,
    ) -> dict[str, int]:
        """Atomically upsert all scanned children of parent_path and sync FTS5."""
        parent = normalize_pan_path(parent_path)
        now = time.time()
        seen_paths: set[str] = set()
        upserted = 0

        with self.conn:
            for item in items:
                p = normalize_pan_path(item["path"])
                seen_paths.add(p)
                name = item["name"]
                is_dir = 1 if item.get("is_dir") else 0
                size = int(item.get("size") or 0)
                ext = extract_ext(name, bool(is_dir))
                modified = str(item.get("modified") or "")
                created = str(item.get("created") or "")
                hash_md5 = str(item.get("hash_md5") or "")
                hash_sha1 = str(item.get("hash_sha1") or "")
                tier, is_noise = classify_asset(p, name, bool(is_dir), size)

                existing = self.conn.execute(
                    "SELECT id FROM entries WHERE path = ?", (p,)
                ).fetchone()
                if existing:
                    entry_id = int(existing["id"])
                    self.conn.execute(
                        """
                        UPDATE entries
                        SET parent_path=?, name=?, ext=?, is_dir=?, size=?,
                            modified=?, created=?, hash_md5=?, hash_sha1=?,
                            tier=?, is_noise=?, deleted=0, synced_at=?
                        WHERE id=?
                        """,
                        (
                            parent, name, ext, is_dir, size,
                            modified, created, hash_md5, hash_sha1,
                            tier, is_noise, now, entry_id,
                        ),
                    )
                else:
                    cur = self.conn.execute(
                        """
                        INSERT INTO entries (
                            path, parent_path, name, ext, is_dir, size,
                            modified, created, hash_md5, hash_sha1,
                            tier, is_noise, deleted, synced_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            p, parent, name, ext, is_dir, size,
                            modified, created, hash_md5, hash_sha1,
                            tier, is_noise, now,
                        ),
                    )
                    entry_id = int(cur.lastrowid)

                # Sync FTS5 row (preserve any cached summary)
                doc_row = self.conn.execute(
                    "SELECT summary FROM doc_cache WHERE path = ?", (p,)
                ).fetchone()
                summary = str(doc_row["summary"]) if doc_row else ""
                self.conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (entry_id,))
                self.conn.execute(
                    "INSERT INTO entries_fts(rowid, path, name, summary) VALUES (?, ?, ?, ?)",
                    (entry_id, p, name, summary),
                )
                upserted += 1

            deleted_count = 0
            if mark_missing_deleted:
                existing_children = self.conn.execute(
                    "SELECT id, path FROM entries WHERE parent_path = ? AND deleted = 0",
                    (parent,),
                ).fetchall()
                for row in existing_children:
                    if row["path"] not in seen_paths:
                        self.conn.execute(
                            "UPDATE entries SET deleted = 1, synced_at = ? WHERE id = ?",
                            (now, row["id"]),
                        )
                        self.conn.execute(
                            "DELETE FROM entries_fts WHERE rowid = ?", (row["id"],)
                        )
                        deleted_count += 1

        return {"upserted": upserted, "deleted": deleted_count}

    def purge_subtree(self, prefix_path: str) -> dict[str, int]:
        """Remove all indexed entries, FTS rows, ZIP entries, and scan queue items under prefix_path."""
        pre = normalize_pan_path(prefix_path)
        like_pat = f"{pre}/%" if pre != "/" else "/%"
        with self.conn:
            rows = self.conn.execute(
                "SELECT id FROM entries WHERE path = ? OR path LIKE ?", (pre, like_pat)
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            if ids:
                self.conn.executemany(
                    "DELETE FROM entries_fts WHERE rowid = ?", [(i,) for i in ids]
                )
                self.conn.execute(
                    "DELETE FROM entries WHERE path = ? OR path LIKE ?", (pre, like_pat)
                )

            zip_rows = self.conn.execute(
                "SELECT id FROM zip_entries WHERE archive_path = ? OR archive_path LIKE ?",
                (pre, like_pat),
            ).fetchall()
            zids = [int(r["id"]) for r in zip_rows]
            if zids:
                self.conn.executemany(
                    "DELETE FROM zip_entries_fts WHERE rowid = ?", [(i,) for i in zids]
                )
                self.conn.execute(
                    "DELETE FROM zip_entries WHERE archive_path = ? OR archive_path LIKE ?",
                    (pre, like_pat),
                )

            q_cur = self.conn.execute(
                "DELETE FROM scan_queue WHERE path = ? OR path LIKE ?", (pre, like_pat)
            )
            return {
                "purged_entries": len(ids),
                "purged_zip_entries": len(zids),
                "purged_queue_items": q_cur.rowcount,
            }

    def get_entry(self, path: str) -> EntryRow | None:
        p = normalize_pan_path(path)
        row = self.conn.execute(
            "SELECT * FROM entries WHERE path = ? AND deleted = 0", (p,)
        ).fetchone()
        return self._to_entry(row) if row else None

    def update_entry_path_after_move(self, src_path: str, dst_path: str) -> None:
        """Keep local SQLite catalog immediately consistent after a cloud move/rename."""
        src = normalize_pan_path(src_path)
        dst = normalize_pan_path(dst_path)
        src_like = f"{src}/%"
        now = time.time()
        with self.conn:
            rows = self.conn.execute(
                "SELECT id, path, name, is_dir, size FROM entries WHERE (path = ? OR path LIKE ?) AND deleted = 0",
                (src, src_like),
            ).fetchall()
            for row in rows:
                old_p = str(row["path"])
                new_p = dst if old_p == src else dst + old_p[len(src):]
                new_parent = parent_pan_path(new_p)
                new_name = new_p.rsplit("/", 1)[-1]
                new_ext = extract_ext(new_name, bool(row["is_dir"]))
                tier, is_noise = classify_asset(new_p, new_name, bool(row["is_dir"]), int(row["size"]))
                self.conn.execute(
                    """
                    UPDATE entries
                    SET path=?, parent_path=?, name=?, ext=?, tier=?, is_noise=?, synced_at=?
                    WHERE id=?
                    """,
                    (new_p, new_parent, new_name, new_ext, tier, is_noise, now, row["id"]),
                )
                doc_row = self.conn.execute(
                    "SELECT summary FROM doc_cache WHERE path = ?", (old_p,)
                ).fetchone()
                summary = str(doc_row["summary"]) if doc_row else ""
                if doc_row:
                    self.conn.execute(
                        "UPDATE doc_cache SET path = ? WHERE path = ?", (new_p, old_p)
                    )
                self.conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (row["id"],))
                self.conn.execute(
                    "INSERT INTO entries_fts(rowid, path, name, summary) VALUES (?, ?, ?, ?)",
                    (row["id"], new_p, new_name, summary),
                )

    def list_under_prefix(
        self,
        prefix: str,
        only_files: bool = False,
        limit: int = 5000,
    ) -> list[EntryRow]:
        pre = normalize_pan_path(prefix)
        like_pat = f"{pre}/%" if pre != "/" else "/%"
        sql = "SELECT * FROM entries WHERE deleted = 0 AND path LIKE ?"
        params: list[Any] = [like_pat]
        if only_files:
            sql += " AND is_dir = 0"
        sql += " ORDER BY path ASC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._to_entry(r) for r in rows]

    # ---------- Millisecond Search (FTS5 Trigram + Short-Token Fallback) ----------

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
        tokens = [t.strip() for t in query.strip().split() if t.strip()]
        long_tokens = [t for t in tokens if len(t) >= 3]
        short_tokens = [t for t in tokens if len(t) < 3]

        where: list[str] = ["e.deleted = 0"]
        params: list[Any] = []

        if long_tokens:
            fts_expr = " AND ".join(_fts5_quote(t) for t in long_tokens)
            base_from = "FROM entries_fts f JOIN entries e ON e.id = f.rowid LEFT JOIN doc_cache d ON d.path = e.path"
            where.append("entries_fts MATCH ?")
            params.append(fts_expr)
            order_by = "ORDER BY bm25(entries_fts), e.is_dir ASC, e.modified DESC"
        else:
            base_from = "FROM entries e LEFT JOIN doc_cache d ON d.path = e.path"
            order_by = "ORDER BY e.is_dir ASC, e.modified DESC, e.size DESC"

        for st in short_tokens:
            pat = f"%{st.lower()}%"
            where.append(
                "(lower(e.name) LIKE ? OR lower(e.path) LIKE ? OR lower(COALESCE(d.summary, '')) LIKE ?)"
            )
            params.extend([pat, pat, pat])

        if prefix:
            pre = normalize_pan_path(prefix)
            if pre != "/":
                where.append("(e.path = ? OR e.path LIKE ?)")
                params.extend([pre, f"{pre}/%"])

        if ext:
            ext_n = ext.lower() if ext.startswith(".") else "." + ext.lower()
            where.append("e.ext = ?")
            params.append(ext_n)

        if tier:
            where.append("e.tier = ?")
            params.append(tier.upper())

        if only_files:
            where.append("e.is_dir = 0")
        elif only_dirs:
            where.append("e.is_dir = 1")

        if min_size is not None:
            where.append("e.size >= ?")
            params.append(int(min_size))
        if max_size is not None:
            where.append("e.size <= ?")
            params.append(int(max_size))

        if not include_noise:
            where.append("e.is_noise = 0")

        sql = f"""
        SELECT e.*, COALESCE(d.summary, '') AS summary
        {base_from}
        WHERE {' AND '.join(where)}
        {order_by}
        LIMIT ?
        """
        params.append(int(limit))
        rows = self.conn.execute(sql, params).fetchall()

        results = []
        for r in rows:
            item = self._to_entry(r).to_dict()
            if r["summary"]:
                item["summary"] = r["summary"]
            results.append(item)

        zip_hits: list[dict[str, Any]] = []
        if include_zip and tokens and not only_dirs:
            zip_hits = self._search_zip_entries(tokens, prefix=prefix, ext=ext, limit=min(limit, 20))

        return {
            "query": query,
            "count": len(results),
            "results": results,
            "zip_hits_count": len(zip_hits),
            "zip_hits": zip_hits,
        }

    def _search_zip_entries(
        self,
        tokens: list[str],
        prefix: str | None = None,
        ext: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        long_tokens = [t for t in tokens if len(t) >= 3]
        short_tokens = [t for t in tokens if len(t) < 3]
        where: list[str] = ["z.is_dir = 0"]
        params: list[Any] = []

        if long_tokens:
            fts_expr = " AND ".join(_fts5_quote(t) for t in long_tokens)
            base_from = "FROM zip_entries_fts zf JOIN zip_entries z ON z.id = zf.rowid"
            where.append("zip_entries_fts MATCH ?")
            params.append(fts_expr)
        else:
            base_from = "FROM zip_entries z"

        for st in short_tokens:
            pat = f"%{st.lower()}%"
            where.append("(lower(z.inner_path) LIKE ? OR lower(z.archive_path) LIKE ?)")
            params.extend([pat, pat])

        if prefix:
            pre = normalize_pan_path(prefix)
            if pre != "/":
                where.append("(z.archive_path = ? OR z.archive_path LIKE ?)")
                params.extend([pre, f"{pre}/%"])

        if ext:
            ext_n = ext.lower() if ext.startswith(".") else "." + ext.lower()
            where.append("lower(z.inner_path) LIKE ?")
            params.append(f"%{ext_n}")

        sql = f"""
        SELECT z.archive_path, z.inner_path, z.uncompressed_size, z.compressed_size, z.compress_type
        {base_from}
        WHERE {' AND '.join(where)}
        LIMIT ?
        """
        params.append(int(limit))
        rows = self.conn.execute(sql, params).fetchall()
        return [
            {
                "archive_path": r["archive_path"],
                "inner_path": r["inner_path"],
                "spec": f"{r['archive_path']}::{r['inner_path']}",
                "uncompressed_size": int(r["uncompressed_size"]),
                "compressed_size": int(r["compressed_size"]),
                "compress_type": int(r["compress_type"]),
            }
            for r in rows
        ]

    # ---------- ZIP Inner Entries ----------

    def save_zip_entries(self, archive_path: str, entries: list[dict[str, Any]]) -> int:
        arch = normalize_pan_path(archive_path)
        now = time.time()
        with self.conn:
            old_rows = self.conn.execute(
                "SELECT id FROM zip_entries WHERE archive_path = ?", (arch,)
            ).fetchall()
            if old_rows:
                self.conn.executemany(
                    "DELETE FROM zip_entries_fts WHERE rowid = ?", [(r["id"],) for r in old_rows]
                )
                self.conn.execute("DELETE FROM zip_entries WHERE archive_path = ?", (arch,))

            for e in entries:
                cur = self.conn.execute(
                    """
                    INSERT INTO zip_entries (
                        archive_path, inner_path, compressed_size, uncompressed_size,
                        header_offset, compress_type, crc32, is_dir, peeked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        arch,
                        e["inner_path"],
                        int(e["compressed_size"]),
                        int(e["uncompressed_size"]),
                        int(e["header_offset"]),
                        int(e["compress_type"]),
                        int(e["crc32"]),
                        1 if e.get("is_dir") else 0,
                        now,
                    ),
                )
                self.conn.execute(
                    "INSERT INTO zip_entries_fts(rowid, archive_path, inner_path) VALUES (?, ?, ?)",
                    (cur.lastrowid, arch, e["inner_path"]),
                )
        return len(entries)

    def get_zip_entries(self, archive_path: str) -> list[dict[str, Any]]:
        arch = normalize_pan_path(archive_path)
        rows = self.conn.execute(
            "SELECT * FROM zip_entries WHERE archive_path = ? ORDER BY inner_path ASC",
            (arch,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_zip_entry(self, archive_path: str, inner_path: str) -> dict[str, Any] | None:
        arch = normalize_pan_path(archive_path)
        norm_inner = inner_path.replace("\\", "/").lstrip("/")
        row = self.conn.execute(
            "SELECT * FROM zip_entries WHERE archive_path = ? AND inner_path = ?",
            (arch, norm_inner),
        ).fetchone()
        return dict(row) if row else None

    # ---------- Doc Cache & LRU ----------

    def get_doc_cache(self, path: str) -> dict[str, Any] | None:
        p = normalize_pan_path(path)
        row = self.conn.execute("SELECT * FROM doc_cache WHERE path = ?", (p,)).fetchone()
        if not row:
            return None
        with self.conn:
            self.conn.execute(
                "UPDATE doc_cache SET last_accessed_at = ? WHERE path = ?", (time.time(), p)
            )
        return dict(row)

    def save_doc_cache(
        self,
        path: str,
        hash_key: str,
        local_path: str,
        size: int,
        summary: str = "",
        preview_text: str = "",
    ) -> None:
        p = normalize_pan_path(path)
        now = time.time()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO doc_cache(path, hash_key, local_path, size, summary, preview_text, cached_at, last_accessed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    hash_key=excluded.hash_key,
                    local_path=excluded.local_path,
                    size=excluded.size,
                    summary=CASE WHEN excluded.summary != '' THEN excluded.summary ELSE doc_cache.summary END,
                    preview_text=CASE WHEN excluded.preview_text != '' THEN excluded.preview_text ELSE doc_cache.preview_text END,
                    cached_at=excluded.cached_at,
                    last_accessed_at=excluded.last_accessed_at
                """,
                (p, hash_key, local_path, size, summary, preview_text, now, now),
            )
            # Refresh FTS summary if entry exists
            row = self.conn.execute(
                "SELECT id, name FROM entries WHERE path = ? AND deleted = 0", (p,)
            ).fetchone()
            if row and summary:
                self.conn.execute("DELETE FROM entries_fts WHERE rowid = ?", (row["id"],))
                self.conn.execute(
                    "INSERT INTO entries_fts(rowid, path, name, summary) VALUES (?, ?, ?, ?)",
                    (row["id"], p, row["name"], summary),
                )

    def evict_lru_cache(self, max_bytes: int) -> dict[str, Any]:
        rows = self.conn.execute(
            "SELECT path, local_path, size FROM doc_cache WHERE local_path != '' ORDER BY last_accessed_at ASC"
        ).fetchall()
        total = sum(int(r["size"]) for r in rows)
        evicted_files = 0
        freed_bytes = 0
        if total <= max_bytes:
            return {"evicted_files": 0, "freed_bytes": 0, "remaining_bytes": total}

        with self.conn:
            for r in rows:
                if total <= max_bytes:
                    break
                lp = Path(str(r["local_path"]))
                if lp.exists() and lp.is_file():
                    try:
                        lp.unlink()
                    except OSError:
                        pass
                self.conn.execute(
                    "UPDATE doc_cache SET local_path = '', size = 0 WHERE path = ?", (r["path"],)
                )
                sz = int(r["size"])
                total -= sz
                freed_bytes += sz
                evicted_files += 1
        return {
            "evicted_files": evicted_files,
            "freed_bytes": freed_bytes,
            "remaining_bytes": max(0, total),
        }

    # ---------- Scan Queue ----------

    def enqueue_scan(
        self,
        path: str,
        depth: int,
        priority: int = 100,
        reset_if_exists: bool = False,
    ) -> None:
        p = normalize_pan_path(path)
        now = time.time()
        with self.conn:
            if reset_if_exists:
                self.conn.execute(
                    """
                    INSERT INTO scan_queue(path, depth, priority, status, reason, updated_at)
                    VALUES (?, ?, ?, 'pending', '', ?)
                    ON CONFLICT(path) DO UPDATE SET
                        depth=excluded.depth,
                        priority=excluded.priority,
                        status='pending',
                        reason='',
                        updated_at=excluded.updated_at
                    """,
                    (p, depth, priority, now),
                )
            else:
                self.conn.execute(
                    """
                    INSERT OR IGNORE INTO scan_queue(path, depth, priority, status, reason, updated_at)
                    VALUES (?, ?, ?, 'pending', '', ?)
                    """,
                    (p, depth, priority, now),
                )

    def clear_scan_queue(self) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM scan_queue")

    def pop_next_pending_scan(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT path, depth, priority FROM scan_queue
            WHERE status = 'pending'
            ORDER BY priority ASC, depth ASC, path ASC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None

    def mark_scan_status(self, path: str, status: str, reason: str = "") -> None:
        p = normalize_pan_path(path)
        with self.conn:
            self.conn.execute(
                "UPDATE scan_queue SET status = ?, reason = ?, updated_at = ? WHERE path = ?",
                (status, reason, time.time(), p),
            )

    def scan_queue_summary(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM scan_queue GROUP BY status"
        ).fetchall()
        return {str(r["status"]): int(r["cnt"]) for r in rows}

    # ---------- Plans & Rollback Log ----------

    def save_plan(self, plan_id: str, summary: str, actions: list[dict[str, Any]]) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO plans(plan_id, created_at, status, summary, actions_json)
                VALUES (?, ?, 'draft', ?, ?)
                """,
                (plan_id, time.time(), summary, json.dumps(actions, ensure_ascii=False)),
            )

    def get_plan(self, plan_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["actions"] = json.loads(d.pop("actions_json"))
        return d

    def update_plan_status(self, plan_id: str, status: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE plans SET status = ? WHERE plan_id = ?", (status, plan_id))

    def record_op(self, plan_id: str, seq: int, op_type: str, src_path: str, dst_path: str) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO op_log(plan_id, seq, op_type, src_path, dst_path, executed_at, reverted)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (plan_id, seq, op_type, src_path, dst_path, time.time()),
            )

    def get_ops_for_rollback(self, plan_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM op_log WHERE plan_id = ? AND reverted = 0 ORDER BY seq DESC",
            (plan_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_op_reverted(self, op_id: int) -> None:
        with self.conn:
            self.conn.execute("UPDATE op_log SET reverted = 1 WHERE id = ?", (op_id,))

    # ---------- Zero-Traffic Audit & Statistics ----------

    def audit(self, top_dirs: int = 15, top_duplicates: int = 20) -> dict[str, Any]:
        totals = self.conn.execute(
            """
            SELECT
                SUM(CASE WHEN is_dir = 0 THEN 1 ELSE 0 END) AS files,
                SUM(CASE WHEN is_dir = 1 THEN 1 ELSE 0 END) AS dirs,
                COALESCE(SUM(CASE WHEN is_dir = 0 THEN size ELSE 0 END), 0) AS total_bytes,
                SUM(CASE WHEN is_dir = 0 AND is_noise = 1 THEN 1 ELSE 0 END) AS noise_files
            FROM entries WHERE deleted = 0
            """
        ).fetchone()

        tier_rows = self.conn.execute(
            """
            SELECT tier, COUNT(*) AS cnt, COALESCE(SUM(size), 0) AS bytes
            FROM entries WHERE deleted = 0 AND is_dir = 0
            GROUP BY tier ORDER BY bytes DESC
            """
        ).fetchall()

        # Top-level folder aggregation
        top_dir_rows = self.conn.execute(
            """
            SELECT
                CASE
                    WHEN instr(substr(path, 2), '/') = 0 THEN '/'
                    ELSE '/' || substr(path, 2, instr(substr(path, 2), '/') - 1)
                END AS top_folder,
                COUNT(*) AS file_count,
                COALESCE(SUM(size), 0) AS total_bytes
            FROM entries
            WHERE deleted = 0 AND is_dir = 0
            GROUP BY top_folder
            ORDER BY total_bytes DESC
            LIMIT ?
            """,
            (top_dirs,),
        ).fetchall()

        dup_rows = self.conn.execute(
            """
            SELECT hash_md5, size, COUNT(*) AS copies, GROUP_CONCAT(path, '\n') AS paths
            FROM entries
            WHERE deleted = 0 AND is_dir = 0 AND hash_md5 != '' AND size > 0
            GROUP BY hash_md5, size
            HAVING COUNT(*) > 1
            ORDER BY (COUNT(*) - 1) * size DESC
            LIMIT ?
            """,
            (top_duplicates,),
        ).fetchall()

        duplicates = []
        reclaimable_bytes = 0
        for r in dup_rows:
            wasted = (int(r["copies"]) - 1) * int(r["size"])
            reclaimable_bytes += wasted
            duplicates.append(
                {
                    "hash_md5": r["hash_md5"],
                    "size": int(r["size"]),
                    "copies": int(r["copies"]),
                    "reclaimable_bytes": wasted,
                    "paths": str(r["paths"]).split("\n"),
                }
            )

        zip_count = int(
            self.conn.execute("SELECT COUNT(DISTINCT archive_path) FROM zip_entries").fetchone()[0]
        )

        return {
            "files": int(totals["files"] or 0),
            "dirs": int(totals["dirs"] or 0),
            "total_bytes": int(totals["total_bytes"] or 0),
            "noise_files": int(totals["noise_files"] or 0),
            "peeked_zip_archives": zip_count,
            "by_tier": [
                {"tier": r["tier"], "files": int(r["cnt"]), "bytes": int(r["bytes"])}
                for r in tier_rows
            ],
            "top_folders": [
                {
                    "folder": r["top_folder"],
                    "files": int(r["file_count"]),
                    "bytes": int(r["total_bytes"]),
                }
                for r in top_dir_rows
            ],
            "duplicate_groups": duplicates,
            "duplicate_reclaimable_bytes_top": reclaimable_bytes,
            "scan_queue": self.scan_queue_summary(),
        }

    @staticmethod
    def _to_entry(row: sqlite3.Row) -> EntryRow:
        return EntryRow(
            id=int(row["id"]),
            path=str(row["path"]),
            parent_path=str(row["parent_path"]),
            name=str(row["name"]),
            ext=str(row["ext"]),
            is_dir=bool(row["is_dir"]),
            size=int(row["size"]),
            modified=str(row["modified"]),
            created=str(row["created"]),
            hash_md5=str(row["hash_md5"]),
            hash_sha1=str(row["hash_sha1"]),
            tier=str(row["tier"]),
            is_noise=bool(row["is_noise"]),
            synced_at=float(row["synced_at"]),
        )
