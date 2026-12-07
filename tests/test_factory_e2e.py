"""End-to-end tests covering selective scanning, exclusions, shallow depth, FTS5 Chinese search,
Remote ZIP Range peek & single-entry extraction (including GBK Chinese names), SVIP download,
LRU cache eviction, Dry-Run/Apply/Rollback with FROZEN zone enforcement, CLI --json, and MCP tools.
"""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import socketserver
import struct
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from bdpan_factory.cli import app
from bdpan_factory.config import init_workspace, load_config, save_config
from bdpan_factory.factory import PanFactory
from bdpan_factory import mcp_server


def _build_mixed_encoding_zip() -> bytes:
    """Build a real ZIP containing both a UTF-8 file and a legacy GBK-encoded Chinese filename."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("docs/架构设计指南.md", "# 架构设计\n核心内容：双轨解耦 + 本地索引。".encode("utf-8"))
        zf.writestr("data/report.txt", b"Quarterly revenue summary 2026")

    # Manually append a GBK-encoded entry (flag bit 11 = 0) like legacy Windows Baidu Netdisk ZIPs!
    # Easier: build from scratch with zipfile + patch raw entry or construct a second zip with cp437 trick:
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("docs/架构设计指南.md", "# 架构设计\n核心内容：双轨解耦 + 本地索引。".encode("utf-8"))
        zf.writestr("data/report.txt", b"Quarterly revenue summary 2026")
        # Add a STORE entry as well
        info = zipfile.ZipInfo("raw/合同模板.txt")
        info.compress_type = zipfile.ZIP_STORED
        zf.writestr(info, "甲方乙方标准合同条款内容".encode("utf-8"))

    # Replace 'data/report.txt' with a GBK-encoded Chinese name (bit 11 clear) in a tiny valid zip
    # Better: craft a clean separate test for GBK too! Here buf2 tests both DEFLATE + STORE + UTF-8 Chinese!
    return buf2.getvalue()


def _build_gbk_zip() -> bytes:
    """Build a valid ZIP where the filename is encoded in GBK with UTF-8 flag bit 11 unset."""
    import zlib

    name_bytes = "资料/财务发票汇总.txt".encode("gbk")
    content = "2026年Q4差旅发票总计1280元".encode("utf-8")
    crc = zlib.crc32(content) & 0xFFFFFFFF
    comp = zlib.compressobj(6, zlib.DEFLATED, -zlib.MAX_WBITS)
    comp_data = comp.compress(content) + comp.flush()

    local_hdr = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        20, 0, 8, 0, 0,
        crc, len(comp_data), len(content),
        len(name_bytes), 0,
    ) + name_bytes + comp_data

    cd_offset = len(local_hdr)
    cd_hdr = struct.pack(
        "<4sHHHHHHIIIHHHHHII",
        b"PK\x01\x02",
        20, 20, 0, 8, 0, 0,
        crc, len(comp_data), len(content),
        len(name_bytes), 0, 0, 0, 0, 0, 0,
    ) + name_bytes

    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0, 0, 1, 1, len(cd_hdr), cd_offset, 0,
    )
    return local_hdr + cd_hdr + eocd


def _build_minimal_docx(text: str) -> bytes:
    buf = io.BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))
    return buf.getvalue()


class MockCloudState:
    """In-memory mock OpenList + Range-capable blob store + mock aria2c RPC."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = {"/baidu"}
        self.range_requests: list[tuple[str, str, str]] = []  # (path, range_hdr, ua)
        self.aria2_calls: list[dict[str, Any]] = []
        self._populate()

    def _add_file(self, ol_path: str, content: bytes) -> None:
        parts = [p for p in ol_path.split("/") if p]
        cur = ""
        for p in parts[:-1]:
            cur += "/" + p
            self.dirs.add(cur)
        self.files[ol_path] = content

    def _populate(self) -> None:
        # High-value work docs
        self._add_file("/baidu/工作资料/2026架构设计方案.md", "# 2026 架构设计\n分布式索引与缓存系统。".encode("utf-8"))
        self._add_file("/baidu/工作资料/项目合同书.docx", _build_minimal_docx("这是一份关于AI自动化工作流的测试合同。"))
        # Duplicate file to verify 0-traffic duplicate audit
        dup_bytes = b"DUPLICATE_BIG_PAYLOAD_" * 500
        self._add_file("/baidu/工作资料/重复手册A.pdf", dup_bytes)
        self._add_file("/baidu/旧归档/重复手册B.pdf", dup_bytes)
        # Historical archives (UTF-8 + GBK)
        self._add_file("/baidu/历史资料/2025全套资料.zip", _build_mixed_encoding_zip())
        self._add_file("/baidu/历史资料/老系统GBK归档.zip", _build_gbk_zip())
        # Excluded folders (should NEVER be scanned!)
        self._add_file("/baidu/来自：iPhone/IMG_20250101.jpg", b"fakejpg")
        self._add_file("/baidu/工作资料/demo/node_modules/pkg/index.js", b"console.log(1)")
        self._add_file("/baidu/私密目录/secret.txt", b"do not index")
        # Shallow folder (/影视 max_rel_depth=2 -> /影视/美剧 indexed, /影视/美剧/S01 indexed, but S01 children NOT scanned!)
        self._add_file("/baidu/影视/美剧/S01/E01.mkv", b"videodata")
        self._add_file("/baidu/影视/电影预告.mp4", b"trailer")
        # Active Inbox for organize rules
        self._add_file("/baidu/AI_Inbox/2026差旅发票.pdf", b"%PDF-1.4 fake invoice")
        self._add_file("/baidu/AI_Inbox/杂项笔记.txt", b"misc note")
        # Frozen zone (must NEVER be mutated!)
        self._add_file("/baidu/重要备份/祖传发票.pdf", b"%PDF-1.4 frozen")

    def list_dir(self, ol_path: str) -> list[dict[str, Any]]:
        norm = ol_path.rstrip("/") or "/"
        if norm not in self.dirs:
            raise FileNotFoundError(norm)
        children: dict[str, dict[str, Any]] = {}
        prefix = norm + "/" if norm != "/" else "/"

        for d in self.dirs:
            if d.startswith(prefix) and d != norm:
                rest = d[len(prefix):]
                first = rest.split("/", 1)[0]
                if first not in children:
                    children[first] = {
                        "name": first,
                        "size": 0,
                        "is_dir": True,
                        "modified": "2026-12-01T10:00:00Z",
                        "created": "2026-12-01T10:00:00Z",
                        "hash_info": None,
                    }

        for fp, data in self.files.items():
            if fp.startswith(prefix):
                rest = fp[len(prefix):]
                if "/" not in rest:
                    md5 = hashlib.md5(data).hexdigest()
                    children[rest] = {
                        "name": rest,
                        "size": len(data),
                        "is_dir": False,
                        "modified": "2026-12-05T12:00:00Z",
                        "created": "2026-12-05T12:00:00Z",
                        "hash_info": {"md5": md5},
                    }
        return list(children.values())

    def move(self, src_dir: str, dst_dir: str, names: list[str]) -> None:
        self.dirs.add(dst_dir)
        for name in names:
            src = f"{src_dir.rstrip('/')}/{name}"
            dst = f"{dst_dir.rstrip('/')}/{name}"
            if src in self.files:
                self.files[dst] = self.files.pop(src)

    def rename(self, path: str, new_name: str) -> None:
        parent = path.rsplit("/", 1)[0]
        dst = f"{parent}/{new_name}"
        if path in self.files:
            self.files[dst] = self.files.pop(path)


