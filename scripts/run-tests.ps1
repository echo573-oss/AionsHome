<#
.SYNOPSIS
    AionsHome 测试入口：定向测试、快速 CI、扩展慢测与浏览器测试。
.DESCRIPTION
    -Profile fast：清单内的主站 unittest、pytest、JS、会客室单测和 Android JVM。
    -Profile slow：主站剩余 Python/JS、会客室剩余 Python（不含 Playwright）。
    -Profile browser：单独运行主站 Playwright 测试，含未以 _browser 命名的文件。
    真设备回归不由本脚本启动；按 aion-chat/docs/devices.md 准备 Android 并在真机操作。
    不传 Profile 时保留主站的 -Suite / -Name / -Filter 定向调用。
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Profile fast
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Profile slow
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Profile browser
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Name test_reply_timing
#>
param(
    [ValidateSet('fast', 'slow', 'browser')][string]$Profile,
    [ValidateSet('python', 'pytest', 'js', 'all')][string]$Suite = 'python',
    [string]$Name = '',
    [string]$Filter = 'test_*',
    # 可指定 CI 已配置的会客室专用环境，不回退到主站环境。
    [string]$LoungePython,
    [switch]$FailFast,
    [switch]$Quiet,
    [switch]$VerboseOutput
)

$ErrorActionPreference = 'Stop'
$total = [Diagnostics.Stopwatch]::StartNew()
if ($Profile -and ($PSBoundParameters.ContainsKey('Suite') -or
        $PSBoundParameters.ContainsKey('Name') -or $PSBoundParameters.ContainsKey('Filter'))) {
    throw '-Profile 不能和 -Suite、-Name、-Filter 一起使用。'
}
if ($Name -and $Name -notmatch '^test_[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$') {
    throw '-Name 必须是 test_ 开头的 unittest 模块名，也可以附带类和方法名。'
}

$showFullOutput = $VerboseOutput -and -not $Quiet
$workspace = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$serverDir = Join-Path $workspace 'aion-chat'
$python = Join-Path $workspace '.venv\Scripts\python.exe'
$loungeDir = Join-Path $workspace 'AionsHome-Visitor-Lounge'
$loungeTestDir = Join-Path $loungeDir 'tests'
if ($LoungePython) {
    $LoungePython = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($LoungePython)
} else {
    $LoungePython = Join-Path $loungeDir '.venv\Scripts\python.exe'
}
$androidDir = Join-Path $workspace 'AionApp'
$pythonRunner = Join-Path $PSScriptRoot 'test-runner-python.py'
$nodeReporter = [Uri]::new((Join-Path $PSScriptRoot 'test-runner-node.cjs')).AbsoluteUri

function Get-TestNames([string]$Root, [string]$Pattern) {
    if (Test-Path -LiteralPath $Root -PathType Container) {
        Get-ChildItem -LiteralPath $Root -Filter $Pattern -File | Sort-Object Name |
            Select-Object -ExpandProperty Name
    }
}

function Test-IsBrowserFile([string]$Name) {
    $path = Join-Path $serverDir $Name
    return $Name -like '*_browser.js' -or ((Test-Path -LiteralPath $path -PathType Leaf) -and
        (Select-String -LiteralPath $path -Pattern '\bplaywright\b|PLAYWRIGHT_PATH' -Quiet))
}

$plan = [Collections.Generic.List[object]]::new()
function Add-TestSuite([string]$Label, [string]$Mode, [string]$Root, [string[]]$Targets,
        [switch]$AllowEmpty, [switch]$Browser) {
    $plan.Add([pscustomobject]@{
        Label = $Label; Mode = $Mode; Root = $Root; Targets = @($Targets | Where-Object { $_ })
        AllowEmpty = [bool]$AllowEmpty; Browser = [bool]$Browser
    })
}

