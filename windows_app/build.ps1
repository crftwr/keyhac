<#
.SYNOPSIS
    Build the self-contained Keyhac Windows application bundle.

.DESCRIPTION
    Windows counterpart of macos_app/build.sh. Assembles build\Keyhac\
    containing a compiled C launcher (Keyhac.exe), an embedded CPython (from
    the python.org "embeddable" package matching the .venv's version), Keyhac's
    own code, PuiKit, and all third-party dependencies.
    Structure ported from XeFM's windows_app/build.ps1.

    The embedded CPython is the free-threaded build (GIL off), like the macOS
    app's, so the .venv has to be one too: 'make venv' picks it (py -3.XXt).

.PARAMETER Arch
    The architecture the bundle is for: x64 (the default, in build\Keyhac) or
    arm64 (in build\arm64\Keyhac). The .venv need not match it. When it does not,
    the build cross-compiles: the embeddable, the headers and import library
    (python.org's full package for the target) and the dependency wheels are
    all fetched for the target, at the versions the venv holds. So one machine
    of either architecture builds both.

.PARAMETER Version
    Version string embedded in Keyhac.exe (e.g. 2.0.0). Defaults to
    keyhac/__init__.py's __version__.

.PARAMETER PythonEmbedUrl
    Override the embeddable-package download URL (default: python.org, matching
    the venv's exact version, verified against the SHA-256 python.org's
    index-windows.json publishes; an override is not verified).

.PARAMETER Zip
    Also produce build\Keyhac-<version>-win-x64.zip (arm64: -win-arm64) for
    distribution.

.PARAMETER Clean
    Remove the build directory and exit.

.PARAMETER Install
    Install the already-built bundle to -InstallDir (default C:\Program Files\Keyhac),
    self-elevating via UAC. Does not build; run the default build first.

.PARAMETER InstallDir
    Target directory for -Install (default C:\Program Files\Keyhac).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File windows_app\build.ps1
    powershell -ExecutionPolicy Bypass -File windows_app\build.ps1 -Version 2.0.0 -Zip
    powershell -ExecutionPolicy Bypass -File windows_app\build.ps1 -Arch arm64 -Zip
    powershell -ExecutionPolicy Bypass -File windows_app\build.ps1 -Install
#>
[CmdletBinding()]
param(
    [ValidateSet('x64', 'arm64')]
    [string]$Arch = 'x64',
    [string]$Version,
    [string]$PythonEmbedUrl,
    [switch]$Zip,
    [switch]$Clean,
    [switch]$Install,
    [string]$InstallDir = 'C:\Program Files\Keyhac'
)

$ErrorActionPreference = 'Stop'

# Git Bash/MSYS make can launch this script with a mangled environment:
# - PATHEXT without ".EXE" (observed: just ".CPL"), which makes PowerShell
#   refuse to execute ANY .exe ("cannot run a document");
# - no 'ProgramFiles(x86)' (parentheses are not legal in a POSIX variable
#   name, so MSYS never exports it), which breaks the vswhere lookup;
# - TEMP/TMP empty, which fails any tool needing scratch space (cl.exe).
# Restore all three so native tools (python, cl, rc) run.
if ($env:PATHEXT -notmatch '(?i)\.EXE') { $env:PATHEXT = '.COM;.EXE;.BAT;.CMD' }
if (-not ${env:ProgramFiles(x86)}) {
    ${env:ProgramFiles(x86)} = "$env:SystemDrive\Program Files (x86)"
}
if (-not $env:TEMP) {
    $env:TEMP = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'Temp' } else { "$env:SystemRoot\Temp" }
}
if (-not $env:TMP) { $env:TMP = $env:TEMP }

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
$ScriptDir   = $PSScriptRoot
$ProjectRoot = Split-Path -Parent $ScriptDir
$SrcDir      = Join-Path $ScriptDir 'src'
$ResDir      = Join-Path $ScriptDir 'resources'
$BuildDir    = Join-Path $ScriptDir 'build'
# Named Keyhac under either, because that is the folder a zip unpacks to.
$ArchDir     = if ($Arch -eq 'x64') { $BuildDir } else { Join-Path $BuildDir $Arch }
$AppRoot     = Join-Path $ArchDir 'Keyhac'    # the distributable folder
$ObjDir      = Join-Path $ArchDir 'obj'      # launcher intermediates
$CacheDir    = Join-Path $ScriptDir '.cache'  # downloaded embeddable zips

$AppName = 'Keyhac'

function Info    ($m) { Write-Host "[INFO] $m" }
function Success ($m) { Write-Host "[SUCCESS] $m" -ForegroundColor Green }
function Warn    ($m) { Write-Host "[WARNING] $m" -ForegroundColor Yellow }
function Fail    ($m) { Write-Host "[ERROR] $m" -ForegroundColor Red; exit 1 }

if ($Clean) {
    if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir; Info "Removed $BuildDir" }
    else { Info "Nothing to clean." }
    return
}

