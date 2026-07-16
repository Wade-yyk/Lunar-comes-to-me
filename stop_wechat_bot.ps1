$ErrorActionPreference = "Stop"

$Processes = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -eq "python.exe" -and
    $_.CommandLine -and
    $_.CommandLine -match "wechat_bot\.py"
}

if (-not $Processes) {
    Write-Host "No running wechat_bot.py process was found."
    exit 0
}

foreach ($Process in $Processes) {
    Write-Host "Stopping wechat_bot.py process $($Process.ProcessId)..."
    Stop-Process -Id $Process.ProcessId -Force
}

Write-Host "WeChat bot stopped."
