param(
    [string]$PythonPath = "",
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

if (-not $env:MOON_BASE_MODEL) {
    $env:MOON_BASE_MODEL = "models/base/Qwen-14B"
}
if (-not $env:MOON_ADAPTER_PATH) {
    $V11Adapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v11_lived_in"
    $V10Adapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v10_full_curated"
    $V9Adapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v9_natural_hp_v2"
    $V8HpAdapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v8_hp_v2"
    $V8Adapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v8_wechat_repair"
    $V7Adapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v7_claude"
    $V2Adapter = Join-Path $ProjectDir "moon_lunar_vow_14b_sft_adapter_v2"
    if (Test-Path -LiteralPath $V11Adapter) {
        $env:MOON_ADAPTER_PATH = $V11Adapter
    }
    elseif (Test-Path -LiteralPath $V10Adapter) {
        $env:MOON_ADAPTER_PATH = $V10Adapter
    }
    elseif (Test-Path -LiteralPath $V9Adapter) {
        $env:MOON_ADAPTER_PATH = $V9Adapter
    }
    elseif (Test-Path -LiteralPath $V8HpAdapter) {
        $env:MOON_ADAPTER_PATH = $V8HpAdapter
    }
    elseif (Test-Path -LiteralPath $V8Adapter) {
        $env:MOON_ADAPTER_PATH = $V8Adapter
    }
    elseif (Test-Path -LiteralPath $V7Adapter) {
        $env:MOON_ADAPTER_PATH = $V7Adapter
    }
    else {
        $env:MOON_ADAPTER_PATH = $V2Adapter
    }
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
