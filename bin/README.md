# 本地原生二进制目录 (`bin/`)

请将以下两个 Windows 原生可执行文件放到本目录（均已被 `.gitignore` 忽略，不会上传到 Git）：

1. **`openlist.exe`**（必需）：从 https://github.com/OpenListTeam/OpenList/releases 下载 Windows amd64 版本并解压放入此目录。
2. **`aria2c.exe`**（推荐）：从 https://github.com/aria2/aria2/releases 下载 Windows 64-bit 版本并解压放入此目录。

放好后在项目根目录运行：
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1
```
