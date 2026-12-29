"""Only one project runs at a time. The run holds a lock on run.lock for as long as its process lives, and the
operating system lets go of it when the process ends, however it ends. RUN.json alone is not enough: when it is
lost while the run goes on, the project looks stopped and can be started a second time."""
import json
import os
import time
from pathlib import Path

FILE = Path(__file__).resolve().parent / "run.lock"
_AT = 1 << 20      # the locked byte lies far behind the text, so others can still read who holds the lock
_HELD = None       # the open file; the lock goes with it


def _try(f):
    f.seek(_AT)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f):
    f.seek(_AT)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_UN)


def acquire(proj, wait=10):
    """Take the lock for this process. False when another run still has it after `wait` seconds."""
    global _HELD
    if _HELD:
        return True
    f = open(FILE, "r+b" if FILE.exists() else "w+b")
    end = time.time() + wait
    while not _try(f):      # also when someone only looks (holder), or the last run is just ending
        if time.time() >= end:
            f.close()
            return False
        time.sleep(0.1)
    f.seek(0)
    f.truncate()
    f.write(json.dumps({"pid": os.getpid(), "path": str(Path(proj).resolve()), "started": time.time()}).encode("utf-8"))
    f.flush()
    _HELD = f
    return True


def release():
    global _HELD
    if _HELD:
        _unlock(_HELD)
        _HELD.close()
        _HELD = None


def holder(alive):
    """{"pid", "path", "started"} of the run that has the lock, or None. `alive(pid)`: does the process live?
    It tells a run from somebody else who is only looking at the same moment."""
    for _ in range(10):
        try:
            f = open(FILE, "r+b")
        except OSError:
            return None
        with f:
            if _try(f):
                _unlock(f)
                return None
            f.seek(0)
            try:
                d = json.loads(f.read(4096).decode("utf-8"))
            except (OSError, ValueError):
                d = None
        if isinstance(d, dict) and alive(d.get("pid")):
            return d
        time.sleep(0.02)
    return None


def holds(proj, alive):
    """The holder when it is this project's run, else None."""
    d = holder(alive)
    same = d and os.path.normcase(str(d.get("path"))) == os.path.normcase(str(Path(proj).resolve()))
    return d if same else None