# ---------------------------------------------------------------------------
# Install action: copy the built bundle to $InstallDir (default Program Files).
# Writing under Program Files needs elevation, so re-launch elevated via UAC if
# we are not already an administrator; the (unelevated) parent then verifies the
# result so the outcome is reported in the visible shell.
# ---------------------------------------------------------------------------
function Invoke-Install {
    if (-not (Test-Path (Join-Path $AppRoot 'Keyhac.exe'))) {
        Fail "No built bundle at $AppRoot. Run 'make windows-app ARCH=$Arch' first."
    }

    $isAdmin = ([Security.Principal.WindowsPrincipal] `
                [Security.Principal.WindowsIdentity]::GetCurrent()
               ).IsInRole([Security.Principal.WindowsBuiltinRole]::Administrator)

    if (-not $isAdmin) {
        Info "Administrator rights are required to write to '$InstallDir'."
        Info 'Requesting elevation (accept the UAC prompt)...'
        $psExe = (Get-Process -Id $PID).Path
        $argLine = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Arch $Arch -Install -InstallDir `"$InstallDir`""
        try {
            Start-Process -FilePath $psExe -Verb RunAs -Wait -ArgumentList $argLine
        } catch {
            Fail "Elevation was declined or failed: $($_.Exception.Message)"
        }
        # Verify from the (unelevated) parent so success/failure is visible here.
        if (Test-Path (Join-Path $InstallDir 'Keyhac.exe')) {
            Success "Installed to $InstallDir"
        } else {
            Fail "Install did not complete (the elevated step failed or was cancelled)."
        }
        return
    }

    # --- Elevated: do the copy -------------------------------------------------
    Info "Installing Keyhac to $InstallDir ..."
    if (Test-Path $InstallDir) {
        Info "Removing existing $InstallDir"
        Remove-Item -Recurse -Force $InstallDir
    }
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    robocopy $AppRoot $InstallDir /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "robocopy failed copying the bundle (code $LASTEXITCODE)" }
    $global:LASTEXITCODE = 0

    # Start Menu shortcut (all users) for discoverability; non-fatal if it fails.
    try {
        $startMenu = [Environment]::GetFolderPath('CommonPrograms')
        $lnkPath = Join-Path $startMenu 'Keyhac.lnk'
        $exePath = Join-Path $InstallDir 'Keyhac.exe'
        $shell = New-Object -ComObject WScript.Shell
        $sc = $shell.CreateShortcut($lnkPath)
        $sc.TargetPath = $exePath
        $sc.WorkingDirectory = $InstallDir
        $sc.IconLocation = "$exePath,0"
        $sc.Description = 'Keyhac - Python-scriptable keyboard customization'
        $sc.Save()
        Info "Created Start Menu shortcut: $lnkPath"
    } catch {
        Warn "Could not create Start Menu shortcut: $($_.Exception.Message)"
    }

    Success "Installed to $InstallDir"
    Info "Launch it from the Start Menu (Keyhac) or run: `"$($exePath)`""
}

if ($Install) {
    Invoke-Install
    return
}

# ---------------------------------------------------------------------------
# Step 1: Locate the build virtual environment and derive Python facts
# ---------------------------------------------------------------------------
Info 'Step 1: Inspecting the build virtual environment...'

$VenvPy = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPy)) {
    Fail ".venv not found at $VenvPy. Run 'make venv' first."
}

# One round-trip that prints the facts we need, tab-separated.
$probe = & $VenvPy -c @"
import sys, sysconfig, platform
print('\t'.join([
    platform.python_version(),                                   # 3.15.2
    '%d.%d' % sys.version_info[:2],                              # 3.15
    '%d%d' % sys.version_info[:2],                               # 315
    sys.base_prefix,                                             # full-CPython root
    sysconfig.get_paths()['purelib'],                           # venv site-packages
    sysconfig.get_platform(),                                    # win-amd64 / win-arm64
    str(int(bool(sysconfig.get_config_var('Py_GIL_DISABLED')))), # 1 = free-threaded
]))
"@
if ($LASTEXITCODE -ne 0) { Fail 'Failed to probe the venv interpreter.' }
$parts        = $probe.Trim() -split "`t"
$PyFull       = $parts[0]
$PyXY         = $parts[1]
$PyNoDot      = $parts[2]
$BasePrefix   = $parts[3]
$SitePkgs     = $parts[4]
$VenvPlatform = $parts[5]
$FreeThreaded = $parts[6] -eq '1'

# The app ships the free-threaded interpreter, so the .venv must be one: its
# version picks the embeddable, and its compileall and its wheels' ABI (cp3XXt)
# are what go into the bundle. A regular venv would build a bundle whose
# extension modules the embedded interpreter refuses to load.
if (-not $FreeThreaded) {
    Fail @"
The .venv is a regular (GIL) Python $PyFull; the Windows app ships the free-threaded build.
Install it and recreate the venv:
  py install $($PyXY)t
  make clean-venv
  make venv
"@
}
# The free-threaded runtime's own names: python315t.dll / python315t.lib. Its
# stdlib zip keeps the plain python315.zip name.
$PyDllName = "python$($PyNoDot)t"

# platform.machine() will not do here: it says ARM64 in an x64 Python running
# under emulation, which is how a build machine on Windows on Arm usually is.
$Cross = $VenvPlatform -ne @{ x64 = 'win-amd64'; arm64 = 'win-arm64' }[$Arch]