if ($Profile) {
    $groups = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'test-profiles.json') -Raw -Encoding UTF8 |
        ConvertFrom-Json
    if ($Profile -eq 'fast') {
        $overlap = @($groups.mainJs | Where-Object { Test-IsBrowserFile $_ })
        if ($overlap.Count) { throw "fast 清单包含浏览器测试：$($overlap -join ', ')" }
        Add-TestSuite '主站 / unittest' 'unittest' $serverDir $groups.mainUnittest
        Add-TestSuite '主站 / pytest' 'pytest' $serverDir $groups.mainPytest
        Add-TestSuite '主站 / node:test' 'node' $serverDir $groups.mainJs
        Add-TestSuite '会客室 / pytest' 'lounge' $loungeTestDir $groups.loungePytest
        Add-TestSuite 'Android / JVM JUnit' 'android' $androidDir @()
    } elseif ($Profile -eq 'slow') {
        $allPy = @(Get-TestNames $serverDir 'test_*.py')
        $allJs = @(Get-TestNames $serverDir 'test_*.js')
        $loungePy = @(Get-TestNames $loungeTestDir 'test_*.py')
        Add-TestSuite '主站扩展 / unittest' 'unittest' $serverDir @($allPy | Where-Object { $_ -notin $groups.mainUnittest })
        Add-TestSuite '主站扩展 / pytest' 'pytest' $serverDir @($allPy | Where-Object { $_ -notin $groups.mainPytest })
        Add-TestSuite '主站扩展 / node:test' 'node' $serverDir @($allJs | Where-Object { $_ -notin $groups.mainJs -and -not (Test-IsBrowserFile $_) })
        Add-TestSuite '会客室扩展 / pytest' 'lounge' $loungeTestDir @($loungePy | Where-Object { $_ -notin $groups.loungePytest })
    } else {
        $browserTests = @(Get-TestNames $serverDir 'test_*.js' | Where-Object { Test-IsBrowserFile $_ })
        Add-TestSuite '主站 / Playwright' 'node' $serverDir $browserTests -Browser
    }
} else {
    $py = @(Get-TestNames $serverDir "$Filter.py")
    # -Suite all 定向运行时可以只匹配一种框架；全都没跑仍失败。
    $allowEmpty = $Suite -eq 'all' -and $Filter -ne 'test_*'
    if ($Suite -in @('python', 'all')) {
        $targets = if ($Name) { @($Name) } else { $py }
        Add-TestSuite '主站 / unittest' 'unittest' $serverDir $targets -AllowEmpty:$allowEmpty
    }
    if ($Suite -in @('pytest', 'all')) {
        Add-TestSuite '主站 / pytest' 'pytest' $serverDir $py -AllowEmpty:$allowEmpty
    }
    if ($Suite -in @('js', 'all')) {
        Add-TestSuite '主站 / node:test' 'node' $serverDir @(Get-TestNames $serverDir "$Filter.js") -AllowEmpty:$allowEmpty
    }
}

function Invoke-Native([string]$Exe, [string[]]$Arguments, [switch]$TailOnly) {
    if ($showFullOutput) { Write-Host ("  {0} {1}" -f $Exe, ($Arguments -join ' ')) -ForegroundColor DarkGray }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $tail = [Collections.Generic.Queue[string]]::new()
        & $Exe @Arguments 2>&1 | ForEach-Object {
            $line = if ($_ -is [Management.Automation.ErrorRecord]) { $_.Exception.Message } else { [string]$_ }
            if ($TailOnly -and -not $showFullOutput) {
                if ($tail.Count -ge 45) { $null = $tail.Dequeue() }
                $tail.Enqueue($line)
            } else { Write-Host $line }
        }
        $code = $LASTEXITCODE
        if ($code -ne 0) { foreach ($line in $tail) { Write-Host $line } }
        return $code
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Get-MissingRuntime($Test) {
    switch ($Test.Mode) {
        { $_ -in @('unittest', 'pytest') } {
            if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
                return "找不到主站 Python：$python；请先安装主站测试环境。"
            }
        }
        'lounge' {
            if (-not (Test-Path -LiteralPath $LoungePython -PathType Leaf)) {
                return "找不到会客室 Python：$LoungePython；请在会客室专用环境安装 .[test]，或用 -LoungePython 指定该环境。"
            }
        }
        'node' {
            if (-not (Get-Command node -CommandType Application -ErrorAction SilentlyContinue)) {
                return 'PATH 找不到 Node.js；请安装 Node 24 或更新版本。'
            }
        }
        'android' {
            if ($env:JAVA_HOME) {
                foreach ($tool in @('java.exe', 'javac.exe')) {
                    if (-not (Test-Path -LiteralPath (Join-Path $env:JAVA_HOME "bin\$tool") -PathType Leaf)) {
                        return 'JAVA_HOME 未指向完整 JDK；需同时具备 java 和 javac。'
                    }
                }
            } elseif (-not (Get-Command java -CommandType Application -ErrorAction SilentlyContinue) -or
                    -not (Get-Command javac -CommandType Application -ErrorAction SilentlyContinue)) {
                return '找不到 JDK；请设置 JAVA_HOME 或把 java、javac 加入 PATH。'
            }
            foreach ($file in @('gradlew.bat', 'gradle\wrapper\gradle-wrapper.jar', 'gradle\wrapper\gradle-wrapper.properties')) {
                if (-not (Test-Path -LiteralPath (Join-Path $androidDir $file) -PathType Leaf)) {
                    return "缺少 Android Gradle Wrapper 文件：$file"
                }
            }
            if (-not (Test-Path -LiteralPath (Join-Path $androidDir 'local.properties') -PathType Leaf) -and
                    -not $env:ANDROID_HOME -and -not $env:ANDROID_SDK_ROOT) {
                return '找不到 Android SDK 配置；请设置 ANDROID_HOME 或 AionApp/local.properties。'
            }
        }
    }
}