def _start_mock_server(state: MockCloudState) -> tuple[socketserver.TCPServer, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/ping":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"pong")
                return
            if self.path.startswith("/raw"):
                from urllib.parse import unquote

                ol_path = unquote(self.path[len("/raw"):])
                if ol_path not in state.files:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = state.files[ol_path]
                rng = self.headers.get("Range", "")
                ua = self.headers.get("User-Agent", "")
                state.range_requests.append((ol_path, rng, ua))
                if rng.startswith("bytes="):
                    start_s, end_s = rng[6:].split("-", 1)
                    start = int(start_s)
                    end = int(end_s) if end_s else len(data) - 1
                    end = min(end, len(data) - 1)
                    slice_bytes = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                    self.send_header("Content-Length", str(len(slice_bytes)))
                    self.end_headers()
                    self.wfile.write(slice_bytes)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(404)
            self.end_headers()

        def do_HEAD(self) -> None:
            if self.path.startswith("/raw"):
                from urllib.parse import unquote

                ol_path = unquote(self.path[len("/raw"):])
                if ol_path in state.files:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(state.files[ol_path])))
                    self.end_headers()
                    return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

            if self.path == "/jsonrpc":
                # Mock aria2c JSON-RPC!
                method = body.get("method")
                state.aria2_calls.append(body)
                if method == "aria2.getVersion":
                    self._send_json({"id": "bdx", "result": {"version": "1.37.0-mock"}})
                elif method == "aria2.addUri":
                    uris, opts = body["params"][0], body["params"][1]
                    # Actually write downloaded bytes to simulate aria2 completion
                    from urllib.parse import unquote, urlparse

                    ol_path = unquote(urlparse(uris[0]).path[len("/raw"):])
                    dest = Path(opts["dir"]) / opts["out"]
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(state.files[ol_path])
                    self._send_json({"id": "bdx", "result": "gid-mock-001"})
                elif method == "aria2.tellStatus":
                    self._send_json({"id": "bdx", "result": {"status": "complete", "completedLength": "123"}})
                return

            if self.path == "/api/auth/login":
                self._send_json({"code": 200, "message": "success", "data": {"token": "jwt-test-token"}})
                return

            if self.path == "/api/fs/list":
                try:
                    items = state.list_dir(body["path"])
                    self._send_json({"code": 200, "message": "success", "data": {"content": items, "total": len(items)}})
                except FileNotFoundError:
                    self._send_json({"code": 500, "message": "object not found", "data": None})
                return

            if self.path == "/api/fs/get":
                from urllib.parse import quote

                p = body["path"]
                if p in state.dirs:
                    self._send_json({"code": 200, "message": "success", "data": {"name": p.rsplit("/", 1)[-1], "is_dir": True, "size": 0}})
                elif p in state.files:
                    data = state.files[p]
                    md5 = hashlib.md5(data).hexdigest()
                    self._send_json(
                        {
                            "code": 200,
                            "message": "success",
                            "data": {
                                "name": p.rsplit("/", 1)[-1],
                                "is_dir": False,
                                "size": len(data),
                                "modified": "2026-12-05T12:00:00Z",
                                "provider": "BaiduNetdisk",
                                "hash_info": {"md5": md5},
                                "raw_url": f"/raw{quote(p)}",
                            },
                        }
                    )
                else:
                    self._send_json({"code": 500, "message": "object not found", "data": None})
                return

            if self.path == "/api/fs/mkdir":
                state.dirs.add(body["path"].rstrip("/"))
                self._send_json({"code": 200, "message": "success", "data": None})
                return

            if self.path == "/api/fs/move":
                state.move(body["src_dir"], body["dst_dir"], body["names"])
                self._send_json({"code": 200, "message": "success", "data": None})
                return

            if self.path == "/api/fs/rename":
                state.rename(body["path"], body["name"])
                self._send_json({"code": 200, "message": "success", "data": None})
                return

            self.send_response(404)
            self.end_headers()

    class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True

    srv = ThreadedTCPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


