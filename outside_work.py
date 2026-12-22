"""Work done in a project outside the orchestrator since its last run (the page's "🔍 Review og vis").

Another session or the user may have committed or changed files after the run stopped. The plan may then no
longer fit, so the web page only starts the project once the planner has reviewed the tasks and milestones
against those changes (`cmd_outside_review` in orchestrator.py). The answer is kept in .orch/PROJECT_REVIEW.json.

Nothing has to be stored when a run ends: the logs say when it was last active, and git's own reflog says which
commit the project was on then. A run whose window was closed, and runs from before this existed, work too.
"""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

REVIEW_FILE = "PROJECT_REVIEW.json"
WORKING_MAX_S = 900      # a review older than this has died
FILE_SLACK_S = 5         # a file written while the run was ending is the run's own
# Only a run writes these. Its final log line can be minutes older than the worker's last change.
RUN_LOGS = (".events.jsonl", ".test.txt", ".out.txt")
# Commits made from the page while nothing runs (milestone_restart.py)
RESTART_COMMIT = re.compile(r"M\d+ startet forfra: |Rullet tilbage til før M\d+")


def git(proj, *args):
    """git's answer, or None when it fails."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", str(proj), "-c", "core.quotepath=off", *args],
                           capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def last_active(orch):
    """When the project's last run was last active, or None if it never ran."""
    orch = Path(orch)
    try:
        last = (orch / "logs" / "orchestrator.log").stat().st_mtime
        with os.scandir(orch / "logs") as entries:
            last = max([last, *(e.stat().st_mtime for e in entries if e.name.endswith(RUN_LOGS))])
    except OSError:
        return None
    try:
        last = max(last, (orch / "STOPPED.json").stat().st_mtime)     # written by nødstop, when it kills the run
    except OSError:
        pass
    return last


def head_at(proj, when):
    """The commit HEAD was on at that time, from the reflog; None if it is not known."""
    f = Path(proj) / ".git" / "logs" / "HEAD"
    if not f.is_file():
        name = (git(proj, "rev-parse", "--git-path", "logs/HEAD") or "").strip()
        if not name:
            return None
        f = Path(proj) / name
    try:
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    first = None
    for line in reversed(lines):
        m = re.match(r"([0-9a-f]{40,64}) ([0-9a-f]{40,64}) .*?> (\d+) [+-]\d{4}(?:\t|$)", line)
        if not m:
            continue
        if int(m[3]) <= when:
            return m[2]
        first = m[1]
    return first if first and first.strip("0") else None


def changed_files(proj, since):
    """Uncommitted files outside .orch/ that were written after that time. A deleted file has no time: left out."""
    out = []
    parts = iter((git(proj, "status", "--porcelain", "-z", "-uall", "--", ".", ":(exclude).orch") or "").split("\0"))
    for p in parts:
        if len(p) < 4:
            continue
        if p[0] in "RC":
            next(parts, None)      # the old name
        try:
            if (Path(proj) / p[3:]).stat().st_mtime > since + FILE_SLACK_S:
                out.append(p[3:])
        except OSError:
            pass
    return sorted(out)


def outside(proj):
    """What was changed outside the orchestrator since the last run: {"since", "base", "head", "commits":
    [{"hash", "subject"}] oldest first, "files", "moved", "sig"}. None when nothing was.

    `sig` says which changes a review has seen. It holds the names of the uncommitted files, not their content:
    a program that keeps writing to a file would otherwise lock the project again after every review."""
    since = last_active(Path(proj) / ".orch")
    head = (git(proj, "rev-parse", "HEAD") or "").strip()
    if not since or not head:
        return None
    base = head_at(proj, since) or head
    commits, moved = [], False
    if base != head:
        rows = [l.partition("\t") for l in
                (git(proj, "log", "--reverse", "--format=%H%x09%s", f"{base}..{head}") or "").splitlines() if l]
        commits = [{"hash": h, "subject": s} for h, _, s in rows if not RESTART_COMMIT.match(s)]
        moved = not rows           # reset to an older commit, or another branch
    files = changed_files(proj, since)
    if not (commits or files or moved):
        return None
    sig = hashlib.sha1("\0".join([head, *files]).encode("utf-8")).hexdigest()[:16]
    return {"since": since, "base": base, "head": head, "commits": commits, "files": files, "moved": moved, "sig": sig}