function Invoke-PythonSuite($Test, [string]$ReportPath) {
    $exe = if ($Test.Mode -eq 'lounge') { $LoungePython } else { $python }
    $arguments = @('-B', $pythonRunner, $Test.Mode, $ReportPath)
    if ($showFullOutput) { $arguments += '--verbose' }
    if ($FailFast) { $arguments += '--fail-fast' }
    $prefix = if ($Test.Mode -eq 'lounge') { 'tests/' } else { '' }
    $arguments += @($Test.Targets | ForEach-Object { $prefix + $_ })
    return Invoke-Native $exe $arguments
}

function Invoke-NodeSuite($Test, [string]$ReportPath) {
    $node = (Get-Command node -CommandType Application | Select-Object -First 1).Source
    $version = & $node --version
    if ($LASTEXITCODE -ne 0 -or "$version" -notmatch '^v(\d+)\.' -or [int]$Matches[1] -lt 24) {
        throw "Node 版本无法运行此入口：$version；需要 Node 24 或更新版本。"
    }
    # 旧 -Suite js 仍能运行定向浏览器测试；fast/slow 不依赖 Playwright。
    if (-not $Profile -or $Test.Browser) {
        $cache = Join-Path $HOME '.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules'
        if (Test-Path -LiteralPath $cache -PathType Container) {
            $env:NODE_PATH = if ($env:NODE_PATH) { "$cache;$env:NODE_PATH" } else { $cache }
            if (-not $env:PLAYWRIGHT_PATH) { $env:PLAYWRIGHT_PATH = Join-Path $cache 'playwright' }
        }
    }
    $env:AIONSHOME_TEST_REPORT = $ReportPath
    $env:AIONSHOME_TEST_VERBOSE = if ($showFullOutput) { '1' } else { '0' }
    $arguments = @('--test', "--test-reporter=$nodeReporter", '--test-reporter-destination=stdout')
    if ($showFullOutput) { $arguments += @('--test-reporter=spec', '--test-reporter-destination=stdout') }
    return Invoke-Native $node ($arguments + $Test.Targets)
}

