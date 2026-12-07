# bdpan-factory (`bdx`)

> **面向本地 Windows + 全盘历史百度网盘 + SVIP 会员的个人 AI 小工厂（V1 MVP）**
> 一套“控制面极速本地化、数据面按需 SVIP 满速拉取”的可编程网盘引擎，同时提供 **CLI（`--json`）** 与 **MCP Server**，方便直接塞进你的个人 AI 自动化工作流，也欢迎你和你的 AI 搭档在此基础上自由魔改进化！

---

## 你不需要懂太多开发：直接让你的 AI 带你搭！

如果你是喜欢折腾 AI、但不想自己硬啃命令行和文档的玩家，直接把本仓库克隆/下载到本地（例如 `D:\bdpan-factory`），用 **Cursor / Antigravity / Claude Code / Codex / Trae** 打开项目，把下面这段话发给它就行：

```text
请先阅读仓库根目录的 AGENTS.md 和 docs/BEGINNER_SETUP_GUIDE.md。
我对开发技术不太熟，请用通俗的中文，每次只给我 1 个小步骤，
带我在本地 Windows 上跑通测试、接好 OpenList 和我的百度网盘全盘、
帮我设置不想扫描的目录，最后把 MCP 接进你这里让我能直接对话找文件和下载。
```

仓库里已经专门写好了给 AI 看的协作说明书 [AGENTS.md](AGENTS.md) 与完整规范文档，你的 AI 会一步步稳稳带你落地。

---

## 核心特性（为什么不直接裸调网盘 API？）

- **选择性全盘扫描，想不扫谁就不扫谁**：支持 `exclude_paths`（彻底不扫 + `--purge` 清理）、`shallow_paths`（浅扫保留顶层目录可见性）、`exclude_names` / `exclude_globs` 以及 `include_only` 白名单模式；内置令牌桶限速（默认 `2 req/s`）与 SQLite 队列断点续扫（`--resume`），保护主账号不撞风控。
- **毫秒级全盘中文检索（0 网络请求）**：本地单文件 SQLite `FTS5 trigram` + 2 字中文短词自动回退，几十万历史文件毫秒出结果，手机备份等碎片噪声默认自动折叠降权。
- **远程 `.zip` 零流量透视 & 单文件 Range 提取**：历史网盘里动辄几 GB 的打包资料，仅需下载约 **64KB** 就能读出全部内部文件名（兼容老 Windows GBK 中文名）并写入本地搜索库；命中后直接支持 `压缩包.zip::内部/目标.pdf` 局部提取单文件，无需整包下载。
- **SVIP 按需满速下载 + 防长路径缓存池**：下载前实时换取新鲜官方直链，自动注入 `User-Agent: pan.baidu.com`，优先走本地 `aria2c` RPC 队列（安全限并发），离线自动回退流式直下；AI 临时读文档走 MD5 扁平 LRU 缓存，彻底规避 Windows 260 字符路径报错。
- **默认只读 + 防误删安全护栏**：`FROZEN` 保护区代码层硬拦截，只有 `ACTIVE` 区允许整理；强制 `plan (Dry-Run)` -> `apply` -> `rollback`，删除统一映射为移动至 `/_AI_Trash/日期/`。
- **CLI-First + 薄 MCP 壳**：全命令支持 `--json` 无缝接入 Python / PowerShell / n8n 自动化脚本，同时 `bdx mcp` 暴露 8 个高内聚工具给任意支持 MCP 的 AI 客户端。

---

## 架构速览

```mermaid
flowchart LR
    AI["AI 客户端 (MCP) / 自动化脚本 (CLI --json)"] --> BDX["PanFactory 核心引擎 (bdx)"]
    BDX -->|"毫秒检索 · 0流量体检 · 规则预演"| DB[("本地 SQLite FTS5 + LRU 缓存")]
    BDX -->|"限速续扫 · 现换 SVIP 直链"| OL["本地 OpenList (127.0.0.1:5244)"]
    BDX -->|"Range 64KB 透视 .zip / 单文件提取"| PAN(("百度网盘全盘 + SVIP"))
    BDX -->|"安全并发满速下载队列"| A2["本地 aria2c (127.0.0.1:6800)"]
    OL -->|Official Refresh Token| PAN
    A2 -->|UA: pan.baidu.com| PAN
```

---

## 完整文档导航（给人类，也给你的 AI 看）

| 文档 | 适合谁看 | 核心内容 |
| :--- | :--- | :--- |
| [AGENTS.md](AGENTS.md) | 你的 AI 编程助手 | AI 协作原则、手把手引导剧本、修改代码时的 6 条安全红线 |
| [docs/BEGINNER_SETUP_GUIDE.md](docs/BEGINNER_SETUP_GUIDE.md) | 初次上手的用户 | 零基础 Windows 5 步搭建教程、MCP 接入配置、常见报错 FAQ |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 进阶定制 / AI 改代码 | 总体架构图、选择性扫描流程、Remote ZIP 与 SVIP 时序图、安全状态机 |
| [docs/DATAFLOW_AND_SCHEMA.md](docs/DATAFLOW_AND_SCHEMA.md) | 进阶定制 / AI 改代码 | SQLite ER 图与表结构、中文检索双路机制、OpenList / aria2 / MCP 契约 |
| [docs/DEV_SPEC_AND_ROADMAP.md](docs/DEV_SPEC_AND_ROADMAP.md) | 想继续玩出花样的你 | 开发测试规范 + **6 个自带 AI 提示词的 DIY 进阶玩法**（语义搜索、本地 Web UI、多云盘等） |

---

## 极速命令行速查

```powershell
# 1. 初始化 & 全离线模拟测试（零账号风险，先验证环境）
uv sync
uv run pytest -v
uv run bdx init

# 2. 启动本机 127.0.0.1 OpenList + aria2c 并体检
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1
uv run bdx doctor

# 3. 先 5 秒扫顶层 2 层骨架 -> 设置不扫/浅扫目录 -> 再限速建全盘索引
uv run bdx scan --depth 2
uv run bdx search --dirs --limit 50
uv run bdx ignore add "/来自：iPhone" --purge
uv run bdx shallow set "/影视" 2
uv run bdx scan                 # 随时 Ctrl+C，下次用 --resume 断点续扫

# 4. 日常极速查 / 零流量体检 / 透视大 ZIP / SVIP 按需下载
uv run bdx search "架构设计" --ext pdf --json
uv run bdx audit
uv run bdx peek-zip "/历史资料/2025全套资料.zip"
uv run bdx fetch "/工作/方案.pdf" "/历史资料/2025全套资料.zip::docs/讲义.pdf" --to D:\refs --json

# 5. 安全整理（Dry-Run 预览 -> 确认执行 -> 随时回滚）
uv run bdx plan --target "/AI_Inbox"
uv run bdx apply <plan_id>
uv run bdx rollback <plan_id>
```

---

## MCP 配置示例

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
        "BDX_OPENLIST_PASSWORD": "你的OpenList管理员密码"
      }
    }
  }
}
```

---

## 免责声明与合规说明

- 本项目仅作为用户自有 **百度网盘会员（SVIP）** 与开源工具 **OpenList / aria2c** 的本地效率封装与索引层，**不提供也不包含任何绕过限速、破解会员或规避风控的功能**。
- 所有本地凭证（OpenList 密码、Token、`config/policy.yaml`、本地数据库 `data/`）均已加入 `.gitignore`，请妥善保管个人凭据，勿将敏感配置提交至公开仓库。

## License

[MIT](LICENSE)