Info "Python:        $PyFull free-threaded (ABI cp$($PyNoDot)t), $VenvPlatform"
Info "Target:        $Arch$(if ($Cross) { ' (cross-compiling)' })"
Info "base_prefix:   $BasePrefix"
Info "site-packages: $SitePkgs"

New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null

# python.org's index of its Windows packages - what Python's install manager
# reads - names each package's URL and SHA-256, so a download is verified, and
# the URL is looked up rather than spelled: the embeddable's file name changed
# between 3.14 (-embed-) and 3.15 (-embeddable-). The same index serves the
# embeddable and the full package, both free-threaded, so one lookup and one
# check cover both (XeFM's build.ps1 does the same). The index is paged by
# "next".
function Find-PythonPackage([string]$Id, [string]$PyVersion) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $url = 'https://www.python.org/ftp/python/index-windows.json'
    while ($url) {
        try {
            $page = Invoke-RestMethod -Uri $url -UseBasicParsing
        } catch {
            Fail "Could not read $url to find $Id $PyVersion.`n$($_.Exception.Message)"
        }
        $hit = $page.versions | Where-Object { $_.id -eq $Id -and $_.'sort-version' -eq $PyVersion } |
               Select-Object -First 1
        if ($hit) { return $hit }
        $url = if ($page.next) { [Uri]::new([Uri]$url, $page.next).AbsoluteUri } else { $null }
    }
    Fail "python.org lists no $Id at $PyVersion (index-windows.json)."
}

# Download a python.org package into the cache once, checking its SHA-256 on
# every use: a cached zip is no more trusted than a fresh one.
function Get-PythonPackage([string]$Id) {
    $pkg = Find-PythonPackage $Id $PyFull
    $name = Split-Path -Leaf ([Uri]$pkg.url).AbsolutePath
    $file = Join-Path $CacheDir $name
    if (Test-Path $file) {
        if ((Get-FileHash -Algorithm SHA256 $file).Hash.ToLower() -eq $pkg.hash.sha256) {
            Info "Using cached $name"
            return $file
        }
        Warn "Cached $name has the wrong hash; re-downloading."
        Remove-Item -Force $file
    }
    Info "Downloading $($pkg.url)"
    try {
        Invoke-WebRequest -Uri $pkg.url -OutFile $file -UseBasicParsing
    } catch {
        Fail "Failed to download $($pkg.url)`n$($_.Exception.Message)"
    }
    $have = (Get-FileHash -Algorithm SHA256 $file).Hash.ToLower()
    if ($have -ne $pkg.hash.sha256) {
        Remove-Item -Force $file
        Fail "SHA-256 mismatch for $name`n  expected $($pkg.hash.sha256)`n  got      $have"
    }
    return $file
}

# python.org's package ids name the architecture its own way.
$PyOrgArch = @{ x64 = '64'; arm64 = 'arm64' }[$Arch]

$PyInclude = Join-Path $BasePrefix 'include'
$PyLibs    = Join-Path $BasePrefix 'libs'
if ($Cross) {
    # The venv's own headers and import library are for its architecture, and
    # the embeddable has neither, so they come from python.org's full package for
    # the target - the one Python's install manager installs - at the venv's
    # exact version.
    $CoreZip = Get-PythonPackage "pythoncore-$($PyXY)t-$PyOrgArch"
    $CoreDir = Join-Path $CacheDir ([IO.Path]::GetFileNameWithoutExtension($CoreZip))
    if (-not (Test-Path (Join-Path $CoreDir "libs\$PyDllName.lib"))) {
        if (Test-Path $CoreDir) { Remove-Item -Recurse -Force $CoreDir }
        Info "Extracting the headers and import library from $(Split-Path -Leaf $CoreZip)"
        Expand-Archive -Path $CoreZip -DestinationPath $CoreDir -Force
    }
    $PyInclude = Join-Path $CoreDir 'include'
    $PyLibs    = Join-Path $CoreDir 'libs'
}

if (-not (Test-Path (Join-Path $PyInclude 'Python.h'))) {
    Fail "Python.h not found under $PyInclude. The .venv must be backed by a full CPython install (headers + libs)."
}
if (-not (Test-Path (Join-Path $PyLibs "$PyDllName.lib"))) {
    Fail "$PyDllName.lib not found under $PyLibs."
}

# Resolve the version string to embed.
if (-not $Version) {
    $keyhacInit = Join-Path $ProjectRoot 'keyhac/__init__.py'
    $m = Select-String -Path $keyhacInit -Pattern '^__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($m) { $Version = $m.Matches[0].Groups[1].Value } else { $Version = '0.0.0' }
}
Info "Bundle version: $Version"

# ---------------------------------------------------------------------------
# Step 2: Locate the C toolchain (cl.exe + rc.exe), importing VS env if needed
# ---------------------------------------------------------------------------
Info 'Step 2: Locating the MSVC toolchain...'

$VsTarget    = @{ x64 = 'amd64'; arm64 = 'arm64' }[$Arch]
$VsComponent = @{ x64 = 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64'
                  arm64 = 'Microsoft.VisualStudio.Component.VC.Tools.ARM64' }[$Arch]

