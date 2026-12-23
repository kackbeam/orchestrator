"""Overlevering til næste forsøg på en opgave: hvad det forrige forsøg nåede, læst fra dets log uden et modelkald.

Hvert forsøg starter med en tom kontekst. Uden overleveringen ved det nye forsøg kun, hvad testen sagde, og leder
efter de samme filer og prøver det samme igen. Afsnittene følger den skabelon, som OpenCode bruger, når den forkorter
en lang samtale (mål, status, blokeringer, filer); mål og blokering står allerede i opgaven og i testens output.
"""
import collections, json, re
from pathlib import Path
from orch_common import patch_files

EDIT_TOOLS = {"edit", "write", "multiedit", "multi_edit", "apply_patch", "patch", "notebookedit"}
READ_TOOLS = {"read"}
SHELL_TOOLS = {"pwsh", "powershell", "bash", "shell"}
PATH_KEYS = ("path", "file_path", "filePath", "file")
MAX_FILES, MAX_COMMANDS, MAX_WORDS, MAX_CHARS = 12, 5, 900, 3500


def _calls(line):
    """The (tool, input) pairs of one line in an events log, from dsh or Claude Code, and what the worker wrote."""
    try:
        e = json.loads(line)
    except ValueError:
        return [], ""
    if not isinstance(e, dict):
        return [], ""
    if e.get("type") == "tool_call":
        args = e.get("input", e.get("arguments"))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        return [(str(e.get("tool") or e.get("name") or "").lower(), args if isinstance(args, dict) else {})], ""
    if e.get("type") in ("text", "final"):
        return [], str(e.get("text") or "")
    if e.get("type") == "assistant":
        parts = (e.get("message") or {}).get("content")
        parts = [p for p in parts if isinstance(p, dict)] if isinstance(parts, list) else []
        return ([(str(p.get("name") or "").lower(), p.get("input") if isinstance(p.get("input"), dict) else {})
                 for p in parts if p.get("type") == "tool_use"],
                "\n".join(str(p.get("text") or "") for p in parts if p.get("type") == "text"))
    return [], ""


def _short_path(p, root):
    """The path as the worker should write it: from the project folder, with /."""
    p, root = str(p).replace("\\", "/"), str(root).replace("\\", "/").rstrip("/")
    return p[len(root) + 1:] if p.lower().startswith(root.lower() + "/") else p


def read_events(path, root):
    """What one attempt did: files it changed and read (most used first), its last commands and its last words."""
    edited, seen, commands, words = collections.Counter(), collections.Counter(), [], ""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            calls, text = _calls(line)
            words = text.strip() or words
            for tool, args in calls:
                file = next((args[k] for k in PATH_KEYS if isinstance(args.get(k), str) and args[k]), "")
                if tool in EDIT_TOOLS:
                    for x in [file] if file else patch_files(args):
                        edited[_short_path(x, root)] += 1
                elif tool in READ_TOOLS and file:
                    seen[_short_path(file, root)] += 1
                elif tool in SHELL_TOOLS and args.get("command"):
                    c = " ".join(str(args["command"]).split())
                    commands = [x for x in commands if x != c] + [c]
    return {"edited": [f for f, _ in edited.most_common(MAX_FILES)],
            "read": [f for f, _ in seen.most_common() if f not in edited][:MAX_FILES],
            "commands": commands[-MAX_COMMANDS:], "words": result_text(words)}


def result_text(words):
    """The worker's last words; from its RESULTAT block only the summary and the problems."""
    m = re.search(r"\{.*\}", words, re.S)
    if "RESULTAT" in words and m:
        try:
            d = json.loads(m[0])
            words = " ".join(str(d.get(k) or "").strip() for k in ("summary", "problems")).strip() or words
        except (ValueError, AttributeError):
            pass
    words = " ".join(words.split())
    return words if len(words) <= MAX_WORDS else words[:MAX_WORDS - 1] + "…"


def previous_log(logs, task):
    """The events log of the attempt before this one, or None. An attempt that was cut off does not count, so the
    new one has the same number and its log is still there. A log from before the task was started over is not used."""
    runs, n = task.get("runs") or [], task.get("attempts", 0)
    if len(runs) < 2:
        return None
    for k in (n, n - 1):
        p = Path(logs) / f"{task['id']}-{k}.events.jsonl"
        try:
            if p.stat().st_size and p.stat().st_mtime >= (runs[-2].get("t0") or 0):
                return p
        except OSError:
            pass
    return None


def handover(logs, task, root, status):
    """The text for the worker's prompt, or "". status: `git status --short`, what lies uncommitted now."""
    path = previous_log(logs, task)
    if not path:
        return ""
    try:
        d = read_events(path, root)
    except OSError:
        return ""
    if not any(d.values()):
        return ""
    changed = [l for l in status.splitlines() if l.strip()]
    out = ["OVERLEVERING FRA DET FORRIGE FORSØG (lavet ud fra dets log; dets egne ord er ikke kontrolleret):"]
    if changed:
        out.append("- Ucommittet i projektet lige nu: " + ", ".join(l[3:].strip() for l in changed[:MAX_FILES])
                   + (f" og {len(changed) - MAX_FILES} mere" if len(changed) > MAX_FILES else "")
                   + ". Se det med git diff, behold det, der er rigtigt, og byg videre på det.")
    else:
        out.append("- Der ligger ingen ucommittede ændringer fra det i projektet.")
    for key, title in (("edited", "Det rettede i"), ("read", "Det læste også (mest brugte først)")):
        if d[key]:
            out.append(f"- {title}: " + ", ".join(d[key]))
    if d["commands"]:
        out.append("- Dets sidste kommandoer:\n" + "\n".join(f"    {c[:200]}" for c in d["commands"]))
    if d["words"]:
        out.append(f"- Det skrev til sidst: {d['words']}")
    out.append("Start med de filer i stedet for at lede forfra, og gentag ikke en løsning, der allerede fejlede.")
    return "\n".join(out)[:MAX_CHARS]
