"""Zero-download Remote ZIP Central Directory Peek & single-entry HTTP Range extractor.

Reads only the tail ~64KB + Central Directory slice of a remote .zip over HTTP Range
so AI can inspect and extract single files from multi-GB historical Baidu Netdisk archives.
"""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path
from typing import Any

import httpx

EOCD_SIG = b"PK\x05\x06"
ZIP64_LOCATOR_SIG = b"PK\x06\x07"
ZIP64_EOCD_SIG = b"PK\x06\x06"
CD_ENTRY_SIG = b"PK\x01\x02"
LOCAL_HEADER_SIG = b"PK\x03\x04"


class ZipPeekError(RuntimeError):
    """Raised when remote ZIP cannot be parsed via HTTP Range."""


def _decode_zip_filename(raw: bytes, flag_bits: int) -> str:
    if flag_bits & 0x800:
        return raw.decode("utf-8", errors="replace")
    # Historical Windows ZIPs on Baidu Netdisk are overwhelmingly GBK/CP936
    for enc in ("gb18030", "gbk", "utf-8", "cp437"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_zip64_extra(
    extra: bytes,
    uncomp_size: int,
    comp_size: int,
    header_offset: int,
) -> tuple[int, int, int]:
    pos = 0
    end = len(extra)
    while pos + 4 <= end:
        hdr_id, data_size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        if hdr_id == 0x0001 and pos + data_size <= end:
            sub = pos
            if uncomp_size == 0xFFFFFFFF and sub + 8 <= pos + data_size:
                uncomp_size = struct.unpack_from("<Q", extra, sub)[0]
                sub += 8
            if comp_size == 0xFFFFFFFF and sub + 8 <= pos + data_size:
                comp_size = struct.unpack_from("<Q", extra, sub)[0]
                sub += 8
            if header_offset == 0xFFFFFFFF and sub + 8 <= pos + data_size:
                header_offset = struct.unpack_from("<Q", extra, sub)[0]
            break
        pos += data_size
    return uncomp_size, comp_size, header_offset


def _get_remote_size(client: httpx.Client, url: str, headers: dict[str, str], known_size: int = 0) -> int:
    if known_size > 0:
        return known_size
    # Try HEAD first
    try:
        r = client.head(url, headers=headers)
        cl = r.headers.get("content-length")
        if cl and int(cl) > 0:
            return int(cl)
    except Exception:
        pass
    # Fallback to 1-byte Range probe
    r = client.get(url, headers={**headers, "Range": "bytes=0-0"})
    cr = r.headers.get("content-range", "")
    m = re.search(r"/(\d+)$", cr)
    if m:
        return int(m.group(1))
    raise ZipPeekError(f"Could not determine remote ZIP size (status={r.status_code}).")


def _fetch_range(client: httpx.Client, url: str, headers: dict[str, str], start: int, end: int) -> bytes:
    r = client.get(url, headers={**headers, "Range": f"bytes={start}-{end}"})
    if r.status_code not in (200, 206):
        raise ZipPeekError(f"HTTP Range {start}-{end} failed with status {r.status_code}.")
    data = r.content
    if r.status_code == 200 and start > 0:
        # Server ignored Range and sent whole file; slice locally
        return data[start : end + 1]
    return data


def peek_remote_zip(
    url: str,
    headers: dict[str, str] | None = None,
    known_size: int = 0,
    timeout: float = 30.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Read only the ZIP Central Directory via HTTP Range and return all member metadata."""
    hdrs = dict(headers or {})
    owns = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=True)
    bytes_transferred = 0
    try:
        total_size = _get_remote_size(http, url, hdrs, known_size=known_size)
        if total_size < 22:
            raise ZipPeekError("File is too small to be a valid ZIP archive.")

        tail_len = min(total_size, 65557)
        tail_start = total_size - tail_len
        tail = _fetch_range(http, url, hdrs, tail_start, total_size - 1)
        bytes_transferred += len(tail)

        eocd_pos = tail.rfind(EOCD_SIG)
        if eocd_pos < 0 or eocd_pos + 22 > len(tail):
            raise ZipPeekError("ZIP End-of-Central-Directory (EOCD) signature not found.")

        _, _, _, _, cd_size, cd_offset, _ = struct.unpack_from("<HHHHIIH", tail, eocd_pos + 4)

        # Handle ZIP64 if fields are saturated
        if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
            loc_pos = eocd_pos - 20
            if loc_pos >= 0 and tail[loc_pos : loc_pos + 4] == ZIP64_LOCATOR_SIG:
                z64_eocd_offset = struct.unpack_from("<Q", tail, loc_pos + 8)[0]
                z64_hdr = _fetch_range(http, url, hdrs, z64_eocd_offset, z64_eocd_offset + 55)
                bytes_transferred += len(z64_hdr)
                if z64_hdr[:4] != ZIP64_EOCD_SIG:
                    raise ZipPeekError("Invalid ZIP64 EOCD record.")
                cd_size, cd_offset = struct.unpack_from("<QQ", z64_hdr, 40)
            else:
                raise ZipPeekError("ZIP64 archive detected but ZIP64 locator was not found.")

        if cd_size == 0:
            return {
                "total_size": total_size,
                "bytes_transferred": bytes_transferred,
                "entry_count": 0,
                "entries": [],
            }

        # Reuse tail buffer if Central Directory is already contained in it!
        if cd_offset >= tail_start and (cd_offset + cd_size) <= total_size:
            rel = cd_offset - tail_start
            cd_bytes = tail[rel : rel + cd_size]
        else:
            cd_bytes = _fetch_range(http, url, hdrs, cd_offset, cd_offset + cd_size - 1)
            bytes_transferred += len(cd_bytes)

        entries: list[dict[str, Any]] = []
        pos = 0
        cd_len = len(cd_bytes)
        while pos + 46 <= cd_len:
            if cd_bytes[pos : pos + 4] != CD_ENTRY_SIG:
                break
            (
                _ver_made,
                _ver_need,
                flags,
                comp_type,
                _mod_time,
                _mod_date,
                crc32,
                comp_size,
                uncomp_size,
                name_len,
                extra_len,
                comment_len,
                _disk_start,
                _int_attr,
                _ext_attr,
                local_offset,
            ) = struct.unpack_from("<HHHHHHIIIHHHHHII", cd_bytes, pos + 4)
            pos += 46
            raw_name = cd_bytes[pos : pos + name_len]
            pos += name_len
            extra = cd_bytes[pos : pos + extra_len]
            pos += extra_len + comment_len

            if uncomp_size == 0xFFFFFFFF or comp_size == 0xFFFFFFFF or local_offset == 0xFFFFFFFF:
                uncomp_size, comp_size, local_offset = _parse_zip64_extra(
                    extra, uncomp_size, comp_size, local_offset
                )

            inner_path = _decode_zip_filename(raw_name, flags).replace("\\", "/").lstrip("/")
            is_dir = inner_path.endswith("/")
            entries.append(
                {
                    "inner_path": inner_path,
                    "compressed_size": comp_size,
                    "uncompressed_size": uncomp_size,
                    "header_offset": local_offset,
                    "compress_type": comp_type,
                    "crc32": crc32,
                    "is_dir": is_dir,
                }
            )

        return {
            "total_size": total_size,
            "bytes_transferred": bytes_transferred,
            "entry_count": len(entries),
            "entries": entries,
        }
    finally:
        if owns:
            http.close()


def extract_remote_zip_entry(
    url: str,
    entry: dict[str, Any],
    dest_file: Path,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch ONLY a single member's byte slice from a remote ZIP via HTTP Range and extract it."""
    comp_type = int(entry["compress_type"])
    if comp_type not in (0, 8):
        raise ZipPeekError(
            f"Unsupported ZIP compression method {comp_type} (only STORE=0 and DEFLATE=8 are supported for partial extraction)."
        )
    if entry.get("is_dir"):
        raise ZipPeekError("Target ZIP entry is a directory, not a file.")

    hdrs = dict(headers or {})
    owns = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=True)
    try:
        offset = int(entry["header_offset"])
        comp_size = int(entry["compressed_size"])
        expected_crc = int(entry["crc32"])

        # Fetch local file header (30 bytes)
        lfh = _fetch_range(http, url, hdrs, offset, offset + 29)
        if len(lfh) < 30 or lfh[:4] != LOCAL_HEADER_SIG:
            raise ZipPeekError("Invalid ZIP local file header at recorded offset.")

        name_len, extra_len = struct.unpack_from("<HH", lfh, 26)
        data_start = offset + 30 + name_len + extra_len
        if comp_size == 0:
            raw_payload = b""
        else:
            raw_payload = _fetch_range(http, url, hdrs, data_start, data_start + comp_size - 1)

        if comp_type == 0:
            plain = raw_payload
        else:
            plain = zlib.decompress(raw_payload, -zlib.MAX_WBITS)

        actual_crc = zlib.crc32(plain) & 0xFFFFFFFF
        if expected_crc and actual_crc != expected_crc:
            raise ZipPeekError(
                f"CRC32 mismatch for {entry['inner_path']}: expected {expected_crc:#x}, got {actual_crc:#x}"
            )

        dest_file.parent.mkdir(parents=True, exist_ok=True)
        dest_file.write_bytes(plain)
        return {
            "inner_path": entry["inner_path"],
            "local_path": str(dest_file.resolve()),
            "bytes_downloaded": len(lfh) + len(raw_payload),
            "bytes_written": len(plain),
            "crc32_ok": True,
        }
    finally:
        if owns:
            http.close()
