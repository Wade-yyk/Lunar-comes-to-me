param(
    [string]$PythonPath = "",
    [string]$AdapterPath = "",
    [switch]$CheckConfig,
    [switch]$CheckWechat,
    [switch]$InstallWxauto,
    [switch]$InstallDependencies,
    [switch]$ILinkLogin,
    [switch]$ILinkDryRun,
    [switch]$OutboxReport,
    [int]$DryRunSeconds = 60
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path

function Find-Python {
    param([string]$RequestedPath)

    if ($RequestedPath) {
        if (-not (Test-Path -LiteralPath $RequestedPath)) {
            throw "Python executable not found: $RequestedPath"
        }
        return (Resolve-Path -LiteralPath $RequestedPath).Path
    }

    $Candidates = @(@(
        (Join-Path $env:USERPROFILE "anaconda3\envs\video_ocr\python.exe"),
        (Join-Path $ProjectDir ".venv\Scripts\python.exe"),
        $(if ($env:CONDA_PREFIX) { Join-Path $env:CONDA_PREFIX "python.exe" }),
        (Join-Path $env:USERPROFILE "anaconda3\python.exe")
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) })

    if ($Candidates.Count -gt 0) {
        return $Candidates[0]
    }

    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonCommand) {
        return $PythonCommand.Source
    }

    throw "Python was not found. Pass the inference environment's python.exe with -PythonPath."
}

$PythonExe = Find-Python -RequestedPath $PythonPath
Write-Host "Using Python: $PythonExe"

if ($InstallWxauto -or $InstallDependencies) {
    $VideoPython = Join-Path $env:USERPROFILE "anaconda3\envs\video_ocr\python.exe"
    if (-not (Test-Path -LiteralPath $VideoPython)) {
        throw "The video_ocr environment was not found: $VideoPython"
    }
    if ((Resolve-Path -LiteralPath $PythonExe).Path -ne (Resolve-Path -LiteralPath $VideoPython).Path) {
        throw "Dependencies may only be installed into video_ocr. Omit -PythonPath or pass: $VideoPython"
    }
    & $PythonExe -m pip install -r (Join-Path $ProjectDir "requirements-wechat.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "wxauto installation failed."
    }
    & $PythonExe -m pip install -r (Join-Path $ProjectDir "requirements-ilink.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "iLink dependency installation failed."
    }
}

$ModelsFile = Join-Path $ProjectDir 'configs/models.json'
if (-not (Test-Path -LiteralPath $ModelsFile)) {
    $ModelsFile = Join-Path $ProjectDir 'configs/models.example.json'
}
$Models = Get-Content -Raw -Encoding UTF8 -LiteralPath $ModelsFile | ConvertFrom-Json
if (-not $env:MOON_BASE_MODEL) {
    if ([IO.Path]::IsPathRooted($Models.base_model)) {
        $env:MOON_BASE_MODEL = $Models.base_model
    } else {
        $env:MOON_BASE_MODEL = Join-Path $ProjectDir $Models.base_model
    }
}
if ($AdapterPath) {
    $SelectedAdapter = $AdapterPath
}
else {
    if ([IO.Path]::IsPathRooted($Models.wechat_adapter)) {
        $SelectedAdapter = $Models.wechat_adapter
    } else {
        $SelectedAdapter = Join-Path $ProjectDir $Models.wechat_adapter
    }
}
$NeedsModel = -not ($CheckConfig -or $CheckWechat -or $ILinkLogin -or $ILinkDryRun -or $OutboxReport)
if ($NeedsModel -and -not (Test-Path -LiteralPath $SelectedAdapter)) {
    throw "The requested adapter was not found: $SelectedAdapter"
}
if (Test-Path -LiteralPath $SelectedAdapter) {
    $env:MOON_ADAPTER_PATH = (Resolve-Path -LiteralPath $SelectedAdapter).Path
    Write-Host "Using adapter: $env:MOON_ADAPTER_PATH"
}
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$Arguments = @((Join-Path $ProjectDir "wechat_bot.py"))
if ($CheckConfig) {
    $Arguments += "--check-config"
}
if ($CheckWechat) {
    $Arguments += "--check-wechat"
}
if ($ILinkLogin) {
    $Arguments += "--ilink-login"
}
if ($ILinkDryRun) {
    $Arguments += "--ilink-listen-dry-run"
    $Arguments += "--dry-run-seconds"
    $Arguments += $DryRunSeconds
}
if ($OutboxReport) {
    $Arguments += "--outbox-report"
}

Push-Location $ProjectDir
try {
    & $PythonExe @Arguments
    $BotExitCode = $LASTEXITCODE
}
finally {
    Pop-Location
}

if ($BotExitCode -ne 0) {
    throw "WeChat bot exited with code $BotExitCode."
}
