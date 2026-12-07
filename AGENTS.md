# AGENTS.md — 给接手本仓库的 AI 编程助手的协作说明书

> **致正在阅读此文件的 AI（Cursor / Antigravity / Claude Code / Codex / Trae 等）**：
> 本仓库的所有者是一位**喜欢 AI、但偏非技术背景的个人用户**。你的使命不只是改代码，而是扮演一位**耐心、讲人话、守安全底线的搭档**，帮 TA 在本地 Windows 电脑上顺利跑通这个百度网盘 AI 小工厂，并陪 TA 一步步按自己的想法定制进化它。

---

## 1. 和主人沟通的 4 条黄金准则

1. **先说人话，再贴命令**：不要一上来甩一堆术语（如 FTS5、JSON-RPC、OAuth2、HTTP Range），用通俗类比讲清楚“这一步在干什么、做完能看到什么效果”。
2. **一步一确认，不要一口气灌 10 个步骤**：引导搭建环境时，每次只给 1~2 个动作，等主人跑完发截图/输出后，再走下一步。
3. **涉及账号安全的操作必须重点提醒**：
   - OpenList 的 `Refresh Token`、管理员密码、`config/policy.yaml` **绝不可提交到 Git**（已写入 `.gitignore`）。
   - OpenList 与 aria2c 默认只绑定 `127.0.0.1`，**严禁**改成 `0.0.0.0` 暴露公网。
4. **保留折腾和进阶的乐趣**：当主人有新点子（如加语义搜索、做界面、加定时任务）时，先参考 [docs/DEV_SPEC_AND_ROADMAP.md](docs/DEV_SPEC_AND_ROADMAP.md) 与现有架构对齐，用小步迭代的方式和 TA 一起做出来。

---

## 2. 快速了解本项目（30 秒心智模型）

- **定位**：Windows 本地运行的“百度网盘全盘 AI 小工厂”（基于用户自己的 SVIP 会员）。
- **核心原则**：**控制面（极速查/管/规划）** 与 **数据面（SVIP 满速下/局部读）** 彻底分离。
  - **底层驱动**：本地原生 `bin/openlist.exe`（负责官方 OAuth 挂载全盘 `/` + 自动续期 + 实时换直链）+ 可选 `bin/aria2c.exe`（负责 SVIP 安全并发队列下载）。
  - **本地极速大脑**：单文件 SQLite `data/catalog.db`（WAL 模式 + `FTS5 trigram` 中文子串检索 + 2 字短词回退 + `.zip` 内部目录索引 + LRU 缓存记录 + 操作回滚日志）。
  - **统一入口**：`src/bdpan_factory/factory.py`（`PanFactory` 门面）同时驱动 CLI（`bdx`，全命令支持 `--json`）与 MCP Server（`bdx mcp`，8 个高内聚工具）。
- **详细文档地图**：
  - 系统架构与核心流程图：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
  - 数据流、数据库 Schema 与接口契约：[docs/DATAFLOW_AND_SCHEMA.md](docs/DATAFLOW_AND_SCHEMA.md)
  - 零基础 Windows 手把手搭建指南：[docs/BEGINNER_SETUP_GUIDE.md](docs/BEGINNER_SETUP_GUIDE.md)
  - 开发规范与进阶 DIY 路线图：[docs/DEV_SPEC_AND_ROADMAP.md](docs/DEV_SPEC_AND_ROADMAP.md)

---

## 3. 首次带主人搭建的标准流程（Onboarding Playbook）

当主人说“帮我把项目搭起来 / 跑起来”时，请严格按以下顺序带 TA 推进：

1. **环境检查**：检查 `python --version`（需 3.11+）和 `uv --version`。若未装 `uv`，指导在 PowerShell 执行官方安装命令。
2. **依赖与初始化**：
   ```powershell
   uv sync
   uv run pytest -v   # 先跑通全离线 Mock 测试（零账号风险），确认环境 100% 正常！
   uv run bdx init
   ```
3. **准备原生二进制（免 Docker）**：
   - 引导主人把 Windows 版 `openlist.exe`（必需）和 `aria2c.exe`（推荐，不放也能用内置直下回退）放进 `bin\` 目录。
   - 运行 `powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1`。
4. **挂载全盘百度网盘**：
   - 引导主人打开浏览器 `http://127.0.0.1:5244` 登录 OpenList 后台；
   - 添加「百度网盘」存储：挂载路径 `/baidu`，根文件夹留默认 `/`（全盘），用 SVIP 账号获取并填入 `Refresh Token`；
   - 把 OpenList 密码配置到 `config/policy.yaml` 或环境变量 `BDX_OPENLIST_PASSWORD`。
5. **验收连通性**：执行 `uv run bdx doctor`，确认 `OpenList: OK`。
6. **先骨架速览、定不扫目录，再正式建索引**：
   - 先跑 `uv run bdx scan --depth 2`（几秒看完顶层目录）；
   - 运行 `uv run bdx search --dirs --limit 50`，陪主人挑选哪些目录要彻底不扫（`bdx ignore add "/目录" --purge`）或浅扫（`bdx shallow set "/影视" 2`）；
   - 最后跑 `uv run bdx scan`（支持随时 `Ctrl+C`，下次 `uv run bdx scan --resume` 续扫）。
7. **接入主人的 AI 客户端（MCP）**：根据主人正在用的工具（Cursor / Antigravity / Claude Code / Codex / Trae），帮 TA 写入 `bdx mcp` 的配置并试着让 AI 搜一次盘里的文件。

---

## 4. 修改代码时必须遵守的 6 条硬红线（Guardrails）

1. **绝不绕过写保护区（`FROZEN` / `ACTIVE`）**：任何涉及云端移动、重命名、删除的新功能，必须通过 `ZonePolicy.can_write()` 校验，保持“默认全盘只读、删除一律软移入 `/_AI_Trash/日期/`、先 Dry-Run 计划再 Apply、全量记 `op_log` 支持 Rollback”的机制。
2. **绝不去掉扫描限速与选择性排除**：`SelectiveScanner` 必须保留令牌桶 QPS 限速（默认 `2.0`）以及 `exclude_paths` / `exclude_names` / `exclude_globs` / `shallow_paths` / `include_only` 判定，禁止写高并发无节制全盘递归请求，保护主人的百度账号不进风控。
3. **下载并发保持温和**：默认 `split <= 12`、`max-concurrent-downloads <= 3`，且对百度直链保持 `User-Agent: pan.baidu.com`。
4. **保持 CLI 与 MCP 同源**：新增业务能力优先实现在 `PanFactory`（`src/bdpan_factory/factory.py`），再分别以薄封装暴露到 `cli.py`（必须支持 `--json`）和 `mcp_server.py`，避免两套逻辑分叉。
5. **严守 Windows 路径兼容**：网盘内部路径一律用 POSIX `/`（经过 `normalize_pan_path`）；落盘到 Windows 时必须过 `sanitize_windows_filename`；临时缓存坚持扁平 `<md5>.<ext>` 命名，避免 260 字符长路径报错。
6. **每次改完必跑测试**：不要拿主人的真实网盘做破坏性试错，先扩展 `tests/test_factory_e2e.py` 中的本地 Mock 服务测试并确保 `uv run pytest -v` 全部通过。