function Import-VsDevEnv {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path $vswhere)) { return $false }
    $vsPath = & $vswhere -latest -products * `
        -requires $VsComponent `
        -property installationPath
    if (-not $vsPath) { return $false }
    $devCmd = Join-Path $vsPath 'Common7\Tools\VsDevCmd.bat'
    if (-not (Test-Path $devCmd)) { return $false }
    # The compiler that runs here. Windows on Arm can run an x64-hosted one too,
    # and may only have that, so the x64 tools are the fallback. Asked of the
    # OS rather than of PROCESSOR_ARCHITECTURE alone, which an x64 PowerShell
    # under emulation reports as AMD64.
    $hostArch = 'amd64'
    $native = $env:PROCESSOR_ARCHITEW6432
    if (-not $native) { $native = $env:PROCESSOR_ARCHITECTURE }
    if ($native -eq 'ARM64' -and
            (Test-Path "$vsPath\VC\Tools\MSVC\*\bin\HostARM64\$($Arch)\cl.exe")) {
        $hostArch = 'arm64'
    }
    Info "Importing environment from $devCmd (host $hostArch, target $VsTarget)"
    cmd /c "`"$devCmd`" -arch=$VsTarget -host_arch=$hostArch && set" | ForEach-Object {
        if ($_ -match '^([^=]+)=(.*)$') {
            [System.Environment]::SetEnvironmentVariable($matches[1], $matches[2])
        }
    }
    return $true
}

# A cl.exe already on PATH is used only if it builds for this target. A developer
# prompt says what it targets; one that does not say is taken to be x64.
$ClTarget = if ($env:VSCMD_ARG_TGT_ARCH) { $env:VSCMD_ARG_TGT_ARCH } else { 'x64' }
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue) -or $ClTarget -ne $Arch) {
    if (-not (Import-VsDevEnv)) {
        Fail @"
MSVC toolchain (cl.exe) for $Arch not found.

Install the 'Build Tools for Visual Studio' with the 'Desktop development with
C++' workload (includes cl.exe, rc.exe, and the Windows SDK), plus, for arm64,
the 'MSVC ARM64/ARM64EC build tools' component:
  https://visualstudio.microsoft.com/downloads/  (scroll to 'Tools for Visual Studio')

This is the Windows analog of the macOS build's Xcode Command Line Tools.
Once installed, re-run this script from a normal PowerShell prompt (it will
auto-import the VS environment) or from a 'x64 Native Tools Command Prompt'.
"@
    }
}
if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) { Fail 'cl.exe still not on PATH after importing the VS environment.' }
if (-not (Get-Command rc.exe -ErrorAction SilentlyContinue)) { Fail 'rc.exe (Windows SDK) not found. Install the Windows 10/11 SDK component.' }
Info "cl.exe: $((Get-Command cl.exe).Source)"
Info "rc.exe: $((Get-Command rc.exe).Source)"

# ---------------------------------------------------------------------------
# Step 3: Fetch + extract the embeddable CPython (version-locked to the venv)
# ---------------------------------------------------------------------------
Info 'Step 3: Preparing the embedded CPython runtime...'

if (Test-Path $AppRoot) { Remove-Item -Recurse -Force $AppRoot }
New-Item -ItemType Directory -Force -Path $AppRoot | Out-Null
if ($PythonEmbedUrl) {
    $EmbedZipName = Split-Path -Leaf ([Uri]$PythonEmbedUrl).AbsolutePath
    $CachedZip = Join-Path $CacheDir $EmbedZipName
    if (-not (Test-Path $CachedZip)) {
        Info "Downloading $PythonEmbedUrl"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        try {
            Invoke-WebRequest -Uri $PythonEmbedUrl -OutFile $CachedZip -UseBasicParsing
        } catch {
            Fail "Failed to download $PythonEmbedUrl`n$($_.Exception.Message)"
        }
    }
    Warn "Using $EmbedZipName from -PythonEmbedUrl, unverified."
} else {
    $CachedZip = Get-PythonPackage "pythonembed-$($PyXY)t-$PyOrgArch"
}

# The whole embedded CPython goes under runtime\ (keeps the bundle root tidy).
# Keyhac.exe delay-loads python3XXt.dll from here after adding runtime\ to the
# DLL search path - see launcher.c - so nothing from the runtime needs to sit
# at the root next to the exe.
$RuntimeDir = Join-Path $AppRoot 'runtime'
New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
Info "Extracting embedded CPython into $RuntimeDir"
Expand-Archive -Path $CachedZip -DestinationPath $RuntimeDir -Force

# The embeddable ships a python3XX._pth that would force an isolated sys.path if
# someone ran the bundled python.exe directly. Our launcher configures paths
# explicitly via PyConfig; remove it so the two mechanisms can't disagree.
Get-ChildItem -Path $RuntimeDir -Filter '*._pth' -File | Remove-Item -Force -ErrorAction SilentlyContinue

# python.org's arm64 embeddable carries an x64 vcruntime140_1.dll (that DLL has
# no arm64 build; nothing arm64 imports it). A binary for another CPU can never
# load in this bundle, so drop any the package ships rather than distribute it.
$PeMachine = @{ x64 = 0x8664; arm64 = 0xAA64 }[$Arch]
Get-ChildItem -Path $RuntimeDir -Recurse -File -Include '*.dll', '*.pyd', '*.exe' | ForEach-Object {
    $bytes = [IO.File]::ReadAllBytes($_.FullName)
    if ($bytes.Length -lt 0x40) { return }
    $peOff = [BitConverter]::ToInt32($bytes, 0x3C)
    if ($peOff -lt 0 -or $peOff + 6 -gt $bytes.Length) { return }
    $machine = [BitConverter]::ToUInt16($bytes, $peOff + 4)
    if ($machine -ne $PeMachine) {
        Info ("Dropping {0} from the runtime: built for machine 0x{1:X4}, not {2}" -f $_.Name, $machine, $Arch)
        Remove-Item -Force $_.FullName
    }
}

