# librice (WebKit's ICE agent, whose sockets patch 0009 sends through the session's relay) for the Windows port: the
# C libraries of the pinned crates (build.sh's versions and crates.io sha256), built with Rust's MSVC toolchain and
# cargo-c (`rustup`, `cargo install cargo-c`) into -Prefix (default C:\wk\deps\rice\root), which OptionsWin.cmake
# finds through LDS_RICE_ROOT. Run once per version, from a shell with Visual Studio's vcvars64.
param([string]$Prefix = "C:\wk\deps\rice\root", [int]$Jobs = 16)
$ErrorActionPreference = "Stop"
$version = "0.4.3"
$crates = @(
  @{ name = "rice-proto"; sha256 = "317f44f4204b7b156ad8eb1986501b2b3f5f2f61d52376f245c2611caf8298ac" },
  @{ name = "rice-io"; sha256 = "8c74248b0a924f80614da29ceb6194f0d94bb41e539cb63e87e3dd1bae620047" }
)
$work = Split-Path -Parent $Prefix
$src = Join-Path $work "src"
New-Item -ItemType Directory -Force -Path $src | Out-Null
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
$env:PKG_CONFIG_PATH = Join-Path $Prefix "lib\pkgconfig"
# the crates' default features, as build.sh's: TURN over TLS with rustls and OpenSSL; OpenSSL is the GStreamer SDK's
# (the prefix bundles its DLLs: manifest.py)
$gst = if ($env:LDS_GSTREAMER_ROOT) { $env:LDS_GSTREAMER_ROOT } else { "C:\gstreamer\1.0\msvc_x86_64" }
$env:OPENSSL_DIR = $gst
$env:OPENSSL_LIB_DIR = Join-Path $gst "lib"
$env:OPENSSL_INCLUDE_DIR = Join-Path $gst "include"
$env:OPENSSL_LIBS = "ssl:crypto"
foreach ($c in $crates) {
  $crate = Join-Path $src "$($c.name)-$version.crate"
  Invoke-WebRequest -UseBasicParsing -UserAgent "lds-build" -OutFile $crate "https://crates.io/api/v1/crates/$($c.name)/$version/download"
  $got = (Get-FileHash -Algorithm SHA256 $crate).Hash.ToLower()
  if ($got -ne $c.sha256) { throw "$($c.name) $version`: sha256 $got, expected $($c.sha256)" }
  tar -C $src -xzf $crate
  Push-Location (Join-Path $src "$($c.name)-$version")
  $port = Join-Path $PSScriptRoot "$($c.name)-$version-windows.patch"  # the crate's C API on Windows (rice-io)
  if (Test-Path $port) { git apply --whitespace=nowarn $port; if ($LASTEXITCODE) { throw "$port does not apply" } }
  foreach ($p in Get-ChildItem (Join-Path $PSScriptRoot "..\rice") -Filter "$($c.name)-$version-*.patch") {  # as build.sh
    git apply --whitespace=nowarn $p.FullName; if ($LASTEXITCODE) { throw "$($p.Name) does not apply" }
  }
  $env:CARGO_TARGET_DIR = Join-Path $work "target"
  cargo cinstall --release --locked -j $Jobs "--prefix=$Prefix" --libdir=lib
  if ($LASTEXITCODE) { throw "cargo cinstall $($c.name) failed" }
  Pop-Location
}
"librice $version in $Prefix"
