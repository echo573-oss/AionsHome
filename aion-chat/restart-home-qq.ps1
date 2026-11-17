param([switch]$CheckOnly, [switch]$StartOnly)

# User-run reload helper. Include the old QQ port for upgrades.
$ErrorActionPreference = 'Stop'
$workspacePath = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $workspacePath '.venv\Scripts\python.exe'
$serverPath = Join-Path $workspacePath 'aion-chat'
$baseUrl = 'http://127.0.0.1:8080'
$outputPath = Join-Path $serverPath 'data\home-reload.stdout.log'
$errorPath = Join-Path $serverPath 'data\home-reload.stderr.log'
$siwcStarter = Join-Path $workspacePath 'scripts\start-siwc-sidecar.ps1'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    throw "AionHome Python environment missing: $pythonPath"
}

function Test-HomePages {
    foreach ($page in @(
        @{Path='/chat'; Marker='id="chatTitle"'},
        @{Path='/kitchen'; Marker='id="kitchenTitle"'},
        @{Path='/music-box'; Marker='music-box.js'}
    )) {
        try {
            $result = Invoke-WebRequest -UseBasicParsing ($baseUrl + $page.Path) -TimeoutSec 2
            if ($result.StatusCode -ne 200 -or $result.Content -notmatch [regex]::Escape($page.Marker)) {
                throw 'Unexpected page'
            }
        } catch {
            throw "Page $($page.Path) is unavailable or served the wrong content."
        }
    }
}

function Show-SiwcStatus {
    try {
        $health = Invoke-RestMethod "$baseUrl/api/siwc/health" -TimeoutSec 3
        if (-not $health.ok) { throw 'Unhealthy sidecar' }
        Write-Host 'SIWC health: OK.'
    } catch {
        Write-Warning 'SIWC health check failed. Other model routes can still be used.'
    }
}

function Test-LocalProxyPort {
    param([string]$ProxyUrl)
    # 只有本机端口才需要探活；远端代理地址照原样使用。
    if (-not $ProxyUrl) { return $false }
    $match = [regex]::Match($ProxyUrl, '^(?:https?://)?(?:127\.0\.0\.1|localhost|::1):(\d+)')
    if (-not $match.Success) { return $true }
    $port = [int]$match.Groups[1].Value
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

function Get-LiveLocalProxy {
    # 代理软件换了端口之后，系统环境变量常常还指着旧端口。
    # 死代理比没代理更糟：请求会被送到没人监听的端口，直接 refused。
    $current = $env:HTTPS_PROXY
    if ($current -and (Test-LocalProxyPort $current)) { return $current }
    foreach ($port in @(7688, 7689, 7897, 7898, 7899, 7890, 7891, 7892, 7893, 1080, 10808, 10809, 9090)) {
        if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
            return "http://127.0.0.1:$port"
        }
    }
    return $null
}

function Clear-DeadProxyVars {
    # 清掉指向已关闭端口的代理变量，让流量走本机 TUN。
    foreach ($key in @('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy')) {
        $value = [Environment]::GetEnvironmentVariable($key, 'Process')
        if ($value -and -not (Test-LocalProxyPort $value)) {
            Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue
            Write-Host "Removed dead proxy variable ${key} ($value)."
        }
    }
}

$targets = @()
$ports = if ($StartOnly -or $CheckOnly) { @(8080) } else { @(8080, 18788, 8788) }
foreach ($servicePort in $ports) {
    $listener = Get-NetTCPConnection -LocalPort $servicePort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $listener) { continue }
    $serviceProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    # A Windows venv launcher may own the child interpreter that holds the port.
    $parentProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($serviceProcess.ParentProcessId)"
    $ownInterpreter = ($serviceProcess.ExecutablePath -eq $pythonPath -or $parentProcess.ExecutablePath -eq $pythonPath)
    $ownCommand = $serviceProcess.CommandLine -match [regex]::Escape($workspacePath + '\')
    if ((-not $ownInterpreter -and -not $ownCommand) -or
        ($servicePort -eq 8080 -and $serviceProcess.CommandLine -notmatch '(?:main\.py|uvicorn\s+main:app)') -or
        ($servicePort -ne 8080 -and $serviceProcess.CommandLine -notmatch 'qq_social\.worker')) {
        # The legacy port may have been taken by an unrelated app since upgrading.
        if ($servicePort -eq 8788) { continue }
        throw "Port $servicePort belongs to an unexpected process; nothing was stopped."
    }
    $targets += $serviceProcess
}
if (-not $CheckOnly -and -not $StartOnly) {
    $seenIds = @{}
    foreach ($t in $targets) { $seenIds[[int]$t.ProcessId] = $true }
    $orphanCandidates = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
        $_.CommandLine -match '(?:^|["''\s\\/])main\.py(?:\s|$|["''])' -and
        -not $seenIds.ContainsKey([int]$_.ProcessId)
    })
    $orphanList = @()
    foreach ($cand in $orphanCandidates) {
        $candParent = if ($cand.ParentProcessId) { Get-CimInstance Win32_Process -Filter "ProcessId=$($cand.ParentProcessId)" } else { $null }
        $ownInterpreter = ($cand.ExecutablePath -eq $pythonPath -or ($candParent -and $candParent.ExecutablePath -eq $pythonPath))
        $ownCommand = $cand.CommandLine -match [regex]::Escape($workspacePath + '\')
        if ($ownInterpreter -or $ownCommand) {
            $orphanList += $cand
            $seenIds[[int]$cand.ProcessId] = $true
        }
    }
    # Stop child interpreters before any uv venv launcher parents.
    $targets += @($orphanList | Sort-Object { if ($_.ExecutablePath -eq $pythonPath) { 1 } else { 0 } }, ProcessId)
}
if ($CheckOnly) {
    Test-HomePages
    Write-Host 'Chat, kitchen and music box: OK.'
    Show-SiwcStatus
    exit 0
}