if (-not (Test-Path (Join-Path $RuntimeDir "$PyDllName.dll"))) {
    Fail "$PyDllName.dll missing after extraction - the embeddable package may not be Python $PyFull's free-threaded one."
}

# ---------------------------------------------------------------------------
# Step 4: Assemble Keyhac's own code under app\
# ---------------------------------------------------------------------------
Info 'Step 4: Copying Keyhac source, PuiKit, and LICENSE...'

$AppDir = Join-Path $AppRoot 'app'
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null

function Copy-Tree ($src, $dst) {
    # robocopy exit codes 0-7 indicate success; >=8 is a real failure.
    robocopy $src $dst /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "robocopy failed copying $src -> $dst (code $LASTEXITCODE)" }
    $global:LASTEXITCODE = 0
}

Copy-Tree (Join-Path $ProjectRoot 'keyhac') (Join-Path $AppDir 'keyhac')

# desktop-io, the desktop layer Keyhac is built on, from wherever the venv
# imports it (a DESKTOP_IO_DIR checkout installed editable, or PyPI's release),
# as PuiKit is below.
$DesktopIoSrc = & $VenvPy -c "import desktop_io, os; print(os.path.dirname(os.path.abspath(desktop_io.__file__)))"
if ($LASTEXITCODE -ne 0 -or -not $DesktopIoSrc -or -not (Test-Path $DesktopIoSrc)) {
    Fail "desktop-io not importable from the venv (resolved: '$DesktopIoSrc'). Install it: make install-desktop-io"
}
Info "desktop-io source: $DesktopIoSrc"
Copy-Tree $DesktopIoSrc (Join-Path $AppDir 'desktop_io')

# The MCP stdio bridge, as a console script.
#
# `pip install keyhac` generates a `keyhac-mcp-bridge` executable from
# pyproject's [project.scripts]. This bundle copies sources next to an embedded
# CPython instead of pip-installing, so nothing generates one - and a bundle
# user then has no command to hand an MCP client that can only spawn a
# subprocess, which is every stdio-only client including Claude Desktop.
#
# The bridge proper is keyhac-mcp-bridge.exe, compiled from src/bridge.c in
# Step 7 - an executable rather than a batch file because the MSIX install
# needs an app execution alias to be launchable at all, and an alias can only
# name an .exe (src/bridge.c explains that at length).
#
# This .cmd stays for the one reason worth keeping it: it is the path published
# in mcp.json and pasted into MCP client configs by everyone running 2.2.0 to
# 2.2.2, and deleting it would break those configs on upgrade. It forwards, so
# there is still exactly one implementation.
Info 'Writing keyhac-mcp-bridge.cmd...'
$BridgeCmd = @'
@echo off
rem keyhac-mcp-bridge - stdio -> HTTP shim for MCP clients that can only spawn a
rem subprocess. Generated by windows_app/build.ps1.
rem
rem Kept for configs written against 2.2.0-2.2.2, which named this file; the
rem bridge itself is keyhac-mcp-bridge.exe beside it. Arguments (a --config for
rem a non-default config.py) are forwarded through.
"%~dp0keyhac-mcp-bridge.exe" %*
exit /b %ERRORLEVEL%
'@ -split "`r?`n"
Set-Content -Path (Join-Path $AppRoot 'keyhac-mcp-bridge.cmd') `
            -Value $BridgeCmd -Encoding ASCII

# Resolve PuiKit's real source dir from the venv (installed editable or from
# PyPI), like macos_app/build.sh does, so PUIKIT_DIR overrides are honoured.
$PuikitSrc = & $VenvPy -c "import puikit, os; print(os.path.dirname(os.path.abspath(puikit.__file__)))"
if ($LASTEXITCODE -ne 0 -or -not $PuikitSrc -or -not (Test-Path $PuikitSrc)) {
    Fail "PuiKit not importable from the venv (resolved: '$PuikitSrc'). Install it: make install-puikit"
}
Info "PuiKit source: $PuikitSrc"

# PuiKit's bundled fonts (Noto Sans/Mono + CJK) are large OFL-licensed binaries
# fetched on demand, so an editable checkout may not have them yet. Fetch is
# idempotent; a wheel install ships them already (no scripts/ dir - skipped).
$FetchFonts = Join-Path (Split-Path -Parent $PuikitSrc) 'scripts\fetch_fonts.py'
if (Test-Path $FetchFonts) {
    Info 'Ensuring bundled Noto fonts are present...'
    & $VenvPy $FetchFonts
    if ($LASTEXITCODE -ne 0) { Warn 'Font fetch failed (offline?); relying on fonts already in the checkout' }
}

Copy-Tree $PuikitSrc (Join-Path $AppDir 'puikit')

# Verify the bundled fonts made it into the app. Shipping a bundle that
# silently falls back to OS fonts (and breaks Japanese text) is the regression
# this guards against, so a missing font fails the build.
$FontsDest = Join-Path $AppDir 'puikit\fonts'
$RequiredFonts = @('NotoSans-Regular.ttf', 'NotoSans-Bold.ttf',
                   'NotoSansMono-Regular.ttf', 'NotoSansMono-Bold.ttf',
                   'NotoSansCJKjp-Regular.otf', 'NotoSansMonoCJKjp-Regular.otf')
$MissingFonts = $RequiredFonts | Where-Object { -not (Test-Path (Join-Path $FontsDest $_)) }
if ($MissingFonts) {
    Fail "Bundled Noto fonts missing from ${FontsDest}: $($MissingFonts -join ', ')`nFetch them and rebuild: $VenvPy $FetchFonts"
}
Info "Bundled Noto fonts present in $FontsDest"

