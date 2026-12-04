# Flite 2.2 (speech synthesis's voices, win/0020) for the Windows port: the pinned source tarball (sha256), built with
# clang-cl into -Prefix (default C:\wk\deps\flite\root) by flite\CMakeLists.txt: one flite.dll with US English, the
# CMU lexicon and the kal, slt, rms and awb voices, which manifest.py copies beside WebKit2.dll. Run once per version,
# from a shell with Visual Studio's vcvars64.
param([string]$Prefix = "C:\wk\deps\flite\root", [int]$Jobs = 16)
$ErrorActionPreference = "Stop"
$version = "2.2"
$sha256 = "ab1555fe5adc3f99f1d4a1a0eb1596d329fd6d74f1464a0097c81f53c0cf9e5c"  # github.com/festvox/flite v2.2
$work = Split-Path -Parent $Prefix
New-Item -ItemType Directory -Force -Path $work | Out-Null
$tarball = Join-Path $work "flite-$version.tar.gz"
if (-not (Test-Path $tarball)) {
  Invoke-WebRequest -UseBasicParsing -UserAgent "lds-build" -OutFile $tarball "https://github.com/festvox/flite/archive/refs/tags/v$version.tar.gz"
}
$got = (Get-FileHash -Algorithm SHA256 $tarball).Hash.ToLower()
if ($got -ne $sha256) { throw "flite $version`: sha256 $got, expected $sha256" }
tar -C $work -xzf $tarball
$source = Join-Path $work "flite-$version"
$build = Join-Path $work "build"
cmake -S (Join-Path $PSScriptRoot "flite") -B $build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=clang-cl `
  "-DFLITE_SOURCE=$($source -replace '\\','/')" "-DCMAKE_INSTALL_PREFIX=$Prefix"
if ($LASTEXITCODE) { throw "cmake (flite) failed" }
cmake --build $build -j $Jobs
if ($LASTEXITCODE) { throw "flite build failed" }
cmake --install $build
if ($LASTEXITCODE) { throw "flite install failed" }
"flite $version in $Prefix"
