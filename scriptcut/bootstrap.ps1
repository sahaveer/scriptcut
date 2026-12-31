# ScriptCut runtime bootstrap (Windows PowerShell 5.1+).
#
# Installs a private Python into the runtime folder and the pinned packages from
# requirements.txt. Every download is checked against a pinned SHA-256 before use.
# The runtime is built in a side folder and only moved into place once it works,
# so a half-finished install never looks ready. Re-running is safe: when the
# runtime exists and requirements.txt is unchanged, it exits at once.
#
# Runtime folder: $env:SCRIPTCUT_RUNTIME_DIR, else %LOCALAPPDATA%\ScriptCut\runtime
# Exit codes: 0 ready, 1 failed (message printed).

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is very slow with the progress bar
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# --- Pinned downloads ---------------------------------------------------------
# Python 3.12.10 is the last 3.12 release with Windows binaries.
$PythonVersion = '3.12.10'
$PythonUrl     = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
$PythonMd5     = 'fe8ef205f2e9c3ba44d0cf9954e1abd3'   # published on python.org
$PythonSha256  = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'   # computed 2026-12-11 from a download matching the MD5
$PipName       = 'pip-26.3.1-py3-none-any.whl'
$PipUrl        = 'https://files.pythonhosted.org/packages/81/58/267b69da183283de67d6f1567dca30b7725f556a5a96451a096e426097e4/pip-26.3.1-py3-none-any.whl'
$PipSha256     = '5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb'
$VcRedistUrl   = 'https://aka.ms/vs/17/release/vc_redist.x64.exe'  # checked by its Microsoft signature

$RepoRoot     = Split-Path -Parent $PSScriptRoot
$Requirements = Join-Path $RepoRoot 'requirements.txt'
if ($env:SCRIPTCUT_RUNTIME_DIR) { $Runtime = $env:SCRIPTCUT_RUNTIME_DIR }
else { $Runtime = Join-Path $env:LOCALAPPDATA 'ScriptCut\runtime' }
$Python  = Join-Path $Runtime 'python.exe'
$Marker  = Join-Path $Runtime 'scriptcut-runtime.txt'
$Staging = "$Runtime.partial"
$Cache   = "$Runtime.downloads"

function Write-Step([string]$text) { Write-Host "  $text" }

function Get-Sha256([string]$path) {
    (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
}

function Get-Pinned([string]$url, [string]$name, [string]$sha256, [string]$md5) {
    New-Item -ItemType Directory -Force -Path $Cache | Out-Null
    $target = Join-Path $Cache $name
    if (Test-Path -LiteralPath $target) {
        if ((Get-Sha256 $target) -eq $sha256) { return $target }
        Remove-Item -LiteralPath $target -Force
    }
    $part = "$target.part"
    Write-Step "Downloading $name"
    Invoke-WebRequest -Uri $url -OutFile $part -UseBasicParsing
    if ($md5 -and ((Get-FileHash -Algorithm MD5 -LiteralPath $part).Hash.ToLowerInvariant() -ne $md5)) {
        Remove-Item -LiteralPath $part -Force
        throw "The download of $name was damaged (MD5 mismatch). Please run ScriptCut again."
    }
    if ((Get-Sha256 $part) -ne $sha256) {
        Remove-Item -LiteralPath $part -Force
        throw "The download of $name was damaged (SHA-256 mismatch). Please run ScriptCut again."
    }
    Move-Item -LiteralPath $part -Destination $target -Force
    return $target
}

function Get-RequirementsStamp {
    "python=$PythonVersion`nisolated=1`nrequirements=$(Get-Sha256 $Requirements)"
}

function Test-Ready {
    (Test-Path -LiteralPath $Python) -and (Test-Path -LiteralPath $Marker) -and
        ((Get-Content -LiteralPath $Marker -Raw).Trim() -eq (Get-RequirementsStamp).Trim())
}

function Invoke-Python([string]$exe, [string[]]$arguments) {
    # -s: without it, pip counts packages of other Python installs on this PC as already installed.
    & $exe -s @arguments
    if ($LASTEXITCODE -ne 0) { throw "Python step failed: $($arguments -join ' ')" }
}

function Install-Packages([string]$exe) {
    Write-Step 'Installing packages (this takes a few minutes the first time)'
    Invoke-Python $exe @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location',
                         '--only-binary=:all:', '-r', $Requirements)
}

