# Windows 本地部署指南

本工具在 Windows 上采用免 Docker 原生绿色部署，依赖 `uv`（Python 环境）、`openlist.exe` 和可选的 `aria2c.exe`。

---

## 1. 环境准备

检查是否已安装 `uv`（Python 3.11+）：

```powershell
uv --version
```

若尚未安装，在 PowerShell 执行官方脚本后重开终端：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

---

## 2. 安装依赖与初始化

```powershell
cd D:\bdpan-factory
uv sync
uv run pytest -v   # 全离线 Mock 端到端测试，验证本地环境
uv run bdx init    # 生成目录结构与本机私有的 config/policy.yaml
```

---

## 3. 准备原生二进制并启动本地服务

将以下两个 Windows 可执行文件放入 `bin\` 目录：

1. **`openlist.exe`（必需）**：从 https://github.com/OpenListTeam/OpenList/releases 下载 `windows-amd64` 压缩包并解压放入 `bin\openlist.exe`。
2. **`aria2c.exe`（推荐）**：从 https://github.com/aria2/aria2/releases 下载 `win-64bit` 压缩包并解压放入 `bin\aria2c.exe`（未放置时 `bdx` 会自动回退为内置流式下载）。

启动后台服务（脚本会自动把 OpenList 绑定限制为 `127.0.0.1`，并可在首次启动时直接指定初始管理员密码）：

```powershell
# 首次启动推荐通过 -OpenListAdminPassword 直接初始化管理员密码（OpenList v4.2+）
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1 -OpenListAdminPassword "你的密码"

# 之后日常启动无需重复传密码：
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1
```

停止服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\stop-services.ps1
```

---

## 4. 在 OpenList 挂载百度网盘全盘

1. 浏览器访问 `http://127.0.0.1:5244`，使用 `admin` 和上一步设置的密码登录并进入 **管理 -> 存储 -> 添加 -> 百度网盘**（如需后续重置密码，可先停服务再执行 `.\bin\openlist.exe admin set 新密码 --data .\bin\data`）：
   - **挂载路径**：`/baidu`（需与 `config\policy.yaml` 的 `openlist.mount_path` 保持一致）
   - **根文件夹 ID**：留默认 `/`（即全盘）
   - **刷新令牌（Refresh Token）**：按 OpenList 官方授权页登录 SVIP 百度账号获取并填入保存
3. 将 OpenList 管理员密码写入 `config\policy.yaml` 的 `openlist.password`，或设置为环境变量 `BDX_OPENLIST_PASSWORD`。
4. 验证连通性：
   ```powershell
   uv run bdx doctor
   ```

---

## 5. 首次建索引建议（先排除脏目录，再限速全扫）

```powershell
# 1. 速览全盘前 2 层骨架
uv run bdx scan --depth 2
uv run bdx search --dirs --limit 50

# 2. 按需设置不扫目录与浅扫目录
uv run bdx ignore add "/来自：iPhone" --purge
uv run bdx ignore add "/老游戏备份" --purge
uv run bdx shallow set "/影视" 2
uv run bdx shallow set "/相册" 1
uv run bdx ignore list

# 3. 正式限速建索引（默认 2 req/s，随时可 Ctrl+C 中断）
uv run bdx scan
# 中断后续扫：
uv run bdx scan --resume
```

若想先只扫描少数高价值目录试跑，可启用白名单模式：

```powershell
uv run bdx include-only "/工作资料" "/电子书"
uv run bdx scan
# 恢复全盘模式：
uv run bdx include-only --clear
```

---

## 6. 接入 MCP 客户端

在支持 MCP 的客户端配置文件中加入（按实际目录修改路径）：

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

## 常见问题（FAQ）

- **`bdx doctor` 提示 `OpenList: DOWN`**：确认已执行 `scripts\start-services.ps1`、浏览器能打开 `http://127.0.0.1:5244`，并核对 `config\policy.yaml` 中的 `password` 与 `mount_path`。
- **大文件下载慢或 403**：确认挂载账号处于 SVIP 有效期内，且未修改 `baidu_user_agent: pan.baidu.com`；建议 `aria2.split` 保持在 `8~12`，避免过高并发触发临时限速。
- **如何开启整理写权限**：默认全盘只读（仅 `/AI_Inbox` 在 `zones.active_paths` 中）；如需允许整理其他目录，在 `config\policy.yaml` 的 `zones.active_paths` 中显式添加，并保持重要历史目录在 `zones.frozen_paths` 中。