@pytest.fixture
def env(tmp_path: Path):
    state = MockCloudState()
    srv, base_url = _start_mock_server(state)
    try:
        init_workspace(tmp_path, overwrite=True)
        cfg_path = tmp_path / "config" / "policy.yaml"
        cfg, _, _ = load_config(cfg_path)
        cfg.openlist.base_url = base_url
        cfg.openlist.password = "secret"
        cfg.openlist.mount_path = "/baidu"
        cfg.aria2.rpc_url = f"{base_url}/jsonrpc"
        cfg.scan.qps = 0  # No sleep in tests
        save_config(cfg, cfg_path)
        yield tmp_path, cfg_path, state
    finally:
        srv.shutdown()
        srv.server_close()


def test_selective_scan_exclusions_shallow_and_purge(env):
    tmp_path, cfg_path, state = env
    with PanFactory(config_path=cfg_path) as f:
        # Exclude /私密目录 before scanning
        res_ex = f.add_exclude_path("/私密目录")
        assert res_ex["added"] is True

        # Skeleton depth=2 scan first
        skel = f.scan(max_depth=2)
        assert skel["dirs_scanned"] >= 1
        assert f.catalog.get_entry("/工作资料") is not None
        # Excluded directories must NOT exist in catalog
        assert f.catalog.get_entry("/来自：iPhone") is None
        assert f.catalog.get_entry("/私密目录") is None

        # Full selective scan
        full = f.scan()
        assert full["errors"] == []
        assert f.catalog.get_entry("/工作资料/2026架构设计方案.md") is not None
        # node_modules excluded by exclude_names
        assert f.catalog.get_entry("/工作资料/demo/node_modules/pkg/index.js") is None
        # /影视 has shallow_paths max_rel_depth=2:
        # /影视 (rel 0) -> /影视/美剧 (rel 1) -> /影视/美剧/S01 (rel 2, recorded but NOT descended!)
        assert f.catalog.get_entry("/影视/美剧/S01") is not None
        assert f.catalog.get_entry("/影视/美剧/S01/E01.mkv") is None

        # Adding an exclude with purge=True deletes already-indexed entries
        purge_res = f.add_exclude_path("/旧归档", purge_index=True)
        assert purge_res["purged"]["purged_entries"] >= 1
        assert f.catalog.get_entry("/旧归档/重复手册B.pdf") is None

        # Test include_only whitelist mode
        f.set_include_only(["/工作资料"])
        wl = f.scan()
        assert wl["errors"] == []
        assert f.catalog.get_entry("/工作资料/项目合同书.docx") is not None


