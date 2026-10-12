<#
 setup.ps1 - one-time setup of a PRIVATE Python for the ko1 tools on Windows.

 Nothing is installed system-wide: no PATH change, no registry, no admin rights.
 Everything goes into the .ko1-env folder next to this script; delete that folder to undo it.
 Normally you don't run this by hand: `ko1` calls it on first use.

   .\setup.ps1            set up (skips if already done)
   .\setup.ps1 -Force     wipe .ko1-env and set it up again

 This script only fetches the first Python (PowerShell and tar.exe are all real Windows needs); the rest is
 ko1_setup.py, the same plain-Python code that also runs on Linux and under Wine. Downloads, all SHA-256 pinned:
   * a standalone CPython 3.12 (astral-sh/python-build-standalone, GitHub release)
   * hidapi, unicorn, capstone Windows wheels (exact PyPI files)
#>
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'      # Invoke-WebRequest is much faster without the progress bar
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Tag     = '20261003'
$PyVer   = '3.12.15'
$PyUrl   = "https://github.com/astral-sh/python-build-standalone/releases/download/$Tag/cpython-$PyVer%2B$Tag-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
$PySha   = '6fba7f2ae506facf41d457ea8293c7497910a675c69a4e954875169410a50402'

$Root    = $PSScriptRoot
$EnvDir  = Join-Path $Root '.ko1-env'
$Ready   = Join-Path $EnvDir 'READY'
$Py      = Join-Path $EnvDir 'python\python.exe'

if ((Test-Path $Ready) -and -not $Force) { Write-Host 'ko1 environment already set up.'; exit 0 }

if (-not [Environment]::Is64BitOperatingSystem) { throw 'Needs 64-bit Windows.' }
if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) {
    throw 'tar.exe not found (it ships with Windows 10 1803 and later). Update Windows, or use the offline zip from make_portable.py.'
}

if (Test-Path $EnvDir) { Remove-Item $EnvDir -Recurse -Force }
New-Item -ItemType Directory -Path $EnvDir | Out-Null

try {
    $tgz = Join-Path $EnvDir 'python.tar.gz'
    Write-Host "[1/3] Downloading Python $PyVer (~22 MB)..."
    Invoke-WebRequest -Uri $PyUrl -OutFile $tgz -UseBasicParsing
    $got = (Get-FileHash -Algorithm SHA256 $tgz).Hash.ToLower()
    if ($got -ne $PySha) { throw "SHA-256 mismatch for the Python download.`n  expected $PySha`n  got      $got" }

    Write-Host '[2/3] Unpacking...'
    tar.exe -xzf $tgz -C $EnvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Py)) { throw 'Unpacking Python failed.' }
    Remove-Item $tgz -Force

    Write-Host '[3/3] Fetching hidapi, unicorn, capstone (hash-checked) via ko1_setup.py...'
    & $Py -s (Join-Path $Root 'ko1_setup.py') --env $EnvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Ready)) { throw 'ko1_setup.py failed (see the message above).' }
    Write-Host 'Setup done.'
}
catch {
    Write-Host "Setup failed: $($_.Exception.Message)" -ForegroundColor Red
    if (Test-Path $EnvDir) { Remove-Item $EnvDir -Recurse -Force -ErrorAction SilentlyContinue }
    exit 1
}
