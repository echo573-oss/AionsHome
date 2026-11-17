# 注册（或更新）每天 10:00 的计划任务。以当前用户、仅在登录时运行，无需管理员。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File register_task.ps1 [-At 10:00]
param([string]$At = '10:00', [string]$TaskName = 'AionsHome-LumiSky')
$ErrorActionPreference = 'Stop'
$cmd = Join-Path $PSScriptRoot 'run_daily.cmd'
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/c "' + $cmd + '"') -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description 'Lumi 记忆星云：每天读一次与知的私聊增量，由 Lumi 决定是否点亮新星星' -Force | Out-Null
Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo | Select-Object TaskName, NextRunTime, LastRunTime, LastTaskResult | Format-List
