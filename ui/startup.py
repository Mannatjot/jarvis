"""Start with Windows: a shortcut in the user's Startup folder that runs `pythonw main.py background`.

The new shortcut is "JARVIS Assistant.lnk". The old Chrome Jarvis's "Jarvis.lnk" (the same name to Windows,
which ignores upper and lower case, as "JARVIS.lnk") is never deleted: when the user agrees, it is moved
to a folder where it can be put back from.
"""

from __future__ import annotations

import shutil
from pathlib import Path

LINK = "JARVIS Assistant.lnk"
OLD = "Jarvis.lnk"


def startup_dir() -> Path:
    from win32com.shell import shell, shellcon
    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, None, 0))


def is_enabled(folder: Path) -> bool:
    return (Path(folder) / LINK).exists()


def _pythonw(python: Path) -> Path:
    python = Path(python)
    return python.with_name("pythonw.exe") if python.name.lower() == "python.exe" else python


def enable(folder: Path, python: Path, root: Path) -> Path:
    import win32com.client
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    link = folder / LINK
    sc = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(link))
    sc.TargetPath = str(_pythonw(python))
    sc.Arguments = f'"{Path(root) / "main.py"}" background'
    sc.WorkingDirectory = str(root)
    sc.Description = "JARVIS, your local assistant"
    sc.Save()
    return link


def read_link(link: Path) -> tuple[str, str, str]:
    import win32com.client
    sc = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(link))
    return sc.TargetPath, sc.Arguments, sc.WorkingDirectory


def disable(folder: Path) -> None:
    """Removes only JARVIS's own startup shortcut, when the user unticks "Start with Windows"."""
    link = Path(folder) / LINK
    if link.exists():
        link.unlink()


def old_link(folder: Path) -> Path | None:
    p = Path(folder) / OLD
    return p if p.exists() else None


def park_old_link(folder: Path, park_dir: Path) -> Path:
    """Moves the old Jarvis's startup shortcut out of the Startup folder, never overwriting anything."""
    src = Path(folder) / OLD
    park_dir = Path(park_dir)
    park_dir.mkdir(parents=True, exist_ok=True)
    dest = park_dir / OLD
    n = 2
    while dest.exists():
        dest = park_dir / f"Jarvis ({n}).lnk"
        n += 1
    shutil.move(str(src), str(dest))
    return dest
