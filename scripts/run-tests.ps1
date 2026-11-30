<#
.SYNOPSIS
    Re-runnable test entry point for AionsHome.

.DESCRIPTION
    Runs stdlib unittest, pytest-native tests, and/or node:test.
    Output is compact by default; use -VerboseOutput for full test logs.

    Tests are run from the aion-chat directory, which is the import root.
    Before importing the application, this script selects an empty temporary
    data directory via AIONSHOME_DATA_DIR (and config.py also falls back to a
    temporary data directory whenever it detects a unittest/pytest process),
    so test runs never touch aion-chat/data/.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Suite all

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Name test_reply_timing

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Filter "test_theater*"
#>
param(
    [ValidateSet('python', 'pytest', 'js', 'all')]
    [string]$Suite = 'python',

    # Python only: a single test module (fast inner loop).
    [string]$Name = '',

    # File-name glob without extension. Default runs every test_* file.
    [string]$Filter = 'test_*',

    # Python: stop at the first failure. All: skip later suites after failure.
    [switch]$FailFast,

    # 保留旧调用；现在默认就是精简模式。
    [switch]$Quiet,

    # 显示通过用例、完整报错和测试日志。
    [switch]$VerboseOutput
)

$ErrorActionPreference = 'Stop'
$showFullOutput = $VerboseOutput -and -not $Quiet

$workspace = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $workspace '.venv\Scripts\python.exe'
$serverDir = Join-Path $workspace 'aion-chat'

