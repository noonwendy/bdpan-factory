# 开发规范与扩展路线图

本文档说明项目模块边界、测试方法以及后续可扩展方向。

---

## 1. 目录结构

```text
bdpan-factory/
├── AGENTS.md                        # 项目上下文与工程约束
├── README.md                        # 总览与快速入口
├── pyproject.toml                   # Python 3.11+ 与 uv 依赖配置
├── config/
│   ├── policy.example.yaml          # 策略配置模板（提交至 Git）
│   └── policy.yaml                  # 本机私有配置（.gitignore 忽略）
├── scripts/
│   ├── start-services.ps1           # 启动本地 127.0.0.1 OpenList + aria2c
│   └── stop-services.ps1            # 停止本地服务
├── docs/
│   ├── SETUP.md                     # Windows 本地部署指南
│   ├── ARCHITECTURE.md              # 系统架构与 Mermaid 流程图
│   ├── DATAFLOW_AND_SCHEMA.md       # 数据流、SQLite Schema 与 API 契约
│   └── DEVELOPMENT.md               # 开发规范与扩展路线图
├── src/bdpan_factory/
│   ├── config.py                    # 路径归一化、ScanPolicy、ZonePolicy、YAML 读写
│   ├── catalog.py                   # SQLite WAL、FTS5 trigram、资产分层、体检
│   ├── scanner.py                   # 令牌桶限速、断点续扫、选择性排除爬虫
│   ├── openlist.py                  # OpenList REST 驱动（JWT/路径映射/SVIP Header）
│   ├── zip_peek.py                  # Remote ZIP Range 目录透视 + 单文件局部提取
│   ├── downloader.py                # aria2c RPC + httpx 回退 + LRU 缓存 + 文档解析
│   ├── organizer.py                 # YAML 规则 + Dry-Run + Apply + Rollback
│   ├── factory.py                   # PanFactory 统一门面（CLI 与 MCP 唯一入口）
│   ├── cli.py                       # Typer CLI (`bdx`)，全命令支持 `--json`
│   └── mcp_server.py                # 薄 MCP Stdio Server (`bdx mcp`，8 个工具)
└── tests/
    └── test_factory_e2e.py          # 全离线 Mock 端到端测试（OpenList + Range + aria2）
```

---

## 2. 开发与测试规范

1. **单一真相源**：新能力先在 `PanFactory`（[factory.py](../src/bdpan_factory/factory.py)）实现并返回可 JSON 序列化的基础数据结构，再分别接入 `cli.py` 与 `mcp_server.py`。
2. **离线 Mock 优先**：`tests/test_factory_e2e.py` 内置了完整的内存级 Mock 服务（模拟 OpenList REST、HTTP Range 206、UTF-8/GBK ZIP 与 aria2c JSON-RPC）。改动后先补测并运行 `uv run pytest -v`，避免在真实网盘上试错写操作。
3. **路径与编码**：网盘逻辑路径统一经 `normalize_pan_path()` 规范为 POSIX `/` 形式；落盘到本地 Windows 文件名一律过 `sanitize_windows_filename()`；文本读写统一 `encoding="utf-8"`。
4. **写操作安全底线**：任何新增的云端写功能必须经过 `ZonePolicy.can_write()` + Dry-Run `plans` + `op_log` 回滚链路。

---

## 3. 扩展路线图（Roadmap）

V1 已覆盖核心闭环，后续可按需独立演进以下方向：

1. **按目录开启的本地语义检索（L1 Embedding）**：针对指定文档目录（如论文/笔记），在 `doc_cache` 旁叠加轻量向量检索（如 `sqlite-vec` 或外部 Embedding API），与现有 FTS5 关键词检索做混合召回。
2. **本地 Web 控制台（`bdx ui`）**：仅绑定 `127.0.0.1` 的轻量页面，用于目录树勾选管理 `exclude_paths` / `shallow_paths`、可视化查看 `audit()` 占比与重复文件、以及页面内审核 Dry-Run 计划并执行/回滚。
3. **收件箱定时归档流水线**：结合 Windows 计划任务与增量扫描，定期对 `/AI_Inbox` 跑确定性规则并输出待审整理摘要。
4. **多存储槽位扩展**：基于 OpenList 原生多网盘特性，将单一 `openlist.mount_path` 扩展为多挂载槽位，实现跨网盘（百度/夸克/阿里云盘/本地 NAS）统一索引与调度。
5. **更多文档格式轻量预览**：在 `downloader.py` 的 `extract_text_preview()` 中，利用标准库 `zipfile + xml` 补齐 `.pptx`、`.xlsx` 与 `.epub` 的零重依赖文本抽取。
6. **分享链接转存插件**：可选集成 `BaiduPCS-Go` 封装 `bdx transfer <share_url>`，打通“转存到 `/AI_Inbox` -> 增量建索引 -> 按需提取”链路。
