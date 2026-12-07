"""SVIP on-demand downloader (aria2c JSON-RPC + streaming httpx fallback), Windows-safe paths, LRU cache, and doc peek."""

from __future__ import annotations

import hashlib
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import httpx

from .catalog import CatalogDB, extract_ext
from .config import Aria2Config, CacheConfig, normalize_pan_path
from .openlist import OpenListClient

WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_windows_filename(name: str) -> str:
    """Make any Baidu Netdisk filename safe on Windows NTFS."""
    cleaned = INVALID_WIN_CHARS.sub("_", name).strip().rstrip(". ")
    if not cleaned:
        cleaned = "unnamed"
    stem = cleaned.split(".")[0].upper()
    if stem in WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"
    if len(cleaned) > 180:
        ext = extract_ext(cleaned, False)
        cleaned = cleaned[: 180 - len(ext)] + ext
    return cleaned


class Aria2RPC:
    """Thin client for local aria2c JSON-RPC daemon."""

    def __init__(self, cfg: Aria2Config, timeout: float = 10.0) -> None:
        self.cfg = cfg
        self.timeout = timeout

    def _call(self, method: str, params: list[Any] | None = None) -> Any:
        call_params: list[Any] = []
        if self.cfg.secret:
            call_params.append(f"token:{self.cfg.secret}")
        if params:
            call_params.extend(params)
        payload = {"jsonrpc": "2.0", "id": "bdx", "method": method, "params": call_params}
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(self.cfg.rpc_url, json=payload)
            r.raise_for_status()
            data = r.json()
            if "error" in data:
                raise RuntimeError(f"aria2 RPC error: {data['error']}")
            return data.get("result")

    def health(self) -> dict[str, Any]:
        try:
            ver = self._call("aria2.getVersion")
            return {"ok": True, "rpc_url": self.cfg.rpc_url, "version": ver.get("version")}
        except Exception as exc:
            return {"ok": False, "rpc_url": self.cfg.rpc_url, "error": str(exc)}

    def add_uri(
        self,
        url: str,
        dest_dir: Path,
        filename: str,
        headers: dict[str, str] | None = None,
    ) -> str:
        dest_dir.mkdir(parents=True, exist_ok=True)
        opts: dict[str, Any] = {
            "dir": str(dest_dir.resolve()),
            "out": filename,
            "split": str(self.cfg.split),
            "max-connection-per-server": str(self.cfg.max_connection_per_server),
            "continue": "true",
            "auto-file-renaming": "false",
            "allow-overwrite": "true",
        }
        if headers:
            opts["header"] = [f"{k}: {v}" for k, v in headers.items()]
            if "User-Agent" in headers:
                opts["user-agent"] = headers["User-Agent"]
        return str(self._call("aria2.addUri", [[url], opts]))

    def tell_status(self, gid: str) -> dict[str, Any]:
        return dict(self._call("aria2.tellStatus", [gid]))

    def wait_for(self, gid: str, poll_interval: float = 0.5, timeout_seconds: float = 600.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        while True:
            st = self.tell_status(gid)
            status = st.get("status")
            if status in ("complete", "error", "removed"):
                return st
            if time.monotonic() > deadline:
                return {**st, "status": "timeout"}
            time.sleep(poll_interval)


class DownloadManager:
    """Manages SVIP direct link resolution, aria2c/direct downloads, MD5 LRU cache, and doc text peek."""

    def __init__(
        self,
        openlist: OpenListClient,
        catalog: CatalogDB,
        aria2_cfg: Aria2Config,
        cache_cfg: CacheConfig,
        project_root: Path,
    ) -> None:
        self.openlist = openlist
        self.catalog = catalog
        self.aria2 = Aria2RPC(aria2_cfg)
        self.aria2_cfg = aria2_cfg
        self.cache_cfg = cache_cfg
        self.project_root = project_root
        self.cache_dir = self._resolve_dir(cache_cfg.dir)
        self.default_download_dir = self._resolve_dir(aria2_cfg.default_download_dir)

    def _resolve_dir(self, raw: str) -> Path:
        p = Path(raw).expanduser()
        return p.resolve() if p.is_absolute() else (self.project_root / p).resolve()

    def _stream_download(
        self,
        url: str,
        dest_file: Path,
        headers: dict[str, str],
        timeout: float = 120.0,
    ) -> int:
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = dest_file.with_suffix(dest_file.suffix + ".bdxpart")
        written = 0
        with httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=True) as client:
            with client.stream("GET", url, headers=headers) as resp:
                resp.raise_for_status()
                with tmp_file.open("wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                        f.write(chunk)
                        written += len(chunk)
        tmp_file.replace(dest_file)
        return written

    def _cache_key(self, pan_path: str, file_meta: dict[str, Any]) -> str:
        hash_info = file_meta.get("hash_info") or {}
        md5 = str(hash_info.get("md5") or "").strip()
        if md5:
            return md5.lower()
        sig = f"{pan_path}|{file_meta.get('size', 0)}|{file_meta.get('modified', '')}"
        return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:24]

    def fetch_to_cache(self, pan_path: str, max_mb: float | None = None) -> dict[str, Any]:
        """Download a file into the MD5-addressed flat LRU cache pool (avoids Windows long-path issues)."""
        p = normalize_pan_path(pan_path)
        cached = self.catalog.get_doc_cache(p)
        if cached and cached.get("local_path"):
            lp = Path(str(cached["local_path"]))
            if lp.exists() and lp.is_file():
                return {
                    "pan_path": p,
                    "local_path": str(lp),
                    "cache_hit": True,
                    "size": lp.stat().st_size,
                    "hash_key": cached.get("hash_key", ""),
                }

        meta = self.openlist.get_file(p)
        if meta.get("is_dir"):
            raise ValueError(f"Cannot fetch directory as file: {p}")
        size = int(meta.get("size") or 0)
        limit_mb = self.cache_cfg.peek_max_file_mb if max_mb is None else max_mb
        if limit_mb > 0 and size > int(limit_mb * 1024 * 1024):
            raise ValueError(
                f"File size ({size / 1024 / 1024:.1f} MB) exceeds cache peek limit ({limit_mb} MB). "
                "Use `bdx fetch` to download large files directly."
            )

        raw_url = str(meta.get("raw_url") or "")
        if not raw_url:
            raise RuntimeError(f"OpenList did not return a raw_url for {p}")

        key = self._cache_key(p, meta)
        ext = extract_ext(str(meta.get("name") or p), False)
        local_file = (self.cache_dir / f"{key}{ext}").resolve()
        if not local_file.exists():
            written = self._stream_download(raw_url, local_file, meta.get("download_headers") or {})
        else:
            written = local_file.stat().st_size

        self.catalog.save_doc_cache(p, key, str(local_file), written)
        self.catalog.evict_lru_cache(int(self.cache_cfg.max_gb * 1024 * 1024 * 1024))
        return {
            "pan_path": p,
            "local_path": str(local_file),
            "cache_hit": False,
            "size": written,
            "hash_key": key,
        }

    def fetch_file(
        self,
        pan_path: str,
        dest_dir: Path | None = None,
        via: str = "auto",
        wait: bool = True,
    ) -> dict[str, Any]:
        """Resolve fresh SVIP raw_url and download to dest_dir via aria2c RPC or streaming fallback."""
        p = normalize_pan_path(pan_path)
        target_dir = (dest_dir or self.default_download_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)

        meta = self.openlist.get_file(p)
        if meta.get("is_dir"):
            raise ValueError(f"Path is a directory, not a file: {p}")

        raw_url = str(meta.get("raw_url") or "")
        if not raw_url:
            raise RuntimeError(f"OpenList returned empty raw_url for {p}")

        headers = meta.get("download_headers") or {}
        safe_name = sanitize_windows_filename(str(meta.get("name") or p.rsplit("/", 1)[-1]))
        dest_file = (target_dir / safe_name).resolve()

        # Check if an identical copy is already cached locally -> instant hard/copy hit!
        cached = self.catalog.get_doc_cache(p)
        if cached and cached.get("local_path"):
            lp = Path(str(cached["local_path"]))
            if lp.exists() and lp.stat().st_size == int(meta.get("size") or lp.stat().st_size):
                if lp.resolve() != dest_file:
                    dest_file.write_bytes(lp.read_bytes())
                return {
                    "pan_path": p,
                    "local_path": str(dest_file),
                    "engine": "cache_hit",
                    "status": "complete",
                    "size": dest_file.stat().st_size,
                }

        use_aria2 = via == "aria2"
        if via == "auto":
            use_aria2 = self.aria2.health().get("ok", False)

        if use_aria2:
            gid = self.aria2.add_uri(raw_url, target_dir, safe_name, headers=headers)
            if wait:
                st = self.aria2.wait_for(gid)
                return {
                    "pan_path": p,
                    "local_path": str(dest_file),
                    "engine": "aria2",
                    "gid": gid,
                    "status": st.get("status"),
                    "error_message": st.get("errorMessage", ""),
                    "size": int(st.get("completedLength") or 0),
                }
            return {
                "pan_path": p,
                "local_path": str(dest_file),
                "engine": "aria2",
                "gid": gid,
                "status": "queued",
                "size": int(meta.get("size") or 0),
            }

        written = self._stream_download(raw_url, dest_file, headers=headers)
        return {
            "pan_path": p,
            "local_path": str(dest_file),
            "engine": "direct_httpx",
            "status": "complete",
            "size": written,
        }

    # ---------- Lightweight Document Peek ----------

    def peek_document(self, pan_path: str, max_chars: int = 6000) -> dict[str, Any]:
        """Pull document into LRU cache and extract bounded text preview for AI consumption."""
        p = normalize_pan_path(pan_path)
        cached = self.catalog.get_doc_cache(p)
        if cached and cached.get("preview_text"):
            text = str(cached["preview_text"])
            return {
                "pan_path": p,
                "cache_hit": True,
                "local_path": cached.get("local_path", ""),
                "chars": len(text[:max_chars]),
                "truncated": len(text) > max_chars,
                "preview": text[:max_chars],
            }

        fetched = self.fetch_to_cache(p)
        local_file = Path(fetched["local_path"])
        text = extract_text_preview(local_file, max_chars=max(max_chars, 12000))
        summary = " ".join(text.split())[:300]
        self.catalog.save_doc_cache(
            p,
            fetched["hash_key"],
            str(local_file),
            fetched["size"],
            summary=summary,
            preview_text=text,
        )
        return {
            "pan_path": p,
            "cache_hit": fetched["cache_hit"],
            "local_path": str(local_file),
            "chars": len(text[:max_chars]),
            "truncated": len(text) > max_chars,
            "preview": text[:max_chars],
        }


