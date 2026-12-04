# The Chromium source tree of LDS Chromium for Windows (build.cmd builds it): depot_tools and `gclient sync` at the
# release tag of the current Stable, as Chromium's Windows instructions check it out. The Linux recipe builds the
# official tarball, which carries only Linux's dependencies (no Windows clang, DXC, ...); gclient pins each of DEPS'
# dependencies by its git commit, CIPD instance or GCS SHA-256, and runs DEPS' hooks (clang, Rust, node, gn).
#   setup.ps1 [-Root C:\cr] [-Version 158.0.8127.107]   (the tree: ROOT\src, about 60 GB)
# Needs Visual Studio 2026 (Build Tools) with "Desktop development with C++" and ATL, Git and Python 3 on PATH; the
# Windows SDK the tree names and its Debugging Tools are installed here when missing.
param([string]$Root = "C:\cr", [string]$Version = "")
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# the Stable Linux builds (native/stable.py): one engine version on every host
if (-not $Version) {
  $pinned = (Select-String -Path "$here\..\VERSION" -Pattern '^CHROMIUM_VERSION=(.+)$').Matches[0].Groups[1].Value
  $newer = & python "$here\..\..\stable.py" chromium $pinned
  if ($LASTEXITCODE) { throw "the current Stable is unknown (native/stable.py failed): -Version names one" }
  $line = $newer | Select-String -Pattern '^CHROMIUM_VERSION=(.+)$'
  $Version = if ($line) { $line.Matches[0].Groups[1].Value } else { $pinned }
}
if ($Version -notmatch '^\d+\.\d+\.\d+\.\d+$') { throw "not a Chromium version: $Version" }

New-Item -ItemType Directory -Force $Root | Out-Null
# the disk and memory a build of the tree needs (native/preflight.py): stop before a 30 GB download that cannot build
& python "$here\..\..\preflight.py" chromium "$Root\src\out\lds" | Out-Null
if ($LASTEXITCODE) { throw "this machine cannot build Chromium (native/preflight.py, above)" }
$dt = "$Root\depot_tools"
if (-not (Test-Path "$dt\gclient.bat")) {
  git clone https://chromium.googlesource.com/chromium/tools/depot_tools.git $dt
  if ($LASTEXITCODE) { throw "depot_tools: git clone failed" }
}
$env:PATH = "$dt;$env:PATH"
$env:DEPOT_TOOLS_WIN_TOOLCHAIN = "0"  # the installed Visual Studio, not Google's internal toolchain package
# Chromium's Windows settings for its checkouts: LF as in the repository (the patches are LF), paths over 260 chars
git config --global core.autocrlf false
git config --global core.filemode false
git config --global core.longpaths true

$gclient = @"
solutions = [{
  "name": "src",
  "url": "https://chromium.googlesource.com/chromium/src.git@refs/tags/$Version",
  "managed": False,
  "custom_deps": {},
  "custom_vars": {"checkout_pgo_profiles": False},
}]
target_os = ["win"]
"@
Set-Content -Path "$Root\.gclient" -Value $gclient -Encoding ascii
Push-Location $Root
try {
  # the tag's tree with no history (-D: dependencies DEPS dropped; --force/--reset: a tree patched by an older series
  # is reset, build.cmd applies the series again)
  & gclient sync --no-history --shallow -D --force --reset --with_tags --jobs 16
  if ($LASTEXITCODE) { throw "gclient sync failed" }
} finally { Pop-Location }
# the Windows SDK this Chromium builds with (build/vs_toolchain.py's SDK_VERSION), from Visual Studio's installer,
# then its Debugging Tools (vs_toolchain.py copies dbghelp.dll), from the SDK's own setup
$kits = "${env:ProgramFiles(x86)}\Windows Kits\10"
$sdkVersion = (Select-String -Path "$Root\src\build\vs_toolchain.py" -Pattern "^SDK_VERSION = '(.+)'").Matches[0].Groups[1].Value
if (-not (Test-Path "$kits\Include\$sdkVersion\um")) {
  $installer = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer"
  $vs = & "$installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
  $component = "Microsoft.VisualStudio.Component.Windows11SDK." + $sdkVersion.Split('.')[2]
  Start-Process "$installer\setup.exe" -Wait -ArgumentList "modify --installPath `"$vs`" --add $component --quiet --norestart"
  if (-not (Test-Path "$kits\Include\$sdkVersion\um")) { throw "Windows SDK $sdkVersion did not install ($component)" }
}
if (-not (Test-Path "$kits\Debuggers\x64\dbghelp.dll")) {
  $sdk = Get-ChildItem "$env:ProgramData\Package Cache" -Recurse -Filter winsdksetup.exe -ErrorAction SilentlyContinue |
    Select-Object -First 1
  if (-not $sdk) { throw "Windows SDK's Debugging Tools are missing: Settings > Apps > Windows Software Development Kit > Modify" }
  Start-Process $sdk.FullName -ArgumentList "/features OptionId.WindowsDesktopDebuggers /quiet /norestart" -Wait
  if (-not (Test-Path "$kits\Debuggers\x64\dbghelp.dll")) { throw "the SDK's Debugging Tools did not install" }
}

# a reset tree has none of the series: build.cmd applies it from the first patch
Remove-Item -Recurse -Force "$Root\src\.lds-patches", "$Root\src\.lds-patches.d" -ErrorAction SilentlyContinue
Set-Content -Path "$Root\src\.lds-version" -Value $Version -Encoding ascii
Write-Output "Chromium $Version in $Root\src"
