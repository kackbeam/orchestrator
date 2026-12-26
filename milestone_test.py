"""Run a milestone's test again from the Plan tab: the test of its last passed task (usually the combined gate), or the
tests of all its passed tasks.

The page starts `orchestrator.py gate <project> <number>` as a process of its own, so a test goes on when the page is
restarted. It runs as the orchestrator runs it: outside the worker's sandbox, with the user's rights, on the project as it is now.
Only commands from the plan are run, never anything the page sends.

The newest run of each milestone is kept in .orch/logs/milestone-tests.json (the logs folder is not in git).
"""
import hashlib, json, os, secrets, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace

FILE, STOP = "milestone-tests.json", "milestone-tests.stop"
START_S = 30   # how long the new process may take to report that it runs
BUSY = "Milepælens test kører. Vent, til den er færdig, eller stop den på fanen Plan."


def milestone(plan, number):
    """The milestone with this number, or None."""
    ms, i = plan.get("milestones") or [], number - 1 - int(plan.get("offset") or 0)
    return ms[i] if 0 <= i < len(ms) else None


def tasks_of(m):
    """The passed tasks with a test, in the plan's order. A command several tasks share is there once, at its last place,
    so the milestone's last test is always the last one."""
    done = [t for t in m.get("tasks") or [] if t.get("status") == "done" and str(t.get("test") or "").strip()]
    return [t for i, t in enumerate(done) if t["test"] not in [x["test"] for x in done[i + 1:]]]


def read(orch):
    try:
        d = json.loads((orch / "logs" / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: r for k, r in d.items() if isinstance(r, dict)} if isinstance(d, dict) else {}


def write(orch, run):
    """Save the run as the newest of its milestone. Windows refuses the swap while someone reads the file, so retry."""
    f = orch / "logs" / FILE
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({**read(orch), str(run["number"]): run}, ensure_ascii=False), encoding="utf-8")
    for i in range(40):
        try:
            return os.replace(tmp, f)
        except PermissionError:
            if i == 39:
                raise
            time.sleep(0.05)


# ---------------------------------------------------------------- the web page's side
def _seen(run):
    """The run as the page shows it: one whose process is gone was cut off."""
    import webview
    if run.get("status") != "working":
        return run
    alive = webview.run_alive({"pid": run["pid"], "started": run.get("born")}) if run.get("pid") else time.time() - run["started"] < START_S
    if alive:
        return run
    return {**run, "status": "stopped", "items": [{**x, "status": "stopped"} if x["status"] == "running" else x for x in run["items"]]}


def state(orch):
    """The newest run in a few words, for the page's poll, or None."""
    runs = read(orch)
    if not runs:
        return None
    r = _seen(max(runs.values(), key=lambda x: x.get("started") or 0))
    return {"id": r["id"], "number": r["number"], "status": r["status"], "step": sum(x["status"] not in ("waiting", "running") for x in r["items"]),
            "now": next((x["id"] for x in r["items"] if x["status"] == "running"), None),   # a change makes the page draw it again
            "ok": all(x["status"] == "ok" for x in r["items"])}


def working(orch):
    return (state(orch) or {}).get("status") == "working"


def wait(orch, say):
    """A run waits here for the test the user has started, however the run was started or its question answered."""
    if working(orch):
        say("🧪 Venter, til milepælens test er færdig (den kan stoppes på fanen Plan) …")
        while working(orch):
            time.sleep(1)


def detail(orch, number, m):
    """What the Plan tab shows on the milestone, or None when it has no passed test. A run of a milestone that has since
    been replaced by another with the same number is not shown."""
    ts = tasks_of(m)
    if not ts:
        return None
    r = read(orch).get(str(number))
    return {"last": {"id": ts[-1].get("id"), "title": ts[-1].get("title", ""), "test": ts[-1]["test"]}, "count": len(ts),
            "run": _seen(r) if r and r.get("title") == m.get("title") else None}


