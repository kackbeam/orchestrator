"""The pictures the vision model has looked at for the worker, kept so the page can show them from the log.

The file in the project is often overwritten or deleted soon after, so a copy of what the model saw is kept in
.orch/logs/vision together with the question and the answer. The log line ends with the copy's id ("#1a2b3c4d").
A line from before that has no id: then the project's file is shown as it is now.
"""
import json, os, re, time, uuid
from pathlib import Path

TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}
KEEP = 200                 # looks per project; the oldest are deleted
MAX_IMAGE = 25 * 2**20     # as describe_image() allows
ID = re.compile(r"[0-9a-f]{8}")


def folder(orch):
    return Path(orch) / "logs" / "vision"


def save(orch, rel, images, ext, question, answer, model):
    """Keep one look. Returns its id, or "" if it could not be saved: that must never cost the worker its answer."""
    try:
        d, look = folder(orch), uuid.uuid4().hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        names = [f"{look}-{i}{ext}" for i in range(len(images))]
        for name, data in zip(names, images):
            (d / name).write_bytes(data)
        (d / f"{look}.json").write_text(json.dumps({"path": str(rel).replace("\\", "/"), "images": names, "question": question.strip(),
                                                    "answer": answer, "model": model, "at": time.time()}, ensure_ascii=False), encoding="utf-8")
        prune(d)
        return look
    except OSError:
        return ""


def prune(d, keep=KEEP):
    old = sorted((f for f in d.glob("*.json") if ID.fullmatch(f.stem)), key=lambda f: f.stat().st_mtime, reverse=True)[keep:]
    for f in old:
        for g in (*d.glob(f"{f.stem}-*"), f):
            try:
                os.unlink(g)
            except OSError:
                pass


def _project_file(orch, path):
    """The picture in the project, or None if it is missing, not a picture or outside the project (also through a link)."""
    try:
        root = Path(orch).resolve().parent
        real = (root / path.replace("\\", "/")).resolve()
        ok = real.suffix.lower() in TYPES and real.is_relative_to(root) and real.is_file()
        return real if ok and real.stat().st_size <= MAX_IMAGE else None
    except (OSError, ValueError):
        return None


def info(orch, look="", path=""):
    """What the page shows: {path, count, question, answer, model, at, kept}, or None when nothing is left to show."""
    if ID.fullmatch(look):
        try:
            d = json.loads((folder(orch) / f"{look}.json").read_text(encoding="utf-8"))
            return {**{k: d.get(k) for k in ("path", "question", "answer", "model", "at")}, "count": len(d["images"]), "kept": True}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    f = _project_file(orch, path) if path else None
    return {"path": path.replace("\\", "/"), "count": 1, "at": f.stat().st_mtime, "kept": False} if f else None


def image(orch, look="", n=0, path=""):
    """(bytes, content type) of a kept picture, or of the project's file when only a path is given. None if it is gone."""
    f = None
    if ID.fullmatch(look):
        f = next((x for x in folder(orch).glob(f"{look}-{int(n)}.*") if x.suffix.lower() in TYPES), None)
    elif path:
        f = _project_file(orch, path)
    try:
        return (f.read_bytes(), TYPES[f.suffix.lower()]) if f else None
    except OSError:
        return None