function Invoke-AndroidSuite([string]$ReportPath) {
    # 在 AGP 注册和配置任务后重定向 XML，否则 AGP 会覆盖报告路径。
    # 只读本次运行的 JUnit XML，旧报告或 Gradle 零退出码不能充当通过证据。
    $xmlDir = [IO.Path]::ChangeExtension($ReportPath, 'junit')
    $initScript = [IO.Path]::ChangeExtension($ReportPath, 'gradle')
    $env:AIONSHOME_TEST_JUNIT_DIR = $xmlDir
    Set-Content -LiteralPath $initScript -Encoding ASCII -Value @'
gradle.projectsEvaluated {
    gradle.rootProject.project(':app').tasks.named('testDebugUnitTest', org.gradle.api.tasks.testing.Test).configure {
        reports.junitXml.required.set(true)
        reports.junitXml.outputLocation.set(new File(System.getenv('AIONSHOME_TEST_JUNIT_DIR')))
    }
}
'@
    $code = Invoke-Native (Join-Path $androidDir 'gradlew.bat') @(
        '--console=plain', '--no-configuration-cache', '--no-build-cache', '-I', $initScript,
        ':app:testDebugUnitTest', '--rerun'
    ) -TailOnly
    if (Test-Path -LiteralPath $xmlDir -PathType Container) {
        $reports = @(Get-ChildItem -LiteralPath $xmlDir -Filter 'TEST-*.xml' -File)
        if ($reports.Count) {
            $counts = @{ passed = 0; failed = 0; skipped = 0 }
            foreach ($report in $reports) {
                [xml]$xml = Get-Content -LiteralPath $report.FullName -Raw -Encoding UTF8
                foreach ($case in $xml.SelectNodes('/testsuite/testcase')) {
                    if ($case.SelectSingleNode('failure|error')) {
                        $counts.failed++
                        Write-Host ("FAIL: {0}.{1}" -f $case.GetAttribute('classname'), $case.GetAttribute('name'))
                    } elseif ($case.SelectSingleNode('skipped')) { $counts.skipped++ }
                    else { $counts.passed++ }
                }
            }
            $counts | ConvertTo-Json -Compress | Set-Content -LiteralPath $ReportPath -Encoding ASCII
        }
    }
    return $code
}

function Invoke-TestSuite($Test, [int]$Index) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $row = [pscustomobject]@{
        Module = $Test.Label; Passed = $null; Failed = $null; Skipped = $null
        Seconds = 0; Status = '失败'; Ok = $false
    }
    Write-Host ''
    Write-Host ("== {0} ==" -f $Test.Label) -ForegroundColor Cyan
    try {
        $missing = Get-MissingRuntime $Test
        if ($missing) {
            $row.Status = '环境缺失'
            Write-Host $missing -ForegroundColor Red
            return $row
        }
        if ($Test.Mode -ne 'android' -and $Test.Targets.Count -eq 0) {
            $row.Status = '无用例'
            $row.Ok = $Test.AllowEmpty
            Write-Host '没有匹配的测试文件。'
            return $row
        }
        foreach ($target in $Test.Targets) {
            $file = if ($Test.Mode -eq 'unittest' -and $target -notlike '*.py') {
                ($target -split '\.')[0] + '.py'
            } else { $target }
            if (-not (Test-Path -LiteralPath (Join-Path $Test.Root $file) -PathType Leaf)) {
                throw "测试清单引用了不存在的文件：$file"
            }
        }
        $reportPath = Join-Path $runDir "suite-$Index.json"
        $runRoot = if ($Test.Mode -eq 'lounge') { $loungeDir } else { $Test.Root }
        Push-Location -LiteralPath $runRoot
        try {
            switch ($Test.Mode) {
                'android' { $code = Invoke-AndroidSuite $reportPath }
                'node' { $code = Invoke-NodeSuite $Test $reportPath }
                default { $code = Invoke-PythonSuite $Test $reportPath }
            }
        } finally { Pop-Location }
        if (-not (Test-Path -LiteralPath $reportPath -PathType Leaf)) {
            throw "未生成本次测试报告（退出码 $code）。请检查上方运行环境或收集错误。"
        }
        $counts = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($key in @('passed', 'failed', 'skipped')) {
            if (-not $counts.PSObject.Properties[$key] -or "$($counts.$key)" -notmatch '^\d+$') {
                throw "测试报告缺少有效的 $key 计数。"
            }
        }
        $row.Passed = [int]$counts.passed
        $row.Failed = [int]$counts.failed
        $row.Skipped = [int]$counts.skipped
        $empty = ($row.Passed + $row.Failed + $row.Skipped) -eq 0
        if ($empty -and ($code -eq 0 -or ($Test.Mode -in @('pytest', 'lounge') -and $code -eq 5))) {
            $row.Status = '无用例'
            $row.Ok = $Test.AllowEmpty
            Write-Host '测试框架没有收集到用例。'
        } elseif ($code -eq 0 -and $row.Passed -gt 0 -and $row.Failed -eq 0) {
            $row.Status = '通过'
            $row.Ok = $true
        } elseif ($code -eq 0 -and $row.Failed -eq 0) {
            $row.Status = '全部跳过'
            Write-Host '没有任何实际通过的用例。' -ForegroundColor Red
        } else {
            Write-Host "测试未通过（退出码 $code）。" -ForegroundColor Red
        }
    } catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
    } finally {
        $row.Seconds = $timer.Elapsed.TotalSeconds
    }
    return $row
}

