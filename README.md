# bdpan-factory (`bdx`)

面向 **Windows 本地 + 全盘百度网盘（SVIP）** 的轻量级文件索引与按需调度引擎，同时提供 **CLI（`--json`）** 与 **MCP Server**，方便直接接入个人脚本与各类 AI Agent 工作流。

---

## 核心特性

- **选择性扫描与灵活排除**：支持 `exclude_paths`（排除子树 + `--purge` 清理旧索引）、`shallow_paths`（浅扫限深，保留顶层目录可见性）、`exclude_names` / `exclude_globs` 以及 `include_only` 白名单模式；内置令牌桶限速（默认 `2 req/s`）与 SQLite 队列断点续扫（`--resume`）。
- **本地毫秒级中文检索（0 网络请求）**：基于单文件 SQLite WAL + `FTS5 trigram` 子串索引与 2 字短词自动回退；默认折叠手机相册/备份碎片噪声。
- **远程 `.zip` 零流量透视与局部提取**：通过 HTTP Range 仅读取 ~64KB 即可列出数 GB 压缩包内的全部文件（兼容 UTF-8 与老 Windows GBK 文件名）并写入索引；支持 `archive.zip::inner/file.pdf` 单文件 Range 提取，无需整包下载。
- **SVIP 按需高速下载与 LRU 缓存**：下载前实时换取新鲜官方直链并注入 `User-Agent: pan.baidu.com`，优先推送至本地 `aria2c` RPC 队列（安全限并发防风控），离线时自动回退流式直下；文档预览走 MD5 扁平 LRU 缓存，规避 Windows 260 字符长路径问题。
- **写操作安全护栏**：默认全盘只读，`FROZEN` 保护区代码层硬拦截；仅 `ACTIVE` 区允许整理，强制 `plan (Dry-Run)` -> `apply` -> `rollback`，删除统一映射为软移动至 `/_AI_Trash/日期/`。
- **CLI-First + 薄 MCP 封装**：所有业务能力收敛于统一门面 `PanFactory`，CLI 全命令支持 `--json`，`bdx mcp` 暴露 8 个高内聚 MCP 工具。

---

## 架构速览

```mermaid
flowchart LR
    CALLER["AI Agent (MCP) / 自动化脚本 (CLI --json)"] --> BDX["PanFactory 核心引擎 (bdx)"]
    BDX -->|"毫秒检索 · 0流量体检 · 规则预演"| DB[("本地 SQLite FTS5 + LRU 缓存")]
    BDX -->|"限速续扫 · 现换 SVIP 直链"| OL["本地 OpenList (127.0.0.1:5244)"]
    BDX -->|"Range 64KB 透视 .zip / 单文件提取"| PAN(("百度网盘全盘 + SVIP"))
    BDX -->|"安全并发队列下载"| A2["本地 aria2c (127.0.0.1:6800)"]
    OL -->|Official Refresh Token| PAN
    A2 -->|UA: pan.baidu.com| PAN
```

---

## 快速开始

> 完整部署步骤与常见问题见 [docs/SETUP.md](docs/SETUP.md)。

```powershell
# 1. 安装依赖、运行离线 Mock 测试并初始化工作目录
uv sync
uv run pytest -v
uv run bdx init

# 2. 将 Windows 版 openlist.exe 与 aria2c.exe 放入 bin/ 后启动本地服务（仅绑定 127.0.0.1）
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1

# 3. 在 http://127.0.0.1:5244 挂载百度网盘到 /baidu，配置密码后体检连通性
uv run bdx doctor

# 4. 建议先 2 层速览全盘骨架 -> 设置排除/浅扫目录 -> 正式限速建索引
uv run bdx scan --depth 2
uv run bdx search --dirs --limit 50
uv run bdx ignore add "/来自：iPhone" --purge
uv run bdx shallow set "/影视" 2
uv run bdx scan                 # 支持 Ctrl+C 中断，下次用 --resume 断点续扫
```

---

## 常用命令（均支持 `--json`）

```powershell
# 毫秒级检索（同时命中已透视的 .zip 内部文件）
uv run bdx search "架构设计" --ext pdf --json

# 0 流量全盘体检（资产分层、Top 目录体积、MD5 重复大文件）
uv run bdx audit

# 远程 .zip 零流量目录透视 / 文档预览
uv run bdx peek-zip "/历史资料/2025全套资料.zip"
uv run bdx peek "/工作/方案.pdf"

# SVIP 按需下载（支持整文件与 ZIP 单文件 Range 提取）
uv run bdx fetch "/工作/方案.pdf" "/历史资料/2025全套资料.zip::docs/讲义.pdf" --to D:\refs --json

# 安全整理（Dry-Run 预览 -> 确认执行 -> 逆序回滚）
uv run bdx plan --target "/AI_Inbox"
uv run bdx apply <plan_id>
uv run bdx rollback <plan_id>
```

---

## MCP 接入配置

```json
{
  "mcpServers": {
    "bdpan-factory": {
      "command": "uv",
      "args": [
        "--directory",
        "D:/bdpan-factory",
        "run",
        "bdx",
        "mcp"
      ],
      "env": {
        "BDX_OPENLIST_PASSWORD": "你的OpenList密码"
      }
    }
  }
}
```

---

## 文档目录

| 文档 | 内容 |
| :--- | :--- |
| [docs/SETUP.md](docs/SETUP.md) | Windows 本地部署指南、OpenList 挂载与 FAQ |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 系统架构图、扫描流程、Remote ZIP 与 SVIP 时序图、安全状态机 |
| [docs/DATAFLOW_AND_SCHEMA.md](docs/DATAFLOW_AND_SCHEMA.md) | SQLite Schema / ER 图、中文检索机制、OpenList / aria2c / MCP 契约 |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 目录结构、开发测试规范与后续扩展路线图 |
| [AGENTS.md](AGENTS.md) | 项目上下文速览与工程约束 |

---

## 免责声明与许可

- 本项目仅作为用户自有百度网盘会员（SVIP）与开源工具 OpenList / aria2c 的本地索引与效率封装，不提供任何绕过限速、破解会员或规避风控的功能。
- 本地凭据与运行时数据（`config/policy.yaml`、`data/`、`cache/`、`downloads/`、`bin/*.exe`）均已纳入 `.gitignore`。

[MIT License](LICENSE)