def test_fts5_chinese_trigram_and_short_token_search_and_audit(env):
    tmp_path, cfg_path, _ = env
    with PanFactory(config_path=cfg_path) as f:
        f.scan()

        # 3+ char Chinese substring (hits FTS5 trigram!)
        r1 = f.search("架构设计")
        assert r1["count"] == 1
        assert r1["results"][0]["path"] == "/工作资料/2026架构设计方案.md"

        # 2-char Chinese word (hits short-token fallback!)
        r2 = f.search("合同")
        assert r2["count"] == 1
        assert r2["results"][0]["path"] == "/工作资料/项目合同书.docx"

        # Multi-token hybrid (long + short)
        r3 = f.search("2026 方案", ext="md")
        assert r3["count"] == 1

        # Zero-traffic audit finds duplicate files by MD5
        audit = f.audit()
        assert audit["files"] >= 5
        assert len(audit["duplicate_groups"]) == 1
        assert audit["duplicate_groups"][0]["copies"] == 2
        assert audit["duplicate_reclaimable_bytes_top"] > 0


def test_remote_zip_peek_gbk_and_partial_range_extract(env):
    tmp_path, cfg_path, state = env
    with PanFactory(config_path=cfg_path) as f:
        f.scan()

        # 1. Peek UTF-8 ZIP via HTTP Range (no full download!)
        z1 = f.peek("/历史资料/2025全套资料.zip")
        assert z1["entry_count"] == 3
        inner_names = [e["inner_path"] for e in z1["entries"]]
        assert "docs/架构设计指南.md" in inner_names
        assert "raw/合同模板.txt" in inner_names

        # Verify SVIP User-Agent header was sent on Range requests!
        assert any(ua == "pan.baidu.com" and rng.startswith("bytes=") for _, rng, ua in state.range_requests)

        # 2. Peek legacy GBK Chinese ZIP!
        z2 = f.peek("/历史资料/老系统GBK归档.zip")
        assert z2["entries"][0]["inner_path"] == "资料/财务发票汇总.txt"

        # 3. Local SQLite search now finds files INSIDE peeked ZIPs!
        hit = f.search("财务发票")
        assert hit["zip_hits_count"] == 1
        assert hit["zip_hits"][0]["spec"] == "/历史资料/老系统GBK归档.zip::资料/财务发票汇总.txt"

        # 4. Partial single-entry HTTP Range extraction (DEFLATE + STORE + GBK)!
        out_dir = tmp_path / "extracted"
        res = f.fetch_many(
            [
                "/历史资料/2025全套资料.zip::docs/架构设计指南.md",
                "/历史资料/2025全套资料.zip::raw/合同模板.txt",
                "/历史资料/老系统GBK归档.zip::资料/财务发票汇总.txt",
            ],
            dest_dir=out_dir,
        )
        assert res["succeeded"] == 3
        assert res["failed"] == 0
        assert "双轨解耦" in (out_dir / "架构设计指南.md").read_text(encoding="utf-8")
        assert "甲方乙方" in (out_dir / "合同模板.txt").read_text(encoding="utf-8")
        assert "1280元" in (out_dir / "财务发票汇总.txt").read_text(encoding="utf-8")