$tempRoot = [IO.Path]::GetTempPath()
$driveRoot = [IO.Path]::GetPathRoot($workspace)
if ($driveRoot -and $driveRoot -notmatch '^C:\\?$') {
    $preferred = Join-Path $driveRoot 'Temp'
    if (Test-Path -LiteralPath $preferred -PathType Container) { $tempRoot = $preferred }
}
$tempRoot = (Resolve-Path -LiteralPath $tempRoot).Path
$runDir = Join-Path $tempRoot ("aionshome-tests-{0}-{1}" -f $PID, [Guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $runDir
$envNames = @('AIONSHOME_DATA_DIR', 'AIONSHOME_LIFE_DIARY_ROOT', 'TEMP', 'TMP', 'PYTHONIOENCODING',
    'PYTHONUNBUFFERED', 'NODE_PATH', 'PLAYWRIGHT_PATH', 'AIONSHOME_TEST_REPORT',
    'AIONSHOME_TEST_VERBOSE', 'AIONSHOME_TEST_JUNIT_DIR')
$savedEnv = @{}
foreach ($var in $envNames) { $savedEnv[$var] = [Environment]::GetEnvironmentVariable($var, 'Process') }
$savedEncoding = [Console]::OutputEncoding
$rows = [Collections.Generic.List[object]]::new()
$hasFailures = $false
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $OutputEncoding = [Console]::OutputEncoding
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUNBUFFERED = '1'
    $env:TEMP = $runDir
    $env:TMP = $runDir
    for ($i = 0; $i -lt $plan.Count; $i++) {
        $test = $plan[$i]
        if ($FailFast -and $hasFailures) {
            $rows.Add([pscustomobject]@{
                Module = $test.Label; Passed = $null; Failed = $null; Skipped = $null
                Seconds = 0; Status = '未运行'; Ok = $false
            })
            continue
        }
        # 每个子套件单独的数据目录；不会触碰正式 chat.db 或 Obsidian。
        $env:AIONSHOME_DATA_DIR = Join-Path $runDir "data-$i"
        $env:AIONSHOME_LIFE_DIARY_ROOT = Join-Path $runDir "life-diary-$i"
        $null = New-Item -ItemType Directory -Path $env:AIONSHOME_DATA_DIR
        $row = Invoke-TestSuite $test $i
        $rows.Add($row)
        if (-not $row.Ok) { $hasFailures = $true }
    }
    Write-Host ''
    $rows | Format-Table -AutoSize -Property @(
        @{ Label = '模块'; Expression = { $_.Module } },
        @{ Label = '通过'; Expression = { if ($null -eq $_.Passed) { '-' } else { $_.Passed } } },
        @{ Label = '失败'; Expression = { if ($null -eq $_.Failed) { '-' } else { $_.Failed } } },
        @{ Label = '跳过'; Expression = { if ($null -eq $_.Skipped) { '-' } else { $_.Skipped } } },
        @{ Label = '耗时'; Expression = { '{0:N2}s' -f $_.Seconds } },
        @{ Label = '状态'; Expression = { $_.Status } }
    ) | Out-Host
    if (-not @($rows | Where-Object { $_.Passed -gt 0 }).Count) { $hasFailures = $true }
    $outcome = if ($hasFailures) { 'FAIL' } else { 'PASS' }
    Write-Host ('RESULT: {0} ({1:N2}s)' -f $outcome, $total.Elapsed.TotalSeconds)
} finally {
    [Console]::OutputEncoding = $savedEncoding
    foreach ($var in $envNames) { [Environment]::SetEnvironmentVariable($var, $savedEnv[$var], 'Process') }
    $resolvedRun = Resolve-Path -LiteralPath $runDir -ErrorAction SilentlyContinue
    if ($resolvedRun -and (Split-Path -Parent $resolvedRun.Path) -eq $tempRoot -and
            (Split-Path -Leaf $resolvedRun.Path) -like "aionshome-tests-$PID-*") {
        Remove-Item -LiteralPath $resolvedRun.Path -Recurse -Force -ErrorAction SilentlyContinue
    }
}
if ($hasFailures) { exit 1 }
exit 0
