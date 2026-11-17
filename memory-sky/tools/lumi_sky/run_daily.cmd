@echo off
REM Scheduled-task entry for AionsHome-LumiSky (daily 10:00). Output is appended to data\task.log.
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
echo ==== %date% %time% ==== >> "..\..\data\task.log"
"D:\AionsHome\.venv\Scripts\python.exe" lumi_sky.py >> "..\..\data\task.log" 2>&1
exit /b %errorlevel%
