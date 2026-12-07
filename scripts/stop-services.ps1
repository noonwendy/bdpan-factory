# 停止本机启动的 OpenList 与 aria2c 后台进程
$ErrorActionPreference = "SilentlyContinue"

foreach ($procName in @("openlist", "aria2c")) {
    $procs = Get-Process -Name $procName -ErrorAction SilentlyContinue
    if ($procs) {
        $procs | Stop-Process -Force
        Write-Host "Stopped $procName ($($procs.Count) process(es))" -ForegroundColor Green
    } else {
        Write-Host "$procName is not running" -ForegroundColor DarkGray
    }
}
