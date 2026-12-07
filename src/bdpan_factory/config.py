"""Configuration, path utilities, and selective scan / safety policy management."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


def normalize_pan_path(path: str) -> str:
    """Normalize a Baidu Netdisk POSIX path to always start with '/' and have no trailing '/'."""
    if not path:
        return "/"
    cleaned = path.replace("\\", "/").strip()
    cleaned = re.sub(r"/+", "/", cleaned)
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    if len(cleaned) > 1 and cleaned.endswith("/"):
        cleaned = cleaned.rstrip("/")
    return cleaned


def join_pan_path(parent: str, name: str) -> str:
    parent_n = normalize_pan_path(parent)
    child = name.strip().strip("/")
    if not child:
        return parent_n
    if parent_n == "/":
        return f"/{child}"
    return f"{parent_n}/{child}"


def parent_pan_path(path: str) -> str:
    p = normalize_pan_path(path)
    if p == "/":
        return "/"
    idx = p.rfind("/")
    return "/" if idx <= 0 else p[:idx]


def basename_pan_path(path: str) -> str:
    p = normalize_pan_path(path)
    if p == "/":
        return ""
    return p.rsplit("/", 1)[-1]


def is_under_path(path: str, prefix: str) -> bool:
    """Return True if path equals prefix or is nested strictly inside prefix."""
    p = normalize_pan_path(path)
    pre = normalize_pan_path(prefix)
    if pre == "/":
        return True
    return p == pre or p.startswith(pre + "/")


def is_ancestor_path(ancestor: str, target: str) -> bool:
    """Return True if ancestor is a strict parent/ancestor of target."""
    a = normalize_pan_path(ancestor)
    t = normalize_pan_path(target)
    if a == t:
        return False
    if a == "/":
        return True
    return t.startswith(a + "/")


def path_depth(path: str) -> int:
    p = normalize_pan_path(path)
    if p == "/":
        return 0
    return p.count("/")


def glob_match_pan(path: str, pattern: str) -> bool:
    """Match a POSIX netdisk path against glob patterns supporting '**'."""
    p = normalize_pan_path(path)
    pat = pattern.replace("\\", "/").strip()
    if not pat:
        return False
    # Convert glob with ** into a regex
    # Normalize leading slash optionality
    target = p if pat.startswith("/") else p.lstrip("/")
    regex_parts: list[str] = ["^"]
    i = 0
    n = len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if i + 1 < n and pat[i + 1] == "*":
                # Consume optional following '/'
                if i + 2 < n and pat[i + 2] == "/":
                    regex_parts.append("(?:.*/)?")
                    i += 3
                else:
                    regex_parts.append(".*")
                    i += 2
            else:
                regex_parts.append("[^/]*")
                i += 1
        elif c == "?":
            regex_parts.append("[^/]")
            i += 1
        else:
            regex_parts.append(re.escape(c))
            i += 1
    regex_parts.append("$")
    return re.match("".join(regex_parts), target, flags=re.IGNORECASE) is not None


class OpenListConfig(BaseModel):
    base_url: str = "http://127.0.0.1:5244"
    username: str = "admin"
    password: str = ""
    token: str = ""
    mount_path: str = "/baidu"
    timeout_seconds: float = 30.0
    baidu_user_agent: str = "pan.baidu.com"


class Aria2Config(BaseModel):
    rpc_url: str = "http://127.0.0.1:6800/jsonrpc"
    secret: str = ""
    split: int = 8
    max_connection_per_server: int = 8
    default_download_dir: str = "./downloads"


class CacheConfig(BaseModel):
    dir: str = "./cache"
    max_gb: float = 10.0
    peek_max_file_mb: float = 50.0


class ScanPolicy(BaseModel):
    root: str = "/"
    qps: float = 2.0
    default_max_depth: int = 20
    include_only: list[str] = Field(default_factory=list)
    exclude_paths: list[str] = Field(
        default_factory=lambda: [
            "/_AI_Trash",
            "/来自：iPhone",
            "/来自：Android",
            "/来自：小米手机",
            "/来自：华为手机",
        ]
    )
    exclude_names: list[str] = Field(
        default_factory=lambda: [
            "node_modules",
            ".git",
            "__pycache__",
            ".venv",
            "$RECYCLE.BIN",
            "System Volume Information",
            ".DS_Store",
            "Thumbs.db",
        ]
    )
    exclude_globs: list[str] = Field(
        default_factory=lambda: [
            "**/手机备份/**",
            "**/照片备份/**",
            "**/*.tmp",
            "**/*.crdownload",
            "**/*.aria2",
        ]
    )
    shallow_paths: dict[str, int] = Field(
        default_factory=lambda: {
            "/影视": 2,
            "/相册": 1,
        }
    )

    def normalized_excludes(self) -> list[str]:
        return [normalize_pan_path(p) for p in self.exclude_paths if p.strip()]

    def normalized_includes(self) -> list[str]:
        return [normalize_pan_path(p) for p in self.include_only if p.strip()]

    def normalized_shallow(self) -> dict[str, int]:
        return {normalize_pan_path(k): max(0, int(v)) for k, v in self.shallow_paths.items() if k.strip()}

    def is_excluded(self, path: str, name: str | None = None) -> tuple[bool, str | None]:
        """Check whether a path is explicitly excluded by path, name, or glob."""
        p = normalize_pan_path(path)
        n = name if name is not None else basename_pan_path(p)

        for ex in self.normalized_excludes():
            if is_under_path(p, ex):
                return True, f"exclude_path:{ex}"

        if n:
            n_lower = n.lower()
            for ex_name in self.exclude_names:
                if n_lower == ex_name.lower() or fnmatch.fnmatch(n_lower, ex_name.lower()):
                    return True, f"exclude_name:{ex_name}"

        for pat in self.exclude_globs:
            if glob_match_pan(p, pat):
                return True, f"exclude_glob:{pat}"

        return False, None

    def include_decision(self, path: str, is_dir: bool) -> Literal["index", "traverse_only", "skip"]:
        """Evaluate optional include_only whitelist."""
        includes = self.normalized_includes()
        if not includes:
            return "index"
        p = normalize_pan_path(path)
        for inc in includes:
            if is_under_path(p, inc):
                return "index"
        if is_dir:
            for inc in includes:
                if is_ancestor_path(p, inc):
                    return "traverse_only"
        return "skip"

    def shallow_blocks_descend(self, dir_path: str) -> tuple[bool, str | None]:
        """Return True if dir_path has reached or exceeded a shallow_paths relative depth cap."""
        p = normalize_pan_path(dir_path)
        shallow = self.normalized_shallow()
        p_depth = path_depth(p)
        for prefix, max_rel_depth in shallow.items():
            if is_under_path(p, prefix):
                rel_depth = p_depth - path_depth(prefix)
                if rel_depth >= max_rel_depth:
                    return True, f"shallow:{prefix}(max_rel_depth={max_rel_depth})"
        return False, None


class ZonePolicy(BaseModel):
    """Write-protection zones. Frozen ALWAYS overrides active. Default posture is read-only."""

    trash_dir: str = "/_AI_Trash"
    frozen_paths: list[str] = Field(
        default_factory=lambda: [
            "/重要备份",
            "/个人资料",
            "/相册",
        ]
    )
    active_paths: list[str] = Field(
        default_factory=lambda: [
            "/AI_Inbox",
        ]
    )

    def can_write(self, path: str) -> tuple[bool, str]:
        p = normalize_pan_path(path)
        trash = normalize_pan_path(self.trash_dir)
        for frozen in self.frozen_paths:
            f_norm = normalize_pan_path(frozen)
            if is_under_path(p, f_norm):
                return False, f"blocked by frozen_paths ({f_norm})"
        if is_under_path(p, trash):
            return True, "allowed (trash_dir)"
        if not self.active_paths:
            return False, "read-only mode: zones.active_paths is empty"
        for active in self.active_paths:
            a_norm = normalize_pan_path(active)
            if is_under_path(p, a_norm):
                return True, f"allowed by active_paths ({a_norm})"
        return False, f"outside zones.active_paths ({', '.join(self.active_paths)})"


class OrganizeRule(BaseModel):
    name: str
    source_prefix: str = "/AI_Inbox"
    extensions: list[str] = Field(default_factory=list)
    name_regex: str | None = None
    min_size_mb: float | None = None
    max_size_mb: float | None = None
    target_dir: str


class FactoryConfig(BaseModel):
    db_path: str = "./data/catalog.db"
    openlist: OpenListConfig = Field(default_factory=OpenListConfig)
    aria2: Aria2Config = Field(default_factory=Aria2Config)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    scan: ScanPolicy = Field(default_factory=ScanPolicy)
    zones: ZonePolicy = Field(default_factory=ZonePolicy)
    rules: list[OrganizeRule] = Field(
        default_factory=lambda: [
            OrganizeRule(
                name="invoices_pdf",
                source_prefix="/AI_Inbox",
                extensions=[".pdf"],
                name_regex=r"(发票|账单|invoice|receipt)",
                target_dir="/AI_Inbox/财务票据",
            ),
            OrganizeRule(
                name="papers_pdf",
                source_prefix="/AI_Inbox",
                extensions=[".pdf", ".epub"],
                name_regex=r"(论文|paper|arxiv|白皮书|指南)",
                target_dir="/AI_Inbox/阅读文献",
            ),
        ]
    )


STARTER_POLICY_YAML = """# bdpan-factory 配置文件 (Windows 本地全盘百度网盘 AI 小工厂)
# 修改后立即生效；敏感密码也可用环境变量 BDX_OPENLIST_PASSWORD / BDX_OPENLIST_TOKEN / BDX_ARIA2_SECRET 覆盖。