def read_review(orch):
    """The latest review of this project, or None. One that never finished counts as failed."""
    try:
        r = json.loads((Path(orch) / REVIEW_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(r, dict):
        return None
    if r.get("status") == "working" and time.time() - float(r.get("started") or 0) > WORKING_MAX_S:
        r = {**r, "status": "error", "error": "planlæggeren svarede ikke inden for 15 minutter"}
    return r


def write_review(orch, data):
    tmp = Path(orch) / "PROJECT_REVIEW.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, Path(orch) / REVIEW_FILE)


def status(out, review):
    """Where the review of these changes stands: "needed", "working", "error" or "done". Only "done" lets it start."""
    if not review or review.get("sig") != out["sig"]:
        return "needed"
    return review.get("status") if review.get("status") in ("working", "error", "done") else "needed"


# ---------------------------------------------------------------- the planner's review
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "milestone": {
            "type": "object",
            "properties": {"verdict": {"type": "string", "enum": ["ok", "adjust", "obsolete"]}, "note": {"type": "string"}},
            "required": ["verdict", "note"], "additionalProperties": False},
        "tasks": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"},
                           "verdict": {"type": "string", "enum": ["ok", "adjust", "done", "drop"]},
                           "note": {"type": "string"}},
            "required": ["id", "verdict", "note"], "additionalProperties": False}},
        "earlier": {"type": "array", "items": {
            "type": "object",
            "properties": {"milestone": {"type": "string"}, "problem": {"type": "string"}},
            "required": ["milestone", "problem"], "additionalProperties": False}},
    },
    "required": ["summary", "milestone", "tasks", "earlier"],
    "additionalProperties": False,
}

SYSTEM = """Et projekt styres af en orchestrator, der lader en worker-model løse planlagte opgaver. Siden sidste kørsel er
projektet ændret uden om orchestratoren, af brugeren eller en anden session. Vurder, om planen stadig passer til
projektet, før det startes igen. Ændringerne er gjort med vilje: foreslå ikke at rulle dem tilbage.
summary: hvad der er ændret, og hvad det betyder for planen, på almindeligt dansk til en bruger, som ikke er
programmør (højst fire sætninger).
milestone: den milepæl, der er i gang. ok = passer stadig, adjust = noget skal justeres, obsolete = den giver ikke
længere mening. note: hvorfor, i højst to sætninger, eller tom ved ok.
tasks: præcis én linje for hver opgave under ÅBNE OPGAVER, med opgavens id. ok = kan køres, som den er. adjust = skal
justeres. done = ændringerne ser ud til allerede at løse den. drop = den er blevet overflødig eller skadelig.
note: en konkret besked til workeren om, hvad der er anderledes, og hvad den skal tage hensyn til (højst tre
sætninger), eller tom ved ok. Nævn filer og navne fra ændringerne.
earlier: færdige milepæle, hvis resultat ændringerne ser ud til at have ødelagt eller ændret; tom, hvis ingen.
Skriv kun det, du kan se i oplysningerne. Er en diff afkortet eller udeladt, så sig, at du ikke har set det hele, når
det betyder noget. Foreslå aldrig at svække, springe over eller mocke en test. Skriv alt på dansk, uden
firkantede parenteser."""

DIFF_MAX, FILE_MAX = 70_000, 12_000
SKIP_DIFF = (r":(exclude).orch", ":(exclude,glob)**/node_modules/**", ":(exclude,glob)**/*.min.js", ":(exclude,glob)**/*.lock")


def _cut(diff):
    """The diff with each file shortened, so that one large file does not take all the room."""
    out, used = [], 0
    for part in re.split(r"(?m)^(?=diff --git )", diff or ""):
        part = "\n".join(l if len(l) <= 400 else l[:300] + " …[linje afkortet]" for l in part.splitlines())
        if len(part) > FILE_MAX:
            part = part[:FILE_MAX] + "\n…[filens diff er afkortet]"
        if used + len(part) > DIFF_MAX:
            out.append(f"({part.splitlines()[0]}: udeladt, samlet diff for stor)")
            continue
        out.append(part)
        used += len(part)
    return "\n".join(x for x in out if x)