function Test-NativeRuntime([string]$exe) {
    # PowerShell 5.1 turns redirected native stderr into errors under 'Stop'; relax it for this probe.
    $ErrorActionPreference = 'Continue'
    # Every compiled package the app loads; any of them can need the Visual C++ runtime.
    & $exe -s -c 'import ctranslate2, av, onnxruntime, numpy, faster_whisper' 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function Install-VcRedist {
    Write-Step 'Installing the Microsoft Visual C++ runtime (Windows may ask for permission)'
    New-Item -ItemType Directory -Force -Path $Cache | Out-Null
    $exe = Join-Path $Cache 'vc_redist.x64.exe'
    Invoke-WebRequest -Uri $VcRedistUrl -OutFile $exe -UseBasicParsing
    $sig = Get-AuthenticodeSignature -LiteralPath $exe
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
        Remove-Item -LiteralPath $exe -Force
        throw 'The Visual C++ runtime download is not signed by Microsoft. It was not run.'
    }
    $proc = Start-Process -FilePath $exe -ArgumentList '/install', '/quiet', '/norestart' -Verb RunAs -Wait -PassThru
    # 0 = installed, 1638 = a newer version is already installed, 3010 = installed, restart pending
    if (@(0, 1638, 3010) -notcontains $proc.ExitCode) {
        throw "The Visual C++ runtime installer failed (code $($proc.ExitCode))."
    }
}

function New-Runtime {
    if (-not $PythonSha256) {
        throw 'This copy of ScriptCut has no pinned Python checksum. Download a release copy of ScriptCut.'
    }
    $zip = Get-Pinned $PythonUrl "python-$PythonVersion-embed-amd64.zip" $PythonSha256 $PythonMd5
    $pip = Get-Pinned $PipUrl $PipName $PipSha256 ''

    if (Test-Path -LiteralPath $Staging) { Remove-Item -LiteralPath $Staging -Recurse -Force }
    Write-Step "Unpacking Python $PythonVersion"
    Expand-Archive -LiteralPath $zip -DestinationPath $Staging -Force

    # The embeddable package ignores site-packages until 'import site' is enabled in its ._pth file.
    $pth = Get-ChildItem -LiteralPath $Staging -Filter 'python*._pth' | Select-Object -First 1
    if (-not $pth) { throw 'The Python package has no ._pth file.' }
    $lines = Get-Content -LiteralPath $pth.FullName | ForEach-Object { if ($_ -match '^\s*#\s*import site\s*$') { 'import site' } else { $_ } }
    if ($lines -notcontains 'import site') { $lines += 'import site' }
    Set-Content -LiteralPath $pth.FullName -Value $lines -Encoding ASCII

    $exe = Join-Path $Staging 'python.exe'
    Write-Step 'Installing pip'
    # Run pip as a module from inside its wheel: pip refuses to modify itself on Windows when
    # started by a path ending in 'pip'. No double quotes in the code (PowerShell 5.1 drops them).
    $shim = 'import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module(''pip'', run_name=''__main__'', alter_sys=True)'
    Invoke-Python $exe @('-c', $shim, $pip, 'install','--disable-pip-version-check', '--no-warn-script-location',
                         '--no-index', $pip)
    Install-Packages $exe
    if (-not (Test-NativeRuntime $exe)) {
        Install-VcRedist
        if (-not (Test-NativeRuntime $exe)) { throw 'The speech engine still does not load after installing the Visual C++ runtime.' }
    }

    # Swap in. The runtime folder may already hold ScriptCut's own instance URL file.
    # python.exe moves last: it is what marks the runtime as present, so an interrupted
    # swap is redone from the start on the next run.
    New-Item -ItemType Directory -Force -Path $Runtime | Out-Null
    $stale = Join-Path $Runtime 'python.exe'
    if (Test-Path -LiteralPath $stale) { Remove-Item -LiteralPath $stale -Force }
    $items = @(Get-ChildItem -LiteralPath $Staging -Force | Where-Object { $_.Name -ne 'python.exe' }) +
             @(Get-Item -LiteralPath (Join-Path $Staging 'python.exe'))
    $items | ForEach-Object {
        $dest = Join-Path $Runtime $_.Name
        if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
        Move-Item -LiteralPath $_.FullName -Destination $dest
    }
    Remove-Item -LiteralPath $Staging -Recurse -Force
}

try {
    if (Test-Ready) { exit 0 }
    # Never change packages under a running ScriptCut (its DLLs are locked). Start it as it is;
    # the update runs on the next start after it is closed.
    $running = @(Get-Process -Name python -ErrorAction SilentlyContinue |
                 Where-Object { $_.Path -and ($_.Path -ieq $Python) })
    if ($running.Count -gt 0) { exit 0 }
    Write-Host 'Setting up ScriptCut (first run, or after an update).'
    if (Test-Path -LiteralPath $Python) {
        Install-Packages $Python          # runtime exists; requirements changed
    } else {
        New-Runtime
    }
    Set-Content -LiteralPath $Marker -Value (Get-RequirementsStamp) -Encoding ASCII
    if (Test-Path -LiteralPath $Cache) { Remove-Item -LiteralPath $Cache -Recurse -Force }
    Write-Step 'Done.'
    exit 0
} catch {
    Write-Host ''
    Write-Host "ScriptCut setup failed: $($_.Exception.Message)"
    Write-Host 'Check your internet connection and run ScriptCut.bat again. Finished steps are kept.'
    exit 1
}
