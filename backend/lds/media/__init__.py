import os
import shutil
import sys
from pathlib import Path

# How this OS installs FFmpeg (the camera feed, audio files and the media library run it).
FFMPEG_HINT = {
    "win32": "install FFmpeg (winget install Gyan.FFmpeg), or pip install 'local-device-studio[media]'",
    "darwin": "install FFmpeg (brew install ffmpeg), or pip install 'local-device-studio[media]'",
}.get(sys.platform, "install FFmpeg (apt install ffmpeg; Fedora: dnf install ffmpeg-free)")

# Where package managers put FFmpeg, which a service's short PATH (launchd's /usr/bin:/bin, a Windows service's) misses:
# Homebrew on Apple Silicon and Intel, MacPorts; winget's and Chocolatey's links
_FFMPEG_DIRS = {
    "darwin": ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"),
    "win32": (os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links"), r"C:\ProgramData\chocolatey\bin"),
}.get(sys.platform, ())


def ffmpeg_tool(name: str = "ffmpeg") -> str | None:
    """`ffmpeg` or `ffprobe`, on every OS: the one in LDS_FFMPEG's directory (or LDS_FFMPEG itself, an ffmpeg file),
    on PATH, in this OS's package managers' directories, else imageio-ffmpeg's own static ffmpeg (the `media` extra:
    a wheel for Linux, Windows and macOS, no package manager); None: none here."""
    own = os.environ.get("LDS_FFMPEG")
    if own:
        here = Path(own)
        if here.is_file() and name == "ffmpeg":
            return str(here)
        if found := shutil.which(name, path=str(here if here.is_dir() else here.parent)):
            return found
    if found := shutil.which(name) or shutil.which(name, path=os.pathsep.join(_FFMPEG_DIRS)):
        return found
    if name != "ffmpeg":
        return None
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]  # the optional `media` extra

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except (ImportError, RuntimeError):  # not installed, or no binary for this platform
        return None
