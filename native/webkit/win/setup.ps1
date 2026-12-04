# The WebKit Windows port's sources for LDS: WebKit at the tag of the WebKitGTK release LDS builds on Linux
# (native/webkit/VERSION), checked out with LF line endings, then these Windows build fixes (patches/) and the LDS
# series (../patches). No administrator rights: a portable Git in the user's profile if none is installed.
#   powershell -ExecutionPolicy Bypass -File setup.ps1 [-Src C:\wk\WebKit] [-Tag webkitgtk-2.54.4]
param([string]$Src = 'C:\wk\WebKit', [string]$Tag = 'webkitgtk-2.54.4')
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$git = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $git) {
  $tools = "$env:USERPROFILE\tools"; New-Item -ItemType Directory -Force $tools | Out-Null
  $git = "$tools\git\cmd\git.exe"
  if (-not (Test-Path $git)) {
    $sfx = "$tools\PortableGit.7z.exe"
    curl.exe -fsSL -o $sfx https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.1/PortableGit-2.56.1-64-bit.7z.exe
    & $sfx -o"$tools\git" -y | Out-Null
    Remove-Item $sfx
  }
}
function Git { & $git -c core.autocrlf=input -c core.longpaths=true @args; if ($LASTEXITCODE) { throw "git $args" } }
if (-not (Test-Path "$Src\.git")) {
  # LF, as the patches and WebKit's generators expect (Git for Windows defaults to CRLF); no layout or JS tests
  Git clone --depth 1 --branch $Tag --filter=blob:none --no-checkout https://github.com/WebKit/WebKit.git $Src
  Git -C $Src config core.autocrlf input
  Git -C $Src config core.longpaths true
  Git -C $Src sparse-checkout set --no-cone '/*' '!/LayoutTests/' '!/JSTests/' '!/PerformanceTests/' '!/Websites/' '!/ManualTests/'
  Git -C $Src checkout -q $Tag
}
# the Windows port's patches, the LDS series, then the Windows changes to files the series patches too (patches-after)
foreach ($p in (Get-ChildItem "$here\patches\*.patch") + (Get-ChildItem "$here\..\patches\*.patch") + (Get-ChildItem "$here\patches-after\*.patch")) {
  & $git -C $Src apply --check $p.FullName 2>$null
  if ($LASTEXITCODE -eq 0) { Git -C $Src apply $p.FullName; "applied $($p.Name)" }
  else { & $git -C $Src apply --check --reverse $p.FullName 2>$null; if ($LASTEXITCODE) { throw "does not apply: $($p.Name)" } }
}
