# 开发规范与进阶 DIY 路线图（Dev Spec & Roadmap）

> 本仓库故意只把 **V1 MVP 核心底座** 做到干净、稳定、有完备单测，而把**最有趣、最个性化的扩展玩法**留给你和你的 AI 搭档一起慢慢打磨！

---

## 1. 代码目录与职责边界

```text
bdpan-factory/
├── AGENTS.md                        # 给 AI 编程助手的协作准则与硬红线
├── README.md                        # 项目总览与快速入口
├── pyproject.toml                   # Python 3.11+ 项目与 uv 依赖声明
├── config/
│   ├── policy.example.yaml          # 提交到 Git 的策略模板（无密码）
│   └── policy.yaml                  # 本机运行配置（被 .gitignore 忽略）
├── scripts/
│   ├── start-services.ps1           # 启动本地 127.0.0.1 OpenList + aria2c
│   └── stop-services.ps1            # 停止本地后台服务
├── docs/
│   ├── BEGINNER_SETUP_GUIDE.md      # 零基础 Windows 手把手搭建指南
│   ├── ARCHITECTURE.md              # 系统架构与 Mermaid 流程图
│   ├── DATAFLOW_AND_SCHEMA.md       # 数据流、SQLite Schema 与 API 契约
│   └── DEV_SPEC_AND_ROADMAP.md      # 本文档：开发规范与 DIY 路线图
├── src/bdpan_factory/
│   ├── config.py                    # 路径归一化、ScanPolicy、ZonePolicy、YAML 读写
│   ├── catalog.py                   # SQLite WAL、FTS5 trigram、资产分层、体检
│   ├── scanner.py                   # 令牌桶限速、断点续扫、选择性排除爬虫
│   ├── openlist.py                  # OpenList REST 驱动（JWT/路径映射/SVIP Header）
│   ├── zip_peek.py                  # Remote ZIP Range 目录透视 + 单文件局部提取
│   ├── downloader.py                # aria2c RPC + httpx 回退 + LRU 缓存 + 文档解析
│   ├── organizer.py                 # YAML 规则 + Dry-Run + Apply + Rollback
│   ├── factory.py                   # PanFactory 统一门面（CLI 与 MCP 唯一数据源）
│   ├── cli.py                       # Typer CLI (`bdx`)，全命令支持 `--json`
│   └── mcp_server.py                # 薄 MCP Stdio Server (`bdx mcp`，8 个工具)
└── tests/
    └── test_factory_e2e.py          # 全离线 Mock 端到端测试（OpenList + Range + aria2）
```

---

## 2. 开发与测试规范（改代码不翻车指南）

1. **单一真相源（Single Source of Truth）**：
   - 所有新增能力都先在 `PanFactory`（[factory.py](../src/bdpan_factory/factory.py)）暴露方法，返回纯 Python `dict` / `list`（可直接 JSON 序列化）。
   - `cli.py` 与 `mcp_server.py` 只负责参数解析、调用 `PanFactory` 和格式化输出，不写业务分支。
2. **先跑 Mock，再碰真盘**：
   - `tests/test_factory_e2e.py` 内置了一个完整的本地内存模拟服务器（同时模拟 OpenList REST API、HTTP Range 206 分片服务、GBK/UTF-8 ZIP 文件、以及 aria2c JSON-RPC）。
   - 任何新功能开发完成后，先补对应测试用例并执行：
     ```powershell
     uv run pytest -v
     ```
   - 全部变绿再接真实网盘验证，**永远不要把未测好的写操作直接对着真实历史目录试错**。
3. **路径与编码纪律**：
   - 只要在网盘域流转，一律用 `normalize_pan_path()` 统一成以 `/` 开头的 POSIX 路径。
   - 只要要写到本地 Windows 磁盘，文件名一律经过 `sanitize_windows_filename()`。
   - 所有文本文件读写显式指定 `encoding="utf-8"`（避免 Windows 默认 GBK 乱码）。
4. **安全红线不可破**：
   - 任何新加的云端写命令（批量重命名、批量去重清理等），都必须经过 `ZonePolicy.can_write()` + Dry-Run `plans` + `op_log`。
   - 任何真实密钥（密码、Token、Cookie）绝不硬编码，统一走 `config/policy.yaml` 或 `BDX_*` 环境变量。

---

## 3. 留给你的 DIY 进化路线图（直接复制提示词给 AI 就能做！）

跑通 V1 以后，你可以挑自己最感兴趣的方向，**直接把下面的提示词发给你的 AI 助手**，让它一步步帮你把小工厂改造成完全属于你的样子：

