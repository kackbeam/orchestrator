"""Start a milestone over (the page's "↺ Start forfra" and "⏪ Rul tilbage hertil" on the Plan tab).

All its tasks go back to pending, as they were when the milestone was approved. With rollback the
project's files also go back to how they were before the milestone. That is done with a new commit
(and a stash for uncommitted changes), so history is never rewritten and nothing is lost.
An older milestone can only be started over with rollback: the ones after it were built on it, so they
leave the plan. With replan the milestone itself goes too, and the planner makes a new one. A copy of
the plan as it was is kept in .orch/logs/.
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
# the orchestrator's own commits: restart() below, and tasks (also of milestones that have left the plan)
OWN_COMMIT = re.compile(r"M\d+ startet forfra: |Rullet tilbage til før M\d+|M\d+\.T\w+: ")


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


def pick(plan, number=None):
    """(milestone, its number, the milestones after it); the newest one without a number."""
    if number is None:
        return (*newest(plan), [])
    ms = plan.get("milestones") or []
    try:
        i = int(number) - 1 - int(plan.get("offset") or 0)
    except (TypeError, ValueError):
        i = -1
    if not 0 <= i < len(ms):
        raise RestartError("Milepælen findes ikke længere; genindlæs siden")
    if i == len(ms) - 1:
        newest(plan)       # refuses one that is not approved
    return ms[i], int(number), ms[i + 1:]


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


def info(proj, number=None):
    """What a restart would do, for the page's dialog."""
    plan = load(proj)
    m, number, later = pick(plan, number)
    base, own, foreign, files = start_commit(proj, m), 0, [], 0
    if base:
        ids = tuple(f"{t.get('id')}:" for x in [m, *later] for t in x.get("tasks") or [])
        docs = tuple(f"{t}: dokumentation" for t in [x.get("title") for x in [m, *later]]
                     + [t for r in plan.get("rollbacks") or [] for t in r.get("removed") or []])
        for s in git(proj, "log", "--format=%s", f"{base}..HEAD", check=False).splitlines():
            if s.startswith(ids + docs) or OWN_COMMIT.match(s):
                own += 1
            else:
                foreign.append(s[:120])
        files = len(git(proj, "diff", "--name-only", base, *NOT_ORCH, check=False).splitlines())
    tasks = m.get("tasks") or []
    return {"number": number, "title": m.get("title"), "tasks": len(tasks), "newest": number + len(later),
            "removed": [{"number": number + i, "title": x.get("title")} for i, x in enumerate(later, 1)],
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


def reopen_wishes(proj, plan, gone, again):
    """Wishes built in a milestone that left the plan wait for the planner again, and their lines leave the
    goal; those of the milestone that runs again are planned, not done. `gone`: labels like "M6"."""
    f = proj / ".orch" / "WISHES.json"
    try:
        lst = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        lst = []
    n = 0
    for x in lst if isinstance(lst, list) else []:
        if not isinstance(x, dict) or x.get("status") not in ("planned", "done"):
            continue
        if x.get("milestone") in gone:
            x.update(status="waiting", note="")
            x.pop("milestone", None)
            x.pop("done_at", None)
            n += 1
        elif x.get("milestone") == again and x["status"] == "done":
            x["status"] = "planned"
            x.pop("done_at", None)
            n += 1
    if n:
        write_json(f, lst)
    if gone and plan.get("goal"):
        marks = tuple(f"(planlagt i {g})" for g in gone)
        plan["goal"] = "".join(l for l in plan["goal"].splitlines(keepends=True)
                               if not (l.startswith("- ") and l.rstrip().endswith(marks)))
    return n


def write_json(f, data):
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)


def restart(proj, rollback, number=None, newest_number=None, replan=False):
    """Start milestone `number` (default: the newest) over. `newest_number` guards against a page that shows
    an older plan: the milestones that leave the plan must be the ones the user saw."""
    proj = Path(proj)
    plan = load(proj)
    m, n, later = pick(plan, number)
    if newest_number is not None and int(newest_number) != n + len(later):
        raise RestartError("Planen er ændret; genindlæs siden")
    if (later or replan) and not rollback:
        raise RestartError("En ældre milepæl kan kun startes forfra, når filerne rulles tilbage")
    stashed = committed = False
    if rollback:
        base = start_commit(proj, m)
        if not base:
            raise RestartError("Milepælens startpunkt findes ikke i git, så filerne kan ikke rulles tilbage")
        if is_dirty(proj):
            git(proj, "stash", "push", "-u", "-m", f"orch: før M{n} blev startet forfra",
                *([] if git(proj, "check-ignore", ".orch", check=False) else NOT_ORCH))
            stashed = True
        git(proj, "restore", f"--source={base}", "--staged", "--worktree", *NOT_ORCH)
        if git(proj, "diff", "--cached", "--name-only", *NOT_ORCH):
            what = (f"Rullet tilbage til før M{n}: filerne er som i {base[:8]}" if later or replan
                    else f"M{n} startet forfra: filerne er rullet tilbage til {base[:8]}")
            git(proj, "commit", "-m", what, *NOT_ORCH)
            committed = True
        m.pop("base", None)         # the next run starts the milestone from the new commit
    removed = ([m] if replan else []) + later
    if removed:
        logs = proj / ".orch" / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / f"plan-before-rollback-M{n}-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(
            json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
        plan["milestones"] = plan["milestones"][:len(plan["milestones"]) - len(removed)]
        plan.setdefault("rollbacks", []).append({
            "at": round(time.time()), "to": n, "replan": bool(replan), "removed": [x.get("title") for x in removed],
            "usd": round(sum(float(t.get("usd") or 0) for x in removed for t in x.get("tasks") or []), 6)})
    first_gone = n if replan else n + 1
    wishes = reopen_wishes(proj, plan, [f"M{i}" for i in range(first_gone, n + len(later) + 1)], f"M{n}")
    out = {"number": n, "stashed": stashed, "committed": committed, "removed": len(removed), "wishes": wishes}
    plan_file = proj / ".orch" / "plan.json"
    if replan:
        write_json(plan_file, plan)
        return {**out, "tasks": 0}
    old = m.get("tasks") or []
    m.setdefault("restarts", []).append({"at": round(time.time()), "rollback": bool(rollback),
                                         "usd": round(sum(float(t.get("usd") or 0) for t in old), 6)})
    m["tasks"] = fresh_tasks(old)
    m["status"] = "approved"
    for k in MILESTONE_RESET:
        m.pop(k, None)
    write_json(plan_file, plan)
    return {**out, "tasks": len(m["tasks"])}
