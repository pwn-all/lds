@echo off
rem The WebKit Windows port (MiniBrowser, WebKit2.dll) from setup.ps1's tree: Visual Studio 2026 with "Desktop
rem development with C++" and its vcpkg, Windows SDK 10.0.26100+, LLVM's clang-cl, CMake, Ninja, Python 3.11, Perl,
rem Ruby, gperf on PATH. Strawberry Perl's MinGW (c\bin) is kept out of PATH and of CMake's search (WEBKIT_IGNORE_PATH).
rem   build.cmd [C:\wk\WebKit] [jobs]   (jobs: what the memory feeds, native\preflight.py: about 2.5 GB a job, as
rem   WebCore's unified sources take 1.5-2.5 GB each)
setlocal
set SRC=%~1
if "%SRC%"=="" set SRC=C:\wk\WebKit
set JOBS=%~2
rem what this machine can build with: its free disk and memory (native\preflight.py), the jobs its memory feeds
python "%~dp0..\..\preflight.py" webkit "%SRC%\WebKitBuild\Release" %JOBS% > "%TEMP%\lds-webkit-jobs.txt" || exit /b 1
set /p JOBS=<"%TEMP%\lds-webkit-jobs.txt"
rem Visual Studio (Community or Build Tools) with the C++ tools: vswhere finds it unless VSPATH names it
if not defined VSPATH for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSPATH=%%i"
if not defined VSPATH set VSPATH=C:\Program Files\Microsoft Visual Studio\18\Community
set PATH=%PATH:C:\Strawberry\c\bin;=%
set WEBKIT_IGNORE_PATH=C:/Strawberry/c;C:/Strawberry/perl
set VCPKG_DISABLE_METRICS=1
rem Apple's ICU (ports\icu, as build.sh's for Linux): an overlay of WebKitRequirements' icu port, whose data is build.sh's
rem icudt78l.dat (share\icuapple\78.1 of the Linux prefix; the port checks its SHA-256)
if not defined LDS_APPLE_ICU_DATA set LDS_APPLE_ICU_DATA=C:\wk\deps\apple-icu\icudt78l.dat
set VCPKG_OVERLAY_PORTS=%~dp0ports
set VCPKG_KEEP_ENV_VARS=LDS_APPLE_ICU_DATA
set VCPKG_MAX_CONCURRENCY=%JOBS%
set CC=clang-cl
set CXX=clang-cl
call "%VSPATH%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
rem vcvars64 sets VCPKG_ROOT to Visual Studio's vcpkg: the manifest's registries pin every dependency
cd /d "%SRC%" || exit /b 1
rem a precompiled header keeps the SDK it was built with, and ninja keeps it while that SDK's headers stay: a newer SDK's
rem headers after it are redefinitions (corecrt.h), so a changed SDK drops the build's precompiled headers
set PCH_SDK=WebKitBuild\Release\lds-pch-sdk.txt
set OLD_SDK=
if exist "%PCH_SDK%" set /p OLD_SDK=<"%PCH_SDK%"
if exist WebKitBuild\Release\Source if not "%OLD_SDK%"=="%WindowsSDKVersion%" (
  for /r WebKitBuild\Release\Source %%p in (cmake_pch.cxx.pch cmake_pch.cxx.obj) do if exist "%%p" del /q "%%p"
)
if exist WebKitBuild\Release (echo %WindowsSDKVersion%)>"%PCH_SDK%"
rem vcpkg installs the ports when CMake configures, which ninja reruns only when vcpkg.json changes: a changed overlay
rem port (ports\icu's data pin) would keep the old one, so a changed ports\ touches vcpkg.json
set PORTS_STAMP=WebKitBuild\Release\lds-ports-sha256.txt
python -c "import hashlib,pathlib,sys;p=pathlib.Path(sys.argv[1]);print(hashlib.sha256(b''.join(f.relative_to(p).as_posix().encode()+f.read_bytes() for f in sorted(p.rglob('*')) if f.is_file())).hexdigest())" "%~dp0ports" > "%TEMP%\lds-webkit-ports.txt" || exit /b 1
set /p PORTS_NEW=<"%TEMP%\lds-webkit-ports.txt"
set PORTS_OLD=
if exist "%PORTS_STAMP%" set /p PORTS_OLD=<"%PORTS_STAMP%"
if exist WebKitBuild\Release\build.ninja if not "%PORTS_OLD%"=="%PORTS_NEW%" copy /b vcpkg.json +,, >nul
if exist WebKitBuild\Release (echo %PORTS_NEW%)>"%PORTS_STAMP%"
set MAKEARGS=-j%JOBS%
rem LDS_NINJA_KEEP_GOING=1: every step that still can is built, so one run shows every failure (as build.sh)
if "%LDS_NINJA_KEEP_GOING%"=="1" set "MAKEARGS=-j%JOBS% -k 0"
rem no API tests, warnings not fatal: clang 23 warns where this branch's compiler did not. As the GTK build: AVIF images,
rem no experimental features (build-webkit's default turns on, e.g., the CSS Painting API, which Safari has not), no media
rem statistics, no layout tests (stated for each, as CMake keeps a cached value)
perl Tools\Scripts\build-webkit --release --avif --no-experimental-features "--makeargs=%MAKEARGS%" --cmakeargs="-DENABLE_API_TESTS=OFF -DDEVELOPER_MODE_FATAL_WARNINGS=OFF -DENABLE_EXPERIMENTAL_FEATURES=OFF -DENABLE_MEDIA_STATISTICS=OFF -DUSE_AVIF=ON -DENABLE_LAYOUT_TESTS=OFF -DUSE_GSTREAMER_WEBRTC=ON"
