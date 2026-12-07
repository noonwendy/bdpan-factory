# Start local OpenList + aria2c services bound strictly to 127.0.0.1 (loopback only)
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\start-services.ps1 -OpenListAdminPassword "YourPassword"

param(
    [string]$OpenListAdminPassword = "",
    [int]$OpenListPort = 5244,
    [string]$Aria2Secret = "",
    [int]$Aria2Port = 6800,
    [int]$MaxConcurrent = 2,
    [int]$Split = 8
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BinDir = Join-Path $ProjectRoot "bin"
$DataDir = Join-Path $ProjectRoot "data"
$DownloadsDir = Join-Path $ProjectRoot "downloads"

New-Item -ItemType Directory -Force -Path $BinDir, $DataDir, $DownloadsDir | Out-Null

$OpenListExe = Join-Path $BinDir "openlist.exe"
$Aria2Exe = Join-Path $BinDir "aria2c.exe"

# 1. Start OpenList (if present)
if (Test-Path $OpenListExe) {
    $running = Get-Process -Name "openlist" -ErrorAction SilentlyContinue
    if ($running) {
        Write-Host "[OpenList] Already running (PID: $($running.Id -join ', '))" -ForegroundColor Green
    } else {
        $olData = Join-Path $BinDir "data"
        New-Item -ItemType Directory -Force -Path $olData | Out-Null

        # Materialize default config.json on first run and enforce loopback-only binding (127.0.0.1)
        $olCfgPath = Join-Path $olData "config.json"
        if (-not (Test-Path $olCfgPath)) {
            & $OpenListExe admin --data $olData --log-std *> $null
        }
        if (Test-Path $olCfgPath) {
            $olCfg = Get-Content $olCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($olCfg.scheme) {
                $olCfg.scheme.address = "127.0.0.1"
                $olCfg.scheme.http_port = $OpenListPort
                $olCfg | ConvertTo-Json -Depth 12 | Set-Content -Path $olCfgPath -Encoding UTF8
            }
        }

        if ($OpenListAdminPassword -ne "") {
            $env:OPENLIST_ADMIN_PASSWORD = $OpenListAdminPassword
        }

        $olLog = Join-Path $DataDir "openlist.log"
        $olErrLog = Join-Path $DataDir "openlist.err.log"
        Start-Process -FilePath $OpenListExe `
            -ArgumentList "server", "--data", $olData, "--log-std" `
            -WorkingDirectory $BinDir `
            -WindowStyle Hidden `
            -RedirectStandardOutput $olLog `
            -RedirectStandardError $olErrLog
        Write-Host "[OpenList] Started at http://127.0.0.1:$OpenListPort (log: $olLog)" -ForegroundColor Green
    }
} else {
    Write-Host "[OpenList] Not found at $OpenListExe" -ForegroundColor Yellow
    Write-Host "           Download Windows release from https://github.com/OpenListTeam/OpenList/releases" -ForegroundColor Yellow
}

# 2. Start aria2c RPC daemon (if present)
if (Test-Path $Aria2Exe) {
    $running = Get-Process -Name "aria2c" -ErrorAction SilentlyContinue
    if ($running) {
        Write-Host "[aria2c]   Already running (PID: $($running.Id -join ', '))" -ForegroundColor Green
    } else {
        $ariaLog = Join-Path $DataDir "aria2.log"
        $argsList = @(
            "--enable-rpc=true",
            "--rpc-listen-all=false",
            "--rpc-listen-port=$Aria2Port",
            "--dir=$DownloadsDir",
            "--max-concurrent-downloads=$MaxConcurrent",
            "--split=$Split",
            "--max-connection-per-server=$Split",
            "--min-split-size=4M",
            "--continue=true",
            "--user-agent=pan.baidu.com",
            "--file-allocation=none",
            "--log=$ariaLog",
            "--log-level=warn"
        )
        if ($Aria2Secret -ne "") {
            $argsList += "--rpc-secret=$Aria2Secret"
        }
        Start-Process -FilePath $Aria2Exe `
            -ArgumentList $argsList `
            -WorkingDirectory $ProjectRoot `
            -WindowStyle Hidden
        Write-Host "[aria2c]   Started RPC at http://127.0.0.1:$Aria2Port/jsonrpc (log: $ariaLog)" -ForegroundColor Green
    }
} else {
    Write-Host "[aria2c]   Not found at $Aria2Exe (optional: bdx will auto-fallback to direct download)" -ForegroundColor Yellow
    Write-Host "           Download Windows release from https://github.com/aria2/aria2/releases" -ForegroundColor Yellow
}