def extract_text_preview(local_file: Path, max_chars: int = 12000) -> str:
    """Zero-heavy-dependency text extractor for plain text, Markdown, code, PDF, and DOCX."""
    ext = local_file.suffix.lower()

    if ext == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(local_file))
            chunks: list[str] = []
            total = 0
            for idx, page in enumerate(reader.pages):
                if total >= max_chars:
                    break
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    piece = f"--- Page {idx + 1} ---\n{page_text}\n"
                    chunks.append(piece)
                    total += len(piece)
            return "".join(chunks)[:max_chars]
        except Exception as exc:
            return f"[PDF text extraction failed: {exc}]"

    if ext == ".docx":
        try:
            with zipfile.ZipFile(local_file, "r") as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            paras: list[str] = []
            for p_elem in root.iter(f"{ns}p"):
                texts = [t.text for t in p_elem.iter(f"{ns}t") if t.text]
                if texts:
                    paras.append("".join(texts))
                if sum(len(x) for x in paras) >= max_chars:
                    break
            return "\n".join(paras)[:max_chars]
        except Exception as exc:
            return f"[DOCX text extraction failed: {exc}]"

    # Plain text / Markdown / JSON / CSV / Source code
    raw = local_file.read_bytes()[: max_chars * 4]
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc)[:max_chars]
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")[:max_chars]