db_path: ./data/catalog.db

openlist:
  base_url: http://127.0.0.1:5244
  username: admin
  password: ""          # 填你的 OpenList 管理员密码，或通过环境变量 BDX_OPENLIST_PASSWORD 传入
  token: ""             # 可选：直接填 OpenList JWT Token
  mount_path: /baidu    # 你在 OpenList 后台挂载百度网盘时的挂载路径（若挂在根目录填 /）
  timeout_seconds: 30
  baidu_user_agent: pan.baidu.com

aria2:
  rpc_url: http://127.0.0.1:6800/jsonrpc
  secret: ""            # 若启动 aria2c 时设置了 --rpc-secret，填在这里
  split: 8              # SVIP 安全并发分片数（建议 8~12，切勿无脑拉高触发风控）
  max_connection_per_server: 8
  default_download_dir: ./downloads

cache:
  dir: ./cache
  max_gb: 10.0          # AI 临时读取文档的本地 LRU 缓存上限
  peek_max_file_mb: 50.0

# ===== 选择性扫描策略（核心防风控 & 过滤脏目录）=====
scan:
  root: /
  qps: 2.0              # 扫描速率上限（次/秒），保护主号不触发 QPS 限流
  default_max_depth: 20

  # 【白名单模式（可选）】留空表示扫全盘；填了目录则只扫这些子树（适合先试跑几个重要目录）
  include_only: []
  #  - /工作资料
  #  - /技术书籍

  # 【彻底不扫的目录】跳过整个子树且不入库；随时可用 `bdx ignore add "/目录"` 增删
  exclude_paths:
    - /_AI_Trash
    - /来自：iPhone
    - /来自：Android
    - /来自：小米手机
    - /来自：华为手机

  # 【任意层级忽略的名称】
  exclude_names:
    - node_modules
    - .git
    - __pycache__
    - .venv
    - $RECYCLE.BIN
    - System Volume Information
    - .DS_Store
    - Thumbs.db

  # 【Glob 通配排除】
  exclude_globs:
    - "**/手机备份/**"
    - "**/照片备份/**"
    - "**/*.tmp"
    - "**/*.crdownload"
    - "**/*.aria2"

  # 【浅扫目录】保留顶层可见性（知道里面有哪些大文件夹），但不钻入底层海量碎片
  # 值表示在该目录下最多继续向下展开几层（0 = 只记录该目录本身，1 = 只看一级子项）
  shallow_paths:
    /影视: 2
    /相册: 1