# Keyhac's own LICENSE goes at the bundle root, alongside THIRD_PARTY_NOTICES.txt.
if (Test-Path (Join-Path $ProjectRoot 'LICENSE')) {
    Copy-Item (Join-Path $ProjectRoot 'LICENSE') (Join-Path $AppRoot 'LICENSE') -Force
}

# ---------------------------------------------------------------------------
# Step 5: Collect third-party dependencies into Lib\site-packages
# ---------------------------------------------------------------------------
# Uses the shared, platform-agnostic collector in tools/ (its PyObjC check
# self-skips off darwin). It resolves the runtime closure of pyproject.toml's
# [project] dependencies via installed metadata - honouring environment
# markers, so the pyobjc frameworks are not picked up on Windows.
# --include-deps-of puikit pulls in PuiKit's own runtime deps (numpy, which the
# win32 Direct2D backend imports) without copying PuiKit itself (its source is
# copied into app\puikit above); desktop-io the same (into app\desktop_io). Each dist is copied with its .dist-info, whose
# license text the notices generator reads in Step 5b. Cross-compiling, the venv
# still decides what goes in and at which versions, but its files are for the
# wrong architecture, so the collector installs wheels for the target instead.
Info 'Step 5: Collecting third-party dependencies...'

$SitePkgsDest = Join-Path $AppRoot 'Lib\site-packages'
$SharedCollector = Join-Path $ProjectRoot 'tools\collect_dependencies.py'
$Pyproject = Join-Path $ProjectRoot 'pyproject.toml'
$CollectorArgs = @('--pyproject', $Pyproject, '--dest', $SitePkgsDest,
                   '--include-deps-of', 'puikit', '--include-deps-of', 'desktop-io')
if ($Cross) {
    $CollectorArgs += @('--target-platform', @{ x64 = 'win_amd64'; arm64 = 'win_arm64' }[$Arch])
}
& $VenvPy $SharedCollector @CollectorArgs
if ($LASTEXITCODE -ne 0) { Fail 'Dependency collection failed.' }

# ---------------------------------------------------------------------------
# Step 5b: Generate aggregated THIRD_PARTY_NOTICES.txt
# ---------------------------------------------------------------------------
# Reproduces the license text of every bundled Python distribution (scanned from
# their .dist-info under Lib\site-packages) plus the non-distribution components:
# the embedded CPython, the copied-in PuiKit source, and the bundled Noto fonts.
# The generator (shared with macos_app/build.sh) fails the build if any bundled
# distribution has no discoverable license, so an incomplete notice can't ship.
Info 'Step 5b: Generating third-party license notices...'

$NoticesScript = Join-Path $ProjectRoot 'tools\generate_third_party_notices.py'
if (-not (Test-Path $NoticesScript)) { Fail "Notices generator not found at $NoticesScript" }
$NoticesOut = Join-Path $AppRoot 'THIRD_PARTY_NOTICES.txt'
$NoticesExtras = @()

# Embedded interpreter's PSF license (ships as the embeddable's LICENSE.txt,
# now under runtime\ after the Step 3 consolidation).
$PyLicense = Join-Path $RuntimeDir 'LICENSE.txt'
if (Test-Path $PyLicense) {
    $NoticesExtras += @('--extra', "Python $PyXY interpreter and standard library (Python Software Foundation License Agreement)=$PyLicense")
} else {
    Warn "Embedded Python LICENSE.txt not found at $PyLicense; interpreter will be omitted from notices."
}

# PuiKit's LICENSE location depends on how PuiKit is installed:
#   * editable checkout (PUIKIT_DIR / ..\puikit): LICENSE sits at the checkout
#     root, one level above the package dir.
#   * published wheel: LICENSE ships inside puikit-*.dist-info (...\licenses\LICENSE).
# In the wheel case the package dir's parent IS the venv site-packages, which
# holds that .dist-info; in the editable case the checkout-root LICENSE is found
# first. So a single parent path resolves both layouts.
$PuikitParent = Split-Path -Parent $PuikitSrc
$PuikitLicense = $null
$rootLicense = Join-Path $PuikitParent 'LICENSE'
if (Test-Path $rootLicense) {
    $PuikitLicense = $rootLicense
} else {
    $distInfo = Get-ChildItem -Path $PuikitParent -Directory -Filter 'puikit-*.dist-info' -ErrorAction SilentlyContinue |
                Select-Object -First 1
    if ($distInfo) {
        $PuikitLicense = Get-ChildItem -Path $distInfo.FullName -Recurse -File -ErrorAction SilentlyContinue |
                         Where-Object { $_.Name -match '^LICEN[SC]E' } |
                         Select-Object -First 1 -ExpandProperty FullName
    }
}
if ($PuikitLicense -and (Test-Path $PuikitLicense)) {
    $NoticesExtras += @('--extra', "PuiKit (MIT License)=$PuikitLicense")
} else {
    Fail "PuiKit LICENSE not found (looked for '$rootLicense' and puikit-*.dist-info under '$PuikitParent'). Install it: make install-puikit"
}

