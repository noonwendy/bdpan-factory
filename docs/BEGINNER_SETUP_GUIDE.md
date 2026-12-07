# 零基础 Windows 搭建指南（给喜欢折腾 AI 的你）

> 这份指南不需要你懂后端开发、Docker 或 Linux。
> 你只需要有一台 **Windows 电脑**、一个 **百度网盘 SVIP 账号**，以及任意一个顺手的 **AI 编程/对话工具**（如 Cursor、Antigravity、Claude Code、Trae 等）。

---

## 最省事的启动姿势：直接把下面这段话发给你的 AI

把本仓库下载到本地文件夹（比如 `D:\bdpan-factory`），用你的 AI 工具打开这个文件夹，直接复制下面这段话发给它：

```text
我刚拿到这个 bdpan-factory 项目，我对开发技术不太熟。
请你先阅读仓库根目录的 AGENTS.md 和 docs/BEGINNER_SETUP_GUIDE.md，
然后用通俗易懂的中文，每次只给我 1 个小步骤，手把手带我在本地 Windows 电脑上把环境装好、
把我的百度网盘通过 OpenList 接进来、挑好不需要扫描的目录，并最终把 MCP 配进你这里让我能直接对话找文件和下载。
```

如果你想自己跟着做一遍（也很简单，一共 5 步），继续往下看即可。

---

## 第一步：安装 `uv`（Python 一键环境管理工具）

按 `Win + X` 打开 **终端 / PowerShell**，输入下面命令检查是否已有 `uv`：

```powershell
uv --version
```

如果提示找不到命令，执行下面这行官方安装脚本（装完关掉重开一次终端）：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

---

## 第二步：初始化项目并跑一次“离线模拟演练”

进入项目文件夹，安装依赖并跑一次自带的模拟测试（**这一步完全离线，不会碰你的真实网盘**）：

```powershell
cd D:\bdpan-factory
uv sync
uv run pytest -v
uv run bdx init
```

只要看到 `6 passed`，就说明你电脑上的 Python、SQLite 中文检索、ZIP 透视、CLI 和 MCP 全部就绪了！
同时项目里会自动生成一份专属配置：`config\policy.yaml`。

---

## 第三步：放入两个小工具（`openlist.exe` 和 `aria2c.exe`）

这套小工厂不用装笨重的 Docker，只需要把两个绿色原生 Windows 程序放到项目里的 `bin\` 文件夹即可：

1. **OpenList（必需，负责帮我们安全登录百度网盘全盘）**
   - 下载地址：https://github.com/OpenListTeam/OpenList/releases
   - 找到文件名带 `windows-amd64.zip` 的压缩包下载，解压出 `openlist.exe`，放进 `D:\bdpan-factory\bin\openlist.exe`。
2. **aria2c（推荐，负责把你的 SVIP 带宽跑满）**
   - 下载地址：https://github.com/aria2/aria2/releases
   - 找到带 `win-64bit` 的压缩包下载，解压出 `aria2c.exe`，放进 `D:\bdpan-factory\bin\aria2c.exe`。
   - *注：如果暂时懒得装 `aria2c`，也能先跑，程序会自动用内置下载器兜底。*

放好之后，一键启动后台服务（它们都**只监听你本机 `127.0.0.1`**，外网访问不到）：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1
```

---

## 第四步：在 OpenList 里挂载你的百度网盘全盘

1. 打开 `data\openlist.log` 找到首次启动打印出来的初始管理员密码（如果没看到，可以运行 `.\bin\openlist.exe admin random --data .\bin\data` 重新生成一个）。
2. 浏览器访问 `http://127.0.0.1:5244`，用账号 `admin` 和刚才的密码登录，点底部 **「管理」** 进入后台。
3. 左侧点 **「存储」 -> 「添加」**，驱动选择 **「百度网盘」**：
   - **挂载路径**：填 `/baidu`
   - **根文件夹 ID**：保持默认 `/`（代表全盘历史文件）
   - **刷新令牌（Refresh Token）**：点击 OpenList 官方文档里提供的百度网盘授权链接，登录你的 **SVIP 百度账号**，把拿到的长字符串粘贴进去
   - 点击保存，看到状态变为 `work` 就成功了！