def order(orch, number, everything=False):
    """Write down which tests to run, for run(). Returns (200, the run) or (HTTP code, {"error"})."""
    import webview
    m = milestone(webview.read_plan(orch), number)
    ts = tasks_of(m) if m else []
    if not ts:
        return 404, {"error": "Milepælen har ingen bestået test at køre"}
    with webview._PROJ_LOCK:
        if working(orch):
            return 409, {"error": BUSY}
        s = webview.project_state(orch)
        if s["running"] and not s["question"]:
            return 409, {"error": "Projektet arbejder lige nu, og testen ville forstyrre workeren. Sæt det på pause først."}
        (orch / "logs" / STOP).unlink(missing_ok=True)
        run = {"id": secrets.token_hex(4), "number": number, "title": m.get("title"), "all": bool(everything), "status": "working",
               "started": time.time(), "changed": [],
               "items": [{"id": t.get("id"), "title": t.get("title", ""), "status": "waiting"} for t in (ts if everything else ts[-1:])]}
        write(orch, run)
    return 200, run


def start(orch, number, everything=False):
    """Start the test in the background. Returns (HTTP code, answer)."""
    import webview
    code, run = order(orch, number, everything)
    if code != 200:
        return code, run
    try:
        subprocess.Popen([webview._python_console(), str(Path(__file__).resolve().with_name("orchestrator.py")), "gate", str(orch.parent),
                          str(number), "--id", run["id"]], cwd=str(orch.parent), env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                         close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except OSError as e:
        write(orch, {**run, "status": "error", "error": str(e)[:300], "ended": time.time()})
        return 500, {"error": f"Testen kunne ikke startes: {e}"}
    return 200, {"ok": True, "milestone_test": state(orch)}


def stop(orch):
    if not working(orch):
        return 409, {"error": "Der kører ingen milepælstest"}
    (orch / "logs" / STOP).write_text("", encoding="utf-8")
    return 200, {"ok": True}


# ---------------------------------------------------------------- the process that runs the test
def changes(o, proj):
    """{path: what is there} for the files that are not as in the last commit, without the orchestrator's own."""
    out = {}
    for line in o.git(proj, "status", "--porcelain=v1", "-uall", "--no-renames", "-z", check=False).split("\0"):
        path = line[3:]
        if not path or path.startswith(".orch/"):
            continue
        try:
            f = proj / path
            st = f.stat()
            out[path] = st.st_mtime_ns if st.st_size > 50_000_000 else hashlib.sha256(f.read_bytes()).hexdigest()
        except OSError:
            out[path] = "gone"
    return out


def run(o, st, number, run_id):
    """Run the tests that start() asked for, one by one, also after one that fails. `o` is the orchestrator module."""
    r = read(st.dir).get(str(number))
    m = milestone(st.data, number)
    if not r or not m or r.get("id") != run_id or r.get("status") != "working" or r.get("pid"):
        sys.exit("Testen startes fra websiden.")
    stopf = st.logs / STOP
    r.update(pid=os.getpid(), born=time.time())
    write(st.dir, r)
    # The plan is not saved from here: a run may be writing to it.
    job = SimpleNamespace(proj=st.proj, logs=st.logs, save=lambda: None)
    by_id = {t.get("id"): t for t in tasks_of(m)}
    try:
        before = changes(o, st.proj)
        for x in r["items"]:
            if stopf.exists():
                x["status"] = "stopped"
                continue
            x.update(status="running", at=time.time())
            write(st.dir, r)
            ok, out = o.exec_test(job, dict(by_id[x["id"]]), "milepael", cancel=stopf.exists)
            x.update(status="stopped" if stopf.exists() and not ok else "ok" if ok else "failed", out=out, seconds=round(time.time() - x["at"], 1))
        after = changes(o, st.proj)
        r["changed"] = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))[:50]
        r["status"] = "stopped" if any(x["status"] == "stopped" for x in r["items"]) else "done"
    except Exception as e:   # the page must not wait for a test that is over
        for x in r["items"]:
            if x["status"] == "running":
                x["status"] = "failed"
        r.update(status="error", error=f"{type(e).__name__}: {e}"[:300])
    finally:
        r["ended"] = time.time()
        write(st.dir, r)
        stopf.unlink(missing_ok=True)
    return r
