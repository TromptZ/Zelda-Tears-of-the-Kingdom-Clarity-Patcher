<#
    TotK Clarity Patcher - packaging
    ================================

    Copies the portable Python runtime (with the zstd module the tool needs)
    next to this script, so run.bat starts the window on a machine that has no
    Python installed.

    Sources, in order:
      1. --Python <folder>, when given
      2. C:\Release_6GB_Patcher\python
      3. C:\Zelda TotK\build-kit\python

    Examples:
      powershell -ExecutionPolicy Bypass -File package.ps1
      powershell -ExecutionPolicy Bypass -File package.ps1 -Python D:\python314
      powershell -ExecutionPolicy Bypass -File package.ps1 -Force
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $here "python"

$candidates = @()
if ($Python) { $candidates += $Python }
$candidates += @(
    "C:\Release_6GB_Patcher\python",
    "C:\Zelda TotK\build-kit\python"
)

$source = $null
foreach ($candidate in $candidates) {
    if (Test-Path (Join-Path $candidate "python.exe")) {
        $source = (Resolve-Path $candidate).Path
        break
    }
}

if (-not $source) {
    Write-Host "No portable Python runtime found. Pass -Python <folder>." -ForegroundColor Red
    Write-Host "Tried:"
    $candidates | ForEach-Object { Write-Host "  $_" }
    exit 1
}

Write-Host "Runtime: $source"
Write-Host "Target : $target"

if (Test-Path $target) {
    if (-not $Force) {
        Write-Host "The python\ folder already exists. Use -Force to replace it." -ForegroundColor Yellow
        exit 1
    }
    Remove-Item $target -Recurse -Force
}

# Copy the runtime, leaving behind caches and byte-code of the source build.
New-Item -ItemType Directory -Path $target | Out-Null
$robocopy = Join-Path $env:SystemRoot "System32\robocopy.exe"
$copyArgs = @(
    $source, $target, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP",
    "/XD", "__pycache__", "site-packages\pip", "site-packages\setuptools",
    "/XF", "*.pyc", "*.pyo"
)
& $robocopy @copyArgs | Out-Null
if ($LASTEXITCODE -ge 8) {
    Write-Host "Copying the runtime failed (code $LASTEXITCODE)." -ForegroundColor Red
    exit 1
}

# The tool needs the zstd module of Python 3.14 (compression.zstd) and Tk.
$pythonExe = Join-Path $target "python.exe"
$checks = @(
    "from compression import zstd; print('zstd', len(zstd.train_dict([b'x'*4096]*64, 8192).dict_content) > 0)",
    "import tkinter; print('tkinter ok')"
)
foreach ($code in $checks) {
    $out = & $pythonExe -c $code 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "This runtime failed a check: $code" -ForegroundColor Red
        Write-Host $out
        exit 1
    }
    Write-Host $out
}

Write-Host ""
Write-Host "Done. Run run.bat to start the tool." -ForegroundColor Green
exit 0
