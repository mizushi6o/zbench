# Step 1: check and update llama.cpp (llama-server).
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\01_update_llamacpp.ps1
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null
$info = "$root\logs\llamacpp-version.txt"

function Show-Version($label) {
    $cmd = Get-Command llama-server -ErrorAction SilentlyContinue
    if (-not $cmd) { Write-Host "[$label] llama-server is not on PATH"; return $null }
    $v = (cmd /c "`"$($cmd.Source)`" --version 2>&1" | Out-String).Trim()
    Write-Host "[$label] $($cmd.Source)"
    Write-Host $v
    return "$($cmd.Source)`n$v"
}

$before = Show-Version "before"

$wg = Get-Command winget -ErrorAction SilentlyContinue
if ($wg) {
    $listed = (winget list --id ggml.llamacpp --accept-source-agreements 2>&1 | Out-String)
    if ($listed -match "ggml.llamacpp") {
        Write-Host "`nUpdating llama.cpp with winget (ggml.llamacpp)..."
        winget upgrade --id ggml.llamacpp --accept-source-agreements --accept-package-agreements
    } else {
        Write-Host "`nllama.cpp was not installed with winget."
        Write-Host "Either install it with:  winget install --id ggml.llamacpp"
        Write-Host "or download the latest Windows build (Vulkan or HIP) from https://github.com/ggml-org/llama.cpp/releases"
    }
} else {
    Write-Host "winget not found. Download the latest build from https://github.com/ggml-org/llama.cpp/releases"
}

Write-Host "`nOpen a NEW PowerShell window if PATH changed, then check again:"
$after = Show-Version "after"
"before:`n$before`n`nafter:`n$after" | Out-File -Encoding utf8 $info
Write-Host "`nSaved to $info"