# ===== 写操作安全保护区（默认只读，防止 AI 误动历史老文件）=====
zones:
  trash_dir: /_AI_Trash   # 删除操作一律改为移动到这里，绝不硬删
  frozen_paths:           # 绝对只读保护区（优先级高于 active_paths）
    - /重要备份
    - /个人资料
    - /相册
  active_paths:           # 只有这里面的目录才允许 AI/规则发起移动与重命名
    - /AI_Inbox

# ===== 确定性整理规则（优先跑规则，0 Token 消耗，且一律先 Dry-Run 预览）=====
rules:
  - name: invoices_pdf
    source_prefix: /AI_Inbox
    extensions: [.pdf]
    name_regex: "(发票|账单|invoice|receipt)"
    target_dir: /AI_Inbox/财务票据
  - name: papers_pdf
    source_prefix: /AI_Inbox
    extensions: [.pdf, .epub]
    name_regex: "(论文|paper|arxiv|白皮书|指南)"
    target_dir: /AI_Inbox/阅读文献
"""


def find_project_root(start: Path | None = None) -> Path:
    """Resolve factory root via BDX_HOME env var, walking up for config/policy.yaml, or CWD."""
    env_home = os.environ.get("BDX_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    cur = (start or Path.cwd()).resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / "config" / "policy.yaml").exists() or (candidate / "pyproject.toml").exists():
            return candidate
    return cur


def default_config_path(root: Path | None = None) -> Path:
    env_cfg = os.environ.get("BDX_CONFIG")
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    return find_project_root(root) / "config" / "policy.yaml"


def resolve_rel_path(base_dir: Path, raw_path: str) -> Path:
    p = Path(raw_path).expanduser()
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()


def init_workspace(root: Path, overwrite: bool = False) -> dict[str, Any]:
    """Create directories and starter config/policy.yaml."""
    root = root.resolve()
    dirs = [root / "config", root / "data", root / "cache", root / "downloads", root / "bin"]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    cfg_path = root / "config" / "policy.yaml"
    created = False
    if overwrite or not cfg_path.exists():
        cfg_path.write_text(STARTER_POLICY_YAML, encoding="utf-8")
        created = True
    return {
        "root": str(root),
        "config_path": str(cfg_path),
        "config_created": created,
        "directories": [str(d) for d in dirs],
    }


def load_config(config_path: Path | None = None) -> tuple[FactoryConfig, Path, Path]:
    """Load FactoryConfig, applying environment overrides. Returns (cfg, cfg_path, project_root)."""
    cfg_path = (config_path or default_config_path()).resolve()
    project_root = cfg_path.parent.parent if cfg_path.parent.name == "config" else cfg_path.parent
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded
    cfg = FactoryConfig.model_validate(raw)

    # Apply secret / runtime env overrides cleanly
    if v := os.environ.get("BDX_OPENLIST_URL"):
        cfg.openlist.base_url = v
    if v := os.environ.get("BDX_OPENLIST_USER"):
        cfg.openlist.username = v
    if v := os.environ.get("BDX_OPENLIST_PASSWORD"):
        cfg.openlist.password = v
    if v := os.environ.get("BDX_OPENLIST_TOKEN"):
        cfg.openlist.token = v
    if v := os.environ.get("BDX_OPENLIST_MOUNT"):
        cfg.openlist.mount_path = normalize_pan_path(v)
    if v := os.environ.get("BDX_ARIA2_URL"):
        cfg.aria2.rpc_url = v
    if v := os.environ.get("BDX_ARIA2_SECRET"):
        cfg.aria2.secret = v

    return cfg, cfg_path, project_root


def save_config(cfg: FactoryConfig, cfg_path: Path) -> None:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    data = cfg.model_dump(mode="python")
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, indent=2)
    cfg_path.write_text(text, encoding="utf-8")
