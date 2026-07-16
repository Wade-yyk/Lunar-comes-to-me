@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_wechat_bot.ps1"
exit /b %ERRORLEVEL%
