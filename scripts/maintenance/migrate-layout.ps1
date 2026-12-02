# One-time, same-volume migration. No overwrites and no deletes.
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
function WorkspacePath([string]$relative) {
    $p = [IO.Path]::GetFullPath((Join-Path $root $relative))
    if (!$p.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) { throw "Outside workspace: $p" }
    for ($a = $p; $a -ne $root; $a = [IO.Path]::GetDirectoryName($a)) {
        if ((Test-Path -LiteralPath $a) -and ((Get-Item -Force -LiteralPath $a).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "Reparse point: $a" }
    }
    return $p
}
$moves = [ordered]@{}
foreach ($name in @('moon_sft_train_v11_lived_in_balanced.jsonl','moon_sft_v11_lived_in_balanced_with_meta.jsonl','moon_v10_holdout_eval.jsonl','moon_v11_holdout_eval.jsonl')) {
    $moves["moon_training_build/$name"] = "data/training/v12/baseline/$name"
}
$moves['moon_training_build/moon_sft_train_v12.jsonl'] = 'data/training/v12/train.jsonl'
$moves['moon_training_build/v12'] = 'data/training/v12/editorial'
$moves['moon_training_build'] = 'archive/datasets/previous-builds'
$moves['old'] = 'archive/datasets/old'
$moves['data/root_corpus'] = 'archive/datasets/root_corpus'
$moves['output_dialogues'] = 'archive/datasets/ocr-dialogues'
foreach ($name in @('finalsum.py','moonsum.py','splite.py')) { $moves["txtfile/$name"] = "archive/scripts/text/$name" }
$moves['txtfile'] = 'data/sources/txtfile'
$moves['videios'] = 'data/sources/videos'
$moves['tools/moon_make_v12.py'] = 'training/curation/build.py'
$moves['tools/moon_verify_v12.py'] = 'training/curation/verify.py'
$moves['tools'] = 'archive/tools'
$moves['scripts/training'] = 'archive/scripts/training'
foreach ($name in @('14b1.0ver','moon_7b_sft_adapter','moon_7b_sft_merged','Theresa_Luna_Final_v1_first_usable_7b','moon_lunar_vow_14b_sft_adapter_v2','moon_lunar_vow_14b_sft_adapter_v8_hp_v2')) {
    $moves[$name] = "archive/models/$name"
}
$active = 'moon_lunar_vow_14b_sft_adapter_v11_lived_in'
$moves[$active] = "models/adapters/$active"
$moves['packages'] = 'archive/packages'
$moves['_system_artifacts'] = 'archive/system-artifacts'
foreach ($name in @('conversation_agent.py','memory_store.py','weixin4_client.py','identity_map.py')) { $moves[$name] = "bot_core/$name" }
$moves['README_WECHAT.md'] = 'docs/README_WECHAT.md'
foreach ($src in $moves.Keys) {
    $a = WorkspacePath $src
    $b = WorkspacePath $moves[$src]
    if (Test-Path -LiteralPath $b) {
        if (Test-Path -LiteralPath $a) { throw "Source and destination both exist: $src and $b" }
        continue
    }
    if (!(Test-Path -LiteralPath $a)) { throw "Missing source: $src" }
}
foreach ($src in $moves.Keys) {
    $a = WorkspacePath $src
    $b = WorkspacePath $moves[$src]
    if (Test-Path -LiteralPath $b) { continue }
    Write-Output "$src -> $($moves[$src])"
    if ($Apply) {
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($b)) | Out-Null
        Move-Item -LiteralPath $a -Destination $b -ErrorAction Stop
        if ((Test-Path -LiteralPath $a) -or !(Test-Path -LiteralPath $b)) { throw "Incomplete move: $src" }
    }
}
