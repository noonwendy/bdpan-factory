# 系统架构设计（Architecture）

`bdpan-factory` 的定位是一个**嵌入个人 AI 自动化工作流的“百度网盘本地微工厂”**，专为 **Windows 本地 + 全盘历史混合文件 + SVIP 会员** 场景设计。

---

## 1. 核心架构思想：控制面与数据面彻底解耦

传统网盘 MCP/脚本最大的问题是让 AI 直接高频请求云端 API，导致检索慢、易撞 429 风控、大文件无法按需预览、以及误操作风险高。本项目的核心设计围绕 5 条原则展开：

1. **控制面本地化（毫秒级 & 零云端调用）**：目录检索、全盘体检、重复文件分析、整理规则预演全部在本地 SQLite WAL 数据库完成，不触碰网络。
2. **数据面按需化（SVIP 满速 & 最小流量）**：仅在真正需要阅读文档或下载目标文件时，才向 OpenList 实时换取新鲜 `raw_url`（避免直链 8 小时过期），并附加 `User-Agent: pan.baidu.com` 推送给 `aria2c` 满速队列或 HTTP Range 局部读取。
3. **选择性扫描优先（先排除，再慢扫）**：全盘历史文件极杂，通过 `exclude_paths` / `shallow_paths` / `exclude_names` / `exclude_globs` / `include_only` + 令牌桶限速 + SQLite 断点续扫队列保护主账号。
4. **CLI-First，MCP 为薄壳**：核心业务逻辑收敛在单门面 `PanFactory`，CLI（全命令 `--json`）和 MCP Server 零逻辑重复，同时服务自动化脚本与对话式 AI Agent。
5. **默认只读 + 双阶段变更**：所有云端写操作受 `FROZEN`/`ACTIVE` 保护区约束，强制 `plan (Dry-Run)` -> `apply` -> `rollback`，删除统一转为软移动至 `/_AI_Trash/日期/`。

---

## 2. 总体系统架构图

```mermaid
flowchart TD
    subgraph UP["上游调用方 (AI & 自动化工作流)"]
        AGENT["AI 客户端 (Cursor / Antigravity / Claude Code / Codex)"]
        FLOW["自动化脚本 (PowerShell / Python / n8n / 定时任务)"]
    end

    subgraph ENTRY["统一入口层"]
        MCP["mcp_server.py (Stdio MCP, 8 个高内聚工具)"]
        CLI["cli.py (bdx CLI, 全命令支持 --json)"]
    end

    FACADE["factory.py (PanFactory 统一门面)"]

    subgraph CTRL["控制面 (本地极速 · 零网络请求)"]
        POLICY["config.py (扫描策略 / 保护区 / YAML 规则)"]
        CAT["catalog.py (SQLite WAL + FTS5 trigram + 资产分层 + 体检)"]
        ORG["organizer.py (规则引擎 / Dry-Run 计划 / 回滚日志)"]
    end

    subgraph DATA["数据面 (按需拉取 · 限速防风控)"]
        SCAN["scanner.py (令牌桶限速 + BFS 断点续扫)"]
        ZIP["zip_peek.py (HTTP Range 64KB 透视 + 单文件局部提取)"]
        DL["downloader.py (aria2c RPC / httpx 回退 + MD5 LRU 缓存 + 文档解析)"]
        OL["openlist.py (OpenList REST 驱动 + JWT 自动续期 + 挂载路径映射)"]
    end

    subgraph WIN["Windows 本地原生运行时 (仅绑定 127.0.0.1)"]
        DB[("data/catalog.db")]
        CACHE[("cache/ (MD5 扁平 LRU 缓存)")]
        OLEXE["bin/openlist.exe (127.0.0.1:5244)"]
        A2EXE["bin/aria2c.exe (127.0.0.1:6800)"]
    end

    CLOUD(("百度网盘全盘 + SVIP 通道"))

    AGENT -->|MCP Stdio| MCP
    FLOW -->|Shell JSON| CLI
    MCP --> FACADE
    CLI --> FACADE

    FACADE --> POLICY
    FACADE --> CAT
    FACADE --> ORG
    FACADE --> SCAN
    FACADE --> ZIP
    FACADE --> DL

    CAT <--> DB
    ORG --> CAT
    ORG --> OL
    SCAN --> CAT
    SCAN --> OL
    ZIP --> OL
    DL --> OL
    DL --> A2EXE
    DL <--> CACHE

    OL -->|HTTP REST| OLEXE
    OLEXE -->|Official OAuth Refresh Token| CLOUD
    A2EXE -->|SVIP 直链 + UA: pan.baidu.com| CLOUD
    ZIP -->|HTTP Range + UA: pan.baidu.com| CLOUD
```

