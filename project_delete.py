"""Remove a project from the page's project list, with or without its folder.

The folder goes to the Windows Recycle Bin, so it can be put back. If it is too big for the bin, Windows
itself asks on the PC before anything is deleted for good. A folder that holds the orchestrator, another
project or the user's own profile is never deleted from here.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECYCLE_WAIT_S = 90
COUNT_S = 3      # a big folder is only counted this long


class DeleteError(Exception):
    pass


def inside(a, b):
    """Is folder a the same as b, or inside it?"""
    a, b = (os.path.normcase(str(Path(x).resolve())) for x in (a, b))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def why_not(proj, others=()):
    """Why the folder must not be deleted, or ""."""
    proj = Path(proj).resolve()
    if proj.parent == proj or inside(Path.home(), proj):
        return "Mappen indeholder din brugerprofil"
    if any(inside(Path.home() / d, proj) for d in ("Desktop", "Documents", "Downloads", "OneDrive")):
        return "Mappen er en af Windows' egne mapper"
    if inside(HERE, proj):
        return "Orchestratoren ligger selv i mappen"
    if inside(proj, HERE):
        return "Mappen ligger inde i orchestratorens egen mappe"
    for o in others:
        if inside(o, proj):
            return f"Projektet {Path(o).name} ligger også i mappen"
    if proj.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(proj)):
        return "Mappen er et link til en anden mappe"
    return ""


def git_count(proj, *args):
    try:
        r = subprocess.run(["git", "-C", str(proj), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return len(r.stdout.splitlines()) if r.returncode == 0 else None


def info(proj, others=()):
    """What is in the folder, for the page's dialog."""
    proj, files, size, t0, more = Path(proj), 0, 0, time.time(), False
    for root, _, names in os.walk(proj):
        for n in names:
            try:
                size += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
            files += 1
        if time.time() - t0 > COUNT_S:
            more = True
            break
    is_repo = (proj / ".git").exists()
    remote = bool(is_repo and git_count(proj, "remote"))
    return {"path": str(proj), "files": files, "size": size, "more": more, "why_not": why_not(proj, others),
            "remote": remote,
            "uncommitted": git_count(proj, "status", "--porcelain", "--", ".", ":(exclude).orch") or 0 if is_repo else 0,
            "unpushed": git_count(proj, "log", "--branches", "--not", "--remotes", "--format=%h") or 0 if remote else 0}


def recycle(path):
    """Move a folder to the Recycle Bin (Windows only). Raises DeleteError when it could not be done."""
    if os.name != "nt":
        raise DeleteError("Papirkurven kan kun bruges på Windows")
    try:
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=RECYCLE_WAIT_S, cwd=HERE,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise DeleteError("Windows blev ikke færdig. Mappen er måske for stor til Papirkurven; se på pc'en, og prøv igen")
    if r.returncode or Path(path).exists():
        raise DeleteError("Mappen kunne ikke lægges i Papirkurven. Er en fil i den åben i et andet program? "
                          + (r.stdout + r.stderr).strip()[-200:])


def _shell_recycle(path):
    """Runs in a process of its own: the shell may show a dialog. Returns the shell's error code."""
    import ctypes
    from ctypes import wintypes

    class Op(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", wintypes.WORD), ("aborted", wintypes.BOOL),
                    ("mappings", wintypes.LPVOID), ("title", wintypes.LPCWSTR)]
    # delete; silent, no "are you sure", to the bin, but ask before destroying what the bin cannot hold
    flags = 0x0004 | 0x0010 | 0x0040 | 0x4000
    op = Op(None, 3, str(path) + "\0", None, flags, False, None, None)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return code or (1223 if op.aborted else 0)     # 1223: cancelled by the user


if __name__ == "__main__":
    c = _shell_recycle(Path(sys.argv[1]).resolve())
    if c:
        print(f"(Windows-fejl {c})")
    sys.exit(1 if c else 0)
