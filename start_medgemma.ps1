# Start Ollama optimized for RTX 5060 Ti 16GB + MedGemma 2 E4B (Gemma 4 PLE full VRAM offload)
# Moves the 2.73 GB Per-Layer Embeddings from PCIe Gen3 Host RAM onto CUDA0 (~0.6 tok/s -> ~45+ tok/s)

$ErrorActionPreference = "Stop"
$ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"

if (-not (Test-Path $ollama)) {
    Write-Error "Ollama not found at $ollama"
}

Get-Process -Name "ollama*" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

$env:LLAMA_ARG_OVERRIDE_TENSOR = ".*=CUDA0"
$env:OLLAMA_KEEP_ALIVE = "10m"
$env:OLLAMA_FLASH_ATTENTION = "1"

Write-Host "Starting Ollama with full VRAM tensor offload (LLAMA_ARG_OVERRIDE_TENSOR=.*=CUDA0)..." -ForegroundColor Cyan
Start-Process -FilePath $ollama -ArgumentList "serve" -WindowStyle Hidden
Start-Sleep -Seconds 3

Write-Host "Running MedGemma 2 E4B Sleep Coach..." -ForegroundColor Green
python -u "$PSScriptRoot\medgemma_sleep_coach.py" @args
