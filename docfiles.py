"""The documentation files behind the page's Dokumentation tab.

Lists the Markdown files of the shown project, of the orchestrator itself and of their wiki copies.
Only a file on that list can be read, so keys, settings and source code never leave through here.
"""
import os, subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOC_EXT = (".md", ".markdown", ".rst")
PLAIN_NAMES = ("readme", "license", "licence", "changelog", "handover", "copying", "notice")   # also without an extension
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
SKIP_DIRS = {"node_modules", "build", "dist", "venv", "target", "vendor", "__pycache__"}
MAX_FILES, MAX_DOC, MAX_IMAGE = 1500, 2 * 2**20, 15 * 2**20
WIKI = ".wiki-cache"


def is_doc(path):
    name = path.rsplit("/", 1)[-1].lower()
    return name.endswith(DOC_EXT) or name in PLAIN_NAMES or (name.endswith(".txt") and name[:-4] in PLAIN_NAMES)


def roots(orch):
    """{id: (title, folder)} in the order the tree shows them."""
    project = Path(orch).resolve().parent
    out = {"project": (project.name, project)}
    if (project / WIKI).is_dir():
        out["project-wiki"] = (f"{project.name} – wiki", project / WIKI)
    if project != HERE:
        out["orch"] = ("Orchestrator", HERE)
        if (HERE / WIKI).is_dir():
            out["orch-wiki"] = ("Orchestrator – wiki", HERE / WIKI)
    return out


def _walk(root):
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_DIRS)
        for f in files:
            yield (Path(folder) / f).relative_to(root).as_posix()


def _names(root):
    """Paths under root. git knows which files are ignored; a folder without git is walked."""
    if (root / ".git").exists():
        try:
            r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "-co", "--exclude-standard"], capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace").split("\0")
        except (OSError, subprocess.SubprocessError):
            pass
    return _walk(root)


def _inside(root, path):
    """The file's real path, or None if it is hidden, missing or outside root (also through a link)."""
    parts = path.replace("\\", "/").split("/")
    if any(p.startswith(".") or ":" in p or not p for p in parts):
        return None
    try:
        real = (root / path).resolve()
        return real if real.is_relative_to(root.resolve()) and real.is_file() else None
    except (OSError, ValueError):
        return None


def list_files(root):
    out = []
    for n in _names(root):
        if n and is_doc(n):
            real = _inside(root, n)
            if real:
                try:
                    st = real.stat()
                except OSError:      # deleted while the list was being made
                    continue
                out.append({"path": n, "size": st.st_size, "mtime": st.st_mtime})
                if len(out) >= MAX_FILES:
                    break
    return sorted(out, key=lambda f: f["path"].lower())


def tree(orch):
    return {"roots": [{"id": i, "title": t, "files": list_files(d)} for i, (t, d) in roots(orch).items()]}


def read_doc(orch, root_id, path):
    """The text of a listed file, or None."""
    root = roots(orch).get(root_id)
    if not root or not is_doc(path):
        return None
    real = _inside(root[1], path)
    if not real or path not in {f["path"] for f in list_files(root[1])}:
        return None
    with open(real, "rb") as f:
        data = f.read(MAX_DOC + 1)
    st = real.stat()
    return {"root": root_id, "path": path, "text": data[:MAX_DOC].decode("utf-8-sig", "replace"), "cut": len(data) > MAX_DOC,
            "size": st.st_size, "mtime": st.st_mtime}


def read_image(orch, root_id, path):
    """(bytes, content type) of a picture used in a document, or None."""
    root, ctype = roots(orch).get(root_id), IMAGE_TYPES.get(Path(path).suffix.lower())
    real = _inside(root[1], path) if root and ctype else None
    if not real or real.stat().st_size > MAX_IMAGE:
        return None
    return real.read_bytes(), ctype