if (Test-Path -LiteralPath $siwcStarter -PathType Leaf) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $siwcStarter
} else {
    Write-Warning 'SIWC launcher is missing.'
}
if (-not $StartOnly) {
    foreach ($serviceProcess in $targets) {
        $current = Get-CimInstance Win32_Process -Filter "ProcessId=$($serviceProcess.ProcessId)"
        if ($current -and $current.CreationDate -eq $serviceProcess.CreationDate) {
            # 进程可能在检查之后自行退出（子进程先走一步很常见）。
            # 这种"已经不在了"不该中断整个重启，只有真的停不掉才报错。
            try {
                Stop-Process -Id $serviceProcess.ProcessId -ErrorAction Stop
            } catch {
                if (Get-Process -Id $serviceProcess.ProcessId -ErrorAction SilentlyContinue) { throw }
            }
        }
    }
}
if (-not $StartOnly -or -not $targets) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $errorPath) | Out-Null
    $oldAgyProxy = $env:AION_AGY_PROXY
    $oldGeminiProxy = $env:AION_GEMINI_PROXY
    $oldHttpProxy = $env:HTTP_PROXY
    $oldHttpsProxy = $env:HTTPS_PROXY
    $oldAllProxy = $env:ALL_PROXY
    $oldPythonUtf8 = $env:PYTHONUTF8
    $oldPythonIoEncoding = $env:PYTHONIOENCODING
    try {
        $env:PYTHONUTF8 = '1'
        $env:PYTHONIOENCODING = 'utf-8:backslashreplace'
        Clear-DeadProxyVars
        $liveProxy = Get-LiveLocalProxy
        if ($liveProxy) {
            $env:HTTP_PROXY = $liveProxy
            $env:HTTPS_PROXY = $liveProxy
            $env:ALL_PROXY = $liveProxy
            if (-not $env:AION_AGY_PROXY -or -not (Test-LocalProxyPort $env:AION_AGY_PROXY)) {
                $env:AION_AGY_PROXY = $liveProxy
            }
            if (-not $env:AION_GEMINI_PROXY -or -not (Test-LocalProxyPort $env:AION_GEMINI_PROXY)) {
                $env:AION_GEMINI_PROXY = $liveProxy
            }
            Write-Host "Local proxy in use: $liveProxy"
        } else {
            Write-Warning 'No local proxy detected; model traffic will rely on the system TUN tunnel.'
        }
        $started = Start-Process -FilePath $pythonPath -ArgumentList '-u','main.py' -WorkingDirectory $serverPath -WindowStyle Hidden -RedirectStandardOutput $outputPath -RedirectStandardError $errorPath -PassThru
    } finally {
        $env:AION_AGY_PROXY = $oldAgyProxy
        $env:AION_GEMINI_PROXY = $oldGeminiProxy
        $env:HTTP_PROXY = $oldHttpProxy
        $env:HTTPS_PROXY = $oldHttpsProxy
        $env:ALL_PROXY = $oldAllProxy
        $env:PYTHONUTF8 = $oldPythonUtf8
        $env:PYTHONIOENCODING = $oldPythonIoEncoding
    }
}

$deadline = (Get-Date).AddSeconds(55)
do {
    if ($started -and $started.HasExited) { throw "AionHome exited. See $errorPath" }
    try {
        Test-HomePages
        Write-Host "Chat, kitchen and music box: OK. $baseUrl"
        Show-SiwcStatus
        if (-not $StartOnly) {
            try {
                $status = Invoke-RestMethod "$baseUrl/api/qq-social/status" -TimeoutSec 3
                if ($null -eq $status.settings.bring_home) { throw 'Unexpected QQ status' }
                Write-Host 'QQ status endpoint: OK. Check account connection on the QQ page.'
            } catch {
                Write-Warning 'QQ status endpoint did not respond. Check the QQ page.'
            }
        }
        exit 0
    } catch {
        $lastFailure = $_.Exception.Message
    }
    if ($StartOnly -and $targets) { break }
    Start-Sleep -Seconds 1
} while ((Get-Date) -lt $deadline)
throw "$lastFailure Check $errorPath or use the restart launcher if an older server is already running."