# desktop-io's LICENSE, found the same two ways as PuiKit's.
$DesktopIoParent = Split-Path -Parent $DesktopIoSrc
$DesktopIoLicense = $null
$rootLicense = Join-Path $DesktopIoParent 'LICENSE'
if (Test-Path $rootLicense) {
    $DesktopIoLicense = $rootLicense
} else {
    $distInfo = Get-ChildItem -Path $DesktopIoParent -Directory -Filter 'desktop_io-*.dist-info' -ErrorAction SilentlyContinue |
                Select-Object -First 1
    if ($distInfo) {
        $DesktopIoLicense = Get-ChildItem -Path $distInfo.FullName -Recurse -File -ErrorAction SilentlyContinue |
                            Where-Object { $_.Name -match '^LICEN[SC]E' } |
                            Select-Object -First 1 -ExpandProperty FullName
    }
}
if ($DesktopIoLicense -and (Test-Path $DesktopIoLicense)) {
    $NoticesExtras += @('--extra', "desktop-io (MIT License)=$DesktopIoLicense")
} else {
    Fail "desktop-io LICENSE not found (looked for '$rootLicense' and desktop_io-*.dist-info under '$DesktopIoParent'). Install it: make install-desktop-io"
}

# Bundled fonts (SIL OFL 1.1) - the license files travel inside the copied
# puikit\fonts. The CJK pair has its own OFL text.
$FontsOfl = Join-Path $FontsDest 'OFL.txt'
if (Test-Path $FontsOfl) {
    $NoticesExtras += @('--extra', "Noto Sans & Noto Sans Mono fonts (SIL Open Font License 1.1)=$FontsOfl")
} else {
    Fail "Font license OFL.txt not found at $FontsOfl"
}
$FontsOflCjk = Join-Path $FontsDest 'OFL-CJK.txt'
if (Test-Path $FontsOflCjk) {
    $NoticesExtras += @('--extra', "Noto Sans CJK JP fonts (SIL Open Font License 1.1)=$FontsOflCjk")
}

$NoticesArgs = @('--title', 'Keyhac', '--scan', $SitePkgsDest) + $NoticesExtras + @('--output', $NoticesOut)
& $VenvPy $NoticesScript @NoticesArgs
if ($LASTEXITCODE -ne 0) { Fail 'Failed to generate third-party license notices (see errors above).' }

# ---------------------------------------------------------------------------
# Step 6: Pre-compile app + deps to .pyc (launcher runs with write_bytecode=0)
# ---------------------------------------------------------------------------
Info 'Step 6: Pre-compiling Python files...'
& $VenvPy -m compileall -q $AppDir $SitePkgsDest
if ($LASTEXITCODE -ne 0) { Warn 'compileall reported problems (non-fatal).' }

# ---------------------------------------------------------------------------
# Step 7: Build resources and compile the launcher
# ---------------------------------------------------------------------------
Info 'Step 7: Compiling the launcher...'

New-Item -ItemType Directory -Force -Path $ObjDir | Out-Null

# Stage .rc + .manifest + .ico into the obj dir so the .rc's relative includes
# resolve. The icon is the committed keyhac/ui/assets/keyhac.ico (regenerated
# from art/icon.svg by `make icons`).
Copy-Item (Join-Path $ResDir 'Keyhac.rc') $ObjDir -Force
Copy-Item (Join-Path $ResDir 'Keyhac.manifest') $ObjDir -Force
$IcoSource = Join-Path $ProjectRoot 'keyhac\ui\assets\keyhac.ico'
if (-not (Test-Path $IcoSource)) { Fail "App icon not found at $IcoSource. Run 'make icons'." }
Copy-Item $IcoSource (Join-Path $ObjDir 'Keyhac.ico') -Force
# The icon is compiled into Keyhac.exe as a resource (see Keyhac.rc); the tray
# still loads its own keyhac.ico from app\keyhac\ui\assets at runtime.

# Generate version_generated.h from $Version (major,minor,patch,build).
$vparts = @($Version -split '[.\-+]') | Where-Object { $_ -match '^\d+$' }
while ($vparts.Count -lt 4) { $vparts += '0' }
$verHeader = @"
/* Generated by build.ps1 - do not edit. */
#pragma once
#define KEYHAC_VER_MAJOR $($vparts[0])
#define KEYHAC_VER_MINOR $($vparts[1])
#define KEYHAC_VER_PATCH $($vparts[2])
#define KEYHAC_VER_BUILD $($vparts[3])
#define KEYHAC_VER_STR   "$Version"
"@
Set-Content -Path (Join-Path $ObjDir 'version_generated.h') -Value $verHeader -Encoding ASCII