def changes_text(proj, out):
    """The outside changes for the planner. New files that git does not track are only named: they may hold secrets."""
    span = (out["base"], out["head"], "--", ".", *SKIP_DIFF)
    parts = []
    if out["commits"]:
        parts.append("## Commits\n" + "\n".join(f"- {c['hash'][:8]} {c['subject'][:200]}" for c in out["commits"][-60:]))
    if out["moved"]:
        parts.append(f"## Git\nProjektet er flyttet fra commit {out['base'][:8]} til {out['head'][:8]} uden nye commits.")
    if out["commits"] or out["moved"]:
        parts.append("## Ændrede filer i commits\n" + (git(proj, "diff", "--stat=120", *span) or "")[-4000:])
        parts.append("## Diff af commits\n" + _cut(git(proj, "diff", "--no-color", "--no-ext-diff", "-U3", *span)))
    if out["files"]:
        tracked = set((git(proj, "ls-files", "-z", "--", *out["files"][:200]) or "").split("\0"))
        new = [f for f in out["files"] if f not in tracked]
        old = [f for f in out["files"][:200] if f in tracked]
        if new:
            parts.append("## Nye filer, der ikke er committet (kun navne)\n" + "\n".join(f"- {f}" for f in new[:100]))
        if old:
            parts.append("## Ændringer, der ikke er committet\n"
                         + _cut(git(proj, "diff", "--no-color", "--no-ext-diff", "-U3", "HEAD", "--", *old)))
    return "\n\n".join(parts)


def current(data):
    """(number, milestone) of the one in progress, or (None, None) when all are done."""
    for i, m in enumerate(data.get("milestones") or []):
        if m.get("status") != "done":
            return i + 1 + int(data.get("offset") or 0), m
    return None, None


def open_tasks(data):
    return [t for t in (current(data)[1] or {}).get("tasks") or [] if t.get("status") == "pending"]


def plan_text(data):
    """The milestones and tasks for the planner: the open tasks in full."""
    off, ms = int(data.get("offset") or 0), data.get("milestones") or []
    num, cur = current(data)
    done = [f"- M{i + 1 + off}: {m.get('title', '')}" for i, m in enumerate(ms) if m.get("status") == "done"]
    parts = ["# FÆRDIGE MILEPÆLE\n" + ("\n".join(done[-40:]) or "(ingen)")]
    if not cur:
        return parts[0] + "\n\n# MILEPÆLEN I GANG\n(ingen; planlæggeren laver den næste ved start. Svar ok.)\n\n# ÅBNE OPGAVER\n(ingen)"
    parts.append(f"# MILEPÆLEN I GANG\nM{num}: {cur.get('title', '')}\n{cur.get('rationale', '')}\n"
                 + "\n".join(f"- {t['id']} [{t.get('status')}] {t.get('title', '')}" for t in cur.get("tasks") or []))
    parts.append("# ÅBNE OPGAVER\n" + ("\n\n".join(
        f"## {t['id']}: {t.get('title', '')}\n{str(t.get('prompt') or '')[:3000]}\nFILER: {', '.join(t.get('files') or [])}\n"
        f"TEST: {str(t.get('test') or '')[:600]}\nFÆRDIG NÅR: {t.get('done_when', '')}" for t in open_tasks(data)) or "(ingen)"))
    return "\n\n".join(parts)


def clean_answer(r, data):
    """The planner's answer as the page shows it; every open task is there, also one the planner forgot."""
    if not isinstance(r, dict) or not str(r.get("summary") or "").strip():
        raise RuntimeError("planlæggeren gav intet brugbart svar")

    def verdict(x, allowed):
        x = x if isinstance(x, dict) else {}
        return {"verdict": x.get("verdict") if x.get("verdict") in allowed else "unknown", "note": str(x.get("note") or "").strip()[:1200]}
    said = {str(t.get("id")): t for t in r.get("tasks") or [] if isinstance(t, dict)}
    return {
        "summary": str(r["summary"]).strip()[:2500],
        "milestone": verdict(r.get("milestone"), ("ok", "adjust", "obsolete")) if current(data)[1] else None,
        "tasks": [{"id": t["id"], "title": str(t.get("title") or ""), **verdict(said.get(t["id"]), ("ok", "adjust", "done", "drop"))}
                  for t in open_tasks(data)],
        "earlier": [{"milestone": str(x.get("milestone") or "")[:200], "problem": str(x.get("problem") or "")[:600]}
                    for x in r.get("earlier") or [] if isinstance(x, dict) and x.get("problem")][:10],
    }


TIP_START = {
    "adjust": "Projektet er ændret uden om orchestratoren, siden opgaven blev skrevet: ",
    "done": "Opgaven er måske allerede løst uden om orchestratoren. Undersøg det først, og lav kun det, der mangler: ",
    "drop": "Opgaven er måske blevet overflødig efter ændringer uden om orchestratoren. Undersøg det først, og ødelæg ikke de ændringer: ",
}


def worker_tips(review):
    """[(task id, text)] for the worker, from the tasks the review did not find fine as they are."""
    return [(t["id"], (TIP_START[t["verdict"]] + t["note"])[:1500]) for t in review.get("tasks") or []
            if t.get("verdict") in TIP_START and t.get("note")]
