# 数据流、数据库 Schema 与接口契约（Dataflow & Schema）

本文档定义 `bdpan-factory` 内部所有持久化表结构、资产分级规则、外部依赖 API 契约以及暴露给 AI / 上游工作流的 CLI/MCP 数据契约。方便后续用 AI 扩展功能时保持数据结构绝对一致。

---

## 1. 本地 SQLite 数据库 ER 图（`data/catalog.db`）

数据库启用 `PRAGMA journal_mode=WAL` 与 `PRAGMA synchronous=NORMAL`，读写并发安全，单文件备份即可迁移全部索引与历史记录。

```mermaid
erDiagram
    entries ||--o| entries_fts : "rowid 同步全文检索"
    entries ||--o| doc_cache : "按 path 关联本地缓存与摘要"
    entries ||--o{ zip_entries : "archive_path 关联压缩包内部文件"
    zip_entries ||--o| zip_entries_fts : "rowid 同步包内全文检索"
    plans ||--o{ op_log : "plan_id 记录可逆执行轨迹"

    entries {
        int id PK
        text path UK "归一化 POSIX 路径，如 /工作/方案.pdf"
        text parent_path "父目录路径"
        text name "文件名或目录名"
        text ext "小写扩展名，如 .pdf"
        int is_dir "0=文件, 1=目录"
        int size "字节数"
        text modified "ISO 修改时间"
        text hash_md5 "文件 MD5 (用于重复体检与缓存键)"
        text tier "DIR / A_DOC / B_ARCHIVE / C_MEDIA / D_NOISE / OTHER"
        int is_noise "1=噪声 (默认搜索折叠)"
        int deleted "软删除墓碑标记"
        real synced_at "Unix 同步时间戳"
    }

    doc_cache {
        text path PK
        text hash_key "MD5 或路径签名"
        text local_path "cache/<hash>.<ext> 本地扁平路径"
        int size "本地文件大小"
        text summary "300 字摘要 (同步回 entries_fts)"
        text preview_text "最多 12000 字预览正文"
        real last_accessed_at "LRU 淘汰依据"
    }

    zip_entries {
        int id PK
        text archive_path "远程 .zip 路径"
        text inner_path "包内 POSIX 路径"
        int compressed_size "压缩后字节数"
        int uncompressed_size "解压后字节数"
        int header_offset "Local File Header 字节偏移 (供 Range 提取)"
        int compress_type "0=STORE, 8=DEFLATE"
        int crc32 "CRC32 校验值"
    }

    scan_queue {
        text path PK
        int depth "相对起点的深度"
        int priority "优先级 (越小越先扫)"
        text status "pending / done / skipped_excluded / failed"
        text reason "跳过或报错原因"
    }

    plans {
        text plan_id PK
        real created_at
        text status "draft / applied / partial / rolled_back"
        text summary
        text actions_json "校验通过的动作数组 JSON"
    }

    op_log {
        int id PK
        text plan_id FK
        int seq "执行序号 (回滚时倒序)"
        text op_type "move / rename / trash"
        text src_path
        text dst_path
        int reverted "0=未撤销, 1=已撤销"
    }
```

---

## 2. 资产自动分诊规则（`classify_asset`）

每次扫描入库时，`catalog.py` 根据扩展名、路径特征与文件体积自动为每个条目打上 `tier` 和 `is_noise` 标签：

| Tier | 判定规则 | 搜索默认行为 | 预览 / 下载建议 |
| :--- | :--- | :--- | :--- |
| `A_DOC` | `.pdf` / `.md` / `.txt` / Office / `.epub` / 常见代码与配置文本，且 `<= 100MB` | 高优展示 | 走 `pan_peek` 缓存抽文本 |
| `B_ARCHIVE` | `.zip` / `.7z` / `.rar` / `.tar` / `.gz` 等压缩包 | 正常展示 | `.zip` 先走 `peek-zip` 零流量透视 |
| `C_MEDIA` | 音视频、系统镜像 `.iso`、安装包 `.exe`/`.apk`、非相册噪声图片 | 正常展示 | 只用元数据定位，按需 `aria2c` 直下 |
| `D_NOISE` | `.tmp`/`.log`/`.ds_store`、手机备份路径下的 `IMG_*`/`WX_CAMERA_*` 等海量碎片 | **默认过滤折叠**（`include_noise=true` 时才显示） | 建议直接配进 `exclude_paths` 或 `shallow_paths` |
| `DIR` | 文件夹 | 正常展示 | 供骨架导航与浅扫定位 |

---

## 3. 中文混合检索引擎数据流（解决 FTS5 trigram 短词盲区）

SQLite `FTS5 trigram` 对 `>= 3` 字符的子串检索速度极快，但对 1~2 字中文词（如 `合同`、`简历`、`AI`）天然无法生成 3-gram。本项目采用**双路自动路由查询**：

