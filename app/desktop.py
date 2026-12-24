"""Puts an icon on the Windows desktop that opens the app."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = (
    "$ErrorActionPreference = 'Stop'; $dir = $env:ICON_DIR; if (-not $dir) { $dir = [Environment]::GetFolderPath('Desktop') }; "
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $dir 'Job App.lnk')); "
    "$s.TargetPath = $env:ICON_TARGET; $s.WorkingDirectory = $env:ICON_ROOT; $s.IconLocation = $env:ICON_PIC; $s.WindowStyle = 7; $s.Save()")


def add(folder=""):
    if sys.platform != "win32":
        raise OSError("This only works on Windows.")
    env = {**os.environ, "ICON_DIR": str(folder), "ICON_TARGET": str(ROOT / "run.bat"), "ICON_ROOT": str(ROOT), "ICON_PIC": str(ROOT / "static" / "pup.ico")}
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT], env=env, check=True, capture_output=True, timeout=30,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.SubprocessError:
        raise OSError("Couldn't add the icon.")
