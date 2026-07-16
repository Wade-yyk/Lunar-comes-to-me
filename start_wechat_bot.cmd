@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_wechat_bot.ps1" %*
exit /b %ERRORLEVEL%
