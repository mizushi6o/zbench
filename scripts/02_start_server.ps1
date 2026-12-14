# Step 2: start llama-server for one model. Keep this window open while the benchmark runs.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\02_start_server.ps1 -Model qwen
#         powershell -ExecutionPolicy Bypass -File scripts\02_start_server.ps1 -Model inkling
param(
    [Parameter(Mandatory = $true)][ValidateSet("qwen", "inkling")][string]$Model,
    [string]$LlamaServer = "llama-server",
    [int]$Port = 8080,
    [int]$Ctx = 32768
)
$root = Split-Path -Parent $PSScriptRoot
$files = @{
    qwen    = @{ file = "Qwen3.8-27B-UD-Q4_K_XL.gguf";    name = "qwen38-27b-ud-q4kxl" }
    inkling = @{ file = "Inkling-2-Mini-UD-Q4_K_XL.gguf"; name = "inkling2-mini-ud-q4kxl" }
}
$m = $files[$Model]
$gguf = Join-Path $root "models\$($m.file)"
if (-not (Test-Path $gguf)) { Write-Host "Model file not found: $gguf"; exit 1 }

# Same server options for every model. Only the model file changes.
$serverArgs = @("-m", $gguf, "-c", "$Ctx", "-ngl", "99", "--jinja", "--host", "127.0.0.1", "--port", "$Port", "-np", "1")

New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null
$ver = (cmd /c "$LlamaServer --version 2>&1" | Out-String).Trim()
@"
config: $($m.name)
model_file: $($m.file)
server_cmd: $LlamaServer $($serverArgs -join ' ')
version:
$ver
"@ | Out-File -Encoding utf8 "$root\logs\server-$($m.name).txt"

Write-Host "Starting: $LlamaServer $($serverArgs -join ' ')"
& $LlamaServer @serverArgs
