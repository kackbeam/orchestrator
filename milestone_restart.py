"""Start the newest milestone over (the page's "↺ Start forfra" on the Plan tab).

All its tasks go back to pending, as they were when the milestone was approved. With rollback the
project's files also go back to how they were before the milestone. That is done with a new commit
(and a stash for uncommitted changes), so history is never rewritten and nothing is lost.
The run must be stopped first: a running orchestrator keeps plan.json in memory.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

TASK_KEYS = ("id", "title", "prompt", "files", "test", "done_when", "worker", "kind")
MILESTONE_RESET = ("review", "worker_score", "doc_gate", "finished_at")
NOT_ORCH = ("--", ".", ":(exclude).orch")


class RestartError(Exception):
    pass


def git(proj, *args, check=True):
    r = subprocess.run(["git", "-C", str(proj), "-c", "core.quotepath=off", *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if check and r.returncode:
        raise RestartError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.rstrip() if r.returncode == 0 else ""


def load(proj):
    try:
        return json.loads((Path(proj) / ".orch" / "plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RestartError("plan.json kan ikke læses")


def newest(plan):
    ms = plan.get("milestones") or []
    if not ms:
        raise RestartError("Der er ingen milepæl endnu")
    if ms[-1].get("status") == "proposed":
        raise RestartError("Milepælen er ikke godkendt endnu, så der er ikke noget at starte forfra")
    return ms[-1], len(ms) + int(plan.get("offset") or 0)


def start_commit(proj, m):
    """The commit the milestone started from, or None when it is unknown or not in this history."""
    base = m.get("base")
    if not base and m.get("tasks"):
        first = git(proj, "log", "--reverse", "--format=%H", "--grep",
                    f"^{re.escape(str(m['tasks'][0].get('id')))}:", check=False).splitlines()
        base = git(proj, "rev-parse", "--verify", "-q", first[0] + "^", check=False) if first else None
    if not base:
        return None
    r = subprocess.run(["git", "-C", str(proj), "merge-base", "--is-ancestor", base, "HEAD"],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return base if r.returncode == 0 else None


def is_dirty(proj):
    return bool(git(proj, "status", "--porcelain", *NOT_ORCH, check=False))


def info(proj):
    """What a restart would do, for the page's dialog."""
    m, number = newest(load(proj))
    base, own, foreign, files = start_commit(proj, m), 0, [], 0
    if base:
        ids = tuple(f"{t.get('id')}:" for t in m.get("tasks") or [])
        for s in git(proj, "log", "--format=%s", f"{base}..HEAD", check=False).splitlines():
            if s.startswith(ids) or s.startswith(f"{m.get('title')}: dokumentation"):
                own += 1
            else:
                foreign.append(s[:120])
        files = len(git(proj, "diff", "--name-only", base, *NOT_ORCH, check=False).splitlines())
    tasks = m.get("tasks") or []
    return {"number": number, "title": m.get("title"), "tasks": len(tasks),
            "done": sum(t.get("status") == "done" for t in tasks), "can_rollback": bool(base),
            "commits": own, "foreign": foreign[:10], "foreign_count": len(foreign), "files": files,
            "dirty": is_dirty(proj)}


def fresh_tasks(tasks):
    """The tasks as approved: parts made by a split are dropped, their parent runs again."""
    parts = set()
    for t in tasks:
        parts |= {i for i in t.get("split_into") or [] if i != t.get("id")}
    out = []
    for t in tasks:
        if t.get("id") in parts:
            continue
        n = {k: t[k] for k in TASK_KEYS if k in t}
        if t.get("escalated"):      # it was moved to the cloud after failing locally
            n["worker"] = "local"
        n.update(status="pending", attempts=0)
        out.append(n)
    return out


def restart(proj, rollback, number=None):
    """Reset the newest milestone. `number` guards against a page that shows an older one."""
    proj = Path(proj)
    plan = load(proj)
    m, n = newest(plan)
    if number is not None and int(number) != n:
        raise RestartError("Milepælen er skiftet; genindlæs siden")
    stashed = committed = False
    if rollback:
        base = start_commit(proj, m)
        if not base:
            raise RestartError("Milepælens startpunkt findes ikke i git, så filerne kan ikke rulles tilbage")
        if is_dirty(proj):
            git(proj, "stash", "push", "-u", "-m", f"orch: før M{n} blev startet forfra", *NOT_ORCH)
            stashed = True
        git(proj, "restore", f"--source={base}", "--staged", "--worktree", *NOT_ORCH)
        if git(proj, "diff", "--cached", "--name-only", *NOT_ORCH):
            git(proj, "commit", "-m", f"M{n} startet forfra: filerne er rullet tilbage til {base[:8]}",
                *NOT_ORCH)
            committed = True
        m.pop("base", None)         # the next run starts the milestone from the new commit
    old = m.get("tasks") or []
    m.setdefault("restarts", []).append({"at": round(time.time()), "rollback": bool(rollback),
                                         "usd": round(sum(float(t.get("usd") or 0) for t in old), 6)})
    m["tasks"] = fresh_tasks(old)
    m["status"] = "approved"
    for k in MILESTONE_RESET:
        m.pop(k, None)
    f = proj / ".orch" / "plan.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)
    return {"number": n, "tasks": len(m["tasks"]), "stashed": stashed, "committed": committed}