---

## 3. 选择性扫描与防风控流程

首次面对几十万级历史全盘文件时，通过“**2 层骨架速览 -> 拉黑/浅扫脏目录 -> 低 QPS 断点续扫**”三步安全建库：

```mermaid
flowchart LR
    START(["启动 bdx scan"]) --> MODE{"resume 模式?"}
    MODE -->|否| INITQ["清空旧队列并入队起始目录"]
    MODE -->|是| RESUMEQ["沿用 scan_queue 中 pending 项"]
    INITQ --> POP["按 priority/depth 取出队首目录"]
    RESUMEQ --> POP

    POP --> EMPTY{"队列为空或达 max_dirs?"}
    EMPTY -->|是| DONE(["返回扫描统计 JSON"])
    EMPTY -->|否| EX{"命中 exclude_paths / names / globs?"}

    EX -->|是| SKIPEX["标记 skipped_excluded 并跳过整棵子树"] --> POP
    EX -->|否| INC{"命中 include_only 规则?"}
    INC -->|skip| SKIPINC["跳过不入库"] --> POP
    INC -->|traverse_only 或 index| RATE["令牌桶限速等待 (默认 2 req/s)"]

    RATE --> API["调用 OpenList /api/fs/list"]
    API --> FILTER["逐项过滤排除规则并做资产分级 (A/B/C/D)"]
    FILTER --> DESC{"子目录是否继续入队?"}
    DESC -->|超 depth 或命中 shallow_paths| NOENQ["仅记录目录本身，不展开子节点"]
    DESC -->|允许展开| ENQ["子目录入队 scan_queue"]
    NOENQ --> COMMIT["单事务写入 entries + entries_fts 并标记 done"]
    ENQ --> COMMIT
    COMMIT --> POP
```

---

## 4. 按需 SVIP 下载与远程 ZIP 零流量透视时序

对于几 GB 的历史 `.zip` 打包资料，AI 无需全包下载，通过 **HTTP Range** 即可完成“先查包内目录 -> 再按需提取单文件”：

```mermaid
sequenceDiagram
    participant AI as AI Agent / 工作流
    participant BDX as PanFactory (bdx)
    participant DB as SQLite Catalog
    participant OL as OpenList (127.0.0.1:5244)
    participant A2 as aria2c (127.0.0.1:6800)
    participant PAN as 百度网盘 SVIP CDN

    AI->>BDX: 1. pan_search("架构设计")
    BDX->>DB: FTS5 trigram + 短词检索 (<10ms)
    DB-->>AI: 命中候选文档 & 历史大包 2025资料.zip

    AI->>BDX: 2. pan_peek("/历史/2025资料.zip")
    BDX->>OL: POST /api/fs/get (获取新鲜 raw_url)
    OL-->>BDX: raw_url + User-Agent: pan.baidu.com
    BDX->>PAN: GET Range: bytes=tail-65557..end (约 64KB)
    PAN-->>BDX: 206 Partial Content (EOCD + Central Directory)
    BDX->>DB: 解析 UTF-8 / GBK 文件名并写入 zip_entries_fts
    BDX-->>AI: 返回包内全部文件列表 (耗时 <1s)

    AI->>BDX: 3. pan_fetch(["/历史/2025资料.zip::docs/核心方案.pdf", "/工作/合同.docx"])
    par ZIP 单文件 Range 提取
        BDX->>PAN: GET Range (仅请求该单文件的压缩字节区间)
        PAN-->>BDX: 206 压缩分片 -> 本地解压 + CRC32 校验落盘
    and 常规文件 SVIP 满速下载
        BDX->>OL: POST /api/fs/get (现换直链)
        BDX->>A2: aria2.addUri (split=8, UA=pan.baidu.com)
        A2->>PAN: 多线程分片满速拉取 (受并发上限保护)
        A2-->>BDX: 下载完成
    end
    BDX-->>AI: 返回全部本地 Windows 绝对路径
```

