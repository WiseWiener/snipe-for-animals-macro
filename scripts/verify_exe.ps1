# Verifies a built executable the way a user would run it: copied ALONE into an
# empty folder, outside the source tree, with no Python on PATH for it to use.
#   powershell -ExecutionPolicy Bypass -File scripts\verify_exe.ps1 [-Exe path]
param([string]$Exe = "dist\Snipe for Animals Macro.exe", [string]$Out = "verify")
$ErrorActionPreference = "Stop"
$Exe = (Resolve-Path $Exe).Path
$OutDir = (New-Item -ItemType Directory -Force $Out).FullName
$Test = Join-Path $env:TEMP ("sfa-exe-test-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $Test | Out-Null
Copy-Item $Exe $Test
$Copy = Join-Path $Test (Split-Path -Leaf $Exe)
if ((Get-ChildItem $Test).Count -ne 1) { throw "the test folder must contain only the executable" }

# Start from a clean AppData state so first-launch folder creation is verified.
$AppData = Join-Path $env:APPDATA "Snipe for Animals Macro"
$Logs = Join-Path $env:LOCALAPPDATA "Snipe for Animals Macro\Logs"
Remove-Item -Recurse -Force $AppData, $Logs -ErrorAction SilentlyContinue

# Hide Python so a missing bundled dependency cannot be satisfied from outside.
$env:PATH = ($env:PATH -split ";" | Where-Object { $_ -notmatch "Python|hostedtoolcache" }) -join ";"
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue

function Run-Exe([string[]]$ExeArgs, [int]$TimeoutS) {
    $p = Start-Process -FilePath $Copy -ArgumentList $ExeArgs -WorkingDirectory $Test -PassThru
    if (-not $p.WaitForExit($TimeoutS * 1000)) { $p.Kill(); throw "timed out: $ExeArgs" }
    return $p.ExitCode
}

$results = [ordered]@{}
$self = Join-Path $OutDir "self-test.json"
$code = Run-Exe @("--self-test", "`"$self`"") 180
$results["self-test exit code"] = $code
if (-not (Test-Path $self)) { throw "self-test wrote no report" }
$report = Get-Content $self -Raw | ConvertFrom-Json
foreach ($c in $report.checks) {
    $mark = if ($c.ok) { "PASS" } elseif ($c.required) { "FAIL" } else { "WARN" }
    Write-Host ("[{0}] {1}: {2}" -f $mark, $c.name, ($c.detail | ConvertTo-Json -Compress -Depth 4))
}
if ($code -ne 0 -or -not $report.passed) { throw "self-test failed" }
if (-not $report.frozen) { throw "the report says it did not run from the frozen executable" }

$smoke = Join-Path $OutDir "smoke-test.json"
$code = Run-Exe @("--smoke-test", "`"$smoke`"") 180
$results["smoke-test exit code"] = $code
if (-not (Test-Path $smoke)) { throw "smoke test wrote no report" }
$sreport = Get-Content $smoke -Raw | ConvertFrom-Json
foreach ($s in $sreport.steps) { Write-Host ("[{0}] {1}: {2}" -f ($(if ($s.ok) {"PASS"} else {"FAIL"})), $s.name, $s.detail) }
if ($code -ne 0 -or -not $sreport.passed) { throw "smoke test failed" }

foreach ($d in @($AppData, (Join-Path $AppData "profiles"), $Logs)) {
    if (-not (Test-Path $d)) { throw "expected folder was not created: $d" }
    $results["created $d"] = $true
}
if ((Get-ChildItem $Test).Count -ne 1) { throw "the executable wrote files next to itself" }
$results["sha256"] = (Get-FileHash -Algorithm SHA256 $Copy).Hash
$results["size MB"] = [math]::Round((Get-Item $Copy).Length / 1MB, 1)
$results | ConvertTo-Json | Set-Content (Join-Path $OutDir "verify-summary.json")
$results | Format-Table -AutoSize | Out-String | Write-Host
Remove-Item -Recurse -Force $Test
Write-Host "Executable verified."
