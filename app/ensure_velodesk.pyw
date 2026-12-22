"""Always-On Keep-Alive Watchdog for VeloDesk (Daemon + Desktop App).

Designed for Windows Task Scheduler (AtLogon + every 2 minutes):
  - Ensures bin/velodesk.exe daemon (127.0.0.1:47831) is alive.
  - Ensures app/velodesk_app.pyw (with always-on 'Hey Vello' wake listener) is alive.
  - Zero-noise when already running: checks the Win32 named mutex read-only so it
    never flashes windows or steals focus.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import urllib.request
from pathlib import Path

MUTEX_NAME = "Local\\VeloDesk.AppUI"
SYNCHRONIZE = 0x00100000
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200

APP_DIR = Path(__file__).resolve().parent
BIN_EXE = APP_DIR.parent / "bin" / "velodesk.exe"
DESK_SCRIPT = APP_DIR / "velodesk_app.pyw"
PYTHONW = Path(sys.executable).with_name("pythonw.exe")
if not PYTHONW.exists():
    PYTHONW = Path(sys.executable)


def _daemon_alive() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:47831/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _desk_alive() -> bool:
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
        if h:
            k32.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def main() -> int:
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    if BIN_EXE.exists() and not _daemon_alive():
        try:
            subprocess.Popen(
                [str(BIN_EXE), "daemon", "--port", "47831"],
                cwd=str(BIN_EXE.parent),
                creationflags=flags,
                close_fds=True,
            )
        except Exception:
            pass

    if DESK_SCRIPT.exists() and not _desk_alive():
        try:
            subprocess.Popen(
                [str(PYTHONW), str(DESK_SCRIPT)],
                cwd=str(APP_DIR),
                creationflags=flags,
                close_fds=True,
            )
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
