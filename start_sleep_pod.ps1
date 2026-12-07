# Launch the Complete 3D Sleep Pod Digital Twin (Modelless Core + Local MedGemma 2 E4B on RTX 5060 Ti)
$ErrorActionPreference = "Stop"
$ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"

$env:LLAMA_ARG_OVERRIDE_TENSOR = ".*=CUDA0"
$env:OLLAMA_KEEP_ALIVE = "10m"
$env:OLLAMA_FLASH_ATTENTION = "1"

try {
    Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
    Write-Host "[OK] Ollama is already running on 127.0.0.1:11434" -ForegroundColor Green
} catch {
    if (Test-Path $ollama) {
        Write-Host "Starting Ollama with full RTX 5060 Ti VRAM offload..." -ForegroundColor Cyan
        Start-Process -FilePath $ollama -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 3
    }
}

Write-Host "Starting 3D Sleep Pod Digital Twin Server at http://127.0.0.1:8780 ..." -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8780"
python -u "$PSScriptRoot\sleep_pod_server.py" --port 8780