### 玩法 1：给 PDF / Word / PPT 加上“按语义搜内容”（本地向量检索）
> 现状：目前已经支持文件名 + 路径 + 缓存摘要毫秒检索；如果还想问“找一下我去年写过关于多智能体记忆机制的那份笔记”（即使文件名里没出现这几个字），可以加一层按目录开启的本地 Embedding。
- **发给 AI 的提示词**：
  ```text
  请阅读 docs/ARCHITECTURE.md 和 src/bdpan_factory/catalog.py。
  我想只针对指定目录（如 /工作资料 和 /学习笔记）增加可选的本地语义搜索（L1 向量索引），
  尽量保持 Windows 零复杂环境依赖（比如用 sqlite-vec 或轻量 Embedding API），
  且不影响现有的 FTS5 毫秒检索。请先给我一个极简设计方案再写代码和 Mock 测试。
  ```

### 玩法 2：做一个极简本机可视化仪表盘（Local Web UI）
> 现状：命令行和 AI 对话都很高效，但想直观勾选“哪些目录不扫”、一眼看清全盘空间占比、或点鼠标确认 AI 的整理计划时，一个只跑在 `127.0.0.1` 的小网页会特别爽。
- **发给 AI 的提示词**：
  ```text
  请基于现有的 PanFactory（src/bdpan_factory/factory.py），帮我加一个 `bdx ui` 命令，
  启动一个只监听 127.0.0.1 的轻量本地网页控制台：
  1) 用目录树勾选快速切换 exclude_paths 和 shallow_paths；
  2) 可视化展示 `audit()` 的资产占比和重复大文件清单；
  3) 在网页里预览 Dry-Run 整理计划并一键点按钮 Apply 或 Rollback。
  ```

### 玩法 3：收件箱定时自动整理流水线（Windows 计划任务）
> 现状：规则引擎和 Dry-Run 已就绪，接上 Windows Task Scheduler 每天晚上自动增量扫描 `/AI_Inbox`，把确定性文件（发票/账单/电子书）归位，把拿不准的生成一份待确认清单发给你。
- **发给 AI 的提示词**：
  ```text
  请帮我写一个 PowerShell 定时任务安装脚本和对应的 `bdx inbox-digest` 命令：
  每天定时增量扫描 `/AI_Inbox`，先用 YAML 规则生成整理计划，
  输出一份 Markdown 日报到 `data/inbox-report.md`，不自动删除任何文件。
  ```

### 玩法 4：把“百度网盘小工厂”升级成“多云盘统一工厂”
> 现状：因为底层用的是 OpenList，它天生同时支持阿里云盘、夸克网盘、115、OneDrive、本地 NAS！你只需要在配置里支持多挂载点（`mounts: [{name: "baidu", path: "/baidu"}, {name: "quark", path: "/quark"}]`），就能用同一套 AI 工具跨网盘统一搜索和调度文件。
- **发给 AI 的提示词**：
  ```text
  请阅读 src/bdpan_factory/openlist.py 和 config.py。
  我想在 OpenList 里同时挂载百度网盘和夸克网盘，帮我把单一 mount_path 升级为多存储槽位支持，
  保持向后兼容，并补齐 Mock 单元测试。
  ```

### 玩法 5：补齐 `.xlsx` / `.pptx` / `.epub` 的轻量预览解析
> 现状：目前 `extract_text_preview()` 已内置纯文本、Markdown、代码、PDF 和 DOCX（零重依赖）；按同样思路用标准库 `zipfile + xml` 就能几十行代码补齐 PPTX 幻灯片文字、XLSX 表头预览和 EPUB 电子书目录摘录。
- **发给 AI 的提示词**：
  ```text
  请查看 src/bdpan_factory/downloader.py 里的 extract_text_preview 函数，
  用不引入重型 C 依赖的方式，顺手补齐 .pptx（提取每页文字）、.xlsx（提取工作表名与前 30 行）和 .epub 的文本预览，
  并在 tests/test_factory_e2e.py 中加上测试。
  ```

### 玩法 6：接上 `BaiduPCS-Go` 作为备用插件（补齐分享链接一键转存）
> 现状：日常检索与 SVIP 下载用 OpenList 最稳；如果经常收到朋友发来的百度网盘分享链接想让 AI 一键“转存到 `/AI_Inbox` -> 自动建索引 -> 挑重点文件下载”，可以把 `BaiduPCS-Go` 封装成一个可选插件命令 `bdx transfer <share_url>`。
