# Tolker historikken med flere parametere (Qwen4, se README «Qwen4 lokalt») om natten.
# Stopper 07:30, før vakten starter. Fabrikken står på pause så lenge modellen kjører.
#   powershell -ExecutionPolicy Bypass -File scripts\utvidet_natt.ps1 [--siden 2025-01-01]
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$Host.UI.RawUI.WindowTitle = "Momentum: utvidet tolkning (la vinduet staa)"
$env:PYTHONUTF8 = "1"
if (-not $env:LOKAL_LLM) { $env:LOKAL_LLM = "llamacpp" }
& "$repo\.venv\Scripts\python.exe" -m scripts.utvidet_tolk --til 07:30 @args
Read-Host "Ferdig. Trykk Enter for aa lukke"