4. 打开项目里的 `config\policy.yaml`，把第 8 行的 `password: ""` 改成你的 OpenList 管理员密码（或者把它设成系统环境变量 `BDX_OPENLIST_PASSWORD`，更安全）。
5. 回到终端做一次体检：
   ```powershell
   uv run bdx doctor
   ```
   看到 `OpenList: OK` 就彻底打通了！

---

## 第五步：先挑“不扫的目录”，再建全盘极速索引

历史网盘往往有几十万个文件，**最聪明的用法是先花 5 秒看一眼顶层骨架，把手机相册、老游戏、私密目录先排除掉，再开始正式扫描**：

```powershell
# 1. 5 秒速览全盘前 2 层目录结构
uv run bdx scan --depth 2

# 2. 列出顶层目录，看看有哪些不想扫
uv run bdx search --dirs --limit 50

# 3. 把彻底不想扫的目录加进黑名单（--purge 会连同已扫进去的记录一起清掉）
uv run bdx ignore add "/来自：iPhone" --purge
uv run bdx ignore add "/老游戏安装包" --purge

# 4. 有些目录想“知道里面有啥大文件夹，但不扫底层几万个文件”，设为浅扫：
uv run bdx shallow set "/影视" 2
uv run bdx shallow set "/相册" 1

# 5. 查看当前的扫描范围规则
uv run bdx ignore list

# 6. 正式开始限速建索引（默认每秒 2 次请求，保护账号；随时 Ctrl+C 暂停）
uv run bdx scan

# 如果中途关机或暂停了，下次接着断点续扫：
uv run bdx scan --resume
```

> **小贴士（白名单试跑）**：如果一开始只想先拿 2 个文件夹体验效果，可以切到白名单模式：
> ```powershell
> uv run bdx include-only "/工作资料" "/电子书"
> uv run bdx scan
> # 玩顺手了想切回全盘：
> uv run bdx include-only --clear
> ```

---

## 第六步：把小工厂接进你的 AI 客户端（MCP）

在你的 AI 客户端（Cursor / Antigravity / Claude Code / Codex 等）的 MCP 配置文件里加上这一段（注意把路径改成你自己的文件夹）：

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

配置好重启 AI 客户端，就可以直接用自然语言指挥它了，例如：
- *“帮我查一下我网盘里有哪些关于合同模板的文件，看看有没有重复占用空间大的？”*
- *“帮我零流量透视一下 `/资料/2023全套教程.zip` 里面有哪些 PDF，把里面讲架构的那一份单独提取下载到我桌面。”*
- *“把 `/个人相册` 加进扫描排除名单，顺便从索引里清掉。”*

---

## 常见问题排查（FAQ）

- **Q：运行 `bdx doctor` 提示 `OpenList: DOWN`？**
  - 先检查 `scripts\start-services.ps1` 是否已运行，浏览器能否打开 `http://127.0.0.1:5244`；再检查 `config\policy.yaml` 里的 `password` 和 `mount_path`（必须和你在 OpenList 里填的挂载路径一致，比如 `/baidu`）。
- **Q：大文件下载速度慢或者报 403？**
  - 确认 OpenList 挂载的账号目前处于 **SVIP 会员有效期**；
  - 确认 `config\policy.yaml` 里 `baidu_user_agent: pan.baidu.com` 没有被删改；
  - 不要把 `aria2.split` 改太大（建议保持 `8~12`），短时间开太高并发反而容易触发百度临时限速。如果触发了，停用几小时自动恢复。
- **Q：怎么停止后台运行的 OpenList 和 aria2c？**
  - 运行 `powershell -ExecutionPolicy Bypass -File .\scripts\stop-services.ps1` 即可一键关停。
- **Q：AI 会不会一不小心把我十几年的老文件删掉？**
  - 不会。默认全盘都是**只读模式**，只有你亲手写进 `zones.active_paths` 的目录（默认只有 `/AI_Inbox`）才允许 AI 提出移动/重命名计划；而且所有变更都强制先出预览单（Dry-Run），删除一律改成移入 `/_AI_Trash/日期/`，随时支持一键 `rollback` 撤销。
