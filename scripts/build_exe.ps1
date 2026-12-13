# Builds the single-file "Snipe for Animals Macro.exe" with PyInstaller.
#   powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
# Needs 64-bit Python 3.12 with: pip install -r requirements-build.txt
# Output: dist\Snipe for Animals Macro.exe and dist\SHA256.txt
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Py = if ($env:PYTHON) { $env:PYTHON } elseif (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }

& $Py scripts\write_version_info.py
if ($LASTEXITCODE -ne 0) { throw "could not write version info" }
& $Py -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name "Snipe for Animals Macro" `
    --icon packaging\icon.ico `
    --version-file packaging\version_info.txt `
    --add-data "sfa_macro\gui\icon.png;sfa_macro\gui" `
    --collect-submodules sfa_macro `
    --collect-submodules winrt `
    --exclude-module tkinter `
    --exclude-module pytest `
    packaging\launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$Exe = Join-Path $Root "dist\Snipe for Animals Macro.exe"
if (-not (Test-Path $Exe)) { throw "the executable was not created" }
$Hash = (Get-FileHash -Algorithm SHA256 $Exe).Hash
"$Hash  Snipe for Animals Macro.exe" | Set-Content -Encoding ascii (Join-Path $Root "dist\SHA256.txt")
Write-Host "Built $Exe"
Write-Host "SHA-256: $Hash"
