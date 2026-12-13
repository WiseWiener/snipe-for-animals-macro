# Runs the automated test suite on Windows.
#   powershell -ExecutionPolicy Bypass -File scripts\run_tests.ps1
# Needs Python 3.10+ with: pip install -r requirements-dev.txt
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root
$Py = if ($env:PYTHON) { $env:PYTHON } elseif (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
$env:QT_QPA_PLATFORM = "offscreen"     # GUI tests run without showing windows
& $Py -m pytest @args
exit $LASTEXITCODE