---

## 5. 安全整理状态机（防 AI 幻觉误删）

```mermaid
stateDiagram-v2
    [*] --> ReadOnlyDefault: 默认全盘只读
    ReadOnlyDefault --> PlanDraft: plan_organize (规则或 AI 提案)

    state PlanDraft {
        [*] --> ZoneCheck: 校验 src 与 dst
        ZoneCheck --> Rejected: 命中 frozen_paths 或不在 active_paths
        ZoneCheck --> ConflictFlag: 目标已存在 (标记 conflict=true)
        ZoneCheck --> ReadyAction: 合法动作 (删除自动映射为移入 /_AI_Trash/日期/)
    }

    PlanDraft --> Applied: apply_plan (重新校验保护区 + 逐条写 op_log + 同步 SQLite)
    Applied --> RolledBack: rollback_plan (按 seq 逆序还原云端与本地索引)
    RolledBack --> [*]
```

---

## 6. 面向 Windows 本地的专项工程考量

| 现实痛点 | 本项目解决方案 | 实现位置 |
| :--- | :--- | :--- |
| Windows NTFS 260 字符长路径报错 | 临时文档缓存池 `cache/` 采用 `<md5>.<ext>` 扁平存储，完全脱离嵌套路径深度 | [downloader.py](../src/bdpan_factory/downloader.py) |
| 网盘历史文件名含 `: ? * \| < >` 或保留名 `CON`/`NUL` | 正式导出落盘前统一经过 `sanitize_windows_filename` 清洗 | [downloader.py](../src/bdpan_factory/downloader.py) |
| 老 Windows 打包的 `.zip` 中文名乱码 | 解析 Central Directory 时检测 UTF-8 Flag (`0x800`)，未置位自动按 `gb18030 -> gbk -> utf-8 -> cp437` 回退解码 | [zip_peek.py](../src/bdpan_factory/zip_peek.py) |
| Windows 编译中文分词 C 扩展门槛高 | 零外部扩展：3 字及以上走 SQLite 内置 `FTS5 trigram`，1~2 字短词自动走 `LIKE` 精确回退 | [catalog.py](../src/bdpan_factory/catalog.py) |
| 免 Docker 原生部署 | 纯绿色单目录部署：`openlist.exe` + `aria2c.exe` + `uv` 托管 Python 环境，附 PowerShell 启停脚本 | [start-services.ps1](../scripts/start-services.ps1) |

---

## 7. 响应速率与性能开支预算（Latency & Overhead）

本架构把**高频查询**全部拦截在本地，把**低频重 IO**隔离到常驻原生进程，典型实测/设计开支如下：

| 操作路径 | 典型延迟 | 瓶颈与优化说明 |
| :--- | :--- | :--- |
| **MCP 长驻调用 `pan_search`** | **< 10 ms**（10 万级条目） | MCP Server 为常驻进程，免 Python 启动开销；SQLite WAL + `FTS5 trigram` 纯本地内存页命中 |
| **单次 CLI `uv run bdx ...`** | ~300–600 ms（冷启动） | 主要耗时在 `uv run` 环境检查 + Python 启动；自动化脚本高频调用建议直接调 `.venv\Scripts\bdx.exe`（可降至 ~120 ms）或直接走常驻 MCP |
| **远程 `.zip` 目录透视（`peek-zip`）** | ~0.3–1.2 s（仅约 64 KB 流量） | 仅需 1 次 `/api/fs/get` + 1–2 次 HTTP Range 206 请求，首次透视后自动缓存至 `zip_entries` 表，二次查询 0 流量 |
| **首次全盘扫描** | 取决于有效目录数 ÷ `qps` | 受百度风控保护主动限速（默认 `2 req/s`），因此务必先 `scan --depth 2` 排除手机备份/海量碎片目录；日常仅按变更目录增量刷新 |
| **常驻内存占用** | ~50–90 MB 合计 | `openlist.exe`（~30–50 MB）+ `aria2c.exe`（~10–20 MB）+ `bdx mcp`（~25 MB）；闲置 CPU 接近 0% |
| **磁盘空间占用** | 索引极小，缓存可控 | 10 万条文件元数据 + FTS5 索引约 25–40 MB；`cache/` 目录由 `cache.max_gb` 按 LRU 自动淘汰封顶 |
