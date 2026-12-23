# CORE-MATH (MIT licence; correctly rounded libm functions) for the Windows port: the LDS math library "cr" that
# JavaScriptCore loads with JSC_ldsMathLibrary=cr (patch 0028) from bin\lds-math\libcr.dll. The files and the commit
# are build.sh's (CORE_MATH_COMMIT, CORE_MATH_FILES: read from it, each SHA-256 checked), compiled with clang as on
# Linux (-O2, no fast math: the functions need IEEE arithmetic) into -Prefix (default C:\wk\deps\core-math), which
# manifest.py copies; libapple.dll beside it is the library "apple" (patch 0180), with math\apple.c's functions in place
# of CORE-MATH's, of which it calls four under the names core_*. Run from a shell with Visual Studio's vcvars64.
param([string]$Prefix = "C:\wk\deps\core-math")
$ErrorActionPreference = "Stop"
$buildSh = Get-Content (Join-Path (Split-Path -Parent $PSScriptRoot) "build.sh")
$commit = ($buildSh | Select-String -Pattern '^CORE_MATH_COMMIT=(\w+)$').Matches[0].Groups[1].Value
$files = $buildSh | Select-String -Pattern '^\s+"([0-9a-f]{64}) (\S+)"$' | ForEach-Object { $_.Matches[0] }
if (-not $commit -or $files.Count -lt 20) { throw "build.sh's CORE-MATH list was not found" }
$src = Join-Path $Prefix "src"
$obj = Join-Path $Prefix "obj"
New-Item -ItemType Directory -Force -Path $src, $obj | Out-Null
foreach ($f in $files) {
  $sum = $f.Groups[1].Value; $path = $f.Groups[2].Value
  $dest = Join-Path $src $path
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
  Invoke-WebRequest -UseBasicParsing -UserAgent "lds-build" -OutFile $dest "https://gitlab.inria.fr/core-math/core-math/-/raw/$commit/$path"
  $got = (Get-FileHash -Algorithm SHA256 $dest).Hash.ToLower()
  if ($got -ne $sum) { throw "core-math $path`: sha256 $got, expected $sum" }
}
$exports = @()
foreach ($c in Get-ChildItem (Join-Path $src "src\binary64\*\*.c")) {
  clang -O2 -std=gnu11 "-I$($c.DirectoryName)" -c $c.FullName -o (Join-Path $obj "$($c.BaseName).o")
  if ($LASTEXITCODE) { throw "clang $($c.Name) failed" }
  $exports += "cr_$($c.BaseName)"
}
$def = Join-Path $Prefix "libcr.def"
Set-Content -Encoding ascii -Path $def -Value (@("LIBRARY libcr", "EXPORTS") + $exports)
clang -shared -o (Join-Path $Prefix "libcr.dll") (Get-ChildItem (Join-Path $obj "*.o")).FullName "-Wl,/DEF:$def"
if ($LASTEXITCODE) { throw "linking libcr.dll failed" }
$apple = Join-Path $Prefix "apple.o"
clang -O2 -std=gnu11 -ffp-contract=off -Wall -c (Join-Path (Split-Path -Parent $PSScriptRoot) "math\apple.c") -o $apple
if ($LASTEXITCODE) { throw "clang apple.c failed" }
$objects = @()
foreach ($f in "acos", "atan", "cos", "sin") {
  $c = Get-Item (Join-Path $src "src\binary64\$f\$f.c")
  $o = Join-Path $Prefix "core_$f.o"
  clang -O2 -std=gnu11 "-Dcr_$f=core_$f" "-I$($c.DirectoryName)" -c $c.FullName -o $o
  if ($LASTEXITCODE) { throw "clang $f.c failed" }
  $objects += $o
}
$own = "acos", "acosh", "asinh", "atan", "atanh", "cos", "sin", "tan"
$objects += @(Get-ChildItem (Join-Path $obj "*.o") | Where-Object { $own -notcontains $_.BaseName } | ForEach-Object { $_.FullName })
$def = Join-Path $Prefix "libapple.def"
Set-Content -Encoding ascii -Path $def -Value (@("LIBRARY libapple", "EXPORTS") + $exports)
clang -shared -o (Join-Path $Prefix "libapple.dll") $apple $objects "-Wl,/DEF:$def"
if ($LASTEXITCODE) { throw "linking libapple.dll failed" }
"CORE-MATH $commit in $Prefix\libcr.dll and libapple.dll ($($exports.Count) functions)"
