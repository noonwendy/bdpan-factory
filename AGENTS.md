# AGENTS.md

`bdpan-factory` 是一个运行在本地 Windows 上的百度网盘（SVIP）全盘索引与按需调度工具，提供统一 CLI（`bdx`）与 Stdio MCP Server（`bdx mcp`）。

## 项目速览

- **控制面 / 数据面解耦**：本地 SQLite WAL（`data/catalog.db` + `FTS5 trigram`）负责检索、体检与规则预演；本地 `openlist.exe`（`127.0.0.1:5244`）负责全盘 OAuth 挂载与直链换取；本地 `aria2c.exe`（`127.0.0.1:6800`）负责限并发 SVIP 下载，离线时自动回退流式 `httpx`。
- **核心门面**：所有业务能力统一经由 `src/bdpan_factory/factory.py`（`PanFactory`）暴露，`cli.py` 与 `mcp_server.py` 均为薄适配层。
- **详细文档**：
  - 部署步骤：`docs/SETUP.md`
  - 架构与流程：`docs/ARCHITECTURE.md`
  - Schema 与接口契约：`docs/DATAFLOW_AND_SCHEMA.md`
  - 开发规范与路线图：`docs/DEVELOPMENT.md`

## 常用命令

```powershell
uv sync
uv run pytest -v
uv run bdx init
uv run bdx doctor
```

## 工程约束（修改代码时需保持）

1. **单一真相源**：新增能力优先实现在 `PanFactory`，再分别接入 `cli.py`（保持 `--json` 输出）与 `mcp_server.py`。
2. **写操作安全边界**：所有云端移动/重命名/删除必须通过 `ZonePolicy.can_write()` 校验（`frozen_paths` 优先于 `active_paths`），遵循 `plan (Dry-Run)` -> `apply` -> `rollback`，删除统一映射为移动至 `/_AI_Trash/日期/`。
3. **扫描与下载防风控**：保留 `SelectiveScanner` 的令牌桶限速与选择性排除（`exclude_paths` / `exclude_names` / `exclude_globs` / `shallow_paths` / `include_only`）；下载并发默认温和（`split <= 12`、`max-concurrent-downloads <= 3`），对百度直链保持 `User-Agent: pan.baidu.com`。
4. **Windows 路径与编码**：网盘路径统一经 `normalize_pan_path()` 转 POSIX 格式；导出到本地磁盘的文件名必须过 `sanitize_windows_filename()`；临时缓存采用扁平 `<md5>.<ext>` 命名；文本读写显式使用 UTF-8。
5. **本地服务安全**：`openlist.exe` 与 `aria2c.exe` 默认仅监听 `127.0.0.1`；严禁将 `config/policy.yaml`、Token、密码或 `data/*.db` 提交到 Git。
6. **先测 Mock**：扩展功能后优先在 `tests/test_factory_e2e.py` 的本地 Mock 环境中补齐测试并跑通 `uv run pytest -v`。
