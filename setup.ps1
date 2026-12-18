# Windows PowerShell / PowerShell 7. Run with an available CUDA driver and Git.
[CmdletBinding()]
param([switch]$DownloadModels)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8='1'
$python=Join-Path $PSScriptRoot 'runtime\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    & py -3.12 -m venv runtime\.venv
    if ($LASTEXITCODE) { throw "Python 3.12 venv creation failed" }
}
& $python -m pip install --extra-index-url https://download.pytorch.org/whl/cu130 -r requirements-win.lock
if ($LASTEXITCODE) { throw "Dependency installation failed" }
& $python -m pip check
if ($LASTEXITCODE) { throw "Broken Python dependencies" }
if ($DownloadModels) {
    & $python scripts\configure.py --download
    if ($LASTEXITCODE) { throw "Incomplete model setup" }
    & $python -c "import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))"
    if ($LASTEXITCODE) { throw "CUDA unavailable" }
    & .\pipeline.cmd check
    if ($LASTEXITCODE) { throw "Pipeline check failed" }
} else {
    Write-Output "Python packages installed. Run setup.ps1 -DownloadModels or configure.py with existing paths."
}