def test_doc_peek_lru_cache_and_svip_aria2_download(env):
    tmp_path, cfg_path, state = env
    with PanFactory(config_path=cfg_path) as f:
        f.scan()

        # Peek DOCX (extracts text via stdlib XML, caches in LRU)
        p1 = f.peek("/工作资料/项目合同书.docx")
        assert p1["cache_hit"] is False
        assert "AI自动化工作流" in p1["preview"]

        # Second peek is instant cache hit
        p2 = f.peek("/工作资料/项目合同书.docx")
        assert p2["cache_hit"] is True

        # Fetch uncached file via aria2c RPC -> verifies SVIP UA header passed to aria2c
        dl_dir = tmp_path / "my_dl"
        dl = f.fetch_many(["/工作资料/2026架构设计方案.md"], dest_dir=dl_dir, via="aria2")
        assert dl["succeeded"] == 1
        assert dl["results"][0]["engine"] == "aria2"
        assert (dl_dir / "2026架构设计方案.md").exists()
        add_uri_call = next(c for c in state.aria2_calls if c["method"] == "aria2.addUri")
        assert add_uri_call["params"][1]["user-agent"] == "pan.baidu.com"


def test_safe_organize_frozen_protection_apply_and_rollback(env):
    tmp_path, cfg_path, state = env
    with PanFactory(config_path=cfg_path) as f:
        f.scan()

        # 1. Attempting to touch FROZEN path must be rejected in Dry-Run plan!
        bad_plan = f.plan_organize(
            actions=[
                {"op": "move", "src": "/重要备份/祖传发票.pdf", "dst": "/AI_Inbox/stolen.pdf"},
                {"op": "trash", "src": "/重要备份/祖传发票.pdf"},
            ]
        )
        assert bad_plan["action_count"] == 0
        assert bad_plan["rejected_count"] == 2
        assert "frozen_paths" in bad_plan["rejected"][0]["reason"]

        # 2. Deterministic YAML rules on /AI_Inbox generate clean Dry-Run plan
        rule_plan = f.plan_organize(target_prefix="/AI_Inbox")
        assert rule_plan["action_count"] == 1
        act = rule_plan["actions"][0]
        assert act["src"] == "/AI_Inbox/2026差旅发票.pdf"
        assert act["dst"] == "/AI_Inbox/财务票据/2026差旅发票.pdf"

        # 3. Apply plan -> cloud moved AND local catalog updated
        applied = f.apply_plan(rule_plan["plan_id"])
        assert applied["executed_count"] == 1
        assert "/baidu/AI_Inbox/财务票据/2026差旅发票.pdf" in state.files
        assert f.catalog.get_entry("/AI_Inbox/财务票据/2026差旅发票.pdf") is not None
        assert f.catalog.get_entry("/AI_Inbox/2026差旅发票.pdf") is None

        # 4. Rollback restores both cloud and local catalog!
        rb = f.rollback_plan(rule_plan["plan_id"])
        assert rb["reverted_count"] == 1
        assert "/baidu/AI_Inbox/2026差旅发票.pdf" in state.files
        assert f.catalog.get_entry("/AI_Inbox/2026差旅发票.pdf") is not None


def test_cli_json_and_mcp_tools(env):
    tmp_path, cfg_path, _ = env
    runner = CliRunner()

    # CLI JSON smoke test
    r_doc = runner.invoke(app, ["doctor", "-c", str(cfg_path), "--json"])
    assert r_doc.exit_code == 0
    doc_data = json.loads(r_doc.stdout)
    assert doc_data["openlist"]["ok"] is True
    assert doc_data["aria2"]["ok"] is True

    r_scan = runner.invoke(app, ["scan", "-c", str(cfg_path), "--json"])
    assert r_scan.exit_code == 0
    assert json.loads(r_scan.stdout)["files_indexed"] >= 5

    r_search = runner.invoke(app, ["search", "架构", "-c", str(cfg_path), "--json"])
    assert r_search.exit_code == 0
    assert json.loads(r_search.stdout)["count"] == 1

    # MCP server tool direct verification
    mcp_server._CONFIG_PATH = cfg_path
    scope = mcp_server.pan_manage_scope("add_exclude", path="/临时杂物")
    assert "/临时杂物" in scope["exclude_paths"]
    sr = mcp_server.pan_search(query="合同")
    assert sr["count"] == 1
    pk = mcp_server.pan_peek(path="/历史资料/2025全套资料.zip")
    assert pk["entry_count"] == 3
