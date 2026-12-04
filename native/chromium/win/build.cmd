@echo off
rem LDS Chromium for Windows x64 from setup.ps1's tree: the LDS series (native\chromium\patches), then the Windows
rem port's (win\patches), the Linux build's args.gn, `chrome` and `lds_unittests` (a build whose tests fail is not
rem installed); manifest.py installs it with lds-build.json as build.sh does.
rem   build.cmd [C:\cr] [jobs] [install dir]   (C:\cr\src; jobs: what the memory feeds, native\preflight.py; no
rem   install dir: build only)
rem LDS_NINJA_KEEP_GOING=1: every step that still can is built, so one run shows every failure (as build.sh);
rem LDS_CHROMIUM_STAGE=plan: up to GN's graph only
setlocal
set ROOT=%~1
if "%ROOT%"=="" set ROOT=C:\cr
set JOBS=%~2
set DEST=%~3
set HERE=%~dp0
set SRC=%ROOT%\src
set PATH=%ROOT%\depot_tools;%PATH%
rem the installed Visual Studio, not Google's internal toolchain package: vswhere finds it (Build Tools included, which
rem vs_toolchain.py does not look for under Program Files (x86)) unless vs2026_install or vs2022_install names it
set DEPOT_TOOLS_WIN_TOOLCHAIN=0
if defined vs2026_install goto vsfound
if defined vs2022_install goto vsfound
for /f "usebackq tokens=1 delims=." %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationVersion`) do set VSMAJOR=%%i
for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSPATH=%%i"
if "%VSMAJOR%"=="18" set "vs2026_install=%VSPATH%"
if "%VSMAJOR%"=="17" set "vs2022_install=%VSPATH%"
:vsfound
cd /d "%SRC%" || exit /b 1
rem what this machine can build with: its free disk and memory (native\preflight.py), the jobs its memory feeds
python "%HERE%..\..\preflight.py" chromium "%SRC%\out\lds" %JOBS% > "%TEMP%\lds-chromium-jobs.txt" || exit /b 1
set /p JOBS=<"%TEMP%\lds-chromium-jobs.txt"

rem what build.sh adds besides the series (zxing-cpp for 0061, DEPS' Linux-only fontconfig): before the patches, as
rem win-0033 patches fontconfig's sources too
python "%HERE%deps.py" "%SRC%" || exit /b 1
rem patchtool runs GNU patch: Git for Windows' (usr\bin), on PATH for that step only
for /f "usebackq tokens=*" %%i in (`git --exec-path`) do set "GITEXEC=%%i"
setlocal
set "PATH=%GITEXEC%\..\..\..\usr\bin;%PATH%"
python "%HERE%..\patchtool.py" --patches "%HERE%..\patches" --patches "%HERE%patches" apply "%SRC%" || exit /b 1
endlocal

set OUT=out\lds
if not exist %OUT% mkdir %OUT%
fc /b "%HERE%..\args.gn" %OUT%\args.gn >nul 2>&1
if errorlevel 1 (
  copy /y "%HERE%..\args.gn" %OUT%\args.gn >nul || exit /b 1
  buildtools\win\gn.exe gen %OUT% || exit /b 1
) else if not exist %OUT%\build.ninja (
  buildtools\win\gn.exe gen %OUT% || exit /b 1
)
set TARGETS=chrome
if exist lds\BUILD.gn set TARGETS=chrome lds_unittests
rem win-0033: the fontconfig DLL LDS's fc-list, fc-match and fc-query take (manifest.py installs it)
if exist third_party\fontconfig\lds_fontconfig.def set TARGETS=%TARGETS% lds_fontconfig.dll
rem LDS_CHROMIUM_STAGE=plan (as build.sh): GN's graph and what Ninja would build, nothing built
if "%LDS_CHROMIUM_STAGE%"=="plan" (
  third_party\ninja\ninja.exe -C %OUT% build.ninja.stamp || exit /b 1
  third_party\ninja\ninja.exe -C %OUT% -n %TARGETS% | findstr /c:"ninja: " /c:"FAILED"
  exit /b 0
)
set NINJAARGS=-j %JOBS%
if "%LDS_NINJA_KEEP_GOING%"=="1" set "NINJAARGS=-j %JOBS% -k 0"
third_party\ninja\ninja.exe -C %OUT% %NINJAARGS% %TARGETS% || exit /b 1
rem the parsers and noise kernels of the patches (0017)
if exist lds\BUILD.gn (
  %OUT%\lds_unittests.exe --gtest_brief=1 || exit /b 1
)
if "%DEST%"=="" exit /b 0
python "%HERE%manifest.py" "%SRC%" "%DEST%" || exit /b 1
