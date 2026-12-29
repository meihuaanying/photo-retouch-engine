# Thin wrapper: safely stop the photo-retouch-engine daemon recorded in the runtime dir's daemon.json.
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Repo '.venv\Scripts\python.exe'
$env:PYTHONPATH = Join-Path $Repo 'src'
if (-not $env:PYTHONUTF8) { $env:PYTHONUTF8 = '1' }
if (-not $env:PYTHONIOENCODING) { $env:PYTHONIOENCODING = 'utf-8' }
if (-not $env:PYTHONDONTWRITEBYTECODE) { $env:PYTHONDONTWRITEBYTECODE = '1' }
& $Py -X utf8 -m photo_engine.cli daemon stop @args
exit $LASTEXITCODE
