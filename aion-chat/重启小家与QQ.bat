@echo off
chcp 65001 >nul
title Restart AionsHome
cd /d "%~dp0"
if /I "%~1"=="-CheckOnly" (
    powershell.exe -NoProfile -File "%~dp0restart-home-qq.ps1" -CheckOnly
    exit /b
)
echo.
echo 正在重启小家，请稍等。正在生成的回复可能中断。
echo.
powershell.exe -NoProfile -File "%~dp0restart-home-qq.ps1" %*
if errorlevel 1 (
    echo.
    echo 重启未完成，请保留这个窗口，把上面的报错发给我。
) else (
    echo.
    echo 重启完成，现在可以刷新手机上的小家首页了。
)
echo.
pause
