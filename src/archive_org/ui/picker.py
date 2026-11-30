"""Standalone helper for native Windows folder picker dialog."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
from typing import Optional

logger = logging.getLogger("archive_org.ui.picker")


def _force_window_foreground(hwnd: int) -> None:
    """Ensure a window is forced to the foreground on Windows even from a background process."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        # Allow any process to set foreground window
        user32.AllowSetForegroundWindow(-1)

        foreground_hwnd = user32.GetForegroundWindow()
        if foreground_hwnd and foreground_hwnd != hwnd:
            foreground_tid = user32.GetWindowThreadProcessId(foreground_hwnd, None)
            current_tid = kernel32.GetCurrentThreadId()
            if foreground_tid != current_tid:
                user32.AttachThreadInput(foreground_tid, current_tid, True)
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)
                user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
                user32.AttachThreadInput(foreground_tid, current_tid, False)
                return

        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
    except Exception as e:
        logger.debug("Failed to force window to foreground: %s", e)


def _ask_folder_tkinter(
    title: str = "Select Wildlife Media Folder or External Drive",
    initial_dir: Optional[str] = None,
) -> Optional[str]:
    """Launch topmost native Windows folder dialog using tkinter with mapped parent window."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    try:
        root.title(title)
        # Position off-screen and make transparent, but keep mapped so it retains Win32 HWND & topmost state
        root.geometry("1x1+-2000+-2000")
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.0)
        root.update()

        hwnd = root.winfo_id()
        if hwnd:
            _force_window_foreground(hwnd)

        root.lift()
        root.focus_force()

        opts: dict[str, str | tk.Tk] = {"title": title, "parent": root}
        if initial_dir and os.path.isdir(initial_dir):
            opts["initialdir"] = initial_dir

        selected_dir = filedialog.askdirectory(**opts)
        if selected_dir and selected_dir.strip():
            return os.path.normpath(selected_dir.strip())
        return None
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def _ask_folder_powershell(
    title: str = "Select Wildlife Media Folder or External Drive",
    initial_dir: Optional[str] = None,
) -> Optional[str]:
    """Fallback: launch native Windows folder dialog via PowerShell with topmost owner."""
    try:
        init_script = ""
        if initial_dir and os.path.isdir(initial_dir):
            escaped_init = initial_dir.replace("'", "''")
            init_script = f"$f.SelectedPath = '{escaped_init}';"

        escaped_title = title.replace("'", "''")
        ps_code = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$f.Description = '{escaped_title}'; "
            "$f.ShowNewFolderButton = $false; "
            f"{init_script} "
            "$owner = New-Object System.Windows.Forms.Form; "
            "$owner.TopMost = $true; "
            "$owner.Opacity = 0; "
            "$owner.ShowInTaskbar = $false; "
            "$owner.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None; "
            "$owner.Size = New-Object System.Drawing.Size(1, 1); "
            "$owner.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual; "
            "$owner.Location = New-Object System.Drawing.Point(-2000, -2000); "
            "$owner.Show(); "
            "$owner.BringToFront(); "
            "$owner.Activate(); "
            "[System.Windows.Forms.Application]::DoEvents(); "
            "$res = $f.ShowDialog($owner); "
            "$owner.Dispose(); "
            "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.SelectedPath }"
        )

        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_code],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            selected = res.stdout.strip()
            if os.path.isdir(selected):
                return os.path.normpath(selected)
    except Exception as e:
        logger.debug("PowerShell folder picker fallback error: %s", e)
    return None


def ask_folder(initial_dir: Optional[str] = None) -> Optional[str]:
    """Launch topmost native Windows folder dialog using tkinter, with PowerShell fallback."""
    title = "Select Wildlife Media Folder or External Drive"

    # 1. Try Tkinter with mapped topmost parent
    try:
        folder = _ask_folder_tkinter(title, initial_dir)
        return folder
    except Exception as e:
        logger.warning("Tkinter folder picker failed (%s), trying PowerShell fallback...", e)

    # 2. If Tkinter fails, fall back to PowerShell
    return _ask_folder_powershell(title, initial_dir)


if __name__ == "__main__":
    init_dir = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else None
    folder = ask_folder(init_dir)
    print(json.dumps({"path": folder}))
