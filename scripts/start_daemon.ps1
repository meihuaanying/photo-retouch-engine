# Thin wrapper: start the photo-retouch-engine loopback daemon (uses the repo's .venv + runtime env vars).
# Respects PHOTO_ENGINE_RUNTIME_DIR / PHOTO_ENGINE_PORT if set by the caller.
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Repo '.venv\Scripts\python.exe'
$env:PYTHONPATH = Join-Path $Repo 'src'
if (-not $env:PYTHONUTF8) { $env:PYTHONUTF8 = '1' }
if (-not $env:PYTHONIOENCODING) { $env:PYTHONIOENCODING = 'utf-8' }
if (-not $env:PYTHONDONTWRITEBYTECODE) { $env:PYTHONDONTWRITEBYTECODE = '1' }
& $Py -X utf8 -m photo_engine.cli daemon start @args
exit $LASTEXITCODE