```mermaid
flowchart LR
    Q["用户查询: '2026 架构 合同'"] --> SPLIT["按空格拆词"]
    SPLIT --> LONG["长词 (>=3字): ['2026']"]
    SPLIT --> SHORT["短词 (<3字): ['架构', '合同']"]
    LONG --> FTS["entries_fts MATCH '&quot;2026&quot;' (trigram 索引秒级收窄)"]
    SHORT --> LIKE["SQL LIKE 过滤 name / path / doc_cache.summary"]
    FTS --> JOIN["合并过滤 prefix / ext / tier / is_noise"]
    LIKE --> JOIN
    JOIN --> ZIPQ["同步检索 zip_entries_fts (已透视压缩包内部文件)"]
    ZIPQ --> OUT["统一 JSON 返回: results + zip_hits"]
```

---

## 4. 外部驱动接口契约

### 4.1 OpenList 本地 REST API（`http://127.0.0.1:5244`）

逻辑网盘路径（如 `/工作/a.pdf`）在 `OpenListClient.to_openlist_path()` 中自动拼接 `openlist.mount_path`（默认 `/baidu` -> `/baidu/工作/a.pdf`）。

| 动作 | 端点 | 请求体关键字段 | 响应关键字段 |
| :--- | :--- | :--- | :--- |
| 登录换 Token | `POST /api/auth/login` | `{"username", "password"}` | `data.token`（401 时自动重登） |
| 列表扫描 | `POST /api/fs/list` | `{"path", "page", "per_page": 0, "refresh"}` | `data.content[]`（`name`, `size`, `is_dir`, `modified`, `hash_info.md5`） |
| 现换直链 | `POST /api/fs/get` | `{"path", "refresh"}` | `data.raw_url`, `data.provider`, `data.hash_info`, `data.header` |
| 建目录 | `POST /api/fs/mkdir` | `{"path"}` | `code == 200` |
| 移动 | `POST /api/fs/move` | `{"src_dir", "dst_dir", "names": [...]}` | `code == 200` |
| 重命名 | `POST /api/fs/rename` | `{"path", "name"}` | `code == 200` |

> **SVIP 直链请求头规则**：当 `provider` 包含 `baidu` 或 `raw_url` 命中百度域（或配置了 `baidu_user_agent`），自动附带 `User-Agent: pan.baidu.com`。

### 4.2 aria2c JSON-RPC（`http://127.0.0.1:6800/jsonrpc`）

- 探活：`aria2.getVersion`（不通时 `via="auto"` 自动无缝降级为内置流式 `httpx` 下载）。
- 下发任务：`aria2.addUri`，传入 `[raw_url]` 与选项 `dir`、`out`（经 Windows 文件名清洗）、`split`、`max-connection-per-server`、`continue="true"`、`user-agent="pan.baidu.com"`、`header`。
- 轮询完成：`aria2.tellStatus` 直到 `complete` / `error` / `removed`。

---

## 5. MCP 工具契约总览（`bdx mcp`）

所有 8 个工具均通过 Stdio 传输（兼容 `mcp 2.x` `MCPServer` 与 `mcp 1.x` `FastMCP`），返回结构化 JSON 字典：

| MCP 工具名 | 对应 CLI 命令 | 网络开销 | 写云端 | 核心用途 |
| :--- | :--- | :--- | :--- | :--- |
| `pan_search` | `bdx search --json` | **0** | 否 | 毫秒级搜全盘元数据、文档摘要及已透视 ZIP 内部文件 |
| `pan_scan` | `bdx scan --json` | 低（限速） | 否 | 骨架速览或增量刷新指定目录到本地 SQLite |
| `pan_manage_scope` | `bdx ignore` / `shallow` / `include-only` | **0** | 否 | 查看/增删不扫目录、浅扫限深、白名单，支持清理历史索引 |
| `pan_audit` | `bdx audit --json` | **0** | 否 | 全盘分层统计、Top 目录体积、MD5 重复大文件体检 |
| `pan_peek` | `bdx peek --json` | 极低 | 否 | `.zip` 走 ~64KB Range 看目录；文档进 LRU 缓存抽文本 |
| `pan_fetch` | `bdx fetch --json` | 按需 SVIP | 否 | 下载整文件或 `archive.zip::inner/file` 单文件提取，返回本地路径 |
| `pan_plan_organize` | `bdx plan --json` | **0** | 否 | 按规则或自定义清单生成 Dry-Run 整理计划（强制保护区校验） |
| `pan_apply_or_rollback` | `bdx apply` / `bdx rollback` | 低 | **是** | 执行已审计划（记 `op_log`），或按逆序一键撤销 |
