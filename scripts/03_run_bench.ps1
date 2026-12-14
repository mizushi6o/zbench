# Step 3: run the benchmark against the running llama-server (start it with 02_start_server.ps1 first).
# Trial (1 run of 2 tasks):  powershell -ExecutionPolicy Bypass -File scripts\03_run_bench.ps1 -Model qwen -Trial
# Main  (10 tasks x 3):      powershell -ExecutionPolicy Bypass -File scripts\03_run_bench.ps1 -Model qwen
# Stopped halfway? Run the same command again: finished runs are skipped.
# Start over from scratch (old log is renamed, not deleted): add -Fresh
param(
    [Parameter(Mandatory = $true)][ValidateSet("qwen", "inkling")][string]$Model,
    [int]$Repeats = 3,
    [switch]$Trial,
    [switch]$Fresh
)
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:PYTHONUTF8 = "1"
$names = @{ qwen = "qwen38-27b-ud-q4kxl"; inkling = "inkling2-mini-ud-q4kxl" }
$name = $names[$Model]
$cfg = "configs\$name.toml"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv not found. Install: powershell -ExecutionPolicy Bypass -c `"irm https://astral.sh/uv/install.ps1 | iex`""
    exit 1
}
uv sync
uv run zbench ping --config $cfg
if ($LASTEXITCODE -ne 0) { Write-Host "Server is not reachable. Is 02_start_server.ps1 running?"; exit 1 }

if ($Trial) {
    uv run zbench run --config $cfg --tasks tasks --only l2-ticket-dept,l3-ticket-dept-timeout --repeats 1 --out "logs\trial-$name.jsonl" --keep-failed failed
    uv run zbench summary "logs\trial-$name.jsonl"
} else {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $extra = @()
    if ($Fresh) { $extra += "--fresh" }
    uv run zbench run --config $cfg --tasks tasks --repeats $Repeats --out "logs\$name.jsonl" --keep-failed failed @extra
    uv run zbench summary "logs\$name.jsonl"
    Write-Host ("Elapsed: {0:N1} min" -f $sw.Elapsed.TotalMinutes)
}