# 包含 JS 的运行先检查 Node，避免在 Python 跑完后才发现环境不完整。
if ($Suite -in @('js', 'all')) {
    $node = Get-Command node -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $node) {
        [Console]::Error.WriteLine('ERROR: node not found on PATH; cannot run the JavaScript suite.')
        exit 1
    }
}

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python environment missing: $python`nRun '一键安装环境.bat' first."
}
if (-not (Test-Path -LiteralPath $serverDir -PathType Container)) {
    throw "Server directory missing: $serverDir"
}

$previousDataDir = $env:AIONSHOME_DATA_DIR
$previousDiaryRoot = $env:AIONSHOME_LIFE_DIARY_ROOT
$previousTemp = $env:TEMP
$previousTmp = $env:TMP
$previousConsoleEncoding = [Console]::OutputEncoding
$previousPythonEncoding = $env:PYTHONIOENCODING
$previousPythonUnbuffered = $env:PYTHONUNBUFFERED
$previousNodePath = $env:NODE_PATH
$previousPlaywrightPath = $env:PLAYWRIGHT_PATH

$tempRoot = [System.IO.Path]::GetTempPath()
$driveRoot = [System.IO.Path]::GetPathRoot($workspace)
if ($driveRoot -and $driveRoot -notmatch '^C:\\?$') {
    $candidateTemp = Join-Path $driveRoot 'Temp'
    try {
        New-Item -ItemType Directory -Force -Path $candidateTemp | Out-Null
        $tempRoot = $candidateTemp
    } catch { }
}
$testDataDir = Join-Path $tempRoot ("aionshome-tests-{0}-{1}" -f $PID, [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $testDataDir | Out-Null

function Invoke-Native {
    param([string]$Label, [string]$Exe, [string[]]$Arguments, [string]$InputText)

    Write-Host ""
    Write-Host "== $Label ==" -ForegroundColor Cyan
    if ($showFullOutput) {
        Write-Host ("   {0} {1}" -f $Exe, ($Arguments -join ' ')) -ForegroundColor DarkGray
    }

    # Native commands write progress/diagnostics to stderr. With
    # ErrorActionPreference=Stop, PowerShell 5.1 turns that into a
    # NativeCommandError record, so relax it for the duration of the call.
    # Streams are left alone: merging them makes stderr render as an
    # ErrorRecord type name instead of the original text.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # Out-Host keeps the child process stdout visible instead of letting it
        # become part of this function's return value (which would swallow the
        # whole test report and leave only the exit code).
        if ($InputText) {
            $InputText | & $Exe @Arguments | Out-Host
        }
        else {
            & $Exe @Arguments | Out-Host
        }
        return $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previous
    }
}

function Invoke-PythonSuite {
    $verbosity = if ($showFullOutput) { '-v' } else { '-q' }
    if ($Name) {
        $arguments = @($verbosity, $Name)
    }
    else {
        $arguments = @('discover', $verbosity, '-s', '.', '-p', "$Filter.py")
    }
    if ($FailFast) { $arguments += '-f' }
    if ($showFullOutput) {
        return Invoke-Native -Label 'Python / unittest' -Exe $python -Arguments (@('-m', 'unittest') + $arguments)
    }

    # -q 只隐藏用例进度。把两个输出描述符交给空设备，连导入日志、
    # logging 与继承描述符的子进程也不刷屏；报告独立写到原 stdout。
    $runner = @'
import os
import sys
import traceback
import unittest


class CompactResult(unittest.TextTestResult):
    def _exc_info_to_string(self, err, test):
        lines = super()._exc_info_to_string(err, test).splitlines()
        return "\n".join(lines[-8:]) + "\n"


with os.fdopen(os.dup(1), "w", encoding="utf-8", errors="backslashreplace") as report:
    with open(os.devnull, "wb") as sink:
        for fd in (1, 2):
            os.dup2(sink.fileno(), fd)

    class CompactRunner(unittest.TextTestRunner):
        def __init__(self, **kwargs):
            super().__init__(stream=report, resultclass=CompactResult, **kwargs)

    try:
        unittest.main(module=None, argv=["unittest", *sys.argv[1:]], testRunner=CompactRunner)
    except Exception:
        traceback.print_exc(limit=-6, file=report)
        sys.exit(1)
'@
    return Invoke-Native -Label 'Python / unittest' -Exe $python -Arguments (@('-') + $arguments) -InputText $runner
}

function Invoke-PytestSuite {
    $files = @(Get-ChildItem -LiteralPath $serverDir -Filter "$Filter.py" -File |
        Sort-Object Name | ForEach-Object { $_.Name })

    if ($files.Count -eq 0) {
        Write-Host "No pytest file matched '$Filter.py'."
        return 0
    }

    $arguments = @('-', '-p', 'no:cacheprovider', '--basetemp', (Join-Path $testDataDir 'pytest'))
    if ($showFullOutput) {
        $arguments += @('-vv', '-s', '--tb=long')
    }
    else {
        $arguments += @('-q', '--tb=short', '--disable-warnings', '--show-capture=no', '-o', 'console_output_style=classic')
    }
    if ($FailFast) { $arguments += '-x' }

    # 用 pytest 的收集规则识别函数、fixture、测试类等。只排除
    # unittest.TestCase，避免 -Suite all 重跑，也支持同文件混用。
    $runner = @'
import sys
import unittest

import pytest


class PytestOnly:
    @pytest.hookimpl(tryfirst=True)
    def pytest_pycollect_makeitem(self, name, obj):
        if isinstance(obj, type) and issubclass(obj, unittest.TestCase):
            return []


class CompactStatus:
    @pytest.hookimpl(wrapper=True)
    def pytest_report_teststatus(self, report):
        category, _, _ = yield
        return category, "", ""


args = sys.argv[1:]
plugins = [PytestOnly()]
if "-q" in args:
    plugins.append(CompactStatus())
result = pytest.main(args, plugins=plugins)
# 过滤条件只命中 unittest 模块时，pytest 没有用例可跑并非失败。
sys.exit(0 if result == pytest.ExitCode.NO_TESTS_COLLECTED else result)
'@
    return Invoke-Native -Label 'Python / pytest' -Exe $python -Arguments ($arguments + $files) -InputText $runner
}

function Invoke-JsSuite {
    $files = @(Get-ChildItem -LiteralPath $serverDir -Filter "$Filter.js" -File |
        Sort-Object Name | ForEach-Object { $_.Name })
    if ($files.Count -eq 0) {
        Write-Warning "No JavaScript test file matched '$Filter.js'; skipping."
        return 0
    }

    $pwNodeModules = Join-Path $HOME '.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules'
    if (Test-Path -LiteralPath $pwNodeModules) {
        $env:NODE_PATH = if ($env:NODE_PATH) { "$pwNodeModules;$env:NODE_PATH" } else { $pwNodeModules }
        if (-not $env:PLAYWRIGHT_PATH) {
            $env:PLAYWRIGHT_PATH = Join-Path $pwNodeModules 'playwright'
        }
    }

    $arguments = @('--test')
    if ($showFullOutput) {
        $arguments += '--test-reporter=spec'
    }
    else {
        # 用 node:test 的结构化事件输出结果，不从普通日志猜测通过或失败。
        $reporterPath = Join-Path $testDataDir 'compact-reporter.cjs'
        Set-Content -LiteralPath $reporterPath -Encoding ASCII -Value @'
const { basename, resolve } = require('node:path');

module.exports = async function* (events) {
    const stderr = new Map();
    for await (const { type, data } of events) {
        const file = data.file && resolve(data.file);
        if (type === 'test:stderr' && file) {
            // Keep a bounded excerpt for a file that crashes before running tests.
            const excerpt = stderr.get(file) || '';
            stderr.set(file, (excerpt + data.message).slice(-4096));
        } else if (type === 'test:fail') {
            const error = data.details.error;
            if (data.todo || error.failureType === 'subtestsFailed') continue;
            const cause = error.cause ?? error;
            const where = file ? basename(file) + ':' + data.line : '';
            const message = (cause.stack ?? String(cause)).split(/\r?\n/).slice(0, 8).join('\n');
            yield 'FAIL: ' + data.name + ' (' + where + ')\n' + message + '\n';
            if (error.exitCode != null && stderr.has(file)) {
                const lines = stderr.get(file).trim().split(/\r?\n/);
                const diagnostic = lines.slice(-20).filter(line => /\b(?:\w*Error|Exception):/.test(line)).at(-1);
                yield (diagnostic || lines.at(-1)) + '\n';
            }
        } else if (type === 'test:summary') {
            if (file) {
                stderr.delete(file);
            } else {
                const { tests, passed, failed, cancelled, skipped, todo } = data.counts;
                yield 'Tests: ' + tests + ', passed: ' + passed + ', failed: ' + failed +
                    ', cancelled: ' + cancelled + ', skipped: ' + skipped + ', todo: ' + todo + '\n';
            }
        }
    }
};
'@
        $reporterUri = [System.Uri]::new($reporterPath).AbsoluteUri
        $arguments += "--test-reporter=$reporterUri"
    }

    return Invoke-Native -Label 'JavaScript / node:test' -Exe $node.Source -Arguments ($arguments + $files)
}

Push-Location -LiteralPath $serverDir
try {
    # Windows PowerShell 5.1 解码子进程输出时也要使用 UTF-8。
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [Console]::OutputEncoding
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUNBUFFERED = '1'
    $env:TEMP = $tempRoot
    $env:TMP = $tempRoot
    $env:AIONSHOME_DATA_DIR = $testDataDir
    $env:AIONSHOME_LIFE_DIARY_ROOT = Join-Path $testDataDir 'life-diary'

    $started = Get-Date
    $failures = 0

    if ($Suite -eq 'python' -or $Suite -eq 'all') {
        if ((Invoke-PythonSuite) -ne 0) { $failures++ }
    }
    if ($Suite -eq 'pytest' -or $Suite -eq 'all') {
        if (-not ($FailFast -and $failures -gt 0)) {
            if ((Invoke-PytestSuite) -ne 0) { $failures++ }
        }
    }
    if ($Suite -eq 'js' -or $Suite -eq 'all') {
        # -FailFast means: do not spend time on the next suite once one failed.
        if (-not ($FailFast -and $failures -gt 0)) {
            if ((Invoke-JsSuite) -ne 0) { $failures++ }
        }
    }
}
finally {
    Pop-Location
    [Console]::OutputEncoding = $previousConsoleEncoding
    $env:PYTHONIOENCODING = $previousPythonEncoding
    $env:PYTHONUNBUFFERED = $previousPythonUnbuffered
    $env:AIONSHOME_DATA_DIR = $previousDataDir
    $env:AIONSHOME_LIFE_DIARY_ROOT = $previousDiaryRoot
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
    $env:NODE_PATH = $previousNodePath
    $env:PLAYWRIGHT_PATH = $previousPlaywrightPath
    $resolvedTestDataDir = Resolve-Path -LiteralPath $testDataDir -ErrorAction SilentlyContinue
    $resolvedTempRoot = (Resolve-Path -LiteralPath $tempRoot).Path
    if ($resolvedTestDataDir -and
        (Split-Path -Parent $resolvedTestDataDir.Path) -eq $resolvedTempRoot -and
        (Split-Path -Leaf $resolvedTestDataDir.Path) -like "aionshome-tests-$PID-*") {
        Remove-Item -LiteralPath $resolvedTestDataDir.Path -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$elapsed = [int]((Get-Date) - $started).TotalSeconds
Write-Host ""
if ($failures -eq 0) {
    Write-Host "RESULT: PASS (${elapsed}s)" -ForegroundColor Green
    exit 0
}
Write-Host "RESULT: FAIL - $failures suite(s) reported errors (${elapsed}s)" -ForegroundColor Red
exit 1