# Compile the resource script -> Keyhac.res
$ResOut = Join-Path $ObjDir 'Keyhac.res'
& rc.exe /nologo /fo $ResOut (Join-Path $ObjDir 'Keyhac.rc')
if ($LASTEXITCODE -ne 0) { Fail 'rc.exe failed.' }

# Compile + link the launcher -> Keyhac.exe (GUI subsystem, no console).
# /MT (static CRT) so Keyhac.exe has no load-time DLL dependency of its own -
# the whole CPython runtime, CRT included, lives under runtime\. python3XXt.dll
# is delay-loaded (delayimp.lib) so it is not resolved until the launcher has
# added runtime\ to the DLL search path.
#
# Py_GIL_DISABLED is defined here because on Windows nothing else defines it:
# one pyconfig.h serves both builds, and an embedder of the free-threaded one
# has to say so. It picks python3XXt.lib (pyconfig.h's #pragma), the object
# layout of the free-threaded ABI, and the DLL name launcher.c loads.
$ExeOut = Join-Path $AppRoot "$AppName.exe"
$clArgs = @(
    '/nologo', '/O2', '/MT', '/W3',
    '/DPy_GIL_DISABLED=1',
    "/I$PyInclude",
    (Join-Path $SrcDir 'launcher.c'),
    $ResOut,
    "/Fe:$ExeOut",
    "/Fo:$ObjDir\",
    '/link',
    "/LIBPATH:$PyLibs",
    '/SUBSYSTEM:WINDOWS',
    "/DELAYLOAD:$PyDllName.dll",
    'delayimp.lib',
    # We embed our own application manifest via Keyhac.rc (RT_MANIFEST).
    # Suppress the linker's auto-generated manifest so the exe doesn't end up
    # with two conflicting RT_MANIFEST resources (two <assembly> roots => the
    # SxS loader reports "Invalid Xml syntax" and the app fails to start).
    '/MANIFEST:NO'
)
Info "cl.exe $($clArgs -join ' ')"
& cl.exe @clArgs
if ($LASTEXITCODE -ne 0) { Fail 'cl.exe failed to build the launcher.' }
if (-not (Test-Path $ExeOut)) { Fail "Launcher was not produced at $ExeOut." }

Success "Built $ExeOut"

# Compile + link the MCP stdio bridge -> keyhac-mcp-bridge.exe (CONSOLE
# subsystem: an MCP client talks JSON-RPC over its stdin/stdout, so unlike
# Keyhac.exe this one needs real standard handles). It embeds no Python - it
# execs runtime\python.exe - so it needs neither the Python headers nor the
# delay-load machinery; /MT keeps it free of any load-time DLL of its own.
$BridgeOut = Join-Path $AppRoot 'keyhac-mcp-bridge.exe'
$bridgeArgs = @(
    '/nologo', '/O2', '/MT', '/W3',
    (Join-Path $SrcDir 'bridge.c'),
    "/Fe:$BridgeOut",
    "/Fo:$ObjDir\",
    '/link',
    '/SUBSYSTEM:CONSOLE'
)
Info "cl.exe $($bridgeArgs -join ' ')"
& cl.exe @bridgeArgs
if ($LASTEXITCODE -ne 0) { Fail 'cl.exe failed to build the MCP bridge.' }
if (-not (Test-Path $BridgeOut)) { Fail "Bridge was not produced at $BridgeOut." }

Success "Built $BridgeOut"

# ---------------------------------------------------------------------------
# Step 8 (optional): Zip for distribution
# ---------------------------------------------------------------------------
if ($Zip) {
    $ZipSuffix = @{ x64 = 'win-x64'; arm64 = 'win-arm64' }[$Arch]
    $ZipOut = Join-Path $BuildDir "Keyhac-$Version-$ZipSuffix.zip"
    if (Test-Path $ZipOut) { Remove-Item -Force $ZipOut }
    Info "Creating $ZipOut"
    # Not Compress-Archive: Windows PowerShell 5.1's writes '\' into entry names,
    # which the zip format forbids - macOS/Linux unzip then drops most files and
    # makes folders with no permissions. Write the entries with '/' ourselves,
    # under the same top-level Keyhac/ folder.
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $RootName = Split-Path -Leaf $AppRoot
    $RootLen = $AppRoot.TrimEnd('\').Length + 1
    $archive = [IO.Compression.ZipFile]::Open($ZipOut, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $null = $archive.CreateEntry("$RootName/")
        Get-ChildItem -Path $AppRoot -Recurse -Force | Sort-Object FullName | ForEach-Object {
            $rel = $RootName + '/' + $_.FullName.Substring($RootLen).Replace('\', '/')
            if ($_.PSIsContainer) {
                $null = $archive.CreateEntry("$rel/")
            } else {
                $null = [IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $archive, $_.FullName, $rel, [IO.Compression.CompressionLevel]::Optimal)
            }
        }
    } finally {
        $archive.Dispose()
    }
    Success "Created $ZipOut"
}

Write-Host ''
Success 'Build complete.'
Info "Bundle: $AppRoot"
Info "Run it:  & '$ExeOut'"
