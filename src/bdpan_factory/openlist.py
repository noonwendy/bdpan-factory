"""OpenList (AList v3/v4 compatible) local REST API driver for full-disk Baidu Netdisk."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import httpx

from .config import OpenListConfig, normalize_pan_path, parent_pan_path


class OpenListError(RuntimeError):
    """Raised when OpenList returns a non-200 API response or network error."""


class OpenListClient:
    """Client for local OpenList server handling auth, mount_path mapping, and SVIP raw_url resolution."""

    def __init__(self, cfg: OpenListConfig, client: httpx.Client | None = None) -> None:
        self.cfg = cfg
        self.base_url = cfg.base_url.rstrip("/")
        self.mount_path = normalize_pan_path(cfg.mount_path)
        self._token: str = cfg.token.strip()
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(cfg.timeout_seconds),
            follow_redirects=True,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> OpenListClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    # ---------- Path Mapping ----------

    def to_openlist_path(self, pan_path: str) -> str:
        """Map logical Baidu Netdisk path ('/工作/a.pdf') -> OpenList path ('/baidu/工作/a.pdf')."""
        p = normalize_pan_path(pan_path)
        if self.mount_path == "/":
            return p
        if p == "/":
            return self.mount_path
        return f"{self.mount_path}{p}"

    def from_openlist_path(self, ol_path: str) -> str:
        p = normalize_pan_path(ol_path)
        if self.mount_path == "/":
            return p
        if p == self.mount_path:
            return "/"
        if p.startswith(self.mount_path + "/"):
            return p[len(self.mount_path):]
        return p

    # ---------- Auth & Core HTTP ----------

    def login(self) -> str:
        if not self.cfg.username:
            raise OpenListError("OpenList username is empty; configure openlist.username or token.")
        resp = self._client.post(
            "/api/auth/login",
            json={"username": self.cfg.username, "password": self.cfg.password},
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 200:
            raise OpenListError(f"OpenList login failed: {payload.get('message')}")
        token = str((payload.get("data") or {}).get("token") or "")
        if not token:
            raise OpenListError("OpenList login succeeded but returned empty token.")
        self._token = token
        return token

    def _ensure_token(self) -> str:
        if not self._token and self.cfg.password:
            return self.login()
        return self._token

    def _post(self, endpoint: str, body: dict[str, Any], retry_auth: bool = True) -> dict[str, Any]:
        token = self._ensure_token()
        headers = {"Authorization": token} if token else {}
        resp = self._client.post(endpoint, json=body, headers=headers)
        if resp.status_code == 401 and retry_auth and self.cfg.password:
            self.login()
            return self._post(endpoint, body, retry_auth=False)
        resp.raise_for_status()
        payload = resp.json()
        code = payload.get("code")
        if code == 401 and retry_auth and self.cfg.password:
            self.login()
            return self._post(endpoint, body, retry_auth=False)
        if code != 200:
            raise OpenListError(
                f"OpenList {endpoint} failed (code={code}): {payload.get('message')}"
            )
        return payload

    # ---------- Health ----------

    def health(self) -> dict[str, Any]:
        try:
            r = self._client.get("/ping")
            ping_ok = r.status_code == 200
        except Exception as exc:
            return {"ok": False, "base_url": self.base_url, "error": str(exc)}

        auth_ok = False
        auth_error = ""
        try:
            self._ensure_token()
            # Probe mount root cheaply
            self.list_dir("/", refresh=False)
            auth_ok = True
        except Exception as exc:
            auth_error = str(exc)

        return {
            "ok": ping_ok and auth_ok,
            "ping_ok": ping_ok,
            "auth_and_mount_ok": auth_ok,
            "base_url": self.base_url,
            "mount_path": self.mount_path,
            "error": auth_error,
        }

    # ---------- Filesystem API ----------

    def list_dir(self, pan_path: str, refresh: bool = False) -> list[dict[str, Any]]:
        ol_path = self.to_openlist_path(pan_path)
        page = 1
        collected: list[dict[str, Any]] = []
        while True:
            payload = self._post(
                "/api/fs/list",
                {
                    "path": ol_path,
                    "password": "",
                    "page": page,
                    "per_page": 0,
                    "refresh": refresh if page == 1 else False,
                },
            )
            data = payload.get("data") or {}
            content = data.get("content") or []
            collected.extend(content)
            total = int(data.get("total") or len(collected))
            if not content or len(collected) >= total:
                break
            page += 1
        return collected

    def get_file(self, pan_path: str, refresh: bool = False) -> dict[str, Any]:
        ol_path = self.to_openlist_path(pan_path)
        payload = self._post(
            "/api/fs/get",
            {"path": ol_path, "password": "", "refresh": refresh},
        )
        data = dict(payload.get("data") or {})
        raw_url = str(data.get("raw_url") or "")
        if raw_url and raw_url.startswith("/"):
            raw_url = urljoin(self.base_url + "/", raw_url.lstrip("/"))
        data["raw_url"] = raw_url
        data["pan_path"] = normalize_pan_path(pan_path)
        data["download_headers"] = self.build_download_headers(raw_url, data)
        return data

    def build_download_headers(
        self,
        raw_url: str,
        file_meta: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """Build required HTTP headers for SVIP Baidu Netdisk direct downloads."""
        headers: dict[str, str] = {}
        meta = file_meta or {}
        # OpenList may supply explicit headers in some drivers
        if isinstance(meta.get("header"), dict):
            for k, v in meta["header"].items():
                headers[str(k)] = str(v)

        provider = str(meta.get("provider") or "").lower()
        url_l = raw_url.lower()
        is_baidu = (
            "baidu" in provider
            or "baidupcs" in url_l
            or "pan.baidu.com" in url_l
            or "d.pcs.baidu.com" in url_l
        )
        if is_baidu or self.cfg.baidu_user_agent:
            headers.setdefault("User-Agent", self.cfg.baidu_user_agent or "pan.baidu.com")
        return headers

    def mkdir(self, pan_path: str) -> None:
        ol_path = self.to_openlist_path(pan_path)
        self._post("/api/fs/mkdir", {"path": ol_path})

    def ensure_dir(self, pan_path: str) -> None:
        """Recursively create directories if they do not exist."""
        target = normalize_pan_path(pan_path)
        if target == "/":
            return
        parts = [p for p in target.split("/") if p]
        cur = ""
        for part in parts:
            cur = f"{cur}/{part}"
            try:
                self.get_file(cur)
            except OpenListError:
                try:
                    self.mkdir(cur)
                except OpenListError:
                    # Ignore race / already-exists
                    pass

    def move(self, src_dir: str, dst_dir: str, names: list[str]) -> None:
        self._post(
            "/api/fs/move",
            {
                "src_dir": self.to_openlist_path(src_dir),
                "dst_dir": self.to_openlist_path(dst_dir),
                "names": names,
            },
        )

    def rename(self, pan_path: str, new_name: str) -> None:
        self._post(
            "/api/fs/rename",
            {
                "path": self.to_openlist_path(pan_path),
                "name": new_name,
            },
        )

    def move_single(self, src_path: str, dst_path: str) -> None:
        """Move and/or rename a single item from src_path to dst_path."""
        src = normalize_pan_path(src_path)
        dst = normalize_pan_path(dst_path)
        if src == dst:
            return
        src_parent = parent_pan_path(src)
        dst_parent = parent_pan_path(dst)
        src_name = src.rsplit("/", 1)[-1]
        dst_name = dst.rsplit("/", 1)[-1]

        self.ensure_dir(dst_parent)

        if src_parent == dst_parent:
            self.rename(src, dst_name)
        elif src_name == dst_name:
            self.move(src_parent, dst_parent, [src_name])
        else:
            # Move first, then rename at destination
            self.move(src_parent, dst_parent, [src_name])
            moved_path = f"{dst_parent}/{src_name}" if dst_parent != "/" else f"/{src_name}"
            self.rename(moved_path, dst_name)
