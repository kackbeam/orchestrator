"""Web view of a running orchestrator, for the phone.

Serves one page that shows the orchestrator's console log, the live model text, the
milestone plan and any question the orchestrator is waiting on, with buttons to answer
and to pause. Everything is read from <project>/.orch; answers and pauses are written
there the same way the `svar` and `pause` commands do, so the web view never talks to
the orchestrator process directly and keeps working across restarts and hot reloads.

Access needs the secret key in web-token.txt next to this file: open the printed link
once (…/?k=<key>) and the browser keeps a cookie. Meant for the home network and
Tailscale; do not forward the port on the router.
"""
import gzip, hmac, importlib, json, os, re, secrets, shutil, socket, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import orch_common
import milestone_test
import run_lock
import strata_server
if "_LOADED_MTIME" in globals():   # hot reload of the page: take the shared rules and model lists along
    __import__("importlib").reload(orch_common)
from orch_common import AGY_MODELS, AGY_DEFAULT_MODEL, AGY_SPEED, think_info, ollama_think_levels, migrate_settings, CLOUD_MODELS, go_prices, CLOUD_PRESETS, FREE_PROVIDERS, provider_headers, HIDDEN_LOCAL_MODELS, VISION_MODELS, VISION_CLOUD, cloud_config, model_provider, vision_choice, set_vision_choice, MODEL_CONTEXT_K, PUSH_DEFAULTS, WORKER_RULES, parse_cloud_pool, bench_score, repair_share, repair_streak

HERE = Path(__file__).resolve().parent
TOKEN_FILE = HERE / "web-token.txt"
DEFAULT_PORT = int(os.environ.get("ORCH_WEB_PORT", "8765"))
DEFAULT_HOST = os.environ.get("ORCH_WEB_HOST", "0.0.0.0")
COOKIE = "orchk"
FIRST_CHUNK = 24000     # bytes of a log shown when the page opens
MAX_CHUNK = 200000      # most bytes sent per poll


def token():
    if TOKEN_FILE.exists():
        for l in TOKEN_FILE.read_text(encoding="utf-8").splitlines():
            if l.strip() and not l.startswith("#"):
                return l.strip()
    t = secrets.token_urlsafe(18)
    TOKEN_FILE.write_text("# nøgle til orchestratorens webside (hemmelig; slet filen for at lave en ny)\n"
                          + t + "\n", encoding="utf-8")
    return t


def pid_alive(pid):
    """True if the process runs. (os.kill(pid, 0) would send Ctrl+C on Windows.)"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    # A pid is reused after a run ends: only a Python process counts as the orchestrator.
    buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    named = k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
    k.CloseHandle(h)
    is_py = bool(named) and os.path.basename(buf.value).lower().startswith("python")
    return bool(ok) and code.value == 259 and is_py    # STILL_ACTIVE and a Python process


def process_started(pid):
    """When the process with this pid was created (epoch seconds), or None if unknown."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if os.name != "nt":
        try:   # Linux: field 22 of /proc/<pid>/stat is the start time in clock ticks after boot
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            boot = next(float(l.split()[1]) for l in Path("/proc/stat").read_text().splitlines()
                        if l.startswith("btime "))
            return boot + int(stat[19]) / os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, IndexError, StopIteration, AttributeError):
            return None
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [ctypes.c_ulonglong() for _ in range(4)]   # creation, exit, kernel, user (FILETIME)
        if not k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
            return None
        return t[0].value / 1e7 - 11644473600          # 100 ns since 1601 -> Unix epoch
    finally:
        k.CloseHandle(h)


def run_alive(run):
    """True if RUN.json's process is still the orchestrator that wrote it. Windows reuses pids:
    a stale RUN.json (a run that ended without removing it) may point at an unrelated process,
    even a Python one. The orchestrator writes "started" after it starts, so a process created
    later than that is someone else."""
    run = run or {}
    if not pid_alive(run.get("pid")):
        return False
    try:
        started = float(run.get("started"))
    except (TypeError, ValueError):
        return True    # an old RUN.json without "started": the pid check is all we have
    created = process_started(run.get("pid"))
    return created is None or created <= started + 2


def read_json(p):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


_PLAN_CACHE = {}   # path -> ((mtime_ns, size), plan)


def read_plan(orch):
    """plan.json, parsed again only when the file has changed: every status poll needs it, and a long
    project's plan is several MB. Shared between requests, so callers must not change it."""
    f = orch / "plan.json"
    try:
        s = f.stat()
    except OSError:
        return {}
    sig, hit = (s.st_mtime_ns, s.st_size), _PLAN_CACHE.get(str(f))
    if hit and hit[0] == sig:
        return hit[1]
    plan = read_json(f)
    if not isinstance(plan, dict):   # being replaced right now: the last good one, not an empty page
        return hit[1] if hit else {}
    _PLAN_CACHE[str(f)] = (sig, plan)
    return plan


def read_tail(path, size):
    """The last `size` bytes of a text file as whole lines ('' if it cannot be read)."""
    try:
        with open(path, "rb") as f:
            n = f.seek(0, os.SEEK_END)
            f.seek(max(0, n - size))
            data = f.read()
    except OSError:
        return ""
    if n > size:
        data = data[data.find(b"\n") + 1:]
    return data.decode("utf-8", "replace")


def read_chunk(path, pos):
    """Bytes of path from pos (pos < 0: the recent end). Returns (text, new_pos, reset)."""
    try:
        size = path.stat().st_size
    except OSError:
        return "", 0, True
    reset = False
    if pos < 0 or pos > size:          # first poll, or the file was replaced
        pos, reset = max(0, size - FIRST_CHUNK), True
    end = min(size, pos + MAX_CHUNK)
    if end <= pos:
        return "", pos, reset
    with open(path, "rb") as f:
        f.seek(pos)
        data = f.read(end - pos)
    # never cut a UTF-8 character in half: hold back an incomplete last character
    cut, i = len(data), len(data) - 1
    while i >= 0 and cut - i < 4 and (data[i] & 0xC0) == 0x80:
        i -= 1
    if i >= 0 and data[i] >= 0xC0:
        need = 2 if data[i] < 0xE0 else 3 if data[i] < 0xF0 else 4
        if cut - i < need:
            cut = i
    if reset and pos > 0:              # started mid-file: begin at a line
        nl = data.find(b"\n")
        if 0 <= nl < 2000:
            data, pos = data[nl + 1:], pos + nl + 1
            cut -= nl + 1
    return data[:cut].decode("utf-8", "replace"), pos + cut, reset


LIVE_MARKS = ("--- tænker ---", "--- skriver ---", "--- værktøjskald ---")


def live_section(path, start):
    """The live text was read from the middle: return the section marker in force at
    `start` (thinking / writing / tool calls), so the page puts the text in the right box."""
    if start <= 0:
        return ""
    try:
        with open(path, "rb") as f:
            head = f.read(start)
    except OSError:
        return ""
    best, mark = -1, ""
    for m in LIVE_MARKS:
        i = head.rfind(("\n" + m).encode("utf-8"))
        if i > best:
            best, mark = i, m
    out = ""
    call = head.rfind(b"\n===== modelkald ")
    if call >= 0 and call > head.rfind(b"\n===== slut"):   # that model call is still open: repeat
        end = head.find(b"\n", call + 1)                   # its header so the page opens its card
        out = head[call + 1:end if end > 0 else None].decode("utf-8", "replace").strip() + "\n"
    if head.rfind(b"\n===== ") > best:   # a new model call started after the last marker
        return out
    return out + (mark + "\n" if mark else "")


def with_scenario(n):
    """A review finding's problem, and when it happens."""
    text = str(n.get("problem") or n.get("issue") or "")[:600]
    return text + (f" Sker når: {n['scenario']}" if n.get("scenario") else "")


_TODO_CACHE = {}
_TD_ITEM = re.compile(r"^ {0,3}(\d{1,2})[.)]\s+(\S.{2,})$")
_TD_SUB = re.compile(r"^(?: {2,}|\t)\s*(?:[-*•+]|\d{1,2}[.)]|[a-z][.)])\s+(\S.+)$")
_TD_FILE = re.compile(r"([\w-]+\.(?:py|js|mjs|cjs|ts|html|css|json|md|kt|kts|java|xml|txt|ps1|sh|ya?ml|toml|gradle|cfg|ini))\b", re.I)
_TD_STEP = re.compile(r"\b(?:let me|let's|i need to|i'll|i will|i should)\s+(?:now\s+|first\s+|also\s+|quickly\s+|just\s+|then\s+)?"
                      r"((\w+)\b(?:[^.?!;\n]|[.](?=\S)){4,110})", re.I)
_TD_VERBS = set("""check read look write run fix update verify add remove create implement test edit apply grep glob search rewrite
insert modify change replace delete build install execute inspect open examine explore commit clean confirm make start view
find list compare move rename refactor restructure split extract copy patch print debug validate set configure ensure use
call try rerun re-run review revert define wire hook handle convert simplify adjust append prepend tighten relax""".split())


def _td_clean(s, n=300):
    s = re.sub(r"\*\*|__", "", s).strip()
    s = re.sub(r"\s+", " ", s).rstrip(":").strip()
    return s[:n] + ("…" if len(s) > n else "")


def live_todo(path):
    """The 📋 pane: the worker's own todo_write list, the latest numbered plan in its
    thinking ("1. … 2. …") and its "Let me …" steps, read from the whole live file."""
    try:
        st = path.stat()
    except OSError:
        return {"name": None}
    key = str(path)
    c = _TODO_CACHE.get(key)
    if c and c[0] == (st.st_mtime, st.st_size):
        return c[1]
    try:
        text = path.read_text("utf-8", "replace")
    except OSError:
        return {"name": None}
    mode, call, tools, fence, in_list = "act", 0, 0, False, False
    todos, todos_call, block, plan, edits, steps = None, 0, None, None, [], []
    agent = False      # a subagent's model call: its own list and plan are not the worker's
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("===== modelkald #"):
            agent = "(🧩 " in s
        if agent:
            continue
        if s == "--- tænker ---":
            mode, fence, in_list = "think", False, False
            continue
        if s == "--- skriver ---":
            mode, fence, in_list = "say", False, False
            continue
        if s == "--- værktøjskald ---":
            mode = "tool"
            continue
        m = re.match(r"^={5} modelkald #(\d+)", s)
        if m:
            call, mode = int(m.group(1)), "act"
            continue
        if s.startswith("=====") or s.startswith("#####"):
            mode = "act"
            continue
        tm = re.match(r"^\[([\w.-]+)\]\s*(\{.*)$", s)
        if tm and mode != "think":
            tools += 1
            name = tm.group(1).lower()
            try:
                a = json.loads(tm.group(2))
            except ValueError:
                a = None
            if isinstance(a, dict):
                if name == "todo_write" and isinstance(a.get("todos"), list):
                    todos = [{"t": _td_clean(str(x.get("content", ""))), "s": str(x.get("status", "pending"))}
                             for x in a["todos"] if isinstance(x, dict)][:40]
                    todos_call = call
                elif name in ("edit", "write", "multiedit", "multi_edit", "apply_patch"):
                    fp = str(a.get("file_path") or a.get("path") or "")
                    for x in [fp] if fp else orch_common.patch_files(a):
                        edits.append((tools, re.split(r"[\\/]", x)[-1].lower()))
            continue
        if mode not in ("think", "say"):
            continue
        if s.startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        line = raw.rstrip()
        mi = _TD_ITEM.match(line)
        if mi:
            n, t = int(mi.group(1)), _td_clean(mi.group(2))
            if n == 1:
                block = {"c": call, "k": tools, "items": [{"n": 1, "t": t, "subs": []}]}
            elif block and block["c"] == call and n == block["items"][-1]["n"] + 1:
                block["items"].append({"n": n, "t": t, "subs": []})
                block["k"] = tools
            if block and len(block["items"]) >= 2 and (plan is None or plan is block or
                                                         len(block["items"]) >= len(plan["items"])):
                plan = block   # the longest list wins (a later short recap or list of options does not)
            in_list = True
        elif in_list and block and _TD_SUB.match(line):
            subs = block["items"][-1]["subs"]
            if len(subs) < 12:
                subs.append(_td_clean(_TD_SUB.match(line).group(1), 220))
        elif s and not line[:1].isspace():
            in_list = False
        for sm in _TD_STEP.finditer(s):
            if sm.group(2).lower() not in _TD_VERBS:
                continue
            t = sm.group(1).strip().rstrip(":,").strip()
            if t.count("`") % 2:
                t = t.replace("`", "")
            t = t[:1].upper() + t[1:]
            k = t.lower()[:60]
            recent = steps[-8:]
            if any(x["k"] == k for x in recent):   # said again: move it to the end
                steps = steps[:-8] + [x for x in recent if x["k"] != k]
            steps.append({"t": t, "c": call, "i": tools, "k": k})
            steps = steps[-60:]
    out_plan = None
    if plan:
        P, last = plan["k"], {}
        items = []
        for i, it in enumerate(plan["items"]):
            files = {f.lower() for f in _TD_FILE.findall(it["t"] + " " + " ".join(it["subs"]))}
            ks = [k for k, f in edits if k > P and f in files]
            if ks:
                last[i] = max(ks)
            items.append({"n": it["n"], "t": it["t"], "subs": it["subs"], "f": sorted(files)})
        cur = max(last, key=last.get) if last else None
        for i, it in enumerate(items):
            it["s"] = "now" if i == cur else "done" if i in last else "open"
        out_plan = {"c": plan["c"], "items": items}
    out_steps = [{"t": x["t"], "c": x["c"], "s": "done" if tools > x["i"] else "now"} for x in steps]
    for x in out_steps[:-1]:
        if x["s"] == "now":
            x["s"] = "done"   # a later step was stated: the model moved on
    res = {"name": path.name, "calls": call, "tools": tools, "todos": todos, "todos_call": todos_call,
           "plan": out_plan, "steps": out_steps}
    _TODO_CACHE.clear()
    _TODO_CACHE[key] = ((st.st_mtime, st.st_size), res)
    return res


def _timeout_min(orch, run):
    s = read_json(orch / "settings.json") or {}
    try:
        return int(float(s.get("worker_timeout_min") or os.environ.get("ORCH_WORKER_TIMEOUT_MIN") or 0)) or 150
    except ValueError:
        return 150


def _attempt_began(orch, tid, now):
    """When the task's newest attempt began, by its ▶ line in the log, or None when the orchestrator's own test has begun
    since. For a run without .clock.json files."""
    try:
        with open(orch / "logs" / "orchestrator.log", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    i = text.rfind(f"] ▶ {tid} ")
    m = re.search(r"\[(\d\d):(\d\d):(\d\d)$", text[:i]) if i >= 0 else None
    if not m or text.find("]   test: ", i) >= 0:
        return None
    d = time.localtime(now)
    began = time.mktime((d.tm_year, d.tm_mon, d.tm_mday, int(m[1]), int(m[2]), int(m[3]), 0, 0, -1))
    return began if began <= now + 5 else began - 86400   # the log has only the time of day


def attempt_left(orch, run, tasks, now):
    """The countdown in the header: {n, left (seconds), limit (minutes), paused}, or None when no worker is at work.
    The run writes <task>-<attempt>.clock.json. One started before that existed has none: then the log is used.
    (Not the task's `runs`: the plan is not saved until later in the attempt.)"""
    t = next((t for t in reversed(tasks) if t.get("in_progress") and t.get("status") not in ("done", "failed", "skipped")), None)
    if not t:
        return None
    n = int(t.get("attempts") or 1)
    if run.get("clock"):
        c = read_json(orch / "logs" / f"{t.get('id')}-{n}.clock.json")
        # no file: the worker has not started yet. An old one: left by a run that was stopped in the middle
        if not isinstance(c, dict) or c.get("ended") or float(c.get("t0") or 0) < float(run.get("started") or 0) - 5:
            return None
    else:
        began = _attempt_began(orch, t.get("id"), now)
        if began is None:
            return None
        c = {"t0": began, "limit": _timeout_min(orch, {})}
    since = c.get("since")
    used = now - float(c["t0"]) - float(c.get("waited") or 0) - (now - since if since else 0)
    return {"n": n, "left": max(0, round(float(c["limit"]) * 60 - used)), "limit": c["limit"], "paused": bool(since)}


def stop_reason_of(orch):
    """Why a stopped run stopped: STOPPED.json if the orchestrator wrote one, else a pause
    seen in the log (a PAUSE file is removed by the run, so the log is the only trace)."""
    reason = (read_json(orch / "STOPPED.json") or {}).get("reason")
    if reason:
        return reason
    lines = read_tail(orch / "logs" / "orchestrator.log", 100_000).splitlines()[-400:]
    for l in reversed(lines):
        if "Pause (PAUSE-filen" in l or "⏸ Pause" in l:
            return "Pause efter opgaven (du bad om det)"
        if "startet (pid" in l:
            break
    return None


def user_note(orch):
    """Standing instructions to the planner (.orch/USER_NOTE.txt), written from the ⚙ tab."""
    try:
        return (orch / "USER_NOTE.txt").read_text(encoding="utf-8-sig", errors="replace")[:4000]
    except OSError:
        return ""


def user_note_save(orch, text):
    """Save (or, when empty, remove) .orch/USER_NOTE.txt; kept out of the project's git."""
    text = str(text or "").strip()[:4000]
    _exclude(orch.parent, ".orch/USER_NOTE*")
    if text:
        tmp = orch / "USER_NOTE.tmp"
        tmp.write_text(text + "\n", encoding="utf-8")
        os.replace(tmp, orch / "USER_NOTE.txt")
    else:
        (orch / "USER_NOTE.txt").unlink(missing_ok=True)
    return text


def claude_worker_of(orch):
    """"claude-opus" when Claude Code does every task in this project, else ""."""
    s = read_json(orch / "settings.json") or {}
    if s.get("worker") != "claude":
        return ""
    return "claude-" + str(s.get("claude_worker_model") or "opus")


def local_worker_of(orch):
    """True when every task is done by the local model, also those the planner marked for the cloud."""
    s = read_json(orch / "settings.json") or {}
    return s.get("worker") != "claude" and s.get("cloud") in ("off", "reviews")


def ran_where(t, claude="", local=False):
    """Where a task ran, or will run: {"cloud": bool, "claude": model name or ""}. The planner's "cloud"
    mark does not count when Claude Code or the local model took the task. `claude` = claude_worker_of() and
    `local` = local_worker_of(), for tasks to come."""
    runs = t.get("runs") or []
    c = str(runs[-1].get("claude") or "") if runs else claude if t.get("status") == "pending" else ""
    cloud = t.get("worker") == "cloud"
    if cloud and runs and t.get("status") == "done":
        cloud = bool(runs[-1].get("cloud", True))
    elif cloud and local and t.get("status") == "pending":
        cloud = False
    return {"cloud": cloud and not c, "claude": c}


def task_rows(m, claude="", local=False):
    """The tasks of one milestone as the page shows them."""
    ts = m.get("tasks") or []
    return [{"id": t.get("id"), "title": t.get("title"), "status": task_status(ts, i),
             **ran_where(t, claude, local), "done_when": t.get("done_when", ""),
             "attempts": t.get("attempts") or 0, "test": t.get("test") or "",
             "files": [str(f) for f in (t.get("files") or [])][:20],
             "result": str(t.get("result") or "")[:1500],
             "started": t.get("started_at") if t.get("in_progress") else None,
             "began": t.get("started_at"), "finished": t.get("finished_at") or t.get("ended_at"),
             "usd": t.get("usd"), "fails": t.get("fails") or 0,
             "runs": [{k: r.get(k) for k in ("t0", "t1", "cloud", "claude", "ok")} for r in (t.get("runs") or [])][-12:],
             "notes": _findings(t.get("review_notes"))}
            for i, t in enumerate(ts)]


def _findings(lst):
    return [{"sev": n.get("severity", ""), "file": n.get("file", ""),
             "problem": with_scenario(n)[:900],
             "fix": str(n.get("fix") or n.get("suggestion") or "")[:400]}
            for n in (lst or []) if isinstance(n, dict)][:12]


def milestone_detail(orch, number):
    """Everything the Plan tab shows about one milestone, or None."""
    plan = read_plan(orch)
    ms, i = plan.get("milestones") or [], number - 1 - int(plan.get("offset") or 0)
    if not 0 <= i < len(ms):
        return None
    m = ms[i]
    texts = {x.get("id"): x.get("text") for x in wishes_state(orch)}
    rv = m.get("review") if isinstance(m.get("review"), dict) else None
    return {"number": number, "title": m.get("title", ""), "status": m.get("status", ""),
            "rationale": m.get("rationale", ""), "finished": m.get("finished_at"), "tasks": task_rows(m, claude_worker_of(orch), local_worker_of(orch)),
            "wishes": [{"text": str(texts[w["id"]])[:600], "planned": bool(w.get("planned")), "later": bool(w.get("later")),
                        "reason": w.get("reason") or ""}
                       for w in (m.get("wishes") or []) if isinstance(w, dict) and texts.get(w.get("id"))],
            "review": rv and {"summary": str(rv.get("summary") or "")[:3000], "findings": _findings(rv.get("findings"))},
            "score": {**m["worker_score"], "reviewed": _was_reviewed(m)} if isinstance(m.get("worker_score"), dict) else None,
            "gate": milestone_test.detail(orch, number, m)}


def _was_reviewed(m):
    import worker_score
    return worker_score.reviewed(m)


def project_state(orch):
    import finish_check, infopanel
    plan = read_plan(orch)
    run = read_json(orch / "RUN.json") or {}
    running = project_running(orch.parent)
    finished = None if running else finish_check.finished(orch, plan)
    q = read_json(orch / "QUESTION.json") if running else None
    if q and not pid_alive(q.get("pid")):
        q = None
    ms = plan.get("milestones") or []
    cur = next((m for m in ms if m.get("status") != "done"), None) or (ms[-1] if ms else None)
    claude, local = claude_worker_of(orch), local_worker_of(orch)
    tasks = task_rows(cur, claude, local) if cur else []
    spent = read_json(orch / "logs" / "cloud-spent.json") or {}
    return {
        "project": orch.parent.name,
        "pid": project_id(orch.parent),
        "running": running,
        "other_running": "" if running else next((d.name for d in others_running(orch.parent)), ""),   # locks ▶ Start
        # Why the run stopped (STOPPED.json, written by the orchestrator); empty while it runs.
        "stop_reason": None if running else stop_reason_of(orch),
        "finished": finished,     # the planner says that the goal is reached: {at, reason, planner}
        "run": {k: run.get(k) for k in ("started", "worker", "planner", "cloud_only", "no_cloud")} if running else None,
        "question": q and {"text": q.get("text", ""), "asked": q.get("asked"), "push": q.get("push") or ""},
        "question_advice": question_advice_state(orch, q),
        "pause_pending": any(orch.glob("PAUSE*")),
        "stop": read_json(orch / "STOP.json") or None,
        "tips": tips_state(orch),
        "lessons": lessons_waiting(),
        "planner_tip": planner_tip_state(orch),
        "cause": planner_tip_state(orch, "CAUSE.json"),     # 🔎 Find årsagen (find_cause.py)
        "wishes": wishes_state(orch),
        "wish_draft": planner_tip_state(orch, "WISHES_DRAFT.json"),
        "milestone": cur and {"title": cur.get("title"), "status": cur.get("status"),
                              "rationale": cur.get("rationale", ""), "tasks": tasks,
                              "number": ms.index(cur) + 1 + int(plan.get("offset") or 0),
                              "review": bool(cur.get("review")),
                              "restarts": len(cur.get("restarts") or [])},
        "milestones_done": sum(1 for m in ms if m.get("status") == "done"),
        "repair_streak": repair_streak(ms),
        "deleting": [x for x in read_json(orch / "DELETE_TASKS.json") or [] if isinstance(x, str)],
        "milestones": [{"number": i + 1 + int(plan.get("offset") or 0), "title": m.get("title"),
                        "status": m.get("status"), "tasks": len(m.get("tasks") or []),
                        **_ms_stats(m),
                        "list": [{"id": t.get("id"), "title": t.get("title"), "status": task_status(m.get("tasks") or [], ti),
                                  **ran_where(t, claude, local)} for ti, t in enumerate(m.get("tasks") or [])]}
                       for i, m in enumerate(ms)],
        "goal": str(plan.get("goal") or "")[:20000],
        "user_note": user_note(orch).strip(),
        "cloud_usd": spent.get("usd"),
        "notices": recent_notices(orch),
        "planner_busy": infopanel.planner_now(orch, running, time.time()),
        "planner_context": read_json(orch / "logs" / "planner-context.json") or None,
        "task_spent": {"id": spent.get("task_id"), "usd": spent.get("task_usd")},
        "timeout_min": _timeout_min(orch, run),
        "clock": attempt_left(orch, run, cur.get("tasks") or [], time.time()) if running and cur else None,
        "settings_pending": bool(running and run.get("settings", "") != settings_sig(orch)),
        "sky_only": sky_only(orch, run if running else {}),
        "scout": helper_on(orch, run if running else {}, "scout", "ORCH_SCOUT", "0"),
        "subagents": helper_on(orch, run if running else {}, "subagents", "ORCH_SUBAGENTS"),
        "subagents_sky": subagents_sky(orch, run if running else {}),
        "auto_cause": switch_on(orch, "auto_cause", "ORCH_AUTO_CAUSE"),
        "worker_next": worker_next(orch, run) if running else None,
        "picks": None if running else picks(orch),
        "reviewers": reviewers(orch, run if running else {}),
        "milestone_test": milestone_test.state(orch),
        "now": time.time(),
    }


def git_diff(proj, staged, limit=90000):
    """The change a question is about: staged (what would be committed) or everything since HEAD."""
    def g(*a):
        r = subprocess.run(["git", "-C", str(proj), "-c", "core.quotepath=off", *a], capture_output=True,
                           timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""
    out = g("diff", "--no-color", "--no-ext-diff", "-U2", *(["--cached"] if staged else ["HEAD"]))
    d = parse_diff(out, limit)
    d["untracked"] = [] if staged else [l for l in g("ls-files", "--others", "--exclude-standard").splitlines() if l][:50]
    return d


def parse_diff(out, limit=90000):
    files, used, cut = [], 0, False
    for part in re.split(r"(?m)^diff --git ", out)[1:]:
        head, _, body = part.partition("\n")
        m = re.match(r"a/(.*?) b/(.*)$", head)
        path = m.group(2) if m else head
        lines = body.split("\n")
        add = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
        rem = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
        hunk = "\n".join(l for l in lines if not l.startswith(("index ", "--- ", "+++ ")))
        if used + len(hunk) > limit:
            hunk, cut = hunk[:max(0, limit - used)] + "\n…", True
        used += len(hunk)
        files.append({"path": path, "add": add, "del": rem, "text": hunk,
                      "binary": "Binary files" in body[:400]})
    return {"files": files[:60], "untracked": [], "truncated": cut or len(files) > 60}


def _git(proj, *a, timeout=15):
    r = subprocess.run(["git", "-C", str(proj), "-c", "core.quotepath=off", *a], capture_output=True,
                       timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""


TASK_ID_RE = re.compile(r"^M\d+\.T\d+[a-z0-9]{0,3}\Z", re.I)


def find_task(plan, tid):
    """(milestone number, milestone, task) of the newest task with this id, or (None, None, None)."""
    ms = plan.get("milestones") or []
    for i in range(len(ms) - 1, -1, -1):
        for t in ms[i].get("tasks") or []:
            if t.get("id") == tid:
                return i + 1 + int(plan.get("offset") or 0), ms[i], t
    return None, None, None


def _context_of(prompt_file):
    """The .context.json written beside a worker prompt (who ran it, model, context size, switch)."""
    return read_json(prompt_file.with_name(prompt_file.name[:-len(".prompt.txt")] + ".context.json")) or {}


def pool_status(orch, entries):
    """The cloud pool with each model's test score and its state in the last run: nede, langsom or klar."""
    health = read_json(orch / "cloud_health.json") or {}
    now, out = time.time(), []
    slow_below = float(os.environ.get("ORCH_POOL_MIN_TPS", "8") or 8)
    for e in entries:
        h = health.get(f"{e['provider']}|{e['model']}") or {}
        score = bench_score(e["model"], BENCH_DIR / "results.jsonl")
        if h.get("down_until", 0) > now:
            state = "nede"
        elif h.get("tps") is not None and h["tps"] < slow_below:
            state = "langsom"
        else:
            state = "klar"
        out.append({"provider": e["provider"], "model": e["model"], "score": score, "state": state,
                    "tps": h.get("tps"), "err": str(h.get("err") or "")[:120],
                    "until": round(h["down_until"]) if state == "nede" else None})
    return out


def vision_info():
    """The vision models, the chosen one and why one cannot be used: a local one Ollama does not have, a cloud one without a key."""
    try:
        have = {m["name"].removesuffix(":latest") for m in _http_json("http://127.0.0.1:11434/api/tags").get("models", [])}
    except Exception:
        have = None
    cfg = cloud_config(model_provider(VISION_CLOUD))
    why = lambda m: ("" if cfg["key"] else f"{cfg['key_env']} mangler.") if m == VISION_CLOUD else \
        "Ikke hentet i Ollama." if have is not None and m not in have else ""
    return {"chosen": vision_choice(), "models": [{"name": m, "missing": why(m)} for m in VISION_MODELS]}


NOTICE_HOURS = 12


def recent_notices(orch):
    """The important messages of the last hours (orchestrator.keep_notice), newest first."""
    data = read_json(orch / "NOTICES.json")
    limit = time.time() - NOTICE_HOURS * 3600
    return [n for n in reversed(data if isinstance(data, list) else [])
            if isinstance(n, dict) and isinstance(n.get("msg"), str) and (n.get("at") or 0) > limit]


def orch_info(orch):
    """The Orchestrator and Worker-regler tabs: the worker rules as written, the user's extra rules, the learned rules
    and the latest worker prompts. model_now is the name the newest attempt's model has its learned rules under."""
    import worker_lessons
    s = read_json(orch / "settings.json") or {}
    try:
        pool = parse_cloud_pool(str(s.get("cloud_pool") or ""))
    except ValueError:
        pool = []
    files = sorted((orch / "logs").glob("*.prompt.txt"), key=lambda f: f.stat().st_mtime, reverse=True)[:40]
    prompts = []
    for f in files:
        m = re.match(r"^(.+)-(\d+)\.prompt\.txt$", f.name)
        c = _context_of(f)
        prompts.append({"name": f.name, "task": m.group(1) if m else f.name,
                        "attempt": int(m.group(2)) if m else 0,
                        "time": round(f.stat().st_mtime), "size": f.stat().st_size,
                        "worker": c.get("worker", ""), "model": c.get("model", ""),
                        "switched": bool(c.get("switched"))})
    return {"rules": WORKER_RULES, "extra": str(s.get("worker_extra_rules") or ""), "prompts": prompts,
            "timeout_min": str(s.get("worker_timeout_min") or ""), "budget_day": str(s.get("budget_day") or ""),
            "review_milestone": str(s.get("review_milestone") or ""), "review_tests": str(s.get("review_tests") or ""),
            "cloud_max": str(s.get("cloud_max") or ""), "cloud": str(s.get("cloud") or ""),
            "worker_effort": str(migrate_settings(s).get("worker_effort") or ""), "claude_escalate": str(s.get("claude_escalate") or ""),
            "pool": pool_status(orch, pool), "cloud_models": CLOUD_MODELS, "vision": vision_info(),
            "lessons": lessons_info(orch), "lessons_off": str(s.get("worker_lessons") or "") == "0",
            "lessons_max": worker_lessons.MAX_ACTIVE, "model_now": worker_lessons.family(prompts[0]["model"]) if prompts else ""}


def orch_prompt(orch, name):
    """One saved worker prompt (a file directly in logs/). None if it is not there."""
    logs = (orch / "logs").resolve()
    f = (logs / name).resolve()
    if not name.endswith(".prompt.txt") or f.parent != logs or not f.is_file():
        return None
    return {"name": name, "text": f.read_text(encoding="utf-8", errors="replace"), "context": _context_of(f)}


_POINT_BAD = re.compile(r"\b(?:FEJL|FEJLEDE|FAIL|FAILED|ERROR|USTABIL TEST|Traceback)\b|\b\w*(?:Error|Exception)\b:|[✗✘❌]|\b[1-9]\d* (?:failed|errors?)\b"
                        r"|\b(?:failures|errors)=[1-9]")
_POINT_OK = re.compile(r"\b(?:OK|PASS|PASSED)\b|\b[Bb]est(?:od|ået)\b|[✓✔✅]|\b[1-9]\d* passed\b|\.\.\. ok$")
_POINT_REPORT = re.compile(r"(?i)(?:fejl|fail).*\bfindings[\\/]\S+\.(?:txt|md)\b")   # where the test saved its report of the failure
_POINT_NOISE = re.compile(r"^(?:\+|At |i |CategoryInfo|FullyQualifiedErrorId)\s*")   # where PowerShell says an error happened


def test_points(text, passed):
    """The lines of a test's output that say what passed and what failed: {"ok": [...], "bad": [...]}. A passed test has no
    failures (it may have tried something twice). A failed one that names none gets its last lines instead."""
    ok, bad, last, shell = [], [], [], []   # shell: PowerShell's own errors, which it breaks over several lines
    part, listed = [], False   # listed: inside the indented list under a heading such as "FEJLEDE DELE:"
    for line in str(text or "").splitlines():
        listed = listed and line[:1].isspace()
        inside = listed
        line = line.strip()
        if not line or _POINT_NOISE.match(line):
            if line and part:
                shell.append(" ".join(part)[:300])
            part = []
            continue
        part.append(line)
        last.append(line[:300])
        hit = ok if passed and _POINT_OK.search(line) else None if passed else \
            bad if inside or _POINT_BAD.search(line) else ok if _POINT_OK.search(line) else bad if _POINT_REPORT.search(line) else None
        if hit is bad and not inside and re.fullmatch(r"[\w ]{1,40}:", line):   # a heading: the list says more than it does
            listed = True
            continue
        if hit is not None and line[:300] not in hit:
            hit.append(line[:300])
    if not passed and not bad:
        bad = [x for x in dict.fromkeys(shell[:3] or last[-3:]) if x not in ok]
    return {"ok": ok[-12:], "bad": bad[-8:]}


def _log_tail(f, since=0, size=64000):
    """The end of a log file, or None when it is missing or older than `since` (left by an earlier task with the same id)."""
    try:
        if f.stat().st_mtime < since - 5:
            return None
        with open(f, "rb") as fh:
            fh.seek(max(0, f.stat().st_size - size))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return None


def task_tries(orch, tid, t):
    """The task's attempts, oldest first. state: ok, bad (the test failed), back (the test passed, but the work was sent back;
    back says by whom: review, guard, empty or ""), full (an answer hit the model's ceiling and nothing was saved, so the test was
    not run), now (not over) and cut (interrupted, does not count and has no number)."""
    runs = [r for r in t.get("runs") or [] if isinstance(r, dict) and r.get("t0")]
    n = int(t.get("attempts") or 0) - (1 if t.get("in_progress") else 0) - sum("ok" in r for r in runs)
    out = []
    for i, r in enumerate(runs):
        nxt = runs[i + 1] if i + 1 < len(runs) else None
        e = {"n": None, "t0": r["t0"], "t1": r.get("t1"), "cloud": bool(r.get("cloud")), "claude": r.get("claude") or "",
             "back": "", "points": None}
        if "ok" not in r:
            e["state"] = "cut" if nxt or r.get("t1") else "now"
            out.append(e)
            continue
        n += 1
        if r.get("back") == "full":
            e.update(n=n, state="full")
            out.append(e)
            continue
        e.update(n=n, state="ok" if r["ok"] else "bad")
        if r["ok"] and (nxt or r.get("back")):
            guard = any(isinstance(g, dict) and g.get("act") == "retry" and nxt and (r.get("t1") or 0) - 5 <= (g.get("t") or 0) <= nxt["t0"] + 5
                        for g in t.get("guard") or [])
            # plans from before "back" was written only have the traces
            e.update(state="back", back=r.get("back") or ("guard" if guard else "review" if t.get("test_review_retry") else ""))
        base = orch / "logs" / f"{tid}-{n}"
        text = _log_tail(base.with_name(base.name + ".test.txt"), r["t0"])
        if not r["ok"]:   # passed once and failed when it was run again
            again = _log_tail(base.with_name(base.name + ".recheck.txt"), r["t0"])
            if again is not None:
                text = "USTABIL TEST: bestod én gang og fejlede, da den blev kørt igen\n" + again
        if text is not None:
            e["points"] = test_points(text, bool(r["ok"]))
        out.append(e)
    return out


def task_detail(orch, tid):
    """Everything about one task for the detail view: plan data, its commit's diff, the last test output."""
    plan = read_plan(orch)
    num, m, t = find_task(plan, tid)
    if t is None:
        return None
    proj = orch.parent
    # the task's commit: "M5.T8: title" (the automatic commit after a passed test)
    line = _git(proj, "log", "-1", "--format=%H%x09%ct%x09%s", "-E", "--grep", "^" + re.escape(tid) + ":")
    commit = None
    if line.strip():
        h, ct, subj = (line.strip().split("\t") + ["", ""])[:3]
        commit = {"hash": h[:10], "time": int(ct or 0), "subject": subj}
        d = parse_diff(_git(proj, "show", "--format=", "--no-color", "--no-ext-diff", "-U2", h), 120000)
        commit.update(d)
    # newest final test run: <id>-<n>.test.txt (n = attempt)
    test = None
    best = -1
    for f in (orch / "logs").glob(f"{tid}-*.test.txt"):
        mm = re.match(re.escape(tid) + r"-(\d+)\.test\.txt$", f.name)
        if mm and int(mm.group(1)) > best:
            best = int(mm.group(1))
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            test = {"attempt": best, "text": txt[-8000:], "cut": len(txt) > 8000, "time": f.stat().st_mtime}
    notes = [{"sev": n.get("severity", ""), "file": n.get("file", ""),
              "problem": with_scenario(n)[:900], "fix": str(n.get("fix") or "")[:400], "attempt": n.get("attempt")}
             for n in (t.get("review_notes") or []) if isinstance(n, dict)]
    notes = sorted(notes, key=lambda n: n["sev"] not in ("important", "major", "critical"))[:20]
    mt = m.get("tasks") or []
    return {"id": tid, "title": t.get("title", ""), "status": task_status(mt, mt.index(t)) if t in mt else t.get("status", ""), "milestone": num,
            "milestone_title": m.get("title", ""), "attempts": t.get("attempts") or 0, "fails": t.get("fails") or 0,
            **ran_where(t, claude_worker_of(orch), local_worker_of(orch)), "escalated": bool(t.get("escalated")),
            "began": t.get("started_at"), "finished": t.get("finished_at") or t.get("ended_at"),
            "usd": t.get("usd"), "runs": t.get("runs") or [], "tries": task_tries(orch, tid, t), "split_into": [str(x) for x in t.get("split_into") or []],
            "done_when": t.get("done_when", ""),
            "prompt": str(t.get("prompt") or "")[:8000], "test_cmd": t.get("test", ""), "files_planned": [str(f) for f in (t.get("files") or [])][:20],
            "result": str(t.get("result") or "")[-2500:], "notes": notes,
            "guard": [g for g in t.get("guard") or [] if isinstance(g, dict)], "commit": commit, "test": test}


# ------------------------------------------------------------ morning report
REPORT_FILE = HERE / "report.json"          # {"on": true, "at": "07:00"}
REPORT_LAST = HERE / "report-last.json"     # {"t": time of the last morning push}


def report_prefs():
    d = read_json(REPORT_FILE) or {}
    at = str(d.get("at") or "07:00")
    return {"on": bool(d.get("on", True)), "at": at if TIME_RE.match(at) else "07:00"}


def _usage_since(orch, since):
    usd = 0.0
    try:
        with open(orch / "logs" / "cloud-usage.jsonl", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                    if time.mktime(time.strptime(d["time"][:19], "%Y-%m-%dT%H:%M:%S")) >= since:
                        usd += float(d.get("usd") or 0)
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return usd


def night_report(since):
    """What happened in every project since `since`: tasks passed / failed, milestones, spend,
    errors, and whether a project waits for an answer."""
    out, tot = [], {"passed": 0, "failed": 0, "skipped": 0, "attempts": 0, "usd": 0.0, "milestones": 0,
                    "waiting": 0, "errors": 0}
    for pid, proj in projects(archived=True):   # also one that was finished and archived in the night
        orch = proj / ".orch"
        plan = read_plan(orch)
        ms = plan.get("milestones") or []
        passed, failed, mdone, attempts = [], [], [], 0
        for i, m in enumerate(ms):
            num = i + 1 + int(plan.get("offset") or 0)
            if (m.get("finished_at") or 0) >= since:
                mdone.append({"number": num, "title": m.get("title", "")})
            for t in m.get("tasks") or []:
                attempts += sum(1 for r in t.get("runs") or [] if (r.get("t0") or 0) >= since)
                end = t.get("finished_at") or t.get("ended_at") or 0
                if end < since:
                    continue
                e = {"id": t.get("id"), "title": t.get("title", ""), "attempts": t.get("attempts") or 0,
                     "fails": t.get("fails") or 0, "usd": t.get("usd"), **ran_where(t),
                     "min": round((end - (t.get("started_at") or end)) / 60)}
                if t.get("status") == "done":
                    passed.append(e)
                else:
                    e["status"] = t.get("status")
                    e["why"] = str(t.get("result") or "")[-300:]
                    failed.append(e)
        errors = []
        try:
            with open(orch / "logs" / "push-log.jsonl", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if d.get("cat") in ("error", "budget", "loop") and \
                            time.mktime(time.strptime(d["time"][:19], "%Y-%m-%dT%H:%M:%S")) >= since:
                        errors.append(str(d.get("msg") or "")[:200])
        except (OSError, KeyError, ValueError):
            pass
        st = project_state(orch)
        usd = _usage_since(orch, since)
        q = st.get("question")
        if not (passed or failed or mdone or attempts or usd or q or errors):
            continue
        cur = st.get("milestone") or {}
        out.append({"id": pid, "name": proj.name, "running": st["running"], "passed": passed, "failed": failed,
                    "milestones": mdone, "attempts": attempts, "usd": round(usd, 4), "errors": errors[-5:],
                    "question": (q or {}).get("push") or ((q or {}).get("text") or "")[:200] if q else None,
                    "now": cur and f"M{cur.get('number')} · " + (cur.get("title") or "")})
        tot["passed"] += len(passed)
        tot["failed"] += sum(1 for f in failed if f.get("status") == "failed")
        tot["skipped"] += sum(1 for f in failed if f.get("status") == "skipped")
        tot["attempts"] += attempts
        tot["usd"] += usd
        tot["milestones"] += len(mdone)
        tot["waiting"] += 1 if q else 0
        tot["errors"] += len(errors)
    tot["usd"] = round(tot["usd"], 4)
    return {"since": since, "until": time.time(), "projects": out, "total": tot}


def report_text(r):
    t = r["total"]
    bits = []
    if t["passed"]:
        bits.append(f"✅ {t['passed']} bestået")
    if t["failed"] or t["skipped"]:
        bits.append(f"❌ {t['failed'] + t['skipped']} fejlet/sprunget over")
    if t["milestones"]:
        bits.append(f"🏁 {t['milestones']} milepæl{'e' if t['milestones'] > 1 else ''} færdig")
    if t["usd"]:
        bits.append(f"💰 ${t['usd']:.2f}")
    wait = [p["name"] for p in r["projects"] if p.get("question")]
    if wait:
        bits.append("❓ " + ", ".join(wait) + " venter på dit svar")
    elif not any(p["running"] for p in r["projects"]):
        bits.append("⏹ intet kører nu")
    since = time.strftime("%H:%M", time.localtime(r["since"]))
    return f"🌅 Siden kl. {since}: " + (" · ".join(bits) if bits else "intet nyt")


def _send_ntfy(title, msg, priority=3, actions=None):
    import urllib.request
    url = _ntfy_target()
    if not url:
        return False
    server, _, topic = url.rpartition("/")
    data = {"topic": topic, "title": title, "message": msg[:400], "priority": priority, "tags": ["sunrise"]}
    web = os.environ.get("ORCH_WEB_URL") or phone_url(DEFAULT_PORT)
    if web:
        data["click"] = web
    if actions:
        data["actions"] = actions
    try:
        urllib.request.urlopen(urllib.request.Request(server + "/", data=json.dumps(data).encode(),
                                                      headers={"Content-Type": "application/json"}), timeout=10).read()
        return True
    except Exception:
        return False


def morning_check():
    """Once a day at the chosen time (within 3 hours of it): push the night's report, if anything happened.
    A marker file made with O_EXCL makes sure only one process sends it."""
    pr = report_prefs()
    if not pr["on"]:
        return
    now = time.localtime()
    h, mi = (int(x) for x in pr["at"].split(":"))
    mins = now.tm_hour * 60 + now.tm_min - (h * 60 + mi)
    if not 0 <= mins < 180:
        return
    mark = HERE / f"report-sent-{time.strftime('%Y-%m-%d')}.flag"
    try:
        fd = os.open(str(mark), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except OSError:
        return
    for old in HERE.glob("report-sent-*.flag"):
        if old != mark:
            old.unlink(missing_ok=True)
    last = float((read_json(REPORT_LAST) or {}).get("t") or 0)
    since = max(last, time.time() - 16 * 3600)
    r = night_report(since)
    try:
        REPORT_LAST.write_text(json.dumps({"t": time.time()}), encoding="utf-8")
    except OSError:
        pass
    if r["projects"]:
        _send_ntfy("Orchestrator: morgenrapport", report_text(r), 3)


def _report_loop():
    while True:
        time.sleep(60)
        try:
            morning_check()
        except Exception:
            pass


_REPORT_THREAD = globals().get("_REPORT_THREAD")   # survives the page's hot reload


def start_report_thread():
    global _REPORT_THREAD
    if _REPORT_THREAD is None or not _REPORT_THREAD.is_alive():
        _REPORT_THREAD = threading.Thread(target=lambda: _report_loop(), daemon=True, name="morningreport")
        _REPORT_THREAD.start()


# ------------------------------------------------------------ tips and the stop menu (control files in .orch)
def _exclude(proj, *patterns):
    """Keep the web page's control files out of the project's commits (.git/info/exclude)."""
    ex = Path(proj) / ".git" / "info" / "exclude"
    if not ex.parent.exists():
        return
    try:
        have = ex.read_text(encoding="utf-8") if ex.exists() else ""
        add = [x for x in patterns if x not in have]
        if add:
            with open(ex, "a", encoding="utf-8") as f:
                f.write("\n" + "\n".join(add) + "\n")
    except OSError:
        pass


def tips_state(orch):
    lst = read_json(orch / "TIPS.json")
    lst = lst if isinstance(lst, list) else []
    plan = read_plan(orch)
    out = []
    for t in lst[-8:]:
        _, _, task = find_task(plan, t.get("task") or "")
        out.append({"id": t.get("id"), "text": str(t.get("text") or "")[:1500], "at": t.get("at"),
                    "task": t.get("task"), "seen": t.get("seen"), "refused": t.get("refused"), "by": t.get("by"),
                    "task_done": bool(task) and task.get("status") in ("done", "failed", "skipped")})
    return out


def planner_tip_state(orch, name="PLANNER_TIP.json"):
    """The planner's last answer to the user: a tip, or a wish made precise (WISHES_DRAFT.json).
    A "working" one older than 15 min is reported as failed."""
    t = read_json(orch / name)
    if not isinstance(t, dict):
        return None
    if t.get("status") == "working" and time.time() - float(t.get("started") or 0) > 900:
        t = {**t, "status": "error", "error": ("Claude" if name == "CAUSE.json" else "planlæggeren") + " svarede ikke inden for 15 minutter"}
    if t.get("status") == "working":   # counted here: the phone's clock may be wrong
        t = {**t, "waited": max(0, round(time.time() - float(t.get("started") or time.time())))}
    if t.get("sent"):   # the id of the message to the worker; False once the user has taken it back
        lst = read_json(orch / "TIPS.json")
        mine = [x for x in lst if isinstance(x, dict) and x.get("id") == t["sent"]] if isinstance(lst, list) else []
        t = {**t, "sent": bool(mine), "delivered": any(x.get("seen") for x in mine)}
    return t


def running_task(orch):
    """Id of the task the project works on right now, or None."""
    if not project_running(orch.parent):
        return None
    # a skipped task can keep its in_progress mark: a finished task is never the running one
    ids = [t.get("id") for m in read_plan(orch).get("milestones") or [] for t in m.get("tasks") or []
           if t.get("in_progress") and t.get("status") not in ("done", "failed", "skipped")]
    return ids[-1] if ids else None


def tip_add(orch, text, remove=None, task=None, by=None):
    """Add a message to the worker and return its id, or remove one the worker has not seen. by="planner" or "claude": a tip the
    user has not read, so it does not outrank the task as the user's own messages do."""
    new = None
    lst = read_json(orch / "TIPS.json")
    lst = lst if isinstance(lst, list) else []
    if remove:
        lst = [t for t in lst if not (t.get("id") == remove and not t.get("seen"))]
    else:
        new = secrets.token_hex(4)
        lst.append({"id": new, "text": text, "at": time.time(), "task": running_task(orch) or task, "seen": None, **({"by": by} if by else {})})
    _exclude(orch.parent, ".orch/TIPS*", ".orch/STOP*")
    tmp = orch / "TIPS.tmp"
    tmp.write_text(json.dumps(lst[-50:], ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, orch / "TIPS.json")
    return new


def wishes_state(orch):
    lst = read_json(orch / "WISHES.json")
    lst = lst if isinstance(lst, list) else []
    return [{k: x.get(k) for k in ("id", "text", "at", "status", "milestone", "note", "done_at")} for x in lst[-40:]
            if isinstance(x, dict)]


def planner_tip_working(orch, question, check=None):
    """Write a 'working' PLANNER_TIP.json at once, before the planner subprocess has even started,
    so the previous tip and its send button disappear immediately. The subprocess overwrites this, as long as the
    file still has the id returned here: an answer to a tip that was stopped or asked for again is thrown away.
    check: the running task, when the planner is to look at the worker."""
    s = read_json(orch / "settings.json") or {}
    planner = s.get("planner") if s.get("planner") in ("claude", "deepseek", "local", "nvidia", "gemini", "opencode") else "deepseek"
    data = {"id": secrets.token_hex(4), "started": time.time(), "planner": planner, "question": question, "check": check, "status": "working"}
    try:
        tmp = orch / "PLANNER_TIP.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, orch / "PLANNER_TIP.json")
    except OSError:
        return ""
    return data["id"]


_TIP_PROCS = {}     # .orch folder -> the process that asks for its tip
_CAUSE_PROCS = {}   # the same for 🔎 Find årsagen


def planner_tip_stop(orch, name="PLANNER_TIP.json", procs=_TIP_PROCS):
    """Stop the tip that is on its way, so it no longer holds a place in the queue for the local model."""
    p = procs.pop(str(orch), None)
    if p and p.poll() is None:   # only our own process, and with what it started (Claude Code)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if (read_json(orch / name) or {}).get("status") == "working":
        (orch / name).unlink(missing_ok=True)


def find_cause_post(orch, body):
    """🔎 Find årsagen: start or stop the search, or send the message the user has read. Returns an error or None.
    "auto": the run asks by itself, after so many failures of the same part (auto_find_cause in orchestrator.py)."""
    name = "CAUSE.json"
    cur, task = planner_tip_state(orch, name) or {}, running_task(orch)
    if body.get("stop"):
        planner_tip_stop(orch, name, _CAUSE_PROCS)
        return None
    if "send" in body:
        text = " ".join(str(body.get("send") or "").split())[:1500]
        if not text:
            return "tom besked"
        if cur.get("status") != "done" or body.get("id") != cur.get("id"):
            return "Svaret er skiftet; se det nye."
        if cur.get("sent"):
            return "Beskeden er allerede sendt."
        if not task or task != cur.get("task"):
            return f"Workeren arbejder ikke længere på {cur.get('task')}, så beskeden er ikke sendt."
        sent = tip_add(orch, text)
        _write_json(orch / name, {**(read_json(orch / name) or {}), "sent": sent, "worker_message": text})
        return None
    if cur.get("status") == "working":
        return "Claude leder allerede efter årsagen. Stop det først."
    if not task:
        return "Der kører ingen opgave lige nu."
    planner_tip_stop(orch, name, _CAUSE_PROCS)   # one that was given up after 15 minutes may still be running
    _exclude(orch.parent, ".orch/CAUSE*")
    cause_id = secrets.token_hex(4)
    _write_json(orch / name, {"id": cause_id, "started": time.time(), "task": task, "status": "working",
                              "question": " ".join(str(body.get("question") or "").split())[:1000],
                              **({"auto": body["auto"]} if body.get("auto") else {})})
    try:
        ask_planner(orch, "--find-cause", ORCH_TIP_ID=cause_id)
    except OSError as e:
        planner_tip_stop(orch, name, _CAUSE_PROCS)
        return f"Claude kunne ikke startes: {e}"
    return None


def ask_planner(orch, *args, **extra_env):
    """Start `orchestrator.py tip` in the background with the project's chosen planner."""
    s = read_json(orch / "settings.json") or {}
    planner = s.get("planner") if s.get("planner") in ("claude", "deepseek", "local", "nvidia", "gemini", "opencode") else "deepseek"
    # ORCH_CHILD makes the child read the project's settings, as a run does.
    env = {**os.environ, "ORCH_CHILD": "1", "PYTHONIOENCODING": "utf-8", **extra_env}
    script = str(Path(__file__).resolve().with_name("orchestrator.py"))
    p = subprocess.Popen([_python_console(), script, "tip", str(orch.parent), "--planner", planner, *args],
                     cwd=str(orch.parent), env=env, close_fds=True,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # the page runs without a console: no window pops up
    if not args:   # a tip; the other questions have a file of their own
        _TIP_PROCS[str(orch)] = p
    elif args[0] == "--find-cause":
        _CAUSE_PROCS[str(orch)] = p
    return planner


def info_panel(orch):
    """Ruderne »Lige nu« og »Det store billede«. Planneren bedes om en ny forklaring, når infopanel.due() siger det."""
    import infopanel
    state = project_state(orch)
    f = infopanel.facts(orch, state)
    with _WISH_LOCK:
        info = infopanel.load(orch)
        planner = (read_json(orch / "settings.json") or {}).get("planner")
        # En lokal planner ville tage grafikkortet fra workeren, så længe projektet kører.
        if not (planner == "local" and state["running"]) and infopanel.due(info, f, time.time()):
            _exclude(orch.parent, ".orch/INFO*")
            info = {**{k: v for k, v in info.items() if k != "error"}, "working": time.time()}
            infopanel.save(orch, info)
            try:
                ask_planner(orch, "--info-panel")
            except OSError as e:
                info = {**info, "working": None, "error": str(e)[:200], "tried": time.time()}
                infopanel.save(orch, info)
    return {**infopanel.view(info, f), "busy": infopanel.busy(orch, state)}


def wish_draft(orch, body):
    """Ask the planner to make a wish precise, or drop the last proposal. Returns an error or None."""
    f = orch / "WISHES_DRAFT.json"
    with _WISH_LOCK:
        if body.get("drop"):
            f.unlink(missing_ok=True)   # an answer still on its way is thrown away
            return None
        cur = planner_tip_state(orch, f.name)
        if cur and cur.get("status") == "working":
            return "Planlæggeren arbejder allerede på et ønske."
        text = " ".join(str(body.get("text") or "").split())[:2000]
        if not text:
            return "tomt ønske"
        _exclude(orch.parent, ".orch/WISHES*")
        s = read_json(orch / "settings.json") or {}
        tmp = orch / "WISHES_DRAFT.tmp"
        tmp.write_text(json.dumps({"id": secrets.token_hex(4), "status": "working", "started": time.time(), "text": text,
                                   "planner": s.get("planner") or "deepseek", "wish_id": str(body.get("id") or "")[:16]},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, f)
        try:
            ask_planner(orch, "--wish-draft")
        except OSError as e:
            f.unlink(missing_ok=True)
            return f"planlæggeren kunne ikke startes: {e}"
    return None


def question_advice_state(orch, q):
    """The planner's recommendation for the waiting question `q`; None if it belongs to an older one."""
    a = planner_tip_state(orch, "QUESTION_ADVICE.json") if q else None
    return a if a and a.get("asked") == q.get("asked") else None


def question_advice(orch, body):
    """Send the waiting question to the planner for a recommendation. Returns an error or None."""
    with _WISH_LOCK:
        q = project_state(orch)["question"]
        if not q:
            return "Orchestratoren venter ikke på et svar lige nu."
        if body.get("asked") and body["asked"] != q.get("asked"):
            return "Spørgsmålet er skiftet; se det nye."
        cur = question_advice_state(orch, q)
        if cur and cur.get("status") == "working":
            return "Planlæggeren arbejder allerede på en anbefaling."
        _exclude(orch.parent, ".orch/QUESTION*")
        s = read_json(orch / "settings.json") or {}
        f, tmp = orch / "QUESTION_ADVICE.json", orch / "QUESTION_ADVICE.tmp"
        tmp.write_text(json.dumps({"id": secrets.token_hex(4), "status": "working", "started": time.time(),
                                   "asked": q.get("asked"), "planner": s.get("planner") or "deepseek",
                                   "note": " ".join(str(body.get("note") or "").split())[:1000]},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, f)
        try:
            ask_planner(orch, "--question-advice")
        except OSError as e:
            f.unlink(missing_ok=True)
            return f"planlæggeren kunne ikke startes: {e}"
    return None


def wish_edit(orch, body):
    """Add a wish, or change/remove/retry one that has not been planned yet. Returns an error or None."""
    with _WISH_LOCK:
        lst = read_json(orch / "WISHES.json")
        lst = lst if isinstance(lst, list) else []
        wid, text = str(body.get("id") or "")[:16], " ".join(str(body.get("text") or "").split())[:2000]
        act = str(body.get("action") or "add")
        if act == "add":
            if not text:
                return "tomt ønske"
            lst.append({"id": secrets.token_hex(4), "text": text, "at": time.time(), "status": "waiting"})
        else:
            x = next((x for x in lst if x.get("id") == wid), None)
            if x is None:
                return "ønsket findes ikke"
            if act == "remove":
                if x.get("status") == "planned":
                    return "ønsket er planlagt og kan ikke slettes nu"
                lst.remove(x)
            elif act in ("edit", "retry"):
                if x.get("status") not in ("waiting", "deferred"):
                    return "kun ventende eller udsatte ønsker kan rettes"
                if act == "edit":
                    if not text:
                        return "tomt ønske"
                    x["text"] = text
                x.update(status="waiting", note="")
                x.pop("postponed", None)
            else:
                return "ukendt handling"
        _exclude(orch.parent, ".orch/WISHES*")
        tmp = orch / "WISHES.tmp"
        tmp.write_text(json.dumps(lst[-200:], ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, orch / "WISHES.json")
    return None


_WISH_LOCK = threading.Lock()


def stop_set(orch, mode, at=""):
    """mode: task (the old pause file), milestone, time (at = "HH:MM", next time that comes), cancel."""
    for pth in list(orch.glob("PAUSE*")) + [orch / "STOP.json"]:
        if mode in ("cancel", "milestone", "time") or pth.name == "STOP.json":
            pth.unlink(missing_ok=True)
    if mode == "task":
        (orch / "PAUSE").write_text("", encoding="utf-8")
    elif mode in ("milestone", "time"):
        d = {"mode": mode, "set": time.time()}
        if mode == "time":
            if not TIME_RE.match(at):
                return "Tid skal skrives som TT:MM"
            h, mi = (int(x) for x in at.split(":"))
            lt = time.localtime()
            until = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, 0, 0, 0, -1))
            if until <= time.time():
                until += 86400
            d.update(at=at, until=until)
        _exclude(orch.parent, ".orch/TIPS*", ".orch/STOP*")
        (orch / "STOP.json").write_text(json.dumps(d), encoding="utf-8")
    return None


def newest_live(logs):
    """The live file written to last. The folder listing already has the times, so only the newest few
    are looked up one by one (the listing can lag for a file that is still open)."""
    try:
        with os.scandir(logs) as it:
            files = sorted(((e.stat().st_mtime, e.path) for e in it if e.name.endswith(".live.txt")), reverse=True)[:8]
        return max((Path(p) for _, p in files), key=lambda f: f.stat().st_mtime, default=None)
    except OSError:
        return None


# ---------------------------------------------------------------- settings (⚙ tab)
# Saved to .orch/settings.json; the orchestrator restarts between tasks when it changes.
# "" always means "default" (the run's own flags / environment).
MODEL_RE = re.compile(r"^[\w.:/@-]{1,120}\Z")
SETTINGS_SPEC = {   # key: (kind, choices or (min, max))
    "planner": ("choice", ["", "deepseek", "claude", "local", "nvidia", "gemini", "opencode"]),
    "nvidia_planner_model": ("model", None), "gemini_planner_model": ("model", None), "opencode_planner_model": ("model", None),
    "claude_model": ("choice", ["", "opus", "sonnet", "haiku"]),
    "planner_effort": ("choice", ["", "off", "low", "medium", "high", "max"]),   # a model without the level gets the nearest
    "claude_escalate": ("choice", ["", "0", "2", "3", "4", "5"]),
    "worker": ("choice", ["", "dsh", "claude", "antigravity"]),
    "claude_worker_model": ("choice", ["", "opus", "haiku"]),   # with worker = claude; "" = opus
    "agy_model": ("choice", ["", *(m for m, _ in AGY_MODELS)]),   # with worker = antigravity; "" = AGY_DEFAULT_MODEL
    "cloud": ("choice", ["", "auto", "reviews", "off", "only"]),   # "reviews": the worker is local, cloud models review
    "cloud_provider": ("choice", ["", "deepseek", "nvidia", "gemini", "opencode"]),
    "dsh_model": ("model", None), "local_model": ("model", None),
    "deepseek_model": ("model", None), "cloud_model": ("model", None),
    "worker_effort": ("choice", ["", "off", "low", "medium", "high", "max"]),
    "cloud_max": ("int", (0, 50)),
    "review_milestone": ("choice", ["", "1", "0"]), "review_tests": ("choice", ["", "1", "0"]),
    "review_reports": ("choice", ["", "1", "0"]),   # analysis reports against the code (report_review.py)
    "craft_anything": ("choice", ["", "1", "0"]),   # reading tools for programs (craft_proxy.py)
    "scout": ("choice", ["", "1", "0"]),   # the helper before a big task (scout.py)
    "subagents": ("choice", ["", "1", "cloud", "0"]),   # the helpers the worker sends out itself; cloud: a local worker's run in the cloud
    "auto_cause": ("choice", ["", "1", "0"]),   # Claude looks for the cause by itself after three equal failures
    "test_reviewer": ("choice", ["", "deepseek", "claude", "nvidia", "gemini", "opencode", "local"]),   # who reviews the tests
    "test_review_nvidia_model": ("model", None), "test_review_gemini_model": ("model", None), "test_review_opencode_model": ("model", None),
    "test_review_local_model": ("model", None), "test_review_claude_model": ("choice", ["", "opus", "sonnet", "haiku"]),
    "test_review_deepseek_model": ("model", None),   # "" = the same DeepSeek model as the planner's
    # who does the other reviews: "provider" or "provider:model", or one of the words given here
    "milestone_reviewer": ("reviewer", ()), "guard_judge": ("reviewer", ()),
    "fail_reviewer": ("reviewer", ("off",)),   # not a local model: the worker's own is on the graphics card meanwhile
    "worker_score": ("reviewer", ("0",)),   # who grades the worker after a milestone
    "fail_reviewer_was": ("reviewer", ()), "worker_score_was": ("reviewer", ()),   # the model to go back to when a right-click turns it on again
    "worker_lessons": ("choice", ["", "1", "0"]),   # rules learned from the worker's weaknesses (worker_lessons.py)
    "guard_auto": ("choice", ["", "1", "0"]),   # a judge settles the clear cases the cheat guard stops
    "worker_timeout_min": ("int", (5, 600)), "notify_hours": ("num", (0, 48)),
    "budget_day": ("num", (0, 1000)),
    "worker_extra_rules": ("text", 4000),   # own rules added to every worker prompt (Worker-regler tab)
    "cloud_pool": ("text", 4000),           # cloud models the orchestrator picks from per task (Orchestrator tab)
    "finish_judge": ("reviewer", ("off",)),   # who holds the goal up against the project in the Færdig-tjek (finish_check.py)
}
_DS_CACHE = {"t": 0, "ids": []}


def _ms_stats(m):
    """Time, attempts and cost of one milestone, for the timeline on the Plan tab."""
    ts = m.get("tasks") or []
    work = sum(max(0, (r.get("t1") or 0) - (r.get("t0") or 0)) for t in ts for r in (t.get("runs") or []) if r.get("t1"))
    return {"work": round(work), "attempts": sum(int(t.get("attempts") or 0) for t in ts),
            "usd": round(sum(float(t.get("usd") or 0) for t in ts), 4),
            "failed": sum(1 for t in ts if t.get("status") in ("failed", "skipped")),
            "repair": repair_share(m)}


def sky_only(orch, run):
    """For the "kun sky" switch in the header: is it on, as saved (else as this run was started)? None = no switch,
    because Claude does the tasks."""
    s = migrate_settings(read_json(orch / "settings.json") or {})
    if (s.get("worker") or run.get("worker")) == "claude":
        return None
    return s["cloud"] == "only" if s.get("cloud") else bool(run.get("cloud_only"))


def switch_on(orch, key, env, default="1"):
    return str((read_json(orch / "settings.json") or {}).get(key) or os.environ.get(env, default)) != "0"


def subagents_sky(orch, run):
    """Is "Sky" chosen for the worker's subagents? "on", or "off" while the cloud is off, so they stay on the PC. None = not chosen."""
    s = migrate_settings(read_json(orch / "settings.json") or {})
    if (s.get("subagents") or os.environ.get("ORCH_SUBAGENTS")) != "cloud":
        return None
    return "off" if (s["cloud"] == "off" if s.get("cloud") else run.get("no_cloud")) else "on"


def helper_on(orch, run, key, env, default="1"):
    """For a switch on the Crew tab: "scout" or "subagents". None = no switch: only dsh as worker has them."""
    s = read_json(orch / "settings.json") or {}
    if (s.get("worker") or run.get("worker") or "dsh") != "dsh":
        return None
    return switch_on(orch, key, env, default)


def reviewers(orch, run):
    """Who checks the work, for the lines at the left of the header: [{key, who, model}]. `who` is a provider, "off",
    "calc" (a calculated score) or "you". A running project shows what it runs with; a line whose reviewer has been
    changed since also has `next`: {who, model}."""
    saved = migrate_settings(read_json(orch / "settings.json") or {})
    picked = run.get("picked")
    if not isinstance(picked, dict):
        return _reviewers(saved, run)
    now = _reviewers(picked, run)
    args = {**run, **{k: saved[k] for k in ("planner", "worker") if saved.get(k)}}   # the choices win over the run's arguments
    if saved.get("cloud"):
        args["no_cloud"] = saved["cloud"] == "off"
    for r, n in zip(now, _reviewers(saved, args)):
        if (r["who"], r["model"]) != (n["who"], n["model"]):
            r["next"] = {"who": n["who"], "model": n["model"]}
    return now


def _reviewers(s, run):
    """The choices are made as in start_test_reviewer(), start_role_reviewers(), score_judges() and guard_judges()
    in orchestrator.py."""
    get = lambda k, default="": str(s.get(k) or default)
    no_cloud = bool(run["no_cloud"]) if "no_cloud" in run else get("cloud") == "off"
    planner, worker = run.get("planner") or get("planner", "deepseek"), run.get("worker") or get("worker", "dsh")
    models = {"deepseek": get("deepseek_model", "deepseek-flash"), "claude": "claude-" + get("claude_model", "opus"),
              **{p: CLOUD_PRESETS[p]["model"] for p in FREE_PROVIDERS},
              "local": get("local_model", "qwen4-35b-64k")}
    off = ("off", "")
    tests, milestones = get("review_tests", "1") != "0", get("review_milestone", "1") != "0"
    deepseek = ("deepseek", models["deepseek"])
    reviewer = deepseek if not no_cloud and (tests or milestones or get("review_reports") == "1") else off

    def chosen(key, standard, claude_ok=False):
        """The model chosen for one job, or the standard when none is, or when it needs the cloud and that is off."""
        who, _, model = get(key).partition(":")
        if who == "off":
            return off
        if not who or (no_cloud and who != "local" and not (who == "claude" and claude_ok)):
            return standard
        return (who, "claude-" + (model or "sonnet") if who == "claude" else model or models[who])
    who = get("test_reviewer", "deepseek")
    test = off if not tests else off if no_cloud and who != "local" else \
        ("claude", "claude-" + get("test_review_claude_model", "sonnet")) if who == "claude" else \
        reviewer if reviewer == off and who == "deepseek" else (who, get(f"test_review_{who}_model", models[who]))
    grade = get("worker_score", "claude")
    asks = planner != "local" or worker == "claude" or not no_cloud
    plain = reviewer if reviewer != off else ("calc", "")
    score = off if grade == "0" else plain if grade == "deepseek" or (not asks and not grade.startswith("local")) else \
        chosen("worker_score", plain if ":" in grade else ("claude", "claude-sonnet"), True)
    judge = "claude" if planner == "local" else planner
    guard = ("you", "") if get("guard_auto") == "0" else chosen("guard_judge",
        (judge, get(f"{judge}_planner_model", models.get(judge, "")) if judge in FREE_PROVIDERS else models.get(judge, "")), True)
    return [{"key": k, "who": w, "model": m} for k, (w, m) in
            (("test", test), ("milestone", chosen("milestone_reviewer", reviewer) if milestones else off),
             ("fail", chosen("fail_reviewer", reviewer)), ("worker", score), ("guard", guard))]


WORKER_KEYS = ("worker", "cloud", "cloud_provider", "cloud_model", "dsh_model", "claude_worker_model", "agy_model")


def worker_next(orch, run):
    """The worker choice saved since the run started: {changed: [keys], and the saved values}; None if the same."""
    then = run.get("picked")
    if not isinstance(then, dict):
        return None
    now = read_json(orch / "settings.json") or {}
    changed = [k for k in WORKER_KEYS if str(now.get(k) or "") != str(then.get(k) or "")]
    return {"changed": changed, **{k: str(now.get(k) or "") for k in WORKER_KEYS}} if changed else None


PICK_KEYS = WORKER_KEYS + ("planner", "local_model", "claude_model", "deepseek_model", "nvidia_planner_model",
                           "gemini_planner_model", "opencode_planner_model")


def picks(orch):
    """Planner and worker as saved, for the two buttons in the header of a stopped project."""
    s = migrate_settings(read_json(orch / "settings.json") or {})
    return {"settings": {k: s[k] for k in PICK_KEYS if s.get(k)}, "dsh_default": _dsh_models()[1]}


def settings_sig(orch):
    import hashlib
    try:
        return hashlib.sha256((orch / "settings.json").read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def clean_settings(body):
    """Validate what the page sent; returns (settings, error)."""
    out = {}
    for k, (kind, arg) in SETTINGS_SPEC.items():
        v = body.get(k, "")
        v = "" if v is None else str(v).strip()
        if v == "":
            continue
        if kind == "choice" and v not in arg:
            return None, f"ugyldig værdi for {k}"
        if kind == "reviewer" and v not in arg:
            who, _, model = v.partition(":")
            if who not in ("deepseek", "claude", *FREE_PROVIDERS, *(() if k == "fail_reviewer" else ("local",))) or \
                    (":" in v and not MODEL_RE.match(model)) or (who == "claude" and model not in ("", "opus", "sonnet", "haiku")):
                return None, f"ugyldig værdi for {k}"
        if kind == "text" and len(v) > arg:
            return None, f"{k} er for lang (højst {arg} tegn)"
        if k == "cloud_pool":
            try:
                parse_cloud_pool(v)
            except ValueError as e:
                return None, f"cloud_pool: {e}"
        if kind == "model" and not MODEL_RE.match(v):
            return None, f"ugyldigt modelnavn for {k}"
        if kind in ("int", "num"):
            try:
                n = int(v) if kind == "int" else float(v)
            except ValueError:
                return None, f"{k} skal være et tal"
            if not arg[0] <= n <= arg[1]:
                return None, f"{k} skal være mellem {arg[0]} og {arg[1]}"
            v = str(n)
        out[k] = v
    return out, None


def _http_json(url, headers=None, timeout=4):
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as r:
        return json.loads(r.read())


def _user_key(name):
    key = os.environ.get(name, "")
    if not key and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                key = winreg.QueryValueEx(h, name)[0]
        except OSError:
            pass
    return key


def _ds_key():
    return _user_key("DEEPSEEK_API_KEY")


def go_usage():
    """How much of the OpenCode Go subscription is used, in percent: {"h5", "week", "month"}, and "full" when a limit is
    reached. None without a key or an answer."""
    key = _user_key("OPENCODE_GO_API_KEY").strip()
    if not key:
        return None
    try:
        u = _http_json("https://opencode.ai/inference/go/v1/usage", {"Authorization": f"Bearer {key}", **provider_headers("opencode")}, 6)["usage"]
        parts = {"h5": u["rolling"], "week": u["weekly"], "month": u["monthly"]}
        return {**{k: round(float(v["percent"])) for k, v in parts.items()}, "full": any(v.get("status") != "ok" for v in parts.values())}
    except Exception:
        return None


_SYS = {"t": 0, "v": None, "bt": 0, "bal": None, "go": None}
_SHOW = {}            # model name -> architecture facts from Ollama /api/show
_WARM = {}            # model name -> {"state": loading|ok|error, "t": time, "act": warm|free}
_MEM_FILE = Path(__file__).with_name("model-mem.json")   # sizes Ollama reported for loaded models


def _http_post(url, body, timeout=10):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def _kv_bytes():
    t = os.environ.get("OLLAMA_KV_CACHE_TYPE", "")
    if not t and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                t = winreg.QueryValueEx(h, "OLLAMA_KV_CACHE_TYPE")[0]
        except OSError:
            pass
    return {"q8_0": 1.07, "q4_0": 0.57}.get(t.strip().lower(), 2.0)


def _model_facts(name):
    if name in _SHOW:
        return _SHOW[name]
    f = {}
    try:
        d = _http_post("http://127.0.0.1:11434/api/show", {"model": name}, 6)
        mi, arch = d.get("model_info") or {}, (d.get("model_info") or {}).get("general.architecture", "")
        g = lambda k: mi.get(f"{arch}.{k}")
        one = lambda v: max(v) if isinstance(v, list) and v else v
        layers, heads = one(g("block_count")) or 0, one(g("attention.head_count")) or 1
        kvh = one(g("attention.head_count_kv")) or heads
        kl = one(g("attention.key_length")) or ((one(g("embedding_length")) or 0) // max(1, heads))
        vl = one(g("attention.value_length")) or kl
        iv = one(g("full_attention_interval"))
        full = -(-layers // iv) if iv else layers   # hybrid models keep a KV cache in every n-th layer only
        m = re.search(r"num_ctx\s+(\d+)", d.get("parameters") or "")
        ctx = int(m.group(1)) if m else 4096
        lab = mi.get("general.size_label") or ""
        act = (re.search(r"-A(\d+(?:\.\d+)?B)", lab) or [None, ""])[1]
        fam = " ".join((d.get("details") or {}).get("families") or []) + " " + arch
        f = {"ctx": ctx, "kv_gb": ctx * full * kvh * (kl + vl) * _kv_bytes() / 1e9,
             "moe": bool(act) or "moe" in fam.lower() or bool(g("expert_count")), "active": act}
        levels, std = ollama_think_levels(d)
        f["think"] = {"levels": list(levels), "std": std}
    except Exception:
        pass
    _SHOW[name] = f
    return f


def _measured():
    try:
        return json.loads(_MEM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def model_fit(tags, vram_gb):
    """For each Ollama model: estimated memory (measured if it has been loaded) and how much fits on the GPU."""
    meas, out = _measured(), {}
    budget = max(0.0, vram_gb - 0.7) if vram_gb else 0   # Windows and the desktop keep some VRAM
    # Ollama never fills the whole budget with weights (buffers, KV cache): learn how much from a measured model
    cal = [x["vram"] / budget for x in meas.values() if budget and x.get("vram") and x["vram"] < x["gb"] * 0.95]
    eff = budget * min(0.9, max(0.6, sum(cal) / len(cal))) if cal else budget * 0.85
    for m in tags:
        n, gbs = m["name"], (m.get("size") or 0) / 1e9
        f = _model_facts(n)
        mm = meas.get(n)
        est = mm["gb"] if mm else gbs + f.get("kv_gb", 0) + 0.6
        if mm and mm.get("vram") is not None:
            gpu = round(min(100, mm["vram"] / mm["gb"] * 100))
        else:
            gpu = round(min(100, eff / est * 100)) if eff and est else None
        out[n] = {"est": round(est, 1), "measured": bool(mm), "moe": f.get("moe", False),
                  "active": f.get("active", ""), "ctx": f.get("ctx"), "gpu": gpu}
    return out


# ---------------------------------------------------------------- model test (bench.py)
BENCH_DIR = Path(__file__).resolve().with_name("bench")
_BENCH_BIG = ("plan", "result", "test_tail", "checks")


_BENCH_LOCK = threading.RLock()   # the queue loop calls bench_stop while it holds the lock


SPEED_LOG = BENCH_DIR / "speed.log"


def speed_error(why):
    """Why a speed test run failed, in plain words."""
    w = str(why or "")
    if re.search(r"timed? ?out", w, re.I):
        return "Svarer ikke (ventede 90 sekunder)"
    if "DEGRADED" in w or re.search(r"Error 5\d\d", w):
        return "Nede eller overbelastet hos udbyderen lige nu"
    if re.search(r"Error 40[13]\b", w):
        return "API-nøglen mangler eller bliver afvist"
    if re.search(r"Error 404\b", w):
        return "Kan ikke bruges med din konto (404)"
    if re.search(r"Error 429\b", w):
        return "For mange kald lige nu (429). Prøv igen om lidt"
    return w[:160] or "Ukendt fejl"


def speed_latest(rows):
    """One model's newest test, what it usually does (up to 20 good runs before that test) and its days."""
    start = max((i for i, r in enumerate(rows) if r.get("run") == 1), default=0)
    avg = lambda rs, k: round(sum(r.get(k) or 0 for r in rs) / len(rs), 1) if rs else None
    good = lambda rs: [r for r in rs if r.get("tps")]
    now, before = rows[start:], good(rows[:start])[-20:]
    days = {}
    for r in rows:
        days.setdefault(str(r.get("time") or "")[:10], []).append(r)
    err = next((r["error"] for r in reversed(now) if r.get("error")), None)
    return {"now": {"time": now[-1].get("time"), "tps": avg(good(now), "tps"), "t_first": avg(good(now), "t_first"),
                    "runs": [r.get("tps") for r in now], "error": speed_error(err) if err else None},
            "usual": avg(before, "tps"),
            "days": [{"day": d, "tps": avg(good(rs), "tps"), "runs": len(good(rs))} for d, rs in sorted(days.items())[-7:]]}


def speed_info():
    """The speed test's state, its log tail and the average tok/s per model (last 20 runs each)."""
    st = read_json(BENCH_DIR / "speed_status.json") or {}
    running = bool(st.get("pid")) and pid_alive(st.get("pid"))
    try:
        log = SPEED_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    except OSError:
        log = []
    by = {}
    try:
        for line in (BENCH_DIR / "speed_results.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            by.setdefault(r.get("model"), []).append(r)
    except OSError:
        pass
    res = []
    for m, rows in by.items():
        latest = speed_latest(rows)
        rows = rows[-20:]
        ok = [r for r in rows if r.get("tps")]
        res.append({"model": m, "provider": rows[-1].get("provider"), "last": rows[-1].get("time"),
                    "runs": len(ok), "errors": len(rows) - len(ok),
                    "tps": round(sum(r["tps"] for r in ok) / len(ok), 1) if ok else None,
                    "t_first": round(sum(r.get("t_first") or 0 for r in ok) / len(ok), 1) if ok else None, **latest})
    res.sort(key=lambda x: -(x["tps"] or 0))
    return {"running": running, "runs": st.get("runs"), "started": st.get("started"), "models": st.get("models"), "log": log, "results": res}


def speed_start(body):
    st = read_json(BENCH_DIR / "speed_status.json") or {}
    if st.get("pid") and pid_alive(st.get("pid")):
        return 409, "Hastighedstesten kører allerede"
    cloud = ["deepseek-flash"] + [m for p in FREE_PROVIDERS for m in CLOUD_MODELS[p]] + [slug for slug, _ in AGY_SPEED]
    models = [m for m in (body.get("models") or []) if m in cloud]
    local = str(body.get("local") or "")
    if local and not re.fullmatch(r"[\w.:/@-]{1,120}", local):
        return 400, "ukendt lokal model"
    if not models and not local:
        return 400, "Vælg mindst én model"
    runs = min(max(int(body.get("runs") or 3), 1), 5)
    cmd = [_python_console(), str(Path(__file__).resolve().with_name("speed_test.py")), "--runs", str(runs),
           "--models", ",".join(models) if models else "none"]
    if local:
        cmd += ["--local", "--local-model", local]
    BENCH_DIR.mkdir(exist_ok=True)
    out = open(SPEED_LOG, "w", encoding="utf-8")
    p = subprocess.Popen(cmd, cwd=str(BENCH_DIR.parent), env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    out.close()
    (BENCH_DIR / "speed_status.json").write_text(json.dumps({"pid": p.pid, "started": time.time(),
                                                              "models": models + ([local] if local else []),
                                                              "runs": runs}), encoding="utf-8")
    return 200, "Hastighedstesten er startet"


def speed_stop():
    st = read_json(BENCH_DIR / "speed_status.json") or {}
    pid = st.get("pid")
    if pid and pid_alive(pid):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        with open(SPEED_LOG, "a", encoding="utf-8") as f:
            f.write("\n⏹ Stoppet fra websiden\n")
    return 200, "Hastighedstesten er stoppet"


def task_status(tasks, i):
    """A task's status for the page. A failed task that the orchestrator split into smaller tasks
    (flag "split_into", or the next task's id is its id plus a letter, M35.T1 -> M35.T1a) is shown
    as "split": it was replaced, not given up."""
    t = tasks[i]
    st = t.get("status")
    if st == "failed":
        nxt = tasks[i + 1].get("id", "") if i + 1 < len(tasks) else ""
        tid = str(t.get("id", ""))
        if t.get("split_into") or (tid and re.fullmatch(re.escape(tid) + r"[a-z]", str(nxt))):
            return "split"
    return st


def _file_tail(f, limit):
    """The last `limit` bytes of a text file, decoded."""
    with open(f, "rb") as fh:
        size = f.stat().st_size
        fh.seek(max(0, size - limit))
        return fh.read().decode("utf-8", errors="replace")


def bench_live(run_id, limit=60000):
    """The model's live output and reasoning for the case that is running now: the newest
    *.live.txt in the test run's projects. While the model is still reading the prompt, the
    newest file holds only its header, so the end of the previous case is shown above it."""
    try:
        files = sorted((BENCH_DIR / "runs" / run_id).glob("*/.orch/logs/*.live.txt"), key=lambda x: x.stat().st_mtime)
    except OSError:
        return None
    if not files:
        return None
    newest = files[-1]
    try:
        text = _file_tail(newest, limit)
        # only the call header so far (worker) or the first line (planner): no words yet
        waiting = text.rstrip().endswith("=====") and "===== slut:" not in text[-200:] \
            or (text.startswith("Live: ") and len(text.strip().splitlines()) == 1)
        name = newest.parent.parent.parent.name + " · " + newest.name
        if waiting and len(files) > 1:
            prev = files[-2]
            text = (_file_tail(prev, limit // 2).rstrip() + "\n\n──── ny opgave: " + name + " ────\n" + text)
    except OSError:
        return None
    return {"name": name, "text": text, "waiting": waiting,
            "age": round(time.time() - newest.stat().st_mtime)}


def fix_old_speed(e):
    """Worker results from before speed_v 2: tok/s included waiting and tools (marked tps_old), and
    for local models it was wrong from the second task or attempt on, so there it is hidden."""
    if e.get("type") == "worker" and e.get("speed_v") != 2 and e.get("tps") is not None:
        if e["tps"] <= 0 or (e.get("kind") == "local" and (e.get("case") not in ("W1", "W4") or e.get("attempts") != 1)):
            e["tps"] = e["tokens"] = None
        else:
            e["tps_old"] = True
    return e


def bench_info():
    """Status of a running model test and all results (without the big fields)."""
    st = read_json(BENCH_DIR / "status.json") or {}
    if st.get("running") and not pid_alive(st.get("pid")):
        st.update(running=False, phase="stoppet (processen er væk)")
    log, live = [], None
    if st.get("run"):
        try:
            # the "python … orchestrator.py live" hint is not needed here: the live text is shown below
            log = [l for l in (BENCH_DIR / "runs" / st["run"] / "bench.log").read_text(encoding="utf-8", errors="replace").splitlines()
                   if "orchestrator.py live" not in l and "Følg modellen i et andet vindue" not in l][-8:]
        except OSError:
            pass
        if st.get("running"):
            live = bench_live(st["run"])
    res = []
    try:
        for line in (BENCH_DIR / "results.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            fix_old_speed(e)
            j = e.get("judge") or {}
            res.append({k: v for k, v in e.items() if k not in _BENCH_BIG and k != "judge"} |
                       ({"judge_total": j.get("total"), "judge_scores": j.get("scores"), "comment": j.get("comment")} if j else {}))
    except OSError:
        pass
    return {"status": st, "log": log, "live": live, "results": res, "queue": queue_read()}


def bench_detail(eid):
    try:
        for line in (BENCH_DIR / "results.jsonl").read_text(encoding="utf-8").splitlines():
            if f'"id": "{eid}"' in line:
                return json.loads(line)
    except (OSError, ValueError):
        pass
    return None


def bench_ids(typ, cases):
    import bench_cases
    return [c["id"] for c in bench_cases.pick(typ, cases)]


def bench_cases_of(typ, cases):
    """Which tasks a test runs (bench_cases.pick): a set, or one task by its id. Only the worker has two sets."""
    if cases and bench_ids(typ, cases) == [cases]:
        return cases
    return cases if cases == "full" or typ == "worker" and cases in ("easy", "both") else "full" if cases in ("easy", "both") else "quick"


def bench_start(body):
    """Start bench.py in the background. Returns (http code, message)."""
    typ, kind = str(body.get("type") or ""), str(body.get("kind") or "")
    model, cases = str(body.get("model") or "")[:120], bench_cases_of(typ, body.get("cases"))
    if typ not in ("planner", "worker") or kind not in (("local", "deepseek", "claude", *FREE_PROVIDERS) if typ == "planner" else ("local", "cloud", *FREE_PROVIDERS)):
        return 400, "ukendt testtype"
    if kind == "local" and strata_server.is_strata(model):
        if model not in strata_server.installed():
            return 400, "Strata eller dens model er ikke hentet på denne pc"
    elif kind == "local":
        try:
            names = [m["name"] for m in _http_json("http://127.0.0.1:11434/api/tags").get("models", [])]
        except Exception:
            return 503, "Ollama svarer ikke"
        if model not in names and model + ":latest" not in names:
            return 400, "ukendt model"
    elif kind == "deepseek" and model and not re.fullmatch(r"[\w.-]{1,60}", model):
        return 400, "ugyldigt modelnavn"
    elif kind in FREE_PROVIDERS:
        if model not in CLOUD_MODELS[kind]:
            return 400, f"ukendt {CLOUD_PRESETS[kind]['label']}-model"
    elif kind == "claude":
        if model not in ("", "opus", "sonnet", "haiku"):
            return 400, "ukendt Claude-model"
    elif kind != "deepseek":
        model = ""
    st = read_json(BENCH_DIR / "status.json") or {}
    if st.get("running") and pid_alive(st.get("pid")):
        return 409, "Der kører allerede en modeltest"
    cmd = [_python_console(), str(Path(__file__).resolve().with_name("bench.py")), typ, "--kind", kind, "--cases", cases]
    if model:
        cmd += ["--model", model]
    env = {k: v for k, v in os.environ.items() if k not in ("ORCH_CHILD", "ORCH_RELOADED", "ORCH_WEB_URL")}
    env["PYTHONIOENCODING"] = "utf-8"
    BENCH_DIR.mkdir(exist_ok=True)
    tmp = BENCH_DIR / "status.tmp"   # shows "starter" at once, before bench.py writes its own
    tmp.write_text(json.dumps({"running": True, "type": typ, "kind": kind, "model": model or kind, "cases": cases,
                               "phase": "starter …", "started": time.time(), "t": time.time(), "i": 0, "n": 0}), encoding="utf-8")
    os.replace(tmp, BENCH_DIR / "status.json")
    p = subprocess.Popen(cmd, cwd=str(BENCH_DIR.parent), env=env, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    st = read_json(BENCH_DIR / "status.json") or {}
    if st.get("pid") is None:
        st["pid"] = p.pid
        (BENCH_DIR / "status.json").write_text(json.dumps(st), encoding="utf-8")
    return 200, "Modeltesten er startet"


def bench_delete(eid):
    """Remove one result from results.jsonl. Returns (http code, message)."""
    eid = str(eid or "")
    if not re.fullmatch(r"[0-9a-f]{6,20}", eid):
        return 400, "ugyldigt resultat-id"
    f = BENCH_DIR / "results.jsonl"
    with _BENCH_LOCK:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except OSError:
            return 404, "ingen resultater"
        keep = [l for l in lines if f'"id": "{eid}"' not in l]
        if len(keep) == len(lines):
            return 404, "resultatet findes ikke (måske allerede slettet)"
        tmp = f.with_suffix(".tmp")
        tmp.write_text("".join(l + "\n" for l in keep), encoding="utf-8")
        os.replace(tmp, f)
    return 200, "Resultatet er slettet"


def bench_stop(reason="stoppet af dig"):
    st = read_json(BENCH_DIR / "status.json") or {}
    pid = st.get("pid")
    if not (st.get("running") and pid_alive(pid)):
        return 409, "Der kører ingen modeltest"
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(int(pid))], capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # Ollama keeps running a generation after its client is killed, and keeps the model in memory.
    # Ask it to unload the model now, so the graphics card is free.
    if st.get("kind") == "local" and strata_server.is_strata(st.get("model")):
        strata_server.release(force=True)
    elif st.get("kind") == "local" and st.get("model"):
        try:
            _http_post("http://127.0.0.1:11434/api/generate", {"model": st["model"], "keep_alive": 0}, 5)
        except Exception:
            pass
    # Keep the stopped task in the results, so the slowest models do not just vanish from them.
    pend = st.pop("pending", None)
    if isinstance(pend, dict) and pend.get("id"):
        t0 = pend.pop("t0", None)
        pend.update(stopped=True, stop_reason=reason, score=0, secs=round(time.time() - t0) if t0 else None)
        with _BENCH_LOCK, open(BENCH_DIR / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(pend, ensure_ascii=False) + "\n")
    st.update(running=False, phase=reason, ended=time.time())
    (BENCH_DIR / "status.json").write_text(json.dumps(st), encoding="utf-8")
    return 200, "Modeltesten er stoppet"


BENCH_QUEUE = BENCH_DIR / "queue.json"
_BQ_MAX = 30
_BQ_CAP = 3600   # seconds per task: the default and the longest


def queue_read():
    q = read_json(BENCH_QUEUE) or {}
    return {"items": [x for x in (q.get("items") or []) if isinstance(x, dict)],
            "cap": int(q.get("cap") or _BQ_CAP), "started": q.get("started"), "current": q.get("current")}


def queue_write(q):
    BENCH_DIR.mkdir(exist_ok=True)
    tmp = BENCH_DIR / "queue.tmp"
    tmp.write_text(json.dumps(q, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, BENCH_QUEUE)


def queue_add(body):
    """Put models in the test queue. Each item is one model; they are tested one after another."""
    typ = str(body.get("type") or "")
    cases = bench_cases_of(typ, body.get("cases"))
    try:
        cap = min(max(int(body.get("cap") or _BQ_CAP), 60), _BQ_CAP)
    except (TypeError, ValueError):
        cap = _BQ_CAP
    raw = body.get("items") or []
    if typ not in ("planner", "worker") or not isinstance(raw, list) or not raw:
        return 400, "ugyldig kø"
    with _BENCH_LOCK:
        q = queue_read()
        for it in raw[:_BQ_MAX]:
            if not isinstance(it, dict):
                continue
            item = {"type": typ, "kind": str(it.get("kind") or "")[:20],
                    "model": str(it.get("model") or "")[:120], "cases": cases}
            same = [x for x in q["items"] if {**x, "cases": cases} == item]
            new = set(bench_ids(typ, cases))
            if any(new <= set(bench_ids(typ, x["cases"])) for x in same):
                continue                 # the same tasks are not queued twice
            same = [x for x in same if set(bench_ids(typ, x["cases"])) < new]
            if same:                     # it covers what the model already waits for, and keeps its place
                same[0]["cases"] = cases
                q["items"] = [x for x in q["items"] if not any(x is y for y in same[1:])]
            else:
                q["items"].append(item)
        q["cap"] = cap
        queue_write(q)
    return 200, f"{len(q['items'])} i køen"


def queue_clear():
    """Empties the waiting list. A test that is already running is not stopped."""
    with _BENCH_LOCK:
        q = queue_read()
        q["items"] = []
        queue_write(q)
    return 200, "Køen er ryddet (den kørende test stopper ikke)"


def bench_waiting(st):
    """True while a model test waits for a project that uses the graphics card (bench.wait_for_gpu)."""
    return str(st.get("phase") or "").startswith("venter på at ")


def queue_rest(q, done):
    """Put the tasks after number `done` of the model that was just stopped first in the queue, one by one."""
    cur = q.get("current") or {}
    rest = bench_ids(cur["type"], cur["cases"])[done:] if done and cur else []
    q["items"][:0] = [{**cur, "cases": c} for c in rest]


def bench_queue_loop():
    """Background loop: starts the next queued model when no test runs, and stops a task that goes over the
    time cap. Each task gets the cap anew, and the model's other tasks still run."""
    case_key, case_t0 = None, 0.0
    while True:
        time.sleep(5)
        try:
            with _BENCH_LOCK:
                q = queue_read()
                st = read_json(BENCH_DIR / "status.json") or {}
                busy = bool(st.get("running")) and pid_alive(st.get("pid"))
                if busy:
                    key = (st.get("pid"), st.get("i"), st.get("case"))
                    if key != case_key or bench_waiting(st):   # a new task: its own clock; waiting is not counted
                        case_key, case_t0 = key, time.time()
                    if q.get("started") and time.time() - case_t0 > q["cap"]:
                        bench_stop(f"tidsgrænse nået ({int(q['cap'] // 60)} min på én opgave)")
                        queue_rest(q, int(st.get("i") or 0))
                        q["started"] = q["current"] = None
                        queue_write(q)
                    continue
                if not q["items"]:
                    if q.get("started"):
                        q["started"] = None
                        queue_write(q)
                    continue
                code, _ = bench_start(q["items"][0])
                if code == 200:
                    q["current"] = q["items"].pop(0)
                    q["started"] = time.time()
                    queue_write(q)
                elif code != 409:   # a bad item is dropped so the queue does not get stuck on it
                    q["items"].pop(0)
                    queue_write(q)
        except Exception as e:
            print("bench-kø:", e, file=sys.stderr)


def system_info():
    """DeepSeek balance, GPU, RAM and what Ollama has loaded, for the settings tab."""
    now = time.time()
    if _SYS["v"] and now - _SYS["t"] < 3:
        return _SYS["v"]
    out = {}
    if now - _SYS["bt"] > 120:   # the balance changes slowly; do not ask DeepSeek every poll
        bal, key = None, _ds_key()
        if key:
            try:
                j = _http_json("https://api.deepseek.com/user/balance", {"Authorization": f"Bearer {key}"}, 6)
                bi = [x for x in j.get("balance_infos", []) if x.get("currency") == "USD"] or j.get("balance_infos", [])
                if bi:
                    bal = {"amount": float(bi[0].get("total_balance") or 0), "cur": bi[0].get("currency", "USD"),
                           "ok": bool(j.get("is_available", True))}
            except Exception:
                bal = _SYS["bal"]
        _SYS.update(bt=now, bal=bal, go=go_usage())
    out["balance"], out["go"] = _SYS["bal"], _SYS["go"]
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=4,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        g = [x.strip() for x in r.stdout.splitlines()[0].split(",")]
        num = lambda x: float(x) if x.replace(".", "", 1).isdigit() else None
        out["gpu"] = {"name": g[0].replace("NVIDIA ", "").replace("GeForce ", ""), "util": num(g[1]),
                      "mem": (num(g[2]) or 0) / 1024, "memt": (num(g[3]) or 0) / 1024, "temp": num(g[4]), "w": num(g[5])}
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
            ms = MS(); ms.len = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            out["ram"] = {"used": (ms.total - ms.avail) / 2**30, "total": ms.total / 2**30}
        except Exception:
            pass
    try:
        from datetime import datetime
        ms = []
        for m in _http_json("http://127.0.0.1:11434/api/ps").get("models", []):
            exp = None
            try:
                e = re.sub(r"(\.\d{6})\d+", r"\1", m.get("expires_at") or "")
                exp = max(0, int(datetime.fromisoformat(e).timestamp() - now))
            except Exception:
                pass
            ms.append({"name": m.get("name"), "gb": (m.get("size") or 0) / 1e9, "vram": (m.get("size_vram") or 0) / 1e9,
                       "ctx": m.get("context_length"), "exp": exp})
        out["ollama"] = ms
        meas = _measured()
        new = {x["name"]: {"gb": round(x["gb"], 2), "vram": round(x["vram"], 2)} for x in ms if x["gb"]}
        if any(meas.get(k) != v for k, v in new.items()):
            meas.update(new)
            try:
                _MEM_FILE.write_text(json.dumps(meas, indent=1), encoding="utf-8")
            except OSError:
                pass
    except Exception:
        out["ollama"] = None   # Ollama is not running
    own = strata_server.installed()
    st = strata_server.status() if own else None
    out["strata"] = {"name": strata_server.name_of(st) or own[0], "loaded": bool((st or {}).get("loaded"))} if own else None
    for k, w in list(_WARM.items()):   # forget finished warm-ups after a while
        if w["state"] != "loading" and now - w["t"] > 120:
            _WARM.pop(k, None)
    out["warm"] = {k: w["state"] + ":" + w.get("act", "warm") for k, w in _WARM.items()}
    _SYS.update(t=now, v=out)
    return out


_STATS = {}   # log path -> (mtime, size, attempts)
_TASK_RE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\] ▶ (M\d+\.T\d+) .*?\(forsøg (\d+)\)(?:\s*☁ (\S+))?(?:\s*🛠 (\w+) · (\S+))?(?:\s*🟠 (claude\S*))?\s*$")


def _parse_attempts(path, dsh_models, dsh_default):
    """Every worker attempt in one orchestrator.log: model, speed, steps, cost and how it ended."""
    from datetime import datetime, timedelta
    out, cur, day, worker, run_model, last = [], None, None, "dsh", None, None

    def close(how):
        nonlocal cur
        if cur:
            cur["end"] = how
            out.append(cur)
        cur = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.match(r"^=+ (\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d) orchestrator startet", line)
            if m:
                close("afbrudt")
                day = datetime.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M:%S")
                last, worker, run_model = day, "dsh", None
                continue
            tm = re.match(r"^\[(\d\d):(\d\d):(\d\d)\]", line)
            ts = None
            if tm and day:
                ts = day.replace(hour=int(tm.group(1)), minute=int(tm.group(2)), second=int(tm.group(3)))
                while last and ts < last - timedelta(hours=12):
                    ts += timedelta(days=1)
                last = ts
            if "] Worker: " in line:
                worker = line.split("] Worker: ", 1)[1].split()[0].strip().lower()
            mm = re.search(r"dsh-worker bruger model (\S+)", line)
            if mm:
                run_model = mm.group(1)
            m = _TASK_RE.match(line.rstrip())
            if m:
                close("tilbage")
                cloud, wk, mdl = m.group(6), m.group(7), m.group(8)
                if m.group(9):   # Claude Code, chosen as worker or by escalation
                    wk, mdl = "claude", m.group(9)
                cur = {"task": m.group(4), "n": int(m.group(5)), "cloud": bool(cloud), "worker": "☁" if cloud else (wk or worker),
                       "model": cloud or mdl or (run_model if worker == "dsh" else None), "run_worker": worker,
                       "t0": ts.timestamp() if ts else None, "tps": [], "ctxk": None, "steps": None, "usd": 0.0,
                       "fails": 0, "t1": None}
                continue
            if not cur:
                continue
            mm = re.search(r"\((\d+(?:[.,]\d+)?) tok/s\)", line)
            if mm:
                cur["tps"].append(float(mm.group(1).replace(",", ".")))
            mm = re.search(r"kontekst \d+k/(\d+)k", line)
            if mm:
                cur["ctxk"] = int(mm.group(1))
            mm = re.search(r"(?:worker brugte|🟠 Claude Code:) (\d+) trin", line)
            if mm:
                cur["steps"] = int(mm.group(1))
            mm = re.search(r"☁ DeepSeek: .*?ca\. \$([\d.]+)", line)
            if mm:
                cur["usd"] += float(mm.group(1))
            if "✘ test fejlede" in line:
                cur["fails"] += 1
            mm = re.search(r"✔ (M\d+\.T\d+) bestået", line)
            if mm and mm.group(1) == cur["task"]:
                cur["t1"] = ts.timestamp() if ts else None
                close("ok")
    close("kører")
    for a in out:   # old lines do not name the local model: work it out from the context size
        if not a["model"] and a["run_worker"] == "dsh":
            k = a["ctxk"]
            if dsh_default and (not k or re.search(rf"-{k}k\b", dsh_default)):
                a["model"] = dsh_default
            else:
                cand = [m for m in dsh_models if k and re.search(rf"-{k}k\b", m)]
                a["model"] = cand[0] if len(cand) == 1 else None
            a["guessed"] = True
        a["model"] = (a["model"] or a["worker"] + " · ?").removesuffix(":latest")
    return out


def model_stats(orch):
    """Speed and success per model, from this project's log and its sibling projects' logs."""
    dsh_models, dsh_default = _dsh_models()
    logs = {orch / "logs" / "orchestrator.log"}
    try:
        logs |= set(orch.parent.parent.glob("*/.orch/logs/orchestrator.log"))
    except OSError:
        pass
    att, projects = [], 0
    for p in logs:
        try:
            st = p.resolve().stat()
        except OSError:
            continue
        key = str(p.resolve()).lower()
        c = _STATS.get(key)
        if not c or c[0] != st.st_mtime or c[1] != st.st_size:
            try:
                c = (st.st_mtime, st.st_size, _parse_attempts(p, dsh_models, dsh_default))
            except Exception:
                continue
            _STATS[key] = c
        if any(a.get("_src") == key for a in att):
            continue
        projects += 1
        att += [dict(a, project=p.parent.parent.parent.name, _src=key) for a in c[2]]
    by = {}
    for a in att:
        if a["end"] in ("afbrudt", "kører"):
            continue
        s = by.setdefault(a["model"], {"model": a["model"], "cloud": a["cloud"], "attempts": 0, "ok": 0,
                                       "first": 0, "first_ok": 0, "tps": [], "dur": [], "steps": [], "usd": 0.0,
                                       "guessed": 0, "last": 0, "projects": set()})
        s["attempts"] += 1
        s["ok"] += a["end"] == "ok"
        if a["n"] == 1:
            s["first"] += 1
            s["first_ok"] += a["end"] == "ok"
        s["tps"] += a["tps"]
        if a["end"] == "ok" and a["t0"] and a["t1"]:
            s["dur"].append(a["t1"] - a["t0"])
        if a["steps"]:
            s["steps"].append(a["steps"])
        s["usd"] += a["usd"]
        s["guessed"] += bool(a.get("guessed"))
        s["last"] = max(s["last"], a["t0"] or 0)
        s["projects"].add(a["project"])
    med = lambda v: sorted(v)[len(v) // 2] if v else None
    res = [{"model": s["model"], "cloud": s["cloud"], "attempts": s["attempts"], "ok": s["ok"],
            "first": s["first"], "first_ok": s["first_ok"], "tps": med(s["tps"]), "dur": med(s["dur"]),
            "steps": med(s["steps"]), "usd": round(s["usd"], 4),
            "usd_task": round(s["usd"] / s["ok"], 4) if s["ok"] and s["usd"] else None,
            "guessed": s["guessed"], "last": s["last"], "projects": sorted(s["projects"])} for s in by.values()]
    res.sort(key=lambda x: (-x["attempts"], x["model"]))
    return {"models": res, "projects": projects}


_LEDGER = {}   # ledger path -> (mtime, size, entries)


def spend_history(orch):
    """DeepSeek spend over time from every project's cloud-usage.jsonl: per day, month, milestone and task."""
    import datetime as dt
    files = {orch / "logs" / "cloud-usage.jsonl"}
    try:
        files |= set(orch.parent.parent.glob("*/.orch/logs/cloud-usage.jsonl"))
    except OSError:
        pass
    rows, seen = [], set()
    for p in files:
        try:
            key = str(p.resolve()).lower()
            st = p.stat()
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        c = _LEDGER.get(key)
        if not c or c[0] != st.st_mtime or c[1] != st.st_size:
            ent = []
            with open(p, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                        t = dt.datetime.fromisoformat(d["time"])
                        ent.append((t, str(d.get("task", "")), float(d.get("usd") or 0)))
                    except (ValueError, KeyError, TypeError):
                        continue
            c = _LEDGER[key] = (st.st_mtime, st.st_size, ent)
        proj = p.parent.parent.parent.name
        rows += [(t, task, usd, proj) for t, task, usd in c[2]]
    now = dt.datetime.now()
    today, month = now.date(), (now.year, now.month)
    kind = lambda task: "review" if task.startswith("review:") else "plan" if task == "plan" else "worker"
    days = {(today - dt.timedelta(days=i)).isoformat(): {"worker": 0.0, "review": 0.0, "plan": 0.0} for i in range(30)}
    months, ms, tasks, projects = {}, {}, {}, {}
    tot = {"all": 0.0, "today": 0.0, "month": 0.0, "week": 0.0, "calls": len(rows)}
    first = min((r[0] for r in rows), default=None)
    for t, task, usd, proj in rows:
        k = kind(task)
        tot["all"] += usd
        if t.date() == today:
            tot["today"] += usd
        if (t.year, t.month) == month:
            tot["month"] += usd
        if (today - t.date()).days < 7:
            tot["week"] += usd
        d = days.get(t.date().isoformat())
        if d is not None:
            d[k] += usd
        mk = f"{t.year}-{t.month:02d}"
        months[mk] = months.get(mk, 0.0) + usd
        projects[proj] = projects.get(proj, 0.0) + usd
        m = re.search(r"\bM(\d+)", task)
        if m:
            e = ms.setdefault((proj, "M" + m.group(1)), {"project": proj, "ms": "M" + m.group(1), "usd": 0.0,
                                                          "worker": 0.0, "review": 0.0, "calls": 0, "last": 0})
            e["usd"] += usd
            e[k if k != "plan" else "worker"] += usd
            e["calls"] += 1
            e["last"] = max(e["last"], t.timestamp())
        tm = re.search(r"\bM\d+\.T\d+", task)
        if tm and k == "worker":
            e = tasks.setdefault((proj, tm.group(0)), {"project": proj, "task": tm.group(0), "usd": 0.0, "tries": 0})
            e["usd"] += usd
            e["tries"] += 1
    active = [sum(v.values()) for k, v in days.items() if (today - dt.date.fromisoformat(k)).days < 14 and sum(v.values()) > 0]
    r4 = lambda x: round(x, 4)
    return {
        "total": {k: (r4(v) if isinstance(v, float) else v) for k, v in tot.items()},
        "since": first.date().isoformat() if first else None,
        "per_active_day": r4(sum(active) / len(active)) if active else None,
        "days": [{"date": k, **{kk: r4(vv) for kk, vv in v.items()}} for k, v in sorted(days.items())],
        "months": [{"month": k, "usd": r4(v)} for k, v in sorted(months.items())],
        "milestones": sorted(({**e, "usd": r4(e["usd"]), "worker": r4(e["worker"]), "review": r4(e["review"])}
                              for e in ms.values()), key=lambda e: -e["last"])[:12],
        "tasks": sorted(({**e, "usd": r4(e["usd"])} for e in tasks.values()), key=lambda e: -e["usd"])[:5],
        "projects": [{"project": k, "usd": r4(v)} for k, v in sorted(projects.items(), key=lambda x: -x[1])],
    }


TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d\Z")


def _ntfy_target():
    v = os.environ.get("ORCH_NTFY", "").strip()
    if not v:
        try:
            v = next((l.strip() for l in Path(__file__).with_name("notify.txt").read_text(encoding="utf-8").splitlines()
                      if l.strip() and not l.strip().startswith("#")), "")
        except OSError:
            v = ""
    if not v:
        return None
    return v.rstrip("/") if v.startswith("http") else "https://ntfy.sh/" + v


def push_prefs(orch):
    p = json.loads(json.dumps(PUSH_DEFAULTS))
    try:
        d = json.loads((orch / "push.json").read_text(encoding="utf-8"))
        p["on"] = bool(d.get("on", True))
        p["events"].update({k: bool(v) for k, v in (d.get("events") or {}).items() if k in p["events"]})
        p["quiet"].update({k: v for k, v in (d.get("quiet") or {}).items() if k in p["quiet"]})
    except (OSError, ValueError, AttributeError):
        pass
    return p


def push_info(orch):
    url = _ntfy_target()
    tgt = None
    if url:
        server, _, topic = url.rpartition("/")
        tgt = {"server": server.split("://", 1)[-1], "topic": topic[:6] + "…" if len(topic) > 8 else topic}
    log = []
    try:
        with open(orch / "logs" / "push-log.jsonl", encoding="utf-8", errors="replace") as fh:
            for line in fh.readlines()[-8:]:
                try:
                    log.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    try:
        held = json.loads((orch / "logs" / "push-held.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        held = []
    rs = read_json(orch / "settings.json") or {}
    return {"target": tgt, "prefs": push_prefs(orch), "log": log[::-1], "held": len(held),
            "click": bool(os.environ.get("ORCH_WEB_URL")), "hours": (rs or {}).get("notify_hours")}


def push_save(orch, body):
    ev = body.get("events") or {}
    q = body.get("quiet") or {}
    if not TIME_RE.match(str(q.get("from", "22:00"))) or not TIME_RE.match(str(q.get("to", "07:00"))):
        return "Tid skal skrives som TT:MM"
    p = {"on": bool(body.get("on", True)),
         "events": {k: bool(ev.get(k, True)) for k in PUSH_DEFAULTS["events"]},
         "quiet": {"on": bool(q.get("on")), "from": str(q.get("from", "22:00")), "to": str(q.get("to", "07:00")),
                   "allow": "none" if q.get("allow") == "none" else "urgent"}}
    tmp = orch / "push.tmp"
    tmp.write_text(json.dumps(p, indent=1), encoding="utf-8")
    os.replace(tmp, orch / "push.json")
    return None


def push_test(orch):
    import urllib.request
    url = _ntfy_target()
    if not url:
        return "Push er ikke sat op (kør: python orchestrator.py notify)"
    server, _, topic = url.rpartition("/")
    msg = "📨 Testbesked fra websiden: push-beskeder virker."
    data = {"topic": topic, "title": f"Orchestrator: {orch.parent.name}", "message": msg, "priority": 3, "tags": ["robot"]}
    if os.environ.get("ORCH_WEB_URL"):
        data["click"] = os.environ["ORCH_WEB_URL"]
    status, err = "sent", None
    try:
        urllib.request.urlopen(urllib.request.Request(server + "/", data=json.dumps(data).encode(),
                                                      headers={"Content-Type": "application/json"}), timeout=10).read()
    except Exception as e:
        status, err = "failed", f"Kunne ikke sende: {e}"
    try:
        (orch / "logs").mkdir(parents=True, exist_ok=True)
        with open(orch / "logs" / "push-log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "cat": "test", "msg": msg, "status": status}) + "\n")
    except OSError:
        pass
    return err


def warm_model(name, act):
    """Load a model into memory for 30 min (or free it) in the background."""
    _WARM[name] = {"state": "loading", "t": time.time(), "act": act}
    _SYS["t"] = 0

    def run():
        try:
            if strata_server.is_strata(name):
                err = strata_server.start(lambda s: None, name) if act == "warm" else None
                if act == "free":
                    strata_server.release(force=True)
                _WARM[name] = {"state": "error" if err else "ok", "t": time.time(), "act": act}
                return
            if act == "warm":
                strata_server.release()   # the graphics card has no room for both
            _http_post("http://127.0.0.1:11434/api/generate",
                       {"model": name, "keep_alive": "30m" if act == "warm" else 0}, 900)
            _WARM[name] = {"state": "ok", "t": time.time(), "act": act}
        except Exception:
            _WARM[name] = {"state": "error", "t": time.time(), "act": act}
        finally:
            _SYS["t"] = 0
    threading.Thread(target=run, daemon=True).start()


def _deepseek_ids():
    if time.time() - _DS_CACHE["t"] < 3600 and _DS_CACHE["ids"]:
        return _DS_CACHE["ids"]
    key = _ds_key()
    ids = []
    if key:
        try:
            ids = [m["id"] for m in _http_json("https://api.deepseek.com/models",
                                              {"Authorization": f"Bearer {key}"}, 8).get("data", [])]
        except Exception:
            pass
    if ids:
        _DS_CACHE.update(t=time.time(), ids=ids)
    return ids or _DS_CACHE["ids"]


def model_contexts():
    """Context window (k tokens) per model id: the cloud models' own, and the local ones as dsh declares them."""
    out = dict(MODEL_CONTEXT_K)
    home = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
    try:
        text = (home / "profiles" / "headless" / "cordis.patch.yml").read_text(encoding="utf-8")
    except OSError:
        return out
    for m, n in re.findall(r"- id: (\S+)\s*\n\s*contextWindow: (\d+)", text):
        out.setdefault(m, int(n) // 1024)
    out.update({m: strata_server.MODELS[m]["context"] // 1024 for m in strata_server.installed()})
    return out


def worker_models():
    """The local models the worker can be set to: Strata's, when it is installed, and Ollama's."""
    return strata_server.installed() + [m for m in _dsh_models()[0] if m not in HIDDEN_LOCAL_MODELS]


def _dsh_models():
    """Ollama models the dsh headless profile knows (only those can be chosen for dsh)."""
    home = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
    try:
        lines = (home / "profiles" / "headless" / "cordis.patch.yml").read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], ""
    out, default, in_ollama, ind = [], "", False, 0
    for i, l in enumerate(lines):
        s = l.strip()
        if s == "ollama:":
            in_ollama, ind = True, len(l) - len(l.lstrip())
            continue
        if in_ollama:
            if s and len(l) - len(l.lstrip()) <= ind:
                in_ollama = False
            elif s.startswith("- id:"):
                out.append(s[5:].strip())
        if s == "- id: agent-default-model":
            for nxt in lines[i + 1:i + 6]:
                if nxt.strip().startswith("model:"):
                    default = nxt.split(":", 1)[1].strip()
    return out, default


def think_options(ollama, deepseek):
    """What each model's thinking can be set to, for the 💭 badge: {model: {"levels", "std"}}."""
    out = {m: _model_facts(m)["think"] for m in ollama if "think" in _model_facts(m)}
    for p, models in {**CLOUD_MODELS, "deepseek": deepseek or CLOUD_MODELS["deepseek"], "claude": ["opus", "sonnet", "haiku"], "strata": strata_server.installed()}.items():
        for m in models:
            t = think_info(p, m)
            if t:
                out[m] = {"levels": list(t[0]), "std": t[1]}
    return out


def settings_options():
    info, loaded, tags = {}, [], []
    try:
        tags = _http_json("http://127.0.0.1:11434/api/tags").get("models", [])
        ollama = sorted(m["name"] for m in tags if m["name"] not in HIDDEN_LOCAL_MODELS)
        for m in tags:
            d = m.get("details") or {}
            info[m["name"]] = {"gb": round((m.get("size") or 0) / 1e9, 1), "params": d.get("parameter_size") or "",
                               "quant": d.get("quantization_level") or ""}
        loaded = [m.get("name") for m in _http_json("http://127.0.0.1:11434/api/ps").get("models", [])]
    except Exception:
        ollama, tags = sorted(info), []
    g = (system_info() or {}).get("gpu") or {}
    fit = model_fit(tags, g.get("memt") or 0) if tags else {}
    dsh, dsh_default = worker_models(), _dsh_models()[1]
    strata = strata_server.installed()
    for m in strata:
        info[m] = {k: strata_server.MODELS[m][k] for k in ("gb", "params")}
    st = strata_server.status() if strata else None
    if st and st.get("loaded"):
        loaded.append(strata_server.name_of(st))
    ds = _deepseek_ids()
    return {"ollama": ollama, "strata": strata, "dsh": dsh, "dsh_default": dsh_default, "deepseek": ds,
            "contexts": model_contexts(), "think": think_options(ollama, ds), "go_prices": go_prices(),
            "cloud_models": {"deepseek": ds or CLOUD_MODELS["deepseek"], **{p: CLOUD_MODELS[p] for p in FREE_PROVIDERS}},
            "agy_models": AGY_MODELS, "agy_default": AGY_DEFAULT_MODEL, "agy_speed": AGY_SPEED if shutil.which("agy") else [],
            "info": info, "loaded": loaded, "fit": fit, "vram": round(g.get("memt") or 0, 1)}


def save_settings(orch, s):
    ex = orch.parent / ".git" / "info" / "exclude"   # never let a worker commit it
    try:
        if ex.parent.exists() and ".orch/settings*" not in ex.read_text(encoding="utf-8", errors="replace"):
            with open(ex, "a", encoding="utf-8") as f:
                f.write("\n.orch/settings*\n")
    except OSError:
        pass
    if not s:
        try:
            (orch / "settings.json").unlink()
        except FileNotFoundError:
            pass
        return
    tmp = orch / "settings.tmp"
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, orch / "settings.json")


_RELOAD_LOCK = threading.Lock()
_LOADED_MTIME = None


def _fresh():
    """Pick up an edited webview.py without restarting the run: reloading re-executes the
    file in this module's namespace, so the running server sees the new page and routes.
    A broken file is ignored (the old code keeps serving)."""
    global _LOADED_MTIME
    mod = sys.modules.get(__name__)
    if __name__ == "__main__" or mod is None:
        return
    try:
        mt = Path(__file__).stat().st_mtime
    except OSError:
        return
    if _LOADED_MTIME is None:
        _LOADED_MTIME = mt
        return
    if mt == _LOADED_MTIME:
        return
    with _RELOAD_LOCK:
        if mt == _LOADED_MTIME:
            return
        old = mt
        try:
            compile(Path(__file__).read_text(encoding="utf-8"), __file__, "exec")
            importlib.reload(mod)
        except Exception:
            pass
        mod._LOADED_MTIME = old   # also stops retrying a broken file


# ---------------------------------------------------------------- projects
# projects.json (next to this file) lists the projects that were `init`ed or `run`; the page
# shows one at a time, chosen per browser with the cookie PCOOKIE, and can start or queue a run.
PROJECTS_FILE = Path(__file__).resolve().parent / "projects.json"
QUEUE_FILE = Path(__file__).resolve().parent / "start-queue.json"
PCOOKIE = "orchp"
_PROJ_LOCK = threading.Lock()


def project_id(proj):
    import hashlib
    return hashlib.sha1(str(Path(proj).resolve()).lower().encode("utf-8")).hexdigest()[:10]


def register_project(proj):
    """Remember a project for the project picker (called by init and run); an archived one is taken out again. Never raises."""
    try:
        proj = str(Path(proj).resolve())
        with _PROJ_LOCK:
            d = read_json(PROJECTS_FILE) or {}
            lst = [x for x in d.get("projects") or [] if isinstance(x, dict) and x.get("path")]
            old = next((x for x in lst if Path(x["path"]).resolve() == Path(proj)), None)
            if old is None or old.get("archived"):
                if old is None:
                    lst.append({"path": proj, "added": time.time()})
                else:
                    del old["archived"]
                tmp = PROJECTS_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps({"projects": lst}, indent=2, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, PROJECTS_FILE)
    except OSError:
        pass


def projects(extra=None, archived=False):
    """Registered projects that still have .orch/plan.json: [(id, project dir)]. The archived ones are only there with
    `archived`: they are out of the picker, but what their milestones say about the models still counts."""
    paths = [x.get("path") for x in (read_json(PROJECTS_FILE) or {}).get("projects") or []
             if isinstance(x, dict) and (archived or not x.get("archived"))]
    if extra:
        paths.append(str(Path(extra).parent))
    out, seen = [], set()
    for pth in paths:
        try:
            d = Path(pth).resolve()
        except (OSError, TypeError):
            continue
        i = project_id(d)
        if i not in seen and (d / ".orch" / "plan.json").is_file():
            seen.add(i)
            out.append((i, d))
    return out


def worker_scores(extra=None, items=False):
    """Each worker model's average score (1-10) over the milestones of all projects: {model: {avg, n, judged}}.
    The scores are on three scales: from a judge who had a review to go by, from a judge who had none, and
    calculated. Only the best kind a model has counts. With items=True each model also gets its milestone reviews."""
    import worker_score
    judged, blind, calc, revs = {}, {}, {}, {}
    for _, d in projects(extra, archived=True):
        plan = read_plan(d / ".orch")
        off = int(plan.get("offset") or 0)
        for i, m in enumerate(plan.get("milestones") or []):
            sc = m.get("worker_score") if isinstance(m, dict) else None
            for w in (sc.get("workers") if isinstance(sc, dict) else None) or []:
                try:
                    name, score = re.sub(r":latest$", "", str(w["model"])), float(w["score"])
                except (KeyError, TypeError, ValueError):
                    continue
                seen = worker_score.reviewed(m)
                (calc if not sc.get("by") else judged if seen else blind).setdefault(name, []).append(score)
                if items:
                    revs.setdefault(name, []).append({
                        "proj": d.name, "m": i + 1 + off, "score": score,
                        "review": str(w.get("review") or "")[:600],
                        "good": [str(x)[:200] for x in (w.get("good") or [])][:4],
                        "bad": [str(x)[:200] for x in (w.get("bad") or [])][:4],
                        "by": sc.get("by") or "", "reviewed": seen, "at": sc.get("at") or 0})
    out = {m: {"avg": round(sum(v) / len(v), 1), "n": len(v), "judged": m in judged or m in blind, "reviewed": m in judged}
           for m, v in {**calc, **blind, **judged}.items()}
    if items:
        for m, lst in revs.items():
            out.setdefault(m, {"avg": 0, "n": 0, "judged": False, "reviewed": False})["items"] = lst[::-1]
    return out


def lessons_info(extra=None):
    """The learned rules per worker model, for the Worker-regler tab."""
    import worker_lessons
    try:
        dirs = [d / ".orch" for _, d in projects(extra, archived=True)]
        return worker_lessons.info([read_plan(d) for d in dirs], [d / "logs" for d in dirs])
    except (OSError, ValueError):
        return []


def lessons_waiting():
    import worker_lessons
    return worker_lessons.waiting()


def project_running(proj):
    """By RUN.json, or by the lock the run holds: RUN.json can be lost while the run goes on."""
    return run_alive(read_json(Path(proj) / ".orch" / "RUN.json")) or bool(run_lock.holds(proj, pid_alive))


def others_running(proj, extra=None):
    """The other projects that run now. Only one project runs at a time."""
    proj = Path(proj).resolve()
    return [d for _, d in projects(extra) if d != proj and project_running(d)]


def pick_orch(handler):
    """The .orch folder this request is about: the browser's choice, else a running
    project, else the server's own, else the first one."""
    default = getattr(handler, "orch_default", None) or type(handler).orch
    lst = projects(default)
    want = ""
    for part in (handler.headers.get("Cookie") or "").split(";"):
        n, _, v = part.strip().partition("=")
        if n == PCOOKIE:
            want = v.strip()
    for i, d in lst:
        if i == want:
            return d / ".orch"
    for i, d in lst:
        if project_running(d):
            return d / ".orch"
    if default is not None:
        return Path(default)
    return lst[0][1] / ".orch" if lst else None


def _ago(t):
    if not t:
        return ""
    s = max(0, time.time() - t)
    if s < 90:
        return "lige nu"
    if s < 5400:
        return f"for {round(s / 60)} min siden"
    if s < 129600:
        return f"for {round(s / 3600)} t siden"
    return f"for {round(s / 86400)} dage siden"


# What was changed outside the orchestrator since a project's last run (outside_work.py). The page asks for the
# project list every 5 s, so the answer is kept for a moment; a start always looks again.
_OUTSIDE = {}
OUTSIDE_TTL = 20


def outside_state(proj, fresh=False):
    """(changes, review, status) of a stopped project; (None, review, "") when nothing was changed outside."""
    import outside_work
    proj, now = Path(proj), time.time()
    if project_running(proj):
        _OUTSIDE.pop(proj, None)
        return None, None, ""
    at, out = _OUTSIDE.get(proj, (0, None))
    if fresh or now - at > OUTSIDE_TTL:
        out = outside_work.outside(proj)
        _OUTSIDE[proj] = (now, out)
    review = outside_work.read_review(proj / ".orch")
    return out, review, outside_work.status(out, review) if out else ""


def outside_locked(proj, fresh=False):
    """Must the plan be reviewed before this project may start?"""
    return outside_state(proj, fresh)[2] not in ("", "done")


def outside_info(proj, fresh=False):
    """For the review sheet."""
    out, review, status = outside_state(proj, fresh)
    if not out:
        return {"status": "", "review": None}
    return {"status": status, "since": out["since"], "moved": out["moved"], "n_commits": len(out["commits"]), "n_files": len(out["files"]),
            "commits": [{"hash": c["hash"][:8], "subject": c["subject"][:200]} for c in out["commits"][::-1][:40]],
            "files": out["files"][:40], "review": None if status == "needed" else review}


def outside_review(proj, body):
    """Have the planner review the plan, or (with "tips") send its notes on to the worker. Returns an error or None."""
    import outside_work
    orch = Path(proj) / ".orch"
    with _WISH_LOCK:
        if project_running(proj):
            return "Projektet kører allerede."
        out, review, status = outside_state(proj, fresh=True)
        if not out:
            return "Der er ikke ændret noget uden om orkestratoren siden sidste kørsel."
        if body.get("tips"):
            if status != "done":
                return "Reviewet er ikke færdigt."
            if review.get("tips_sent"):
                return "Workeren har allerede fået rettelserne."
            for tid, text in outside_work.worker_tips(review):
                tip_add(orch, text, task=tid)
            outside_work.write_review(orch, {**review, "tips_sent": time.time()})
            return None
        if status == "working":
            return "Reviewet er allerede i gang."
        _exclude(orch.parent, ".orch/PROJECT_REVIEW*")
        s = read_json(orch / "settings.json") or {}
        outside_work.write_review(orch, {**out, "id": secrets.token_hex(4), "status": "working", "started": time.time(),
                                         "planner": s.get("planner") or "deepseek"})
        try:
            ask_planner(orch, "--outside-review")
        except OSError as e:
            (orch / outside_work.REVIEW_FILE).unlink(missing_ok=True)
            return f"planlæggeren kunne ikke startes: {e}"
    return None


def finish_info(proj):
    """For the 🏁 sheet: the planner's word, the test a check would run, and the newest check."""
    import finish_check as fc
    orch = Path(proj) / ".orch"
    plan = read_plan(orch)
    r, head, sig = fc.read(orch), fc.head(proj), fc.plan_sig(orch, plan)
    test = fc.newest_test(plan)[1]
    stale = bool(r and r.get("status") == "done" and (r.get("head"), r.get("sig")) != (head, sig))
    return {"name": Path(proj).name, "running": project_running(proj), "finished": fc.finished(orch, plan), "test": (test or {}).get("test") or "",
            "check": r and {**r, "stale": stale, "now": time.time()}, "judge_only": fc.can_judge_only(r, head, sig)}


def finish_post(proj, body):
    """Start or stop the Færdig-tjek, or make a wish of something it found missing. Returns an error or None."""
    import finish_check as fc
    orch, act = Path(proj) / ".orch", body.get("action")
    if act == "stop":
        return None if fc.stop(orch) else "Der kører intet færdig-tjek."
    if act == "wish":
        r, i = fc.read(orch) or {}, body.get("point")
        points = r.get("points") or []
        if r.get("status") != "done" or type(i) is not int or not 0 <= i < len(points) or not points[i].get("wish"):
            return "Punktet findes ikke længere."
        if points[i].get("wished"):
            return "Det er allerede et ønske."
        err = wish_edit(orch, {"text": points[i]["wish"]})
        if not err:
            fc.set_wished(orch, i)
        return err
    if act not in ("start", "judge"):
        return "ukendt valg"
    with _PROJ_LOCK:      # nothing may start the project meanwhile
        if project_running(proj):
            return "Projektet kører. Stop det først."
        if fc.working(orch):
            return fc.BUSY
        if milestone_test.working(orch):
            return milestone_test.BUSY
        if act == "judge" and not fc.can_judge_only(fc.read(orch), fc.head(proj), fc.plan_sig(orch, read_plan(orch))):
            return "Projektet er ændret siden testen, så hele tjekket skal køres igen."
        _exclude(proj, ".orch/FINISH*")
        fc.order(orch, secrets.token_hex(4), act == "judge")
        try:
            ask_planner(orch, "--finish-check")
        except OSError as e:
            fc.stop(orch)
            return f"tjekket kunne ikke startes: {e}"
    return None


def finish_row(orch, plan):
    """For the project list: is it finished, and what did the newest check say (when it still holds)?"""
    import finish_check as fc
    r = fc.read(orch) or {}
    said = r.get("status") == "done" and r.get("sig") == fc.plan_sig(orch, plan)
    return {"finished": bool(fc.finished(orch, plan)), "check": "working" if r.get("status") == "working" else r.get("verdict") if said else ""}


def archived_info():
    """The archived projects, for the bottom of the list, newest first."""
    at = {project_id(x["path"]): x["archived"] for x in (read_json(PROJECTS_FILE) or {}).get("projects") or []
          if isinstance(x, dict) and x.get("path") and x.get("archived")}
    rows = [(i, d, read_plan(d / ".orch").get("milestones") or []) for i, d in projects(archived=True) if i in at]
    return sorted(({"id": i, "name": d.name, "at": at[i], "ago": _ago(at[i]), "milestones": sum(m.get("status") == "done" for m in ms)}
                   for i, d, ms in rows), key=lambda x: -x["at"])


def projects_info(current):
    q = read_json(QUEUE_FILE) or {}
    line = line_read()
    out = []
    for i, d in projects(current):
        orch = d / ".orch"
        plan = read_plan(orch)
        ms = plan.get("milestones") or []
        cur = next((m for m in ms if m.get("status") != "done"), None) or (ms[-1] if ms else None)
        tasks = (cur or {}).get("tasks") or []
        done = sum(1 for t in tasks if t.get("status") in ("done", "skipped"))
        run = project_running(d)
        qn = read_json(orch / "QUESTION.json") if run else None
        last = None
        for f in (orch / "logs" / "orchestrator.log", orch / "plan.json"):
            try:
                last = max(last or 0, f.stat().st_mtime)
            except OSError:
                pass
        status = ("ask" if qn and pid_alive(qn.get("pid")) else "run") if run else "stop"
        changed, _, reviewed = outside_state(d)
        out.append({"id": i, "name": d.name, "path": str(d), "status": status,
                    "pause": run and any(orch.glob("PAUSE*")),
                    "ms": (f"M{ms.index(cur) + 1 + int(plan.get('offset') or 0)} · {done}/{len(tasks)}"
                           if cur else "ingen milepæle endnu"),
                    "title": (cur or {}).get("title") or "",
                    "all_done": bool(ms) and all(m.get("status") == "done" for m in ms),
                    "finish": {"finished": False, "check": ""} if run else finish_row(orch, plan),
                    "last": _ago(last), "last_t": last,
                    "current": current is not None and Path(current).resolve() == orch.resolve(),
                    "outside": changed and {"commits": len(changed["commits"]), "files": len(changed["files"]), "status": reviewed},
                    "queued": q.get("id") == i,
                    "line": line["ids"].index(i) + 1 if i in line["ids"] else 0})
    out.sort(key=lambda x: (x["status"] == "stop", -(x["last_t"] or 0)))
    names = {x["id"]: x["name"] for x in out}
    return {"projects": out, "queue": q or None,
            "line": [{"id": i, "name": names.get(i, "?")} for i in line["ids"] if i in names], "archived": archived_info()}


# ---------------------------------------------------------------- reverse engineering (reverse.py)
_REV_LOCK = threading.Lock()


def on_this_pc(handler):
    """Is the page open on the PC itself? Tailscale also connects from 127.0.0.1, but forwards a header."""
    h = handler.headers
    host = (h.get("Host") or "").rsplit(":", 1)[0].lower()
    return (handler.client_address[0] in ("127.0.0.1", "::1") and host in ("localhost", "127.0.0.1", "[::1]")
            and not h.get("X-Forwarded-For") and not h.get("X-Forwarded-Host"))


def reverse_job():
    """The latest reverse engineering job. One whose process died counts as failed."""
    import reverse
    job = reverse.read_job()
    if job and job.get("state") == "working":
        dead = not pid_alive(job["pid"]) if job.get("pid") else time.time() - (job.get("at") or 0) > 30
        if dead:
            job.update(state="error", message="Jobbet stoppede uventet. Prøv igen.")
    if job and job.get("project"):
        job["id"] = project_id(job["project"])
    return job


def reverse_info(handler):
    import reverse
    base = str(reverse.HERE.parent)
    roots = [str(d.parent) for _, d in projects() if d.parent.is_dir() and "\\Temp\\" not in str(d)]
    return {"tools": reverse.tools_info(), "job": reverse_job(), "here": on_this_pc(handler),
            "nvidia": list(CLOUD_MODELS["nvidia"]), "gemini": list(CLOUD_MODELS["gemini"]), "opencode": list(CLOUD_MODELS["opencode"]), "dsh": worker_models(), "contexts": model_contexts(), "scores": worker_scores(handler.orch_default),
            "speed": {r["model"]: r["now"] for r in speed_info()["results"]}, "rules": WORKER_RULES, "root": base, "roots": list(dict.fromkeys([base, *roots])),
            "types": reverse.PROGRAMS, "head": reverse.HEAD, "folder_max": reverse.FOLDER_PROGRAMS}


def project_add_info(handler, path):
    """What "➕ Tilføj projekt" shows: the usual folder and the download, or the user's GitHub repositories. Returns (code, answer)."""
    import project_add
    base, listed = Path(__file__).resolve().parent.parent, [d for _, d in projects(handler.orch_default)]
    if path == "/api/project-add":
        return 200, {"root": str(base), "job": project_add.job()}
    try:
        rows = project_add.repos()
    except project_add.Problem as e:
        return 502, {"error": str(e)}
    here = project_add.on_pc(listed, dict.fromkeys([base, *(d.parent for d in listed)]))
    names = {str(d).lower() for d in listed}
    for r in rows:
        r["path"] = here.get(r["repo"].lower(), "")
        r["listed"] = r["path"].lower() in names
    return 200, {"repos": rows}


def project_add_post(handler, path, body):
    """Look at a folder, download a repository or put a folder on the list. Returns (code, answer)."""
    import project_add
    listed = [d for _, d in projects(handler.orch_default)]
    try:
        if path == "/api/project-add/check":
            out = project_add.check(body.get("path"), listed)
        elif path == "/api/project-add/clone":
            return 200, {"ok": True, "job": project_add.clone(body.get("repo"), body.get("root"))}
        elif path == "/api/project-add":
            out = project_add.add(body.get("path"), body.get("goal"), listed, register_project)
        else:
            return 404, {"error": "ukendt"}
    except (project_add.Problem, OSError) as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, **out, "id": project_id(out["path"])}


def reverse_upload(query, data):
    """One piece of a program sent from the phone. Returns (code, answer)."""
    import reverse
    one = lambda k: (query.get(k) or [""])[0]
    try:
        return 200, reverse.upload(one("name"), int(one("total")), int(one("offset")), data, one("id"))
    except ValueError:
        return 400, {"error": "ugyldig overførsel"}
    except (reverse.Problem, OSError) as e:
        return 400, {"error": str(e)}


def reverse_folder_pick(data):
    """Which files to send from a folder on another device: [[path, size, start of the file as base64], ...]."""
    import base64, reverse
    try:
        entries = [(str(p), int(size), base64.b64decode(head)) for p, size, head in json.loads(data)]
    except (ValueError, TypeError):
        return 400, {"error": "ugyldig mappe"}
    paths, found = reverse.choose_programs(entries)
    if not paths:
        return 400, {"error": "Der er ikke noget program i mappen, som kan analyseres"}
    return 200, {"paths": paths, "found": found}


def reverse_post(handler, path, body):
    """Choose a file, create an analysis project or install a missing tool. Returns (code, answer)."""
    import reverse
    if path in ("/api/reverse/list", "/api/reverse/mkdir"):
        try:
            if path.endswith("mkdir"):
                return 200, {"ok": True, "path": reverse.make_folder(body.get("path"), body.get("name"))}
            return 200, reverse.browse(body.get("path"), bool(body.get("files")))
        except (reverse.Problem, OSError, ValueError) as e:
            return 400, {"error": str(e)}
    if path == "/api/reverse/folder":
        folder = str(body.get("path") or "")
        if not re.match(r"[A-Za-z]:[\\/]", folder) or not Path(folder).is_dir():
            return 400, {"error": "Mappen findes ikke på pc'en"}
        try:
            paths, found = reverse.folder_programs(folder)
        except (reverse.Problem, OSError) as e:
            return 400, {"error": str(e)}
        return 200, {"paths": paths, "found": found}
    if path == "/api/reverse/upload-cancel":
        try:
            reverse.drop_upload(reverse.upload_folder(body.get("id")) / "x")
        except reverse.Problem:
            pass        # already gone
        return 200, {"ok": True}
    if path == "/api/reverse/browse":
        if not on_this_pc(handler):
            return 409, {"error": "Browse åbner et vindue på pc'en. Skriv filens sti i stedet."}
        try:
            if body.get("folder") == "programs":
                return 200, {"ok": True, "path": reverse.pick_folder(str(body.get("start") or ""), "Vælg mappen med det, der skal analyseres")}
            if body.get("folder"):
                return 200, {"ok": True, "path": reverse.pick_folder(str(body.get("start") or ""))}
            return 200, {"ok": True, "paths": reverse.pick_files()}
        except (OSError, subprocess.SubprocessError) as e:
            return 500, {"error": f"Vinduet kunne ikke åbnes: {e}"}
    if path == "/api/reverse/create":
        chosen = body.get("files") if isinstance(body.get("files"), list) else [body.get("file")]
        files = list(dict.fromkeys(f for f in (str(x or "").strip().strip('"') for x in chosen) if f))
        question = str(body.get("question") or "").strip()[:4000]
        if not files:
            return 400, {"error": "Vælg et program"}
        if len(files) > reverse.FILES_MAX:
            return 400, {"error": f"Vælg højst {reverse.FILES_MAX} filer"}
        for f in files:
            if not re.match(r"[A-Za-z]:[\\/]", f) or not Path(f).exists():
                return 400, {"error": f"Filen findes ikke på pc'en: {f[:200]}"}
        if not question:
            return 400, {"error": "Skriv, hvad du gerne vil vide"}
        try:
            root = reverse.check_root(body.get("root")) if body.get("root") else None
            planner = str(body.get("planner") or "")
            reverse.planner_settings(planner)
            worker = str(body.get("worker") or "")
            reverse.worker_settings(worker)
        except (reverse.Problem, OSError) as e:
            return 400, {"error": str(e)}
        args = ["create"] + (["--local"] if body.get("local") else []) + ([f"--root={root}"] if root else [])
        args += ([f"--planner={planner}"] if planner else []) + ([f"--worker={worker}"] if worker else [])
        rules = str(body.get("rules") or "").replace("\0", "").strip()
        if len(rules) > 4000:
            return 400, {"error": "Reglerne må højst fylde 4000 tegn"}
        args += [f"--rules={rules}"] if rules else []
        name = str(body.get("name") or "").strip()[:60]
        args += ([f"--name={name}"] if name else []) + ["--", *files, question]
    elif path == "/api/reverse/install":
        if body.get("tool") not in reverse.TOOLS:
            return 400, {"error": "ukendt værktøj"}
        args = ["install", body["tool"]]
    else:
        return 404, {"error": "ukendt"}
    with _REV_LOCK:
        if (reverse_job() or {}).get("state") == "working":
            return 409, {"error": "Et andet job er i gang. Vent, til det er færdigt."}
        try:
            reverse.spawn(args)
        except OSError as e:
            return 500, {"error": f"kunne ikke starte: {e}"}
    return 200, {"ok": True}


def _python_console():
    """python.exe (not pythonw.exe): a run needs a console for its questions."""
    exe = Path(sys.executable)
    alt = exe.with_name("python.exe")
    return str(alt if exe.name.lower() == "pythonw.exe" and alt.exists() else exe)


def launch_run(proj):
    """Start `orchestrator.py run <proj>` in its own console window on the PC."""
    env = {k: v for k, v in os.environ.items() if k not in ("ORCH_CHILD", "ORCH_RELOADED", "ORCH_WEB_URL")}
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen([_python_console(), str(Path(__file__).resolve().with_name("orchestrator.py")), "run", str(proj)],
                     cwd=str(proj), env=env, creationflags=flags, close_fds=True)
    _LAUNCHED[project_id(proj)] = time.time()


def kill_run(orch, reason):
    """End the project's run now, with everything it started. The page shows `reason`.
    False: the process is still there after 5 s. RUN.json is then kept, so nobody starts a second run."""
    run = read_json(orch / "RUN.json") or {}
    if not run_alive(run):
        run = run_lock.holds(orch.parent, pid_alive) or run
    pid = int(run.get("pid") or 0)
    tmp = orch / "STOPPED.tmp"
    tmp.write_text(json.dumps({"reason": reason, "at": time.strftime("%H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, orch / "STOPPED.json")
    if pid and run_alive(run):   # never kill a process that only reuses the pid
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.kill(pid, 9)
        for _ in range(50):
            if not run_alive(run):
                break
            time.sleep(0.1)
        if run_alive(run):
            (orch / "STOPPED.json").unlink(missing_ok=True)
            return False
    for f in ("RUN.json", "RUN.lock"):
        try:
            (orch / f).unlink()
        except OSError:
            pass
    return True


def restart_milestone(orch, body):
    """Stop the run if needed, start a milestone over, and run it. Returns (code, answer)."""
    import milestone_restart as mr
    proj = orch.parent
    with _PROJ_LOCK:   # the project queue must not start another project in between
        try:
            i = mr.info(proj, body.get("number"))
            if body.get("newest", i["number"]) != i["newest"]:
                raise mr.RestartError("Planen er ændret; genindlæs siden")
            if (i["removed"] or body.get("replan")) and not body.get("rollback"):
                raise mr.RestartError("En ældre milepæl kan kun startes forfra, når filerne rulles tilbage")
            if body.get("rollback") and not i["can_rollback"]:
                raise mr.RestartError("Milepælens startpunkt findes ikke i git, så filerne kan ikke rulles tilbage")
            if project_running(proj):
                if (read_json(orch / "RUN.json") or {}).get("pid") == os.getpid():
                    raise mr.RestartError("Kørslen viser selv denne side. Stop den først, og prøv igen")
                if not kill_run(orch, "Stoppet, fordi milepælen startes forfra"):
                    raise mr.RestartError("Kørslen kunne ikke stoppes, så intet er ændret")
            r = mr.restart(proj, bool(body.get("rollback")), i["number"], i["newest"], bool(body.get("replan")))
            (orch / "DELETE_TASKS.json").unlink(missing_ok=True)
        except (mr.RestartError, subprocess.TimeoutExpired, OSError) as e:
            return 409, {"error": str(e)}
        busy = next((d.name for d in others_running(proj, orch)), None)
        if not busy:
            try:
                launch_run(proj)
            except OSError as e:
                return 500, {"error": f"Milepælen er nulstillet, men kørslen kunne ikke startes: {e}"}
    return 200, {"ok": True, **r, "started": not busy, "busy": busy}


def delete_task(orch, body):
    """Take a task that has not begun out of the newest milestone. Returns (code, answer)."""
    tid = str(body.get("id") or "")
    f = orch / "DELETE_TASKS.json"
    with _PROJ_LOCK:
        plan = read_json(orch / "plan.json") or {}     # a copy of its own: read_plan() is shared
        tasks = ((plan.get("milestones") or [{}])[-1].get("tasks")) or []
        t = next((t for t in tasks if t.get("id") == tid), None)
        if t is None:
            return 404, {"error": "Opgaven findes ikke i den nyeste milepæl"}
        if t.get("status") != "pending":
            return 409, {"error": "Kun en opgave, der ikke er færdig, kan slettes"}
        queued = [x for x in read_json(f) or [] if isinstance(x, str)] if f.exists() else []
        if len([x for x in tasks if x.get("id") not in queued]) < 2:
            return 409, {"error": "Det er milepælens eneste opgave. Brug ⏪ på milepælen, og få den planlagt på ny"}
        if project_running(orch.parent):      # the run has the plan in memory; it does it before the next task
            if t.get("in_progress"):
                return 409, {"error": "Workeren arbejder på opgaven nu"}
            _exclude(orch.parent, ".orch/DELETE*")
            _write_json(f, sorted({*queued, tid}))
            return 200, {"ok": True, "later": True}
        tasks.remove(t)
        _write_json(orch / "plan.json", plan)
    return 200, {"ok": True, "later": False}


GOAL_MAX = 100_000
LAUNCH_WAIT = 20    # seconds a new run may take to write RUN.json; it has read the plan before that
_LAUNCHED = {}      # project id -> when this page started a run there


def goal_sig(text):
    import hashlib
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def goal_info(orch):
    """The whole goal for the editor (the status poll cuts a very long one)."""
    text = str(read_plan(orch).get("goal") or "")
    return {"goal": text, "sig": goal_sig(text), "max": GOAL_MAX}


def goal_save(orch, body):
    """Change the goal in plan.json. Returns (code, answer). `sig` is the version the user edited. Refused
    while the project runs: the run has the plan in memory and would write the old goal back."""
    text = str(body.get("text") or "").replace("\r\n", "\n").strip()
    if not text:
        return 400, {"error": "Målet kan ikke være tomt"}
    if len(text) > GOAL_MAX:
        return 400, {"error": f"Målet er for langt (højst {GOAL_MAX} tegn)"}
    with _PROJ_LOCK:      # the project queue must not start it meanwhile
        if project_running(orch.parent) or time.time() - _LAUNCHED.get(project_id(orch.parent), 0) < LAUNCH_WAIT:
            return 409, {"error": "Projektet kører. Stop det først, eller skriv et 💡 ønske"}
        plan = read_json(orch / "plan.json")     # a copy of its own: read_plan() is shared
        if not isinstance(plan, dict):
            return 409, {"error": "plan.json kan ikke læses"}
        if body.get("sig") != goal_sig(str(plan.get("goal") or "")):
            return 409, {"error": "Målet er ændret et andet sted imens", "changed": True}
        plan["goal"] = text
        try:
            _write_json(orch / "plan.json", plan)
        except OSError as e:
            return 500, {"error": str(e)}
    return 200, {"ok": True, "goal": text, "sig": goal_sig(text)}


def _write_json(f, data):
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for i in range(20):
        try:
            return os.replace(tmp, f)
        except PermissionError:     # Windows refuses the swap while a status poll reads the file
            if i == 19:
                raise
            time.sleep(0.05)


def _busy(target):
    """Why the project cannot be taken off the list now, or ""."""
    import finish_check
    if project_running(target):
        return f"{target.name} kører. Stop det først"
    if finish_check.working(target / ".orch"):
        return finish_check.BUSY
    return milestone_test.BUSY if milestone_test.working(target / ".orch") else ""


def _leave_picker(handler, pid, target):
    """The project is no longer in the picker: take it out of the queues, and let the page show another. The project queue
    (line_edit) has a lock of its own and is the caller's."""
    if (read_json(QUEUE_FILE) or {}).get("id") == pid:
        cancel_queue()
    cls = type(handler)      # a page started for this project alone no longer has one of its own
    for k in ("orch", "orch_default"):
        if getattr(cls, k, None) and Path(getattr(cls, k)).parent.resolve() == target:
            setattr(cls, k, None)


def archive_project(handler, pid, on):
    """Put a stopped project away, or take it back. Its files are not touched. Returns (code, answer)."""
    with _PROJ_LOCK:
        target = dict(projects(archived=True)).get(pid)
        if target is None:
            return 404, {"error": "ukendt projekt"}
        busy = _busy(target) if on else ""
        if busy:
            return 409, {"error": busy}
        d = read_json(PROJECTS_FILE) or {}
        for x in d.get("projects") or []:
            if isinstance(x, dict) and x.get("path") and project_id(x["path"]) == pid:
                x.pop("archived", None)
                if on:
                    x["archived"] = time.time()
        _write_json(PROJECTS_FILE, d)
        if on:
            _leave_picker(handler, pid, target)
    if on:
        line_edit(pid, "remove")
    return 200, {"ok": True, "name": target.name}


def remove_project(handler, pid, files):
    """Take a stopped project off the list; with `files` its folder goes to the Recycle Bin first."""
    import project_delete as pd
    with _PROJ_LOCK:      # nothing may start it meanwhile
        lst = dict(projects(handler.orch, archived=True))
        target = lst.get(pid)
        if target is None:
            return 404, {"error": "ukendt projekt"}
        busy = _busy(target)
        if busy:
            return 409, {"error": busy}
        if files:
            no = pd.why_not(target, [d for i, d in lst.items() if i != pid])
            if no:
                return 409, {"error": f"{no}, så den slettes ikke herfra"}
            try:
                pd.recycle(target)
            except (pd.DeleteError, OSError) as e:
                return 409, {"error": str(e)}
        d = read_json(PROJECTS_FILE) or {}
        d["projects"] = [x for x in d.get("projects") or [] if not isinstance(x, dict) or not x.get("path")
                         or project_id(x["path"]) != pid]
        _write_json(PROJECTS_FILE, d)
        _leave_picker(handler, pid, target)
    line_edit(pid, "remove")
    return 200, {"ok": True, "name": target.name, "files": bool(files)}


def cancel_queue():
    q = read_json(QUEUE_FILE) or {}
    QUEUE_FILE.unlink(missing_ok=True)
    if q.get("paused_by_queue") and q.get("after"):   # undo the pause we added for it
        for p in (Path(q["after"]) / ".orch").glob("PAUSE*"):
            p.unlink(missing_ok=True)


def run_queue(finished=None):
    """Start the queued project if the one it waits for has stopped. `finished` is the
    project dir of a run that just ended in this process. Returns the started name or None.
    Without such an entry, the project queue (run_line) is tried."""
    with _PROJ_LOCK:
        q = read_json(QUEUE_FILE)
        if not q:
            q = None
    if q is None:
        return run_line() if finished else None
    with _PROJ_LOCK:
        q = read_json(QUEUE_FILE)
        if not q:
            return None
        target = next((d for i, d in projects() if i == q.get("id")), None)
        after = q.get("after")
        if target is None:
            QUEUE_FILE.unlink(missing_ok=True)
            return None
        done = Path(finished).resolve() if finished else None
        waiting = after and project_running(after) and Path(after).resolve() != done
        waiting = waiting or any(d != done for d in others_running(target))   # or yet another project has started
        if waiting or project_running(target):
            if project_running(target):
                QUEUE_FILE.unlink(missing_ok=True)
            return None
        # Claim the entry by renaming it: two processes may watch the queue (a run's own web
        # page and the always-on service); only the one whose rename works starts the run.
        claim = QUEUE_FILE.with_name(f"start-queue.{os.getpid()}.claim")
        try:
            os.replace(QUEUE_FILE, claim)   # fails if another process took it first
        except OSError:
            return None
        if read_json(claim) != q:
            claim.unlink(missing_ok=True)
            return None
        claim.unlink(missing_ok=True)
        try:
            launch_run(target)
        except OSError:
            return None
        return target.name


# The project queue (🧾 project picker → "➕ Kø"): project ids that start one at a time, each when
# no project runs any more (the running one finished, was paused or stopped). A start is not
# repeated within LINE_GRACE seconds: the new run needs a moment before it shows as running.
LINE_FILE = HERE / "project-queue.json"     # {"ids": [...], "launched": time, "last": name}
LINE_GRACE = 120


def line_read():
    d = read_json(LINE_FILE) or {}
    ids = [str(x) for x in d.get("ids") or [] if isinstance(x, str)]
    return {"ids": ids, "launched": float(d.get("launched") or 0), "last": d.get("last") or ""}


def line_write(d):
    tmp = LINE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, LINE_FILE)


def line_edit(pid, action):
    with _PROJ_LOCK:
        d = line_read()
        ids = [x for x in d["ids"] if x != pid]
        if action == "add":
            ids.append(pid)
        elif action == "up":
            i = d["ids"].index(pid) if pid in d["ids"] else 0
            ids.insert(max(0, i - 1), pid)
        d["ids"] = ids
        line_write(d)
        return d


def run_line():
    """Start the first queued project when no project runs. Returns the started name or None."""
    with _PROJ_LOCK:
        d = line_read()
        if not d["ids"] or time.time() - d["launched"] < LINE_GRACE or read_json(QUEUE_FILE):
            return None
        lst = projects()
        if any(project_running(x) for _, x in lst):
            return None
        known = dict(lst)
        while d["ids"] and d["ids"][0] not in known:   # a project that no longer exists
            d["ids"].pop(0)
        if not d["ids"]:
            line_write(d)
            return None
        # one that was changed outside the orchestrator waits in the queue for its review; the next one goes first
        pid = next((i for i in d["ids"] if i in known and not outside_locked(known[i])), None)
        if pid is None:
            return None
        # claim by renaming (two web processes may watch the queue): only one start
        claim = LINE_FILE.with_name(f"project-queue.{os.getpid()}.claim")
        try:
            os.replace(LINE_FILE, claim)
        except OSError:
            return None
        d["ids"].remove(pid)
        target = known[pid]
        d.update(launched=time.time(), last=target.name)
        line_write(d)
        claim.unlink(missing_ok=True)
    try:
        launch_run(target)
    except OSError:
        return None
    return target.name


def _queue_loop():
    while True:
        time.sleep(4)
        try:
            run_queue() or run_line()
        except Exception:
            pass


_QUEUE_THREAD = None


def start_queue_thread():
    global _QUEUE_THREAD
    start_report_thread()
    if _QUEUE_THREAD is None:
        _QUEUE_THREAD = threading.Thread(target=lambda: _queue_loop(), daemon=True, name="startqueue")
        _QUEUE_THREAD.start()


class Handler(BaseHTTPRequestHandler):
    server_version = "orchestrator-web"
    orch = None          # chosen per request (pick_orch)
    orch_default = None  # the server's own project (None for `web` without a project)
    key = ""

    def log_message(self, fmt, *args):   # keep the orchestrator's console clean
        pass

    # ---------------------------------------------------------------- helpers
    def _authed(self, q):
        k = (q.get("k") or [""])[0]
        if k and hmac.compare_digest(k, self.key):
            return "url"
        for part in (self.headers.get("Cookie") or "").split(";"):
            n, _, v = part.strip().partition("=")
            if n == COOKIE and hmac.compare_digest(v, self.key):
                return "cookie"
        return None

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        packed = len(body) > 1500 and "gzip" in (self.headers.get("Accept-Encoding") or "") and not ctype.startswith("image/")
        if packed:   # the page is 350 KB and mostly text: about a fifth over the phone's connection
            body = gzip.compress(body, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if packed:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    # ---------------------------------------------------------------- routes
    def do_GET(self):
        _fresh()
        return _route_get(self)

    def do_POST(self):
        _fresh()
        return _route_post(self)


def _route_get(self):
        self.orch = pick_orch(self)
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/manifest.json":
            return self._send(200, MANIFEST, "application/manifest+json")
        if u.path == "/icon.svg":
            return self._send(200, ICON, "image/svg+xml")
        how = self._authed(q)
        if not how:
            return self._send(403, LOCKED, "text/html; charset=utf-8")
        start_queue_thread()
        if u.path == "/api/reverse":
            return self._send(200, reverse_info(self))
        if u.path == "/api/projects":
            return self._send(200, projects_info(self.orch))
        if u.path in ("/api/project-add", "/api/project-add/github"):
            return self._send(*project_add_info(self, u.path))
        if u.path == "/api/project-remove":     # what is in the folder, for the dialog
            import project_delete
            lst, pid = dict(projects(self.orch, archived=True)), (q.get("id") or [""])[0]
            if pid not in lst:
                return self._send(404, {"error": "ukendt projekt"})
            return self._send(200, project_delete.info(lst[pid], [d for i, d in lst.items() if i != pid]))
        if u.path == "/api/project-review":
            lst, pid = dict(projects(self.orch)), (q.get("id") or [""])[0]
            return self._send(200, outside_info(lst[pid])) if pid in lst else self._send(404, {"error": "ukendt projekt"})
        if u.path == "/api/project-finish":
            lst, pid = dict(projects(self.orch)), (q.get("id") or [""])[0]
            return self._send(200, finish_info(lst[pid])) if pid in lst else self._send(404, {"error": "ukendt projekt"})
        if self.orch is None:
            if u.path == "/" and how != "url":
                return self._send(200, NO_PROJECT, "text/html; charset=utf-8")
            if u.path != "/":
                return self._send(404, {"error": "intet projekt"})
        if u.path == "/":
            if how == "url":   # store the key and drop it from the address bar
                c = f"{COOKIE}={self.key}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax"
                return self._send(303, "", "text/plain", {"Set-Cookie": c, "Location": "/"})
            # Lax (not Strict): a tap on a push message is a cross-site navigation, and a
            # Strict cookie is not sent then. Refreshing it here upgrades old Strict cookies.
            page = PAGE.replace("@@PROJECT@@", self.orch.parent.name).replace(
                "@@ROOT@@", json.dumps(str(self.orch.parent.resolve()) + os.sep).replace("<", "\\u003c")).replace(
                "@@VER@@", PAGE_VER).replace("@@PID@@", project_id(self.orch.parent))
            return self._send(200, page,
                              "text/html; charset=utf-8",
                              {"Set-Cookie": f"{COOKIE}={self.key}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax",
                               "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; "
                               "style-src 'unsafe-inline'; img-src 'self' data:"})
        if u.path == "/api/diff":
            if not project_state(self.orch).get("question"):
                return self._send(409, json.dumps({"error": "intet spørgsmål"}))
            try:
                d = git_diff(self.orch.parent, (q.get("staged") or ["0"])[0] == "1")
            except (OSError, subprocess.SubprocessError) as e:
                return self._send(500, json.dumps({"error": str(e)}))
            return self._send(200, json.dumps(d))
        if u.path == "/api/state":
            st = project_state(self.orch)
            # The milestone list and the goal are by far the largest part and rarely change: the page
            # says which version it has, and they are left out while that is still the right one.
            import hashlib
            st["plan_sig"] = hashlib.sha1(json.dumps([st["pid"], st["milestones"], st["goal"]]).encode()).hexdigest()[:12]
            if (q.get("plan") or [""])[0] == st["plan_sig"]:
                del st["milestones"], st["goal"]
            logs = self.orch / "logs"
            lp = int((q.get("log_pos") or ["-1"])[0])
            txt, pos, reset = read_chunk(logs / "orchestrator.log", lp)
            st["log"] = {"text": txt, "pos": pos, "reset": reset}
            st["ver"] = PAGE_VER
            live = newest_live(logs)
            name = (q.get("live_name") or [""])[0]
            vp = int((q.get("live_pos") or ["-1"])[0])
            if live:
                if live.name != name:
                    vp = -1
                txt, pos, reset = read_chunk(live, vp)
                if reset and txt:
                    txt = live_section(live, pos - len(txt.encode("utf-8"))) + txt
                st["live"] = {"name": live.name, "text": txt, "pos": pos, "reset": reset,
                              "age": time.time() - live.stat().st_mtime}
            else:
                st["live"] = None
            return self._send(200, st)
        if u.path == "/api/milestone-restart":
            import milestone_restart as mr
            try:
                return self._send(200, mr.info(self.orch.parent, (q.get("n") or [None])[0]))
            except (mr.RestartError, subprocess.TimeoutExpired, OSError) as e:
                return self._send(409, {"error": str(e)})
        if u.path == "/api/info":
            return self._send(200, info_panel(self.orch))
        if u.path == "/api/goal":
            return self._send(200, goal_info(self.orch))
        if u.path == "/api/todo":
            live = newest_live(self.orch / "logs")
            return self._send(200, live_todo(live) if live else {"name": None})
        if u.path == "/api/settings":
            s = migrate_settings(read_json(self.orch / "settings.json"))
            try:
                saved = (self.orch / "settings.json").stat().st_mtime
            except OSError:
                saved = None
            return self._send(200, {"settings": s, "options": settings_options(), "saved": saved})
        if u.path == "/api/jobs":
            import jobs
            roots = {os.getpid(): ""}
            for _, d in projects(self.orch_default):   # a run started from a terminal is not under the web page
                run = read_json(d / ".orch" / "RUN.json")
                if run_alive(run):
                    roots[int(run["pid"])] = d.name
            try:
                return self._send(200, jobs.info(roots))
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                return self._send(503, {"error": f"Listen kunne ikke hentes: {e}"[:300]})
        if u.path == "/api/system":
            return self._send(200, system_info())
        if u.path == "/api/bench":
            return self._send(200, bench_info())
        if u.path == "/api/worker-scores":
            return self._send(200, worker_scores(self.orch_default))
        if u.path == "/api/crew":
            import crew
            try:
                return self._send(200, {"crew": crew.info()})
            except OSError as e:
                return self._send(503, {"error": str(e)})
        if u.path == "/api/favorites":
            return self._send(200, {"favorites": orch_common.favorites()})
        if u.path == "/api/worker-reviews":
            return self._send(200, worker_scores(self.orch_default, items=True))
        if u.path == "/api/speed":
            return self._send(200, speed_info())
        if u.path == "/api/bench-detail":
            d = bench_detail(re.sub(r"[^0-9a-f]", "", (q.get("id") or [""])[0])[:12])
            return self._send(200 if d else 404, d or {"error": "findes ikke"})
        if u.path == "/api/stats":
            return self._send(200, model_stats(self.orch))
        if u.path == "/api/spend":
            return self._send(200, spend_history(self.orch))
        if u.path == "/api/push":
            d = push_info(self.orch)
            d["report"] = report_prefs()
            return self._send(200, d)
        if u.path == "/api/docs":
            import docfiles
            return self._send(200, docfiles.tree(self.orch))
        if u.path == "/api/docs/source":
            import docfiles
            d = docfiles.read_source(self.orch, (q.get("path") or [""])[0])
            return self._send(404 if d.get("error") else 200, d)
        if u.path in ("/api/docs/file", "/api/docs/image"):
            import docfiles
            root, name = (q.get("root") or [""])[0], (q.get("path") or [""])[0]
            if u.path.endswith("image"):
                img = docfiles.read_image(self.orch, root, name)
                return self._send(200, *img) if img else self._send(404, {"error": "findes ikke"})
            d = docfiles.read_doc(self.orch, root, name)
            return self._send(200, d) if d else self._send(404, {"error": "findes ikke"})
        if u.path in ("/api/look", "/api/look/image"):
            import image_looks
            look, name, n = ((q.get(k) or [""])[0] for k in ("id", "path", "n"))
            if u.path.endswith("image"):
                img = image_looks.image(self.orch, look, int(n) if re.fullmatch(r"\d{1,3}", n) else 0, name)
                return self._send(200, *img) if img else self._send(404, {"error": "findes ikke"})
            d = image_looks.info(self.orch, look, name)
            return self._send(200, d) if d else self._send(404, {"error": "findes ikke"})
        if u.path == "/api/orch":
            return self._send(200, orch_info(self.orch))
        if u.path == "/api/orch/prompt":
            d = orch_prompt(self.orch, (q.get("name") or [""])[0])
            return self._send(200, d) if d else self._send(404, {"error": "findes ikke"})
        if u.path == "/api/milestone":
            n = (q.get("n") or [""])[0]
            d = milestone_detail(self.orch, int(n)) if re.fullmatch(r"\d{1,5}", n) else None
            return self._send(200, d) if d else self._send(404, {"error": "ukendt milepæl"})
        if u.path == "/api/task":
            tid = (q.get("id") or [""])[0]
            if not TASK_ID_RE.match(tid):
                return self._send(400, {"error": "ugyldigt opgave-id"})
            try:
                d = task_detail(self.orch, tid)
            except (OSError, subprocess.SubprocessError) as e:
                return self._send(500, {"error": str(e)})
            return self._send(200, d) if d else self._send(404, {"error": "ukendt opgave"})
        if u.path == "/api/report":
            try:
                since = float((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            since = since or time.time() - 14 * 3600
            r = night_report(max(since, time.time() - 7 * 86400))
            r["text"] = report_text(r)
            r["prefs"] = report_prefs()
            return self._send(200, r)
        return self._send(404, {"error": "ukendt"})


def act_answer(pid, code):
    """A tap on an answer button in the push: the one-time code answers the waiting question."""
    target = dict(projects()).get(pid)
    if not target or not code:
        return 404, "Ukendt projekt eller kode"
    orch = target / ".orch"
    q = read_json(orch / "QUESTION.json") or {}
    if not q or not pid_alive(q.get("pid")):
        return 409, "Spørgsmålet er allerede besvaret"
    ans = next((v for c, v in (q.get("codes") or {}).items() if hmac.compare_digest(str(c), code)), None)
    if ans is None:
        return 403, "Koden passer ikke (spørgsmålet er skiftet?)"
    tmp = orch / "SVAR.tmp"
    tmp.write_text(str(ans), encoding="utf-8")
    os.replace(tmp, orch / "SVAR.txt")
    return 200, f"Svaret »{ans}« er sendt til {target.name}"


def _route_post(self):
        self.orch = pick_orch(self)
        u = urlparse(self.path)
        if u.path == "/api/act":   # push button: the one-time code is the authorisation
            qa = parse_qs(u.query)
            code, msg = act_answer((qa.get("p") or [""])[0][:20], (qa.get("c") or [""])[0][:64])
            return self._send(code, {"ok": code == 200, "message": msg})
        if not self._authed(parse_qs(u.query)):
            return self._send(403, {"error": "ingen adgang"})
        if self.headers.get("X-Orch") != "1":   # blocks cross-site form posts
            return self._send(400, {"error": "mangler header"})
        if u.path in ("/api/reverse/upload", "/api/reverse/upload-pick"):     # a piece of a file, or a long list
            import reverse
            size = self.headers.get("Content-Length") or ""
            if not size.isdecimal() or int(size) > reverse.CHUNK_MAX:
                return self._send(413, {"error": "stykket er for stort"})
            data = self.rfile.read(int(size))
            if len(data) < int(size):       # the connection broke; the page sends it again
                return None
            return self._send(*(reverse_folder_pick(data) if u.path.endswith("-pick") else reverse_upload(parse_qs(u.query), data)))
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 8 * GOAL_MAX if u.path in ("/api/goal", "/api/project-add") else 20000)
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "ugyldig json"})
        if not isinstance(body, dict):     # a list or a number would break the handlers below
            body = {}
        if u.path in ("/api/bench-start", "/api/bench-stop", "/api/bench-delete", "/api/bench-queue-add", "/api/bench-queue-clear"):
            b = body if isinstance(body, dict) else {}
            code, msg = (bench_start(b) if u.path == "/api/bench-start" else
                         bench_delete(b.get("id")) if u.path == "/api/bench-delete" else
                         queue_add(b) if u.path == "/api/bench-queue-add" else
                         queue_clear() if u.path == "/api/bench-queue-clear" else bench_stop())
            return self._send(code, {"ok": code == 200, "message": msg, "error": None if code == 200 else msg})
        if u.path in ("/api/speed-start", "/api/speed-stop"):
            b = body if isinstance(body, dict) else {}
            code, msg = speed_start(b) if u.path == "/api/speed-start" else speed_stop()
            return self._send(code, {"ok": code == 200, "message": msg, "error": None if code == 200 else msg})
        if u.path == "/api/vision":
            try:
                set_vision_choice(str((body if isinstance(body, dict) else {}).get("model") or ""))
            except (OSError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"ok": True, "vision": vision_info()})
        if u.path == "/api/favorite":
            b = body if isinstance(body, dict) else {}
            try:
                return self._send(200, {"favorites": orch_common.set_favorite(b.get("model"), bool(b.get("on")))})
            except (OSError, ValueError) as e:
                return self._send(400, {"error": str(e)})
        if u.path == "/api/lesson":
            import worker_lessons
            b = body if isinstance(body, dict) else {}
            try:
                worker_lessons.act(b.get("id"), b.get("action"), b.get("text"))
            except (worker_lessons.Problem, OSError, ValueError) as e:
                return self._send(400, {"error": str(e)})
            return self._send(200, {"ok": True, "lessons": lessons_info(self.orch)})
        if u.path.startswith("/api/reverse/"):
            code, out = reverse_post(self, u.path, body if isinstance(body, dict) else {})
            return self._send(code, out)
        if u.path == "/api/project-add" or u.path.startswith("/api/project-add/"):
            return self._send(*project_add_post(self, u.path, body))
        if u.path in ("/api/select", "/api/start", "/api/start-cancel", "/api/project-pause", "/api/line", "/api/project-remove",
                      "/api/project-review", "/api/project-finish", "/api/project-archive"):
            return _route_projects(self, u.path, body if isinstance(body, dict) else {})
        orch = self.orch
        if orch is None:
            return self._send(404, {"error": "intet projekt"})
        if u.path == "/api/milestone-test":
            n = body.get("number") if isinstance(body, dict) else None
            if isinstance(body, dict) and body.get("stop"):
                return self._send(*milestone_test.stop(orch))
            if type(n) is not int:
                return self._send(400, {"error": "ukendt milepæl"})
            import finish_check
            if finish_check.working(orch):
                return self._send(409, {"error": finish_check.BUSY})
            return self._send(*milestone_test.start(orch, n, body.get("all") is True))
        if u.path in ("/api/answer", "/api/milestone-restart") and milestone_test.working(orch):   # the run would go on in the middle of the test
            return self._send(409, {"error": milestone_test.BUSY})
        if u.path == "/api/answer":
            text = " ".join(str(body.get("text", "")).split())[:4000]
            q = project_state(orch)["question"]
            if not q:
                return self._send(409, {"error": "Orchestratoren venter ikke på et svar lige nu."})
            if body.get("asked") and body["asked"] != q.get("asked"):
                return self._send(409, {"error": "Spørgsmålet er skiftet; se det nye."})
            tmp = orch / "SVAR.tmp"
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, orch / "SVAR.txt")
            return self._send(200, {"ok": True})
        if u.path == "/api/tip":
            text = " ".join(str(body.get("text", "")).split())[:1500]
            rm = str(body.get("remove") or "")[:16]
            if not text and not rm:
                return self._send(400, {"error": "tom besked"})
            tip_add(orch, text, remove=rm or None)
            out = {"ok": True, "tips": tips_state(orch)}
            if text and body.get("from_planner"):   # the planner's tip was sent: its card has done its job
                try:
                    (orch / "PLANNER_TIP.json").unlink()
                except OSError:
                    pass
                out["planner_tip"] = planner_tip_state(orch)
            return self._send(200, out)
        if u.path == "/api/task-delete":
            code, out = delete_task(orch, body if isinstance(body, dict) else {})
            return self._send(code, out)
        if u.path == "/api/goal":
            return self._send(*goal_save(orch, body if isinstance(body, dict) else {}))
        if u.path == "/api/planner_tip":
            if isinstance(body, dict) and body.get("stop"):
                planner_tip_stop(orch)
                return self._send(200, {"ok": True, "planner_tip": planner_tip_state(orch)})
            cur = planner_tip_state(orch)
            if cur and cur.get("status") == "working":
                return self._send(409, {"error": "Planlæggeren arbejder allerede på et tip. Stop det først."})
            planner_tip_stop(orch)   # one that was given up after 15 minutes may still be running
            question = " ".join(str(body.get("question", "")).split())[:1000]
            _exclude(orch.parent, ".orch/PLANNER_TIP*")   # the tip file is never committed
            tip_id = planner_tip_working(orch, question, running_task(orch))   # the old tip (and its send button) is gone at once
            # In an environment variable, so the question cannot be read as a command-line option.
            ask_planner(orch, ORCH_TIP_QUESTION=question, ORCH_TIP_ID=tip_id)
            return self._send(200, {"ok": True, "planner_tip": planner_tip_state(orch)})
        if u.path == "/api/find_cause":
            err = find_cause_post(orch, {k: v for k, v in body.items() if k != "auto"} if isinstance(body, dict) else {})
            return self._send(409, {"error": err}) if err else self._send(
                200, {"ok": True, "cause": planner_tip_state(orch, "CAUSE.json"), "tips": tips_state(orch)})
        if u.path == "/api/user_note":
            try:
                text = user_note_save(orch, body.get("text") if isinstance(body, dict) else "")
            except OSError as e:
                return self._send(500, {"error": str(e)})
            return self._send(200, {"ok": True, "user_note": text})
        if u.path == "/api/question_advice":
            err = question_advice(orch, body if isinstance(body, dict) else {})
            return self._send(409, {"error": err}) if err else self._send(
                200, {"ok": True, "question_advice": planner_tip_state(orch, "QUESTION_ADVICE.json")})
        if u.path == "/api/wish_draft":
            err = wish_draft(orch, body if isinstance(body, dict) else {})
            return self._send(400, {"error": err}) if err else self._send(
                200, {"ok": True, "wish_draft": planner_tip_state(orch, "WISHES_DRAFT.json")})
        if u.path == "/api/wish":
            err = wish_edit(orch, body if isinstance(body, dict) else {})
            return self._send(400, {"error": err}) if err else self._send(200, {"ok": True, "wishes": wishes_state(orch)})
        if u.path == "/api/stop":
            mode = str(body.get("mode") or "")
            if mode not in ("task", "milestone", "time", "cancel"):
                return self._send(400, {"error": "ukendt valg"})
            if mode != "cancel" and not project_running(orch.parent):
                return self._send(409, {"error": "Orchestratoren kører ikke"})
            err = stop_set(orch, mode, str(body.get("at") or ""))
            return self._send(400, {"error": err}) if err else self._send(200, {"ok": True})
        if u.path == "/api/kill":   # emergency stop: ends the run now, the current task is not finished
            if not project_running(orch.parent):
                return self._send(409, {"error": "Orchestratoren kører ikke"})
            if not kill_run(orch, "Nødstop: stoppet med det samme fra websiden (opgaven er ikke færdig)"):
                return self._send(500, {"error": "Kørslen kunne ikke stoppes og kører stadig. Prøv igen"})
            return self._send(200, {"ok": True})
        if u.path == "/api/milestone-restart":
            return self._send(*restart_milestone(orch, body if isinstance(body, dict) else {}))
        if u.path == "/api/report-prefs":
            at = str(body.get("at") or "07:00")
            if not TIME_RE.match(at):
                return self._send(400, {"error": "Tid skal skrives som TT:MM"})
            tmp = REPORT_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"on": bool(body.get("on", True)), "at": at}), encoding="utf-8")
            os.replace(tmp, REPORT_FILE)
            return self._send(200, {"ok": True, "prefs": report_prefs()})
        if u.path == "/api/pause":
            if body.get("cancel"):
                for p in orch.glob("PAUSE*"):
                    try:
                        p.unlink()
                    except OSError:
                        pass
            else:
                (orch / "PAUSE").write_text("", encoding="utf-8")
            return self._send(200, {"ok": True})
        if u.path == "/api/push":
            err = push_save(orch, body if isinstance(body, dict) else {})
            return self._send(400 if err else 200, {"error": err} if err else {"ok": True})
        if u.path == "/api/push-test":
            err = push_test(orch)
            return self._send(502 if err else 200, {"error": err} if err else {"ok": True})
        if u.path == "/api/warm":
            name, act = str(body.get("model") or ""), "free" if body.get("action") == "free" else "warm"
            try:
                names = strata_server.installed() if strata_server.is_strata(name) else [m["name"] for m in _http_json("http://127.0.0.1:11434/api/tags").get("models", [])]
            except Exception:
                return self._send(503, {"error": "Ollama svarer ikke"})
            if name not in names and name + ":latest" in names:
                name += ":latest"
            if name not in names:
                return self._send(400, {"error": "ukendt model"})
            if (_WARM.get(name) or {}).get("state") != "loading":
                warm_model(name, act)
            return self._send(200, {"ok": True, "model": name})
        if u.path == "/api/settings":
            body = body if isinstance(body, dict) else {}
            if isinstance(body.get("changes"), dict):
                # Only what the user changed on this page is applied to the file as it is
                # now, so a page opened before someone else saved cannot undo their change.
                merged = migrate_settings(read_json(orch / "settings.json"))
                for k, v in body["changes"].items():
                    if k in SETTINGS_SPEC:
                        if v is None or str(v).strip() == "":
                            merged.pop(k, None)
                        else:
                            merged[k] = v
                body = merged
            elif not body.get("reset"):
                return self._send(400, {"error": "siden er forældet; genindlæs den"})
            s, err = clean_settings(body)
            if err:
                return self._send(400, {"error": err})
            save_settings(orch, s)
            return self._send(200, {"ok": True, "settings": s})
        return self._send(404, {"error": "ukendt"})


REVIEW_FIRST = "Projektet er ændret uden om orkestratoren siden sidste kørsel. Tryk »Review og vis« først"
GOAL_REACHED = "Planlæggeren vurderer, at målet er nået"


def is_finished(proj):
    import finish_check
    return finish_check.finished(Path(proj) / ".orch", read_plan(Path(proj) / ".orch")) is not None


def _route_projects(self, path, body):
    lst = dict(projects(self.orch))
    pid = str(body.get("id") or "")
    if path == "/api/start-cancel":
        cancel_queue()
        return self._send(200, {"ok": True})
    if path == "/api/project-remove":        # these two also know the archived ones
        code, out = remove_project(self, pid, body.get("files") is True)
        return self._send(code, out)
    if path == "/api/project-archive":
        return self._send(*archive_project(self, pid, body.get("on") is True))
    if pid not in lst:
        return self._send(404, {"error": "ukendt projekt"})
    target = lst[pid]
    if path == "/api/project-finish":
        err = finish_post(target, body)
        return self._send(409, {"error": err}) if err else self._send(200, {"ok": True, **finish_info(target)})
    if path == "/api/line":
        act = str(body.get("action") or "")
        if act not in ("add", "remove", "up"):
            return self._send(400, {"error": "ukendt valg"})
        if act == "add" and outside_locked(target, fresh=True):
            return self._send(409, {"error": REVIEW_FIRST, "review": True})
        if act == "add" and is_finished(target):
            return self._send(409, {"error": GOAL_REACHED, "finished": True})
        d = line_edit(pid, act)
        return self._send(200, {"ok": True, "line": d["ids"]})
    if path == "/api/select":
        c = f"{PCOOKIE}={pid}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax"
        return self._send(200, {"ok": True}, extra={"Set-Cookie": c})
    if path == "/api/project-review":
        err = outside_review(target, body)
        return self._send(409, {"error": err}) if err else self._send(200, {"ok": True, **outside_info(target)})
    if path == "/api/project-pause":
        orch = target / ".orch"
        if body.get("cancel"):
            for p in orch.glob("PAUSE*"):
                p.unlink(missing_ok=True)
        elif project_running(target):
            (orch / "PAUSE").write_text("", encoding="utf-8")
        else:
            return self._send(409, {"error": f"{target.name} kører ikke"})
        return self._send(200, {"ok": True})
    # /api/start
    if project_running(target):
        return self._send(409, {"error": f"{target.name} kører allerede"})
    if milestone_test.working(target / ".orch"):
        return self._send(409, {"error": milestone_test.BUSY})
    if outside_locked(target, fresh=True):
        return self._send(409, {"error": REVIEW_FIRST, "review": True})
    import finish_check
    if finish_check.working(target / ".orch"):
        return self._send(409, {"error": finish_check.BUSY, "finished": True})
    if body.get("again") is not True and is_finished(target):      # it would only ask the planner, and stop again
        return self._send(409, {"error": GOAL_REACHED, "finished": True})
    busy = [d for i, d in lst.items() if i != pid and project_running(d)]
    if busy:
        other = busy[0]
        if not body.get("after_pause"):
            return self._send(409, {"error": f"{' og '.join(d.name for d in busy)} kører", "busy": other.name})
        added = not any((other / ".orch").glob("PAUSE*"))
        (other / ".orch" / "PAUSE").write_text("", encoding="utf-8")
        tmp = QUEUE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"id": pid, "name": target.name, "after": str(other),
                                   "after_name": other.name, "paused_by_queue": added,
                                   "at": time.time()}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, QUEUE_FILE)
        return self._send(200, {"ok": True, "queued": True, "after": other.name})
    try:
        launch_run(target)
    except OSError as e:
        return self._send(500, {"error": f"kunne ikke starte: {e}"})
    QUEUE_FILE.unlink(missing_ok=True)
    if pid in line_read()["ids"]:
        line_edit(pid, "remove")
    return self._send(200, {"ok": True, "started": target.name})


NO_PROJECT = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>Orchestrator</title><body style="font:16px system-ui;background:#14161a;color:#e9edf2;padding:24px">
<h2>Ingen projekter endnu</h2><p>Kør <code>orchestrator.py init &lt;projekt&gt; --goal-file …</code> på pc'en,
så dukker projektet op her.</p>"""


def addresses(port):
    """Links to show the user: localhost, LAN and Tailscale (name first, if known)."""
    out = []
    ts_name, ts_ips = None, []
    try:
        r = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True,
                           timeout=5, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            self_ = (json.loads(r.stdout).get("Self") or {})
            ts_name = (self_.get("DNSName") or "").rstrip(".") or None
            ts_ips = [ip for ip in self_.get("TailscaleIPs") or [] if ":" not in ip]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    for url in serve_urls(port):   # `tailscale serve` in front of us: https, no firewall rule needed
        out.append(("Tailscale", url))
    if ts_name:
        out.append(("Tailscale", f"http://{ts_name}:{port}"))
    for ip in ts_ips:
        out.append(("Tailscale", f"http://{ip}:{port}"))
    try:
        ips = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        ips = []
    for ip in ips:
        if ip.startswith("127.") or ip in ts_ips:
            continue
        a, b = (int(x) for x in ip.split(".")[:2])
        kind = "Tailscale" if a == 100 and 64 <= b <= 127 else "hjemmenet"
        out.append((kind, f"http://{ip}:{port}"))
    out.append(("denne pc", f"http://localhost:{port}"))
    return out


def serve_urls(port):
    """https addresses that `tailscale serve` proxies to this port (e.g. after
    `tailscale serve --bg 8765`)."""
    try:
        r = subprocess.run(["tailscale", "serve", "status", "--json"], capture_output=True, text=True,
                           timeout=5, encoding="utf-8", errors="replace")
        web = (json.loads(r.stdout or "{}") or {}).get("Web") or {} if r.returncode == 0 else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    urls = []
    for hostport, cfg in web.items():
        for path, h in ((cfg or {}).get("Handlers") or {}).items():
            proxy = str((h or {}).get("Proxy") or "").rstrip("/")
            if path == "/" and re.search(rf"(localhost|127\.0\.0\.1):{port}$", proxy):
                host, _, p = hostport.rpartition(":")
                urls.append(f"https://{host}" + ("" if p == "443" else f":{p}"))
    return urls


def phone_url(port):
    """Best address for links in push messages (no key: the phone has the cookie)."""
    for kind, url in addresses(port):
        if kind == "Tailscale":
            return url
    return None


def serve(orch, port=DEFAULT_PORT, host=DEFAULT_HOST):
    """Create the server (raises OSError if the port is taken). orch=None: no project of its
    own (the always-on web service); the page then shows a registered project."""
    orch = Path(orch) if orch else None
    if orch is not None:
        register_project(orch.parent)
    start_queue_thread()
    h = type("H", (Handler,), {"orch": orch, "orch_default": orch, "key": token()})
    # No SO_REUSEADDR: on Windows it lets a second server bind the same port, and the two
    # then answer requests at random (old and new page mixed). Fail instead.
    cls = type("Srv", (ThreadingHTTPServer,), {"allow_reuse_address": False})
    srv = cls((host, port), h)
    srv.daemon_threads = True
    threading.Thread(target=bench_queue_loop, daemon=True, name="benchqueue").start()   # every web start, incl. "web --wait"
    return srv


def describe(port, say=print):
    k = token()
    say(f"Webside (mobil): åbn ÉN gang med nøglen, så husker telefonen den:")
    for kind, url in addresses(port):
        say(f"  {kind:10} {url}/?k={k}")


def port_in_use(port, host="127.0.0.1"):
    """True if something already listens on the port (another run or the web service)."""
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def start_background(orch, port=DEFAULT_PORT, host=DEFAULT_HOST, say=print):
    """Start in a daemon thread; never raises (the web view must not stop a run)."""
    try:
        srv = serve(orch, port, host)
    except OSError as e:
        say(f"Webside ikke startet (port {port} optaget? {e}). Kør evt. 'web' for sig.")
        return None
    threading.Thread(target=srv.serve_forever, daemon=True, name="webview").start()
    describe(port, say)
    return srv


# ---------------------------------------------------------------- static content
MANIFEST = json.dumps({
    "name": "Orchestrator", "short_name": "Orchestrator", "start_url": "/",
    "display": "standalone", "background_color": "#14161a", "theme_color": "#14161a",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]})

ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="14" fill="#14161a"/>
<circle cx="32" cy="32" r="7" fill="#7cc4ff"/>
<g stroke="#7cc4ff" stroke-width="4" stroke-linecap="round">
<line x1="32" y1="25" x2="32" y2="12"/><line x1="38" y1="36" x2="49" y2="43"/>
<line x1="26" y1="36" x2="15" y2="43"/></g>
<g fill="#e9edf2"><circle cx="32" cy="10" r="5"/><circle cx="51" cy="44" r="5"/>
<circle cx="13" cy="44" r="5"/></g></svg>"""

LOCKED = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>Orchestrator</title><body style="font:16px system-ui;background:#14161a;color:#e9edf2;padding:24px">
<h2>Ingen adgang</h2><p>Åbn linket med <code>?k=…</code>, som orchestratoren skriver ved start
(eller se <code>web-token.txt</code> i orchestrator-mappen). Bagefter husker browseren nøglen.</p>
<script>/* opened from another app: an old SameSite=Strict cookie is only sent on a same-site
reload, so try that once */
if (!sessionStorage.getItem("orchRetry")) { sessionStorage.setItem("orchRetry","1"); location.reload(); }
else sessionStorage.removeItem("orchRetry");</script>"""

PAGE = r"""<!doctype html>
<html lang="da"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#14161a">
<link rel="manifest" href="/manifest.json">
<link rel="icon" href="/icon.svg">
<title>@@PROJECT@@ · Orchestrator</title>
<style>
:root{--bg:#14161a;--panel:#1d2026;--line:#2c3038;--text:#e9edf2;--dim:#9aa3ae;
  --blue:#7cc4ff;--green:#6fd08c;--amber:#f2c14e;--red:#ff7a7a;--violet:#c4a7ff}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);
  font:15px/1.4 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
body{display:flex;flex-direction:column;height:100dvh}
/* the installed app: 100dvh can be taller than what Android shows, which hid the footer's buttons */
@media (display-mode: standalone){ body{position:fixed;inset:0;height:auto} }
header{position:relative;overflow:hidden;padding:10px 14px 8px;padding-top:max(10px,env(safe-area-inset-top));
  border-bottom:1px solid var(--line);background:var(--panel)}
header>*:not(#xp){position:relative;z-index:1}
#xp{position:absolute;inset:0;pointer-events:none}
#xpd{position:absolute;left:0;top:0;bottom:0;width:0;background:linear-gradient(90deg,rgba(111,208,140,.14),rgba(111,208,140,.30));
  box-shadow:inset -2px 0 0 rgba(111,208,140,.55);transition:width 1.2s ease}
#xpc{position:absolute;top:0;bottom:0;width:0;transition:left 1.2s ease,width 1.2s ease;
  background:repeating-linear-gradient(-45deg,rgba(111,208,140,.13) 0 8px,rgba(111,208,140,.05) 8px 16px);
  background-size:22.6px 22.6px;animation:xpmove 1.5s linear infinite}
@keyframes xpmove{to{background-position:22.6px 0}}
#xpbar{position:absolute;left:0;bottom:0;height:3px;width:0;background:var(--green);transition:width 1.2s ease;
  box-shadow:0 0 8px var(--green)}
header.lvl #xpd{background:rgba(111,208,140,.45);transition:width 1.2s ease,background .3s}

.row{display:flex;align-items:center;gap:8px}
h1{font-size:17px;margin:0;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pill{font-size:12px;padding:3px 9px;border-radius:99px;background:#2a2e36;color:var(--dim);white-space:nowrap}
.pill.run{background:#1f3a29;color:var(--green)}
#atm{border:0;font-family:inherit;font-variant-numeric:tabular-nums;cursor:pointer;flex:none} #atm.lo{background:#3d3418;color:var(--amber)} #atm.out{background:#3a2222;color:var(--red)}
h1#pjbtn{cursor:pointer;flex:0 1 auto;display:flex;align-items:center;gap:5px;min-width:0}
h1#pjbtn span{overflow:hidden;text-overflow:ellipsis}
#other{display:none;width:calc(100% - 24px);max-width:760px;margin:8px auto 0;padding:10px 14px;border-radius:12px;align-items:center;gap:12px;
  text-align:left;font:14px system-ui;cursor:pointer;background:#16301f;border:1px solid #2f6b45;color:var(--text);flex:none}
#other.show{display:flex} #other.ask{background:#33290f;border-color:#c79a2e}
#other span{flex:1;min-width:0;overflow-wrap:anywhere} #other b{flex:none;font-weight:600}
h1#pjbtn::after{content:"▾";font-size:13px;color:var(--dim);flex:none}
#pjq{font-size:12px;color:var(--amber);white-space:nowrap}
#hpw{display:inline-flex;align-items:center;gap:6px;min-width:0;overflow:hidden;font-size:13px;color:var(--dim);white-space:nowrap}
#hpw:empty{display:none} #hpw{padding:4px 5px 10px;margin:-4px -5px -10px}   /* room for the buttons' shadow, which overflow:hidden would cut */
#hpw .pw{display:inline-flex;align-items:center;gap:4px;padding:2px 9px;border-radius:99px;background:#1c2028;border:1px solid var(--line);overflow:hidden;text-overflow:ellipsis}
#hpw .pw b{color:var(--text);font-weight:600} #hpw .ar{color:#5c6370}
#hpw button.pw,#setstat button.sb{font:inherit;color:inherit;cursor:pointer;padding:4px 12px;border:1px solid #434c5a;background:linear-gradient(180deg,#363e4a,#232932);
  box-shadow:0 3px 8px rgba(0,0,0,.45),inset 0 1px 0 rgba(255,255,255,.14),inset 0 -2px 3px rgba(0,0,0,.25);transition:background .15s,box-shadow .15s,transform .1s}
#hpw button.pw:hover,#setstat button.sb:hover{border-color:#5b6b80;background:linear-gradient(180deg,#414b59,#2a313c)}
#hpw button.pw:active,#setstat button.sb:active{transform:translateY(1px);box-shadow:0 1px 3px rgba(0,0,0,.5),inset 0 2px 4px rgba(0,0,0,.35)}
#hpw button.pw.sky{flex:none}
#hpw .sky u{position:relative;width:26px;height:14px;margin-left:2px;border-radius:99px;background:#4a5260;text-decoration:none}
#hpw .sky u::after{content:"";position:absolute;top:2px;left:2px;width:10px;height:10px;border-radius:50%;background:#dfe5ec;transition:left .15s}
#hpw .sky.on u{background:#3b82c4} #hpw .sky.on u::after{left:14px}
#hpw .pw i{font-style:normal;font-size:10px;color:#6b7380}
.lr .rn{display:inline-block;padding:0 7px;border-radius:99px;background:#3d3418;color:#ffe08a;font-size:12px}
#hpw .pwc{display:inline-flex;flex-direction:column;align-items:flex-end;gap:3px;min-width:0}
#hpw:has(.pnext){align-items:flex-start} #hpw .pwc>button.pw{max-width:100%}
#hpw button.pw.pnext{display:block;max-width:100%;box-sizing:border-box;text-overflow:ellipsis;padding:1px 8px;font-size:11px;text-align:center;white-space:nowrap;color:#ffe08a;
  background:#3d3418;border-color:#7a6520}
#hpw .pw .tps{margin-left:4px;padding-left:7px;border-left:1px solid #3a404c;color:#f2c84b;font-weight:600;font-variant-numeric:tabular-nums}
#qpick{position:fixed;inset:0;z-index:60;display:none;background:#0008;align-items:flex-start;justify-content:center;padding-top:70px}
#qpick.on{display:flex}
#qpick .qb{width:min(480px,94vw);max-height:75vh;overflow:auto;background:#191c22;border:1px solid var(--line);border-radius:14px;padding:10px;box-shadow:0 12px 40px #000a}
#qpick h3{margin:2px 6px 8px;font-size:15px} #qpick .qn{margin:0 6px 8px;font-size:12px;color:var(--dim)}
#qpick .qg{margin:10px 6px 4px;font-size:11.5px;letter-spacing:.05em;color:var(--dim);text-transform:uppercase}
#qpick .qo{display:flex;width:100%;align-items:center;gap:8px;text-align:left;padding:9px 10px;margin:2px 0;border-radius:10px;border:1px solid transparent;background:none;color:var(--text);font:inherit;font-size:14px;cursor:pointer}
#qpick .qo:hover{background:#232833} #qpick .qo.cur{border-color:#3b5f8a;background:#1c2634}
.fvr{display:flex;align-items:center} .fvr>button:first-child{flex:1;min-width:0}   /* a model and its heart */
button.fv{flex:none;width:38px;height:40px;padding:0;border:0;border-radius:10px;background:none;color:#6b7380;font-size:21px;line-height:1;cursor:pointer}
@media (max-width:640px){ #qpick button.fv,#qpick .fvr>i{width:32px} }
button.fv:hover{background:#2a303b;color:#ff8fa3} button.fv.on{color:#ff5c77} .fvr>i{flex:none;width:38px}
.mopt.off{cursor:not-allowed} .mopt.off .nm,.mopt.off .mmeta{opacity:.38} .mopt .why{color:var(--amber);font-size:12px;margin-top:2px}
#qpick .qo.off{cursor:not-allowed} #qpick .qo.off:hover{background:none} #qpick .qo.off .nm,#qpick .qo.off .cx,#qpick .qo.off em{color:#5c6470} #qpick .qo .why{display:block;margin-top:2px;color:var(--amber);font-size:11.5px}
#qpick .qo .tk{display:block;color:#9fc9ff;font-size:11.5px;font-weight:400;margin-top:1px} #qpick .qo small{color:var(--dim);font-size:11.5px} #qpick .qr{margin-left:auto;display:flex;align-items:center;gap:10px;flex:none}
#qpick .qo .nm{min-width:0} #qpick .qo .st{display:block;margin-top:2px;color:#f2c84b;font-size:12px;font-weight:600;white-space:nowrap;font-variant-numeric:tabular-nums}
#qpick .qo .pr{display:inline-block;padding:0 7px;border-radius:99px;font-size:11px;font-weight:600;line-height:17px;white-space:nowrap}
#qpick .qo .pr.low{background:#1f3a29;color:var(--green)} #qpick .qo .pr.high{background:#3a2222;color:#ff9b9b} #qpick .qo .pr.usd{background:#3d3418;color:var(--amber)}
#qpick .qo .cx{min-width:34px;text-align:right;font-size:12px;font-weight:600;color:#a9c7ee;font-variant-numeric:tabular-nums}
/* phone: the small facts stand under each other, so the name keeps its room beside the heart */
@media (max-width:640px){ #qpick .qr{flex-direction:column;align-items:flex-end;gap:1px} #qpick .qo em:empty{display:none} #qpick .qo small{max-width:110px;text-align:right} }
#qpick .qo em{font-style:normal;font-size:12px;font-weight:600;min-width:86px;text-align:right;color:var(--green);font-variant-numeric:tabular-nums} #qpick .qo em.slow{color:var(--amber)} #qpick .qo em.bad{color:#ff9b9b;font-weight:400}
@media (max-width:640px){ #hpw{font-size:11.5px;gap:3px} #hpw .pw,#hpw button.pw{padding:2px 7px} #hpw .lb{display:none} }
/* phone: the squeezed worker button is too narrow for the chosen model's name, so it gets the whole row below */
@media (max-width:640px){ #hpw:has(.pnext){position:relative;padding-bottom:22px;margin-bottom:-12px}
  #hpw button.pw.pnext{position:absolute;left:5px;right:5px;top:29px;max-width:none} }
#pj{position:fixed;left:0;right:0;top:0;z-index:41;max-height:85vh;overflow:auto;background:var(--panel);
  border-bottom:1px solid var(--line);border-radius:0 0 16px 16px;padding:12px 12px 14px;
  padding-top:max(12px,env(safe-area-inset-top));transform:translateY(-105%);visibility:hidden;
  transition:transform .25s ease,visibility 0s .25s;box-shadow:0 10px 30px #0008}
#pj.show{transform:none;visibility:visible;transition:transform .28s cubic-bezier(.2,.9,.3,1)}
#pj h2{font-size:15px;margin:2px 4px 10px;color:var(--dim);font-weight:600;display:flex;align-items:center}
#pj h2 button{margin-left:auto;background:none;border:0;color:var(--dim);font-size:20px;cursor:pointer}
.pjr{border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin-bottom:8px;background:#1b1e24}
.pjr.cur{border-color:var(--blue);box-shadow:inset 3px 0 0 var(--blue)}
.pjr .t{display:flex;align-items:center;gap:8px}
.pjr .n{font-weight:700;font-size:16px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pjr .m{font-size:13px;color:#c9d1db;margin-top:5px}
.pjr .s{font-size:12.5px;color:var(--dim);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pjr .b{display:flex;gap:8px;margin-top:9px;flex-wrap:wrap}
.pjr .b button{font-size:14px;padding:7px 12px;border-radius:10px;border:1px solid var(--line);
  background:#262a31;color:var(--text);cursor:pointer}
.pjr .b button.go{background:#1f3a29;border-color:#2f6b45;color:var(--green)}
.pjr .b button.rv{background:#1c2a3a;border-color:#2e5478;color:var(--blue)}
.pjr .b button:disabled{opacity:.4;cursor:not-allowed}
.pjr .o{font-size:12.5px;color:var(--amber);margin-top:4px} .pjr .o.ok{color:var(--dim)}
.orv{border:1px solid var(--line);border-radius:11px;padding:9px 11px;margin:0 0 8px;font-size:14px;overflow-wrap:anywhere}
.orv small{display:block;color:var(--dim);font-size:13px;margin-top:3px}
.orv .v{float:right;margin-left:8px;font-size:12.5px;color:var(--amber)} .orv .v.ok{color:var(--green)}
.orvw{display:flex;gap:10px;align-items:center;margin:4px 2px 12px}
.orvd{font-size:13px;color:var(--dim);margin:0 2px 12px} .orvd div{margin-top:4px;overflow-wrap:anywhere}
.pjr .b button.rm{color:var(--dim)} .pjr .b button.ar{margin-left:auto;color:var(--dim)}
.pill.fin{background:#1f3a29;color:var(--green)}
.pja{margin:12px 2px 4px} .pja>summary{cursor:pointer;color:var(--dim);font-size:14px;padding:6px 2px} .pja .pjr{opacity:.85}
.fcv{border:1px solid var(--line);border-left:4px solid var(--amber);border-radius:11px;padding:10px 12px;margin:0 0 10px;font-size:15px;overflow-wrap:anywhere}
.fcv.yes,.fcv.user{border-left-color:var(--green)} .fcv.no{border-left-color:var(--red)} .fcv p{margin:6px 0 0;font-size:14px}
.fch{font-size:13px;color:var(--dim);margin:14px 2px 6px;font-weight:600}
.fcr{display:flex;gap:9px;padding:6px 2px;font-size:14px;border-bottom:1px solid var(--line)} .fcr>i{font-style:normal;flex:none;width:20px;text-align:center}
.fcr>div{flex:1;min-width:0;overflow-wrap:anywhere} .fcr small{display:block;color:var(--dim);font-size:13px;margin-top:2px}
.fcr details{font-size:13px;color:var(--dim);margin-top:3px} .fcr summary{cursor:pointer} .fcr details div{margin-top:4px}
.fcr pre{margin:5px 0 0;padding:8px 10px;border-radius:9px;background:#101318;border:1px solid var(--line);font:12px/1.5 ui-monospace,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;max-height:200px;overflow:auto}
.fcr button{font:inherit;font-size:13px;margin-top:6px;padding:5px 11px;border-radius:9px;border:1px solid var(--line);background:#22262e;color:var(--text);cursor:pointer} .fcr button:disabled{opacity:.5}
.pjr .b button.pz{background:#3d3418;border-color:#6b5720;color:var(--amber)}
#pjnew{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 10px} #pjnew button{flex:1 1 240px;padding:11px;border-radius:12px;font-size:14px}
.apr{align-items:flex-start} .apr small{display:block;margin-top:2px} .apr em{flex:none;font-style:normal;font-size:12.5px;color:var(--green)} .apr:disabled{opacity:.55;cursor:default}
#aplist{max-height:46vh;overflow:auto;margin-top:8px} #aperr:empty{display:none} .rev .apath{overflow-wrap:anywhere}
.rev label{display:block;font-size:12.5px;color:var(--dim);margin:12px 2px 5px}
.rev .rsec{display:flex;align-items:center;gap:8px;margin:20px 2px 2px;font-size:12px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:#8ea0b6}
.rev .rsec::after{content:"";flex:1;height:1px;background:linear-gradient(90deg,var(--line),transparent)}
.rev .rsec:first-child{margin-top:4px}
.rev input[type=text],.rev textarea,.rev select{width:100%;box-sizing:border-box;font:inherit;font-size:15px;padding:9px 11px;border-radius:10px;border:1px solid var(--line);background:#14161a;color:var(--text);transition:border-color .15s,box-shadow .15s}
.rev select{appearance:none;-webkit-appearance:none;padding-right:34px;cursor:pointer;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' viewBox='0 0 12 8'%3E%3Cpath fill='none' stroke='%239aa3ae' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round' d='M1 1.5 6 6.5 11 1.5'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 12px center} .rev select:disabled{opacity:.6;cursor:default}
.rev input[type=text]:focus,.rev textarea:focus,.rev select:focus{outline:none;border-color:#4f82c4;box-shadow:0 0 0 3px rgba(124,196,255,.15)}
.rev textarea{min-height:92px;resize:vertical}
.micw{position:relative;display:block;min-width:0} .micw>input,.micw>textarea{width:100%!important;max-width:none!important;box-sizing:border-box;padding-right:44px!important}
.micw>.mic{position:absolute;right:5px;top:50%;transform:translateY(-50%);width:32px;height:min(32px,calc(100% - 4px));padding:0;border:0;border-radius:9px;background:#ffffff12;color:var(--text);font-size:15px;line-height:1;cursor:pointer}
.micw.ta>.mic{top:7px;height:32px;transform:none} .micw>.mic:hover{background:#ffffff24}
#logbar:not(.srch) .micw,.micw:has(>[style*="display: none"]){display:none}   /* a hidden field hides its microphone */
.micw>.mic.on{background:#8a2626;color:#fff;animation:pulse 1s ease-in-out infinite}
.rev .rf{display:flex;gap:8px} .rev .rf input,.rev .rf textarea{flex:1;min-width:0} .rev #rvfile{min-height:0;resize:none;white-space:pre;overflow:auto;scrollbar-width:none} .rev .rf button{align-self:flex-start}
.fb:not(:empty){margin-top:8px;padding:10px;border-radius:11px;border:1px solid #2e5478;background:#14161a}
.fbp{display:flex;flex-wrap:wrap;gap:6px} .fbp button{padding:6px 10px;font-size:13px}
.rev .rup{width:100%;margin-top:8px;padding:11px} .upl:not(:empty){margin-top:8px;padding:10px 12px;border-radius:11px;border:1px solid #2e5478;background:#14161a;font-size:14px}
.upl .upt{display:flex;gap:9px;align-items:center} .upl .upt span{flex:1;min-width:0;overflow-wrap:anywhere} .upl .gnote{margin:7px 0 0}
.upl .upb{height:6px;margin-top:9px;border-radius:3px;background:#2a313c;overflow:hidden} .upl .upb i{display:block;height:100%;background:#7cc4ff}
#rvdest{overflow-wrap:anywhere} .fbh{margin:9px 2px 6px;font-size:13px;font-weight:600;overflow-wrap:anywhere} .fbl{max-height:260px;overflow:auto}
.fbr{display:flex;gap:9px;align-items:center;width:100%;padding:9px 8px;margin:0;border:0;border-radius:8px;background:none;text-align:left;font-size:14px}
.fbr:hover{background:#222a35} .fbr.on{background:#24405e} .fbr i{font-style:normal;flex:none} .fbr span{flex:1;min-width:0;overflow-wrap:anywhere} .fbr small{color:var(--dim);flex:none}
.fbf{display:flex;flex-wrap:wrap;gap:8px;margin-top:9px} .fbf[hidden]{display:none} .fbf input{flex:1 1 160px!important;width:auto!important;min-width:0} .fbf button{flex:none}
.rev .revl{display:flex;gap:9px;align-items:center;color:var(--text);font-size:14px}
.rev .orules{max-height:230px;font-size:12px;color:#b9c2cd}
.rev .rgo{width:100%;padding:13px;margin-top:16px;font-size:15px;border-radius:12px;box-shadow:0 4px 14px rgba(124,196,255,.22)}
.rev button.pri.rgo{background:linear-gradient(180deg,#8fccff,#5ea6ef)}
.rev .rt{display:flex;gap:9px;align-items:center;padding:8px 2px;border-top:1px solid var(--line);font-size:13.5px}
.rev .rt span{flex:1;min-width:0} .rev .rt small{display:block;color:var(--dim)}
.rev .rs{font-size:14px;padding:4px 2px} .rev .rs.old{color:var(--dim)}
.rev .rerr{color:#ff9b9b;font-size:14px;margin:12px 2px;overflow-wrap:anywhere}
#pjback{position:fixed;inset:0;z-index:40;background:#000a;opacity:0;pointer-events:none;transition:opacity .25s}
#pjback.show{opacity:1;pointer-events:auto}
.pill.ask{background:#3d3418;color:var(--amber)}
#plnow{display:flex;align-items:center;gap:12px;width:100%;margin:9px 0 0;padding:12px 16px;border:1px solid #8a6fe0;border-radius:14px;
  background:linear-gradient(90deg,#4a3787,#2c2450);color:#fff;font:inherit;font-size:16px;text-align:left;cursor:pointer}
#plnow[hidden]{display:none} #plnow:hover{border-color:#b7a2ff}
#plnow i{flex:none;font-style:normal;font-size:24px;line-height:1;animation:pulse 1.6s ease-in-out infinite}
#plnow b{flex:none;font-size:20px;letter-spacing:.05em} #plnow u{flex:none;margin-left:auto;text-decoration:none;font-variant-numeric:tabular-nums}
#plnow span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#ddd3ff}
#plnow.rv{border-color:#ffe08a;background:linear-gradient(90deg,#f7cb4d,#d9a32c);color:#231a02} #plnow.rv:hover{border-color:#fff} #plnow.rv span{color:#463506}
.pill.off{background:#3a2222;color:var(--red)}
.pill.net{background:#3a2222;color:var(--red)}
/* the header "now" card: what the orchestrator/model is doing right now (phase, task, last line) */
#hnow{--hc:#c9d1db;--hb:#262a31;margin-top:7px;padding:8px 10px 8px 12px;border-radius:12px;
  background:linear-gradient(180deg,rgba(255,255,255,.035),rgba(255,255,255,.01));border:1px solid #2c323b;
  border-left:3px solid var(--hc);transition:border-color .3s}
#hnow .hn1{display:flex;align-items:center;flex-wrap:wrap;gap:5px 8px;min-width:0}
#hnow .hph{flex:none;max-width:100%;box-sizing:border-box;overflow:hidden;text-overflow:ellipsis;font-weight:700;font-size:17px;padding:3px 11px;border-radius:99px;background:var(--hb);color:var(--hc);
  white-space:nowrap;transition:background .3s,color .3s}
#hnow .hph.run::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:currentColor;
  margin-right:7px;vertical-align:1px;animation:pulse 1.4s ease-in-out infinite;box-shadow:0 0 8px currentColor}
#hnow .hc{color:var(--dim);font-size:14px;white-space:nowrap} #hnow .hc b{color:var(--text);font-weight:600}
#hnow .hctx{display:inline-flex;align-items:center;gap:5px;margin-left:auto;color:var(--dim);font-size:13.5px;white-space:nowrap}
#hnow .bar{width:46px;height:6px;border-radius:3px;background:#2a2e36;overflow:hidden}
#hnow .bar i{display:block;height:100%;background:linear-gradient(90deg,#6fd08c,#9be3b0)}
#hnow .bar.hi i{background:linear-gradient(90deg,#e0b44a,#f0cf73)} #hnow .bar.max i{background:linear-gradient(90deg,#e06a6a,#ff9b9b)}
#hnow .hdo{margin-top:7px;font-size:15.5px;line-height:1.35;display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 8px;min-width:0}
#hnow .hdo:empty,#hnow .hact:empty,#hnow .hwhim:empty{display:none}
/* a long command is cut off with "…" instead of running out of the card and under the gauges */
#hnow .hact{color:#dfe5ec;font-weight:600;min-width:0;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#hnow .hact .k-tool{display:inline}
#hnow .hact .tag{display:inline-block;min-width:3.4em;margin-right:7px;padding:0 6px;border-radius:6px;background:#1f2a38;color:var(--blue);font-weight:600;text-align:center}
#hnow .hact .tag.t-read{background:#1c2a3b;color:#8fc1ff} #hnow .hact .tag.t-edit{background:#33290f;color:#f0c66b}
#hnow .hact .tag.t-run{background:#15302f;color:#7fe0d2} #hnow .hact .tag.t-oth{background:#2a2e36;color:#b9c1cc}
#hnow .hact .tag.t-gh{background:#3a1f2b;color:#ff9fb8} #hnow .hact .tag.t-rea{background:#2b2342;color:#c9b0ff}
#hnow .hact .dir{color:var(--dim)} #hnow .hact b{color:#e6eef7;font-weight:600}
#hnow .hact .cmd{color:#c4d3e2} #hnow .hact .ex{margin-left:4px;font:12px system-ui,sans-serif;color:var(--dim)}
#hnow .hact .dl{color:#ff9b9b} #hnow .hact .ad{color:#8fe0a8}
#hnow .hwhim{font-style:italic;font-size:14.5px;background:linear-gradient(90deg,var(--hc) 0%,#fff 45%,var(--hc) 90%);background-size:220% 100%;
  -webkit-background-clip:text;background-clip:text;color:transparent;animation:hshim 2.6s linear infinite}
#hnow .hwhim.plain{animation:none;background:none;color:var(--dim)}
#hnow .hwt{display:flex;align-items:center;gap:10px;margin-top:8px}
#set[data-g="run"]>[data-g="test"],#set[data-g="run"]>[data-g="sys"],
#set[data-g="test"]>[data-g="run"],#set[data-g="test"]>[data-g="sys"],
#set[data-g="sys"]>[data-g="run"],#set[data-g="sys"]>[data-g="test"]{display:none!important}
#set[data-g="test"] #setdiff,#set[data-g="sys"] #setdiff,#set[data-g="test"] #setbar,#set[data-g="sys"] #setbar{display:none!important}
.bcmpw{overflow-x:auto;margin:6px 0}
.bcmp table{width:100%;border-collapse:collapse;font-size:13px}
.bcmp th{text-align:left;font-weight:600;color:var(--dim);padding:5px 6px;border-bottom:1px solid var(--line);white-space:nowrap}
.bcmp td{padding:5px 6px;border-bottom:1px solid var(--line);white-space:nowrap;font-variant-numeric:tabular-nums}
.bcmp td small{color:var(--dim);margin-left:3px;font-size:11px}
.bcmp td .g{color:var(--green);font-weight:700} .bcmp td .y{color:var(--amber);font-weight:700} .bcmp td .r{color:var(--red);font-weight:700}
#pinfo .tln{color:var(--dim);font-weight:600}
#pinfo .tlb{height:9px;border-radius:5px;background:#2a2e36;overflow:hidden}
#pinfo .tlb i{display:block;height:100%;border-radius:5px;background:var(--green)}
#pinfo .tlb i.hi{background:var(--amber)} #pinfo .tlb i.max{background:var(--red)}
#pinfo .prep{display:flex;height:12px;border-radius:6px;overflow:hidden;margin:2px 0 8px} #pinfo .prep i{background:var(--green)} #pinfo .prep u{background:var(--amber)}
#pinfo .tlv{color:var(--dim);white-space:nowrap;font-variant-numeric:tabular-nums;font-size:12px}
#hnow{position:relative;padding-right:330px}
#hnow .hctx{display:none}
#rings{position:absolute;right:10px;top:50%;transform:translateY(-50%);display:flex;gap:8px}
.hring{position:relative;width:56px;height:56px;border-radius:50%;
  background:radial-gradient(circle at 50% 35%,#2f343e 0%,#1d2027 62%,#13151a 100%);
  box-shadow:0 5px 9px rgba(0,0,0,.6),0 1px 2px rgba(0,0,0,.45),inset 0 2px 3px rgba(255,255,255,.07),inset 0 -3px 5px rgba(0,0,0,.5)}
.hring::after{content:"";position:absolute;inset:0;border-radius:50%;pointer-events:none;
  background:linear-gradient(180deg,rgba(255,255,255,.22),rgba(255,255,255,0) 55%);
  -webkit-mask:radial-gradient(farthest-side,transparent 69%,#000 71%,#000 92%,transparent 94%);
  mask:radial-gradient(farthest-side,transparent 69%,#000 71%,#000 92%,transparent 94%)}
.hring svg{width:100%;height:100%;transform:rotate(-90deg);filter:drop-shadow(0 1px 1px rgba(0,0,0,.7)) drop-shadow(0 -1px 0 rgba(255,255,255,.08))}
.hring circle{fill:none;stroke-width:5}
.hring .gt{stroke:#2a2e36}
.hring .gv{stroke:var(--green);stroke-linecap:round;stroke-dasharray:113.1;stroke-dashoffset:113.1;transition:stroke-dashoffset .8s ease,stroke .4s}
.hring.hi .gv{stroke:var(--amber)} .hring.max .gv{stroke:var(--red)}
#ctxg .gv{stroke:#b49cff} #ctxg.hi .gv{stroke:var(--amber)} #ctxg.max .gv{stroke:var(--red)} #ctxg small{font-size:7.5px;letter-spacing:.02em}
#ramg .gv{stroke:#5fd4c4} #ramg.hi .gv{stroke:var(--amber)} #ramg.max .gv{stroke:var(--red)}
#tmpg .gv{stroke:#ff9f6b} #tmpg.hi .gv{stroke:var(--amber)} #tmpg.max .gv{stroke:var(--red)}
#vramg .gv{stroke:#7fb4ff} #vramg.hi .gv{stroke:var(--amber)} #vramg.max .gv{stroke:var(--red)}
.hring b{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font:700 14px ui-monospace,Consolas,monospace;
  color:var(--text);font-variant-numeric:tabular-nums;padding-bottom:7px}
.hring small{position:absolute;left:0;right:0;bottom:13px;text-align:center;font-size:9px;letter-spacing:.06em;color:var(--dim)}
.hring.off{opacity:.35}
#planng{display:none}
@property --p{syntax:'<number>';inherits:false;initial-value:0}
/* the filled part runs green -> yellow -> red along the ring, like a real gauge */
.hring .gv{display:none}
.hring .arc{position:absolute;inset:0;border-radius:50%;--p:0;
  background:conic-gradient(#3fcf6e 0%,#3fcf6e 45%,#f2c84b 62%,#f2c84b 74%,#ef5350 88%,#ef5350 100%);
  -webkit-mask:radial-gradient(farthest-side,transparent 69%,#000 71%,#000 92%,transparent 94%),conic-gradient(#000 calc(var(--p)*1%),transparent 0);
  -webkit-mask-composite:source-in;mask-composite:intersect;transition:--p .8s}
@media (max-width:640px){ #hnow{padding-right:112px} #hnow .hph{max-width:calc(100% + 104px)} #ramg,#tmpg{display:none} #vramg,#gpug{display:none} #planng{display:block} #ctxg small,#planng small{font-size:7px;letter-spacing:.02em} .hring{width:48px;height:48px} #rings{right:7px} .hring b{font-size:12px;padding-bottom:6px} .hring small{bottom:10px;font-size:8px} }
#hnow .hwt:empty{display:none}
#hnow .hwt .wb{flex:1;min-width:60px;max-width:520px;height:9px;border-radius:5px;background:#2a2e36;overflow:hidden;position:relative}
#hnow .hwt .wb i{position:absolute;inset:0 auto 0 0;border-radius:5px;background:linear-gradient(90deg,#b8862a,var(--amber));transition:width .9s linear}
#hnow .hwt .wb i::after{content:"";position:absolute;inset:0;background:repeating-linear-gradient(-45deg,rgba(255,255,255,.16) 0 6px,transparent 6px 12px);
  background-size:17px 17px;animation:xpmove 1.2s linear infinite}
#hnow .hwt .wt{font:600 14px ui-monospace,Consolas,monospace;color:#e9dcb8;white-space:nowrap;font-variant-numeric:tabular-nums}
#hnow .hwt .wt small{font:400 12.5px system-ui,sans-serif;color:var(--dim);margin-left:4px}
#hnow .hwt.over .wb i{background:linear-gradient(90deg,#c0603a,#e08a5a)}
@keyframes hshim{from{background-position:110% 0}to{background-position:-110% 0}}
#hnow.prompt{--hc:#a9d4ff;--hb:#1e3247} #hnow.think{--hc:#cdb8ff;--hb:#2c2440} #hnow.say{--hc:var(--green);--hb:#1f3a29}
#kill.armed{background:#b3261e;color:#fff;border-color:#ff6b6b}
#hnow.tool,#hnow.wait{--hc:var(--amber);--hb:#3d3418} #hnow.test{--hc:#8fe0e8;--hb:#173439}
#hnow.plan{--hc:#a9d4ff;--hb:#1e3247} #hnow.ask{--hc:var(--amber);--hb:#3d3418} #hnow.stop{--hc:var(--red);--hb:#3a2222} #hnow.fin{--hc:var(--green);--hb:#1f3a29}
#q{--qa:#f2c14e;--qb1:#33290f;--qb2:#1c1810;--qbd:#6b5720;--qi:#4a3a14;
  position:fixed;left:0;right:0;bottom:0;z-index:41;max-height:84vh;overflow:auto;overscroll-behavior:contain;
  padding:8px 14px calc(14px + env(safe-area-inset-bottom));border-radius:22px 22px 0 0;
  background:linear-gradient(170deg,var(--qb1),var(--qb2) 60%);border:1px solid var(--qbd);border-bottom:0;
  box-shadow:0 -10px 40px #000a;transform:translateY(105%);visibility:hidden;transition:transform .32s cubic-bezier(.2,.9,.3,1),visibility 0s .32s}
#q.show{transform:none;visibility:visible;transition:transform .32s cubic-bezier(.2,.9,.3,1)}
#q.t-ms{--qa:#8fc4ff;--qb1:#16263a;--qb2:#121820;--qbd:#2e5478;--qi:#1e3247}
#q.t-ok{--qa:#7fdc9c;--qb1:#16301f;--qb2:#111a14;--qbd:#2f6b45;--qi:#1f3a29}
#q.t-err{--qa:#ff9b9b;--qb1:#361c1c;--qb2:#1b1212;--qbd:#6a2c2c;--qi:#4a2424}
#qback{position:fixed;inset:0;z-index:40;background:#000a;opacity:0;pointer-events:none;transition:opacity .3s}
#qback.show{opacity:1;pointer-events:auto}
.qgrab{display:block;width:42px;height:5px;border-radius:3px;background:var(--qbd);margin:2px auto 12px;padding:0}
.qhead{display:flex;gap:11px;align-items:center;margin-bottom:10px;touch-action:none}
.qic{width:42px;height:42px;flex:none;border-radius:14px;display:grid;place-items:center;background:var(--qi);font-size:22px;
  box-shadow:0 0 0 0 var(--qa);animation:qping 2.4s ease-out infinite}
@keyframes qping{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--qa) 45%,transparent)}70%,100%{box-shadow:0 0 0 12px transparent}}
.qt{font:700 17px system-ui,sans-serif;color:var(--qa)} #qsub{font-size:12.5px;color:#b8b2a2;margin-top:1px}
#qmin{margin-left:auto;flex:none;width:38px;height:38px;border-radius:12px;padding:0;background:#ffffff10;color:#ddd;font-size:18px}
#qpill{position:fixed;left:50%;bottom:calc(var(--fh,64px) + 12px);z-index:39;transform:translateX(-50%);display:none;
  align-items:center;gap:8px;padding:10px 16px;border-radius:999px;background:#4a3a14;color:#ffe3a3;font-weight:600;
  border:1px solid #6b5720;box-shadow:0 6px 20px #000a;white-space:nowrap;animation:qbob 2s ease-in-out infinite}
#qpill.show{display:flex}
@keyframes qbob{50%{transform:translateX(-50%) translateY(-3px)}}
#qprev{margin:2px 0 10px;padding:10px 12px;border-radius:12px;background:#00000038;border:1px solid #ffffff12}
#qprev .pt{font-weight:700;font-size:14.5px;margin-bottom:6px} #qprev .pt span{font:700 12px system-ui;padding:1px 7px;border-radius:6px;
  background:var(--qi);color:var(--qa);margin-right:6px;vertical-align:1px}
#qprev .pr{display:flex;gap:8px;padding:4px 0;font-size:13.5px;color:#d5dbe3;border-top:1px solid #ffffff0d}
#qprev .pr b{flex:none;font:600 12px ui-monospace,Consolas,monospace;color:var(--dim);width:2.2em}
#qprev details summary{font-size:13px;color:var(--qa);margin-top:6px}
.qact{position:sticky;bottom:calc(-14px - env(safe-area-inset-bottom));margin:0 -14px calc(-14px - env(safe-area-inset-bottom));
  padding:4px 14px calc(14px + env(safe-area-inset-bottom));background:linear-gradient(transparent,var(--qb2) 14px)}
#qrecent{display:flex;gap:6px;overflow-x:auto;margin:0 0 8px;scrollbar-width:none} #qrecent::-webkit-scrollbar{display:none}
#qrecent button{flex:none;max-width:70%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:5px 11px;border-radius:999px;
  font-size:12.5px;background:#ffffff10;color:#d7d2c4}
#qctx .rows{padding:4px 2px 2px;font-size:13.5px;max-height:34vh;overflow:auto}
#qctx .lr{grid-template-columns:0 1.6em minmax(0,1fr)} #qctx .lr .tm{overflow:hidden}
#qdiff{margin:2px 0 6px} #qdiff>summary{font-size:13px;color:var(--qa);margin:2px 0 6px}
#qdiff>summary .st{color:var(--dim)} .df{border:1px solid #ffffff14;border-radius:10px;margin:6px 0;overflow:hidden;background:#0000003a}
.df>summary{margin:0;padding:7px 10px;display:flex;gap:8px;align-items:baseline;font:12.5px ui-monospace,Consolas,monospace;color:#dfe6ee}
.df>summary::before{content:none!important} .df>summary .p{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.df>summary .n{margin-left:auto;flex:none} .da{color:#8fe0a8} .dd{color:#ff9b9b} .dh{color:#8fc4ff}
.df pre{margin:0;padding:6px 0;max-height:40vh;overflow:auto;font:11.5px/1.45 ui-monospace,Consolas,monospace;border-top:1px solid #ffffff10}
.df pre span{display:block;padding:0 10px;white-space:pre} .df pre .da{background:#1d3326aa} .df pre .dd{background:#3a2222aa}
.df pre .dh{background:#1e324766;margin-top:4px}
#qrecent button.tp{background:#ffffff08;border:1px dashed #ffffff26}
#qbtns button.stop.armed{background:#6a2020;color:#fff;animation:pulse .9s ease-in-out infinite}
#qsent{display:none;align-items:center;gap:10px;margin-top:10px;padding:11px 12px;border-radius:12px;background:#1f3a29;color:#c9f2d6;font-weight:600}
#q.sent #qsent{display:flex} #q.sent #qbtns,#q.sent .qin,#q.sent #qrecent{opacity:.35;pointer-events:none}
.spin{width:16px;height:16px;flex:none;border-radius:50%;border:2px solid #c9f2d655;border-top-color:#c9f2d6;animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
#qpush{font-weight:600;font-size:15px;line-height:1.4;margin-bottom:6px}
#qtext{white-space:pre-wrap;font-size:15px;line-height:1.4;margin-bottom:8px;color:#efe6cc}
#qctx summary{font-size:13px;color:var(--qa);margin:2px 0 6px}
#qctx pre{max-height:30vh;overflow:auto;margin:0 0 8px;padding:8px 10px;border-radius:10px;background:#00000040;
  font-size:12px;color:#d8d2c0}
#qadv{margin:0 0 10px} #qadv .ask{width:100%;padding:10px 12px;border-radius:12px;background:#2b2745;border:1px solid #57509a;color:#dcd7ff;font-weight:600}
#qadv .box{padding:10px 12px;border-radius:12px;background:#231f3a;border:1px solid #57509a;color:#e6e2ff;font-size:14px;line-height:1.4;overflow-wrap:anywhere}
#qadv .box.wait{display:flex;align-items:center;gap:10px} #qadv .box p{margin:6px 0 0} #qadv .box .pick{font-weight:700;font-size:15px}
#qadv .box .ans{padding:7px 10px;border-radius:9px;background:#00000040} #qadv .row{display:flex;flex-wrap:wrap;gap:8px;margin-top:9px}
#qadv .row button{padding:7px 11px;font-size:13px;background:#ffffff14;color:#e6e2ff}
#qbtns button.rec{outline:2px solid #a79bff;outline-offset:1px} #qbtns .rtag{align-self:flex-start;margin-top:3px;padding:1px 8px;border-radius:99px;background:#57509a;color:#fff;font-size:11.5px;font-weight:600}
#q.sent #qadv{opacity:.35;pointer-events:none}
#qbtns{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:10px 0}
#qbtns button{display:flex;align-items:center;gap:8px;padding:12px;border-radius:12px;font-size:15px;font-weight:600;
  background:#3a3325;color:var(--text);border:1px solid #5b4f35;text-align:left}
#qbtns button .k{margin-left:auto;font:600 11px ui-monospace,Consolas,monospace;color:#c9b98a;
  border:1px solid #6b5f45;border-radius:6px;padding:1px 5px}
#qbtns button.go{background:#1f3a29;border-color:#2f6b45;color:#c9f2d6}
#qbtns button.again{background:#1e3247;border-color:#2e5478;color:#cfe6ff}
#qbtns button.stop{background:#3a2222;border-color:#6a2c2c;color:#ffc9c9}
#qbtns button.claude{background:#3a2a1f;border-color:#7a4e2e;color:#ffd9bd}
#qbtns.ex{grid-template-columns:1fr} #qbtns.ex button{padding:10px 12px}
#qbtns .bi{flex:none;font-size:18px} #qbtns .bl{display:flex;flex-direction:column;min-width:0;gap:1px}
#qbtns .bl small{font-size:12.5px;font-weight:400;opacity:.78;line-height:1.3}
#qtask{display:flex;gap:9px;align-items:flex-start;margin:0 0 10px;padding:9px 11px;border-radius:12px;background:#00000033;border:1px solid #ffffff12}
#qtask .id{flex:none;font:700 12px ui-monospace,Consolas,monospace;padding:2px 7px;border-radius:6px;background:var(--qi);color:var(--qa)}
#qtask .tt2{min-width:0;font-size:14px;font-weight:600;line-height:1.35;color:#e6e1d4}
#qtask .cs{display:flex;flex-wrap:wrap;gap:5px;margin-top:5px}
#qtask .cs span{font-size:11.5px;font-weight:400;padding:1px 8px;border-radius:10px;background:#ffffff12;color:#cfc8b6}
#qinx{font-size:12px;color:#b8b2a2;margin:5px 2px 0} #qinx:empty{display:none}
.qin #qmic{background:#ffffff14;color:var(--text);display:none} .qin #qmic.ok{display:block}
.qin #qmic.on{background:#6a2020;color:#fff;animation:pulse 1s ease-in-out infinite}
#qplan{background:none;border:0;color:var(--qa);padding:2px 0;font-size:13.5px;text-decoration:underline}
button{font:inherit;border:0;border-radius:10px;padding:10px 14px;background:#2f343d;color:var(--text)}
button:active{filter:brightness(1.3)}
button.pri{background:var(--blue);color:#0b1420;font-weight:600}
button.warn{background:#4a3a14;color:var(--amber)}
.qin{display:flex;gap:8px;align-items:flex-end}
.qin textarea{flex:1;min-width:0;font:inherit;font-size:15px;padding:10px 12px;border-radius:12px;border:1px solid #5b4f35;
  background:#16140e;color:var(--text);resize:none;max-height:30vh;line-height:1.35}
.qin button{width:48px;height:44px;flex:none;border-radius:12px;font-size:18px;padding:0}
main{flex:1;min-height:0;position:relative}
.pane{position:absolute;inset:0;overflow:auto;display:none;-webkit-overflow-scrolling:touch}
.pane.on{display:block}
.pane.fromr{animation:panein .2s ease-out} .pane.froml{--from:-32px;animation:panein .2s ease-out}
@keyframes panein{from{transform:translateX(var(--from,32px));opacity:.35}}
@media (prefers-reduced-motion:reduce){ .pane.fromr,.pane.froml{animation:none} }
pre{margin:0;padding:10px 12px 40px;white-space:pre-wrap;word-break:break-word;
  font:13.5px/1.45 ui-monospace,"Cascadia Mono",Consolas,monospace}
#logbar{position:sticky;top:0;z-index:3;display:flex;gap:6px;align-items:center;padding:7px 8px;
  background:rgba(20,22,26,.94);backdrop-filter:blur(6px);border-bottom:1px solid var(--line)}
#logbar button{padding:5px 12px;border-radius:999px;font-size:13px;background:#232830;color:var(--dim)}
#logbar button.on{background:#2b3a4f;color:var(--text);font-weight:600}
#logbar .n{margin-left:auto;font-size:12px;color:var(--dim)}
#log{padding:6px 8px 48px;font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.lr{display:grid;grid-template-columns:4.9em 1.7em minmax(0,1fr);column-gap:3px;align-items:baseline;padding:2px 0}
.lr .tm{font:12px ui-monospace,"Cascadia Mono",Consolas,monospace;color:var(--dim)}
.lr .ic{text-align:center;font-size:14px}
.lr .tx{white-space:pre-wrap;word-break:break-word}
.lr .tag{font-weight:600;margin-right:6px}
.lr .ctx{display:inline-block;margin-left:6px;padding:0 6px;border-radius:7px;font:11px/1.6 system-ui,sans-serif;
  background:#262a31;color:var(--dim);vertical-align:1px}
.lr .ctx.hi{background:#3d3418;color:var(--amber)} .lr .ctx.max{background:#3a2222;color:var(--red)}
.lr.mono .tx{font:400 13.5px/1.45 ui-monospace,"Cascadia Mono",Consolas,monospace}
.lr.cont{padding-top:0}
.lr.blank{height:6px;padding:0}
.k-tool .tag{color:var(--blue)} .k-tool .tx{color:#c4d3e2;font-weight:400}
.k-say .tx{color:var(--green)} .k-cloud .tx{color:#a9d4ff} .k-bridge .tx{color:var(--violet)}
.k-ok .tx{color:var(--green);font-weight:600} .k-err .tx{color:var(--red)} .k-warn .tx{color:var(--amber)}
.k-fix .tx{color:#b7c0cb} .k-dim .tx,.k-dim .ic{color:var(--dim);opacity:.8} .k-test .tx{color:#e6d38a}
.k-plan .tx{color:var(--violet)} .k-ask .tx{color:var(--amber);font-weight:600}
.lr.k-task{margin:12px -8px 4px;padding:8px 8px 7px;background:#1b2028;
  border-top:1px solid var(--line);border-bottom:1px solid var(--line);box-shadow:0 4px 10px #0006}
.tsec{margin:10px -8px 4px;border-top:1px solid var(--line)}
.tsec>summary{position:sticky;top:41px;z-index:2;list-style:none;margin:0;padding:8px 30px 7px 8px;color:inherit;font-size:inherit;
  background:#1b2028;border-bottom:1px solid var(--line);box-shadow:0 4px 10px #0005;cursor:pointer}
.tsec>summary::-webkit-details-marker{display:none} .tsec>summary::before{content:none!important}
.tsec>summary::after{content:"▾";position:absolute;right:11px;top:10px;color:var(--dim);transition:transform .2s}
.tsec:not([open])>summary::after{transform:rotate(-90deg)}
.tsec>summary .lr.k-task{margin:0;padding:0;background:none;border:0;box-shadow:none}
.tsec .sb{padding:4px 8px 6px}
.tsm{display:flex;flex-wrap:wrap;gap:5px;margin:5px 0 0 calc(4.9em + 1.7em + 6px)}
.tsm span{font-size:11.5px;padding:1px 8px;border-radius:99px;background:#262a31;color:#b9c1cc}
/* which model does the task: plain text after the chips, a little smaller than the title row's model status */
.tsm span.wm{background:none;padding:1px 2px 1px 4px;margin-left:16px;font-size:12px;color:#9aa6b3;white-space:nowrap;align-self:center}
.tsm span.wm b{font-weight:600}
/* model names everywhere share one colour (blue-violet, chosen by the user) */
.mdl,.tsm span.wm b,.mpick .nm,.mopt .nm{color:#8fa3ff}
b.mdl{font-weight:600}
.tsec.ok>summary{border-left:3px solid #2f6b45} .tsec.fail>summary{border-left:3px solid #6a2c2c}
.tsec.run>summary{border-left:3px solid var(--blue)} .tsec.run>summary .ic{animation:pulse 1.6s ease-in-out infinite}
.tsec.ok .tsm .st{background:#1f3a29;color:var(--green)} .tsec.fail .tsm .st{background:#3a2222;color:var(--red)}
.tsec.run .tsm .st{background:#1e3247;color:#a9d4ff}
.tsec.retry>summary{border-left:3px solid #6b5720} .tsec.retry .tsm .st,.tsm .tr{background:#3d3418;color:var(--amber)}
.tsec.stop .tsm .st{background:#2a2e36;color:var(--dim)}
.tsec:not([open])>summary{box-shadow:none}
#logbar #lsb{padding:5px 10px} #lq{display:none;flex:1;min-width:0;font:inherit;font-size:13.5px;padding:5px 11px;border-radius:999px;
  border:1px solid var(--line);background:var(--bg);color:var(--text)}
#logbar.srch #lq{display:block} #logbar.srch [data-f]{display:none}
#logn{cursor:pointer} .lr.nohit{display:none}
.k-task .tx{font-weight:700;color:var(--text);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.lgrp.g-rev .lr:first-child .tx{color:#dbe3ec;font-weight:400}
.k-task .tid{display:inline-block;margin-right:7px;padding:0 7px;border-radius:7px;background:#2b3a4f;color:#cfe3ff;
  font:700 12.5px/1.7 system-ui,sans-serif;vertical-align:1px}
.k-task .try{margin-left:6px;font-weight:400;font-size:12.5px;color:var(--dim)}
.k-task .try{white-space:nowrap}
#log .k-test .tx{font-weight:500}
.lr.bn .tx{justify-self:start;padding:3px 11px;border-radius:9px;font-weight:600}
.lr.k-ok.bn .tx{background:#1d3326;border:1px solid #2f6b45} .lr.k-err.bn .tx{background:#3a2222;border:1px solid #6a2c2c}
.lr.k-warn.bn .tx{background:#33290f;border:1px solid #6b5720}
.lr.k-res .tx{border-left:3px solid var(--green);padding:5px 9px;background:#18241c;border-radius:0 9px 9px 0;color:#cdeed7}
.k-tool .tag{display:inline-block;min-width:3.4em;margin-right:7px;padding:0 6px;border-radius:6px;background:#1f2a38;
  font:600 11.5px/1.75 system-ui,sans-serif;text-align:center;vertical-align:1px}
.k-tool .dir{color:var(--dim);word-break:normal;overflow-wrap:anywhere} .k-tool b{word-break:normal;overflow-wrap:anywhere}
.k-tool .dir{color:var(--dim)} .k-tool b{color:#e3ecf5;font-weight:600}
/* tidier tool rows: one calm monospace size, coloured tool chips, the file name a little brighter */
#log .lr .tt{font:400 13.5px/1.5 ui-monospace,"Cascadia Mono",Consolas,monospace;color:#b9c6d4}
#log .k-tool b,#lact .k-tool b{font-weight:600;color:#e6eef7}
#log .k-tool .tag,#lact .k-tool .tag{min-width:3.6em;font-weight:600;letter-spacing:.02em}
.k-agent .tx{color:#a9e3f0} .k-astep .tx{color:#8fb3bd} .lr.k-agent{box-shadow:inset 2px 0 0 #2f7f92;border-radius:0}
.cri{height:19px;width:auto;vertical-align:-4px;shape-rendering:crispEdges} .crn{margin-right:7px}
.who{flex:none;margin-right:7px;padding:0 7px;border-radius:99px;background:#12323b;color:#7fd8ec;font-size:.88em;font-weight:600}
.k-astep .tag{margin-right:7px;padding:0 6px;border-radius:6px;background:#1c2a30;color:#9cc7d3;font-weight:600}
.turn.agent{margin-left:14px;border-color:#235361} .turn.agent .th{background:#14272d;color:#8fdcee} .turn.agent.on{border-color:#2f9bb5}
.turn .th .job{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#c4dfe6} .tgrp.agent{margin-left:14px;border-color:#235361}
.k-tool .tag.t-read,.turn .th .tl .tag.t-read{background:#1c2a3b;color:#8fc1ff}
.k-tool .tag.t-edit,.turn .th .tl .tag.t-edit{background:#33290f;color:#f0c66b}
.k-tool .tag.t-run,.turn .th .tl .tag.t-run{background:#15302f;color:#7fe0d2}
.k-tool .tag.t-oth,.turn .th .tl .tag.t-oth{background:#2a2e36;color:#b9c1cc}
.k-tool .tag.t-gh,.turn .th .tl .tag.t-gh{background:#3a1f2b;color:#ff9fb8}
.k-tool .tag.t-rea,.turn .th .tl .tag.t-rea{background:#2b2342;color:#c9b0ff}
/* Live tab: calmer rows, a soft card per box, a quiet hover */
#lact .lr.mono .tx{font-size:13px;color:#b9c6d4}
#lact .lr{border-radius:7px;padding:2px 4px;margin:0 -2px}
#lact .lr:hover{background:#1c2027}
#lact .lr .tm,#lthink .lr .tm{opacity:.6;font-size:11px}
#lact .k-tool .cmd{display:block;margin-top:1px;font:12.5px/1.45 ui-monospace,"Cascadia Mono",Consolas,monospace;color:#8b97a5;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lact .k-tool.k-pend .tag{animation:pulse 1.6s ease-in-out infinite}
#lthink .k-think{border-left-color:#5b4b85}
#lact .k-say .tx{color:#bfe7cb}
#lact .k-json .tx{font:12px/1.5 ui-monospace,"Cascadia Mono",Consolas,monospace;color:#8f9daa}
#lact .k-json .jk{color:#c4a7ff}
#lthink .k-think .tx{line-height:1.6;font-style:normal;color:#d2cbe6}
#lthink .k-think:not(.code){padding-top:3px;padding-bottom:3px}
#lthink .k-think .tx code{font:12.5px ui-monospace,"Cascadia Mono",Consolas,monospace;padding:0 4px;border-radius:4px;background:#2a2540;color:#e2d6ff}
#lthink .k-think .tx .num{color:#c4a7ff;font-weight:700}
.lhead{letter-spacing:.01em}
.lhead>span:first-child{font-weight:700}
#log .lr{border-radius:7px;padding:2px 4px;margin:0 -4px}
#log .lr:not(.k-task):hover{background:#1c2027}
#log .lr .tm{opacity:.65;font-size:11.5px}
#log .lr.k-tool .ic{opacity:.8;font-size:13px}
#log .lr .ctx{opacity:.85}
.k-tool .ex{margin-left:4px;font:12px system-ui,sans-serif;color:var(--dim)} .k-tool .dl{color:#ff9b9b} .k-tool .ad{color:#8fe0a8}
.lgrp{margin:6px 0 6px calc(4.9em + 3px);border:1px solid var(--line);border-radius:12px;background:var(--panel);overflow:hidden}
.lgrp>summary{list-style:none;display:flex;gap:8px;align-items:baseline;padding:9px 11px;cursor:pointer;margin:0;
  color:var(--text);font-size:14.5px}
.lgrp>summary::before{content:none!important}
.lgrp>summary::-webkit-details-marker{display:none}
.lgrp>summary .st{font-weight:600} .lgrp>summary .sm{color:var(--dim);font-size:12.5px;margin-left:auto;white-space:nowrap}
.lgrp>summary .ar{color:var(--dim);transition:transform .2s} .lgrp[open]>summary .ar{transform:rotate(90deg)}
.lgrp>.gb{padding:2px 10px 8px;border-top:1px solid var(--line)} .lgrp .lr{grid-template-columns:0 1.7em minmax(0,1fr)}
.lgrp .lr .tm{overflow:hidden}
.lgrp.g-start>summary .st{color:var(--violet)} .lgrp.g-rev>summary .st{color:#a9d4ff}
#log.f-imp .k-tool,#log.f-imp .k-astep,#log.f-imp .k-say:not(.k-res),#log.f-imp .k-dim,#log.f-imp .k-bridge,#log.f-imp .k-fix,
#log.f-imp .k-test,#log.f-imp .blank,#log.f-imp .lr.cont:not(.k-err):not(.k-warn){display:none}
#log.f-imp .lgrp .lr{display:grid}
#log.f-err .lr:not(.k-err):not(.k-warn):not(.k-task),#log.f-err .lgrp{display:none}
/* Log tab: one card per task, a quiet clock (once a minute), filters in one pill */
#logbar{gap:8px}
#logbar .seg{display:flex;padding:3px;border-radius:999px;background:#1a1d23;border:1px solid var(--line)}
#logbar .seg button{flex:none;overflow:visible;white-space:nowrap;padding:4px 13px;background:none;border:0}
#logbar .seg button.on{background:linear-gradient(#34475f,#2a3a4e);box-shadow:inset 0 1px 0 #ffffff1f,0 1px 3px #0007}
#logbar .seg .c{display:none;margin-left:6px;padding:0 6px;border-radius:99px;background:#3d3418;color:var(--amber);font:600 11px/1.6 system-ui,sans-serif}
#logbar .seg .c.on{display:inline-block} #logbar .seg .c.bad{background:#4a2424;color:#ffaaaa}
#logbar.srch .seg,#logbar.srch #lfold{display:none}
#logbar #lfold,#logbar #lsb{padding:5px 11px}
#log .tsec{margin:12px 0;border:1px solid var(--line);border-left:3px solid #3a404a;border-radius:12px;background:#171a1f;box-shadow:0 2px 8px #0004}
#log .tsec>summary{border:0;border-radius:0 11px 0 0;padding:10px 32px 10px 10px;background:linear-gradient(#20262f,#1b2028);box-shadow:none}
#log .tsec[open]>summary{border-bottom:1px solid var(--line)}
#log .tsec:not([open])>summary{border-radius:0 11px 11px 0}
#log .tsec>summary:hover{background:#242b35}
#log .tsec.ok{border-left-color:#3c8f5b} #log .tsec.fail{border-left-color:#a84444}
#log .tsec.run{border-left-color:var(--blue);box-shadow:0 0 0 1px #7cc4ff2b,0 2px 12px #0006}
#log .tsec.retry{border-left-color:#b08a2c}
#log .tsec .sb{padding:7px 10px 9px}
#log .tsec>summary .lr{margin:0}
#log .lr .tm{font-size:11.5px;font-variant-numeric:tabular-nums}
#log .lr .tm i{font-style:normal;opacity:.55}
#log .lr .tm.rep{opacity:0} #log .lr:hover .tm.rep{opacity:.65}
#log .k-tool .tag,#log .k-test .tag{border-radius:99px}
.k-test .tag{display:inline-block;min-width:3.6em;margin-right:7px;padding:0 6px;background:#33290f;color:#f0c66b;
  font:600 11.5px/1.75 system-ui,sans-serif;text-align:center;vertical-align:1px}
#log .k-say:not(.k-res) .tx{color:#bfe7cb}
#log .lr.k-res{margin:6px -4px} #log .lr.bn{margin:5px -4px}
#log .lr.hb{opacity:.75}
#log .tsec .k-task .try{display:none}
/* the chip row says which attempt, from the second one on */
#log .lgrp{margin:8px 0;border-radius:12px;background:#171a1f}
#log .sb .lgrp{margin-left:calc(4.9em + 3px);background:#1b1f25}
#log:empty::after,#log.f-err[data-bad="0"]::after{content:"Loggen er tom endnu";display:block;padding:44px 12px;text-align:center;color:var(--dim)}
#log.f-err[data-bad="0"]:not(:empty)::after{content:"✅ Ingen fejl eller advarsler i den viste log"}
#log.f-err .tsec:not(:has(.sb .k-err,.sb .k-warn)){display:none}
/* a long command is cut; a click on the row shows all of it */
#log .lr.k-tool{cursor:pointer}
#log .lr.k-tool.full .tx{white-space:pre-wrap;flex-wrap:wrap} #log .lr.k-tool.full .tt{white-space:pre-wrap;word-break:break-word;overflow:visible;flex:1 1 60%}
@media (max-width:999px){
  #log .lr.k-tool:not(.full) .tx{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
}
@media (max-width:600px){
  #log .lr{grid-template-columns:2.9em 1.6em minmax(0,1fr)} #log .lgrp .lr{grid-template-columns:0 1.6em minmax(0,1fr)}
  #log .lr .tm i{display:none} #log .tsm{margin-left:0} #log .sb .lgrp{margin-left:0}
  #logbar .seg button{padding:4px 11px} #log .tsm span.wm{margin-left:4px}
  /* the open task's header stays on screen while the log scrolls: one low line with id, title and 🧾. A folded task keeps its chips. */
  #log .tsec[open]>summary{display:flex;align-items:center;gap:4px;padding:0 30px 0 9px;min-height:34px;top:calc(var(--logbar,41px) - 1px)}
  #log .tsec[open]>summary::after{top:7px}
  #log .tsec[open]>summary .lr{display:block;flex:1;min-width:0}
  #log .tsec[open]>summary .tm,#log .tsec[open]>summary .ic,#log .tsec[open] .tsm span:not(.tdl){display:none}
  #log .tsec[open]>summary .tx{display:block;font-size:13px;line-height:1.5;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #log .tsec[open]>summary .tid{font-size:11.5px;padding-top:0;padding-bottom:0}
  #log .tsec[open] .tsm{margin:0;flex:none}
  #log .tsec[open] .tsm .tdl{background:none;border:0;font-size:0;padding:6px 9px} #log .tsec[open] .tsm .tdl::before{content:"🧾";font-size:14px}
}
.lr.k-start{margin-top:12px;padding:6px 0;border-top:2px solid var(--line)} .k-start .tx{color:var(--violet);font-weight:600}
.l-tool{color:var(--blue)} .l-err{color:var(--red)} .l-ok{color:var(--green)}
.l-warn{color:var(--amber)} .l-say{color:var(--violet)} .l-beat{color:var(--dim)}
#p-plan{overflow:hidden}
#plan{display:grid;grid-template-columns:350px minmax(0,1fr);height:100%;max-width:1500px;margin:0 auto;box-sizing:border-box}
#ptree{display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--line);padding:14px 0 0 12px}
#ptree .pth{display:flex;align-items:baseline;justify-content:space-between;gap:8px;padding:0 14px 9px 4px} #ptree .pth b{font-size:16px} #ptree .pth small{color:var(--dim);font-size:12.5px}
#pfind{margin:0 12px 9px 0;font:14px system-ui,sans-serif;padding:8px 11px;border-radius:10px;border:1px solid var(--line);background:#14171c;color:var(--text)}
#plist{flex:1;min-height:0;overflow:auto;padding:0 10px 24px 0}
#plist button{width:100%;display:flex;gap:10px;align-items:flex-start;text-align:left;background:none;border:1px solid transparent;color:var(--text);cursor:pointer;box-sizing:border-box}
#plist button>span{flex:1;min-width:0;overflow-wrap:anywhere} #plist small{display:block;font-size:12px;font-weight:400;color:var(--dim);margin-top:2px} #plist small b{color:var(--red);font-weight:600}
#plist .pov{padding:9px 10px;border-radius:12px;font-size:14px;font-weight:600;margin-bottom:8px;background:#1a1e25;border-color:var(--line)} #plist .pov i{font-style:normal}
#plist .pm{position:relative;margin-bottom:3px}
#plist .pm::before{content:"";position:absolute;left:20px;top:22px;bottom:-14px;width:2px;background:#2b3039} #plist .pm:last-child::before{bottom:18px} #plist .pm:last-child:not(.open)::before{display:none}
#plist .pm>button{position:relative;padding:8px 9px;border-radius:12px;font-size:14px;line-height:1.35;font-weight:600}
#plist .pm em{font:700 11.5px system-ui,sans-serif;color:var(--dim);margin-right:7px}
#plist .pd{flex:none;width:23px;height:23px;border-radius:50%;display:grid;place-items:center;font:700 11.5px system-ui,sans-serif;background:#23272f;border:2px solid #3f4550;color:var(--dim);box-sizing:border-box}
#plist .done .pd{background:#1f3a29;border-color:#2f6b45;color:var(--green)} #plist .cur .pd{background:#26364a;border-color:var(--blue);color:#dcebff;box-shadow:0 0 0 4px #6cb4ff22} #plist .ask .pd{background:#3d3418;border-color:#8a6d22;color:var(--amber)}
#plist .done>button{font-weight:500;color:#cfd6df} #plist .ask small{color:var(--amber)}
#plist button:hover{background:#1c2129} #plist button.on{background:#22304a;border-color:#3d5f8c;color:#fff} #plist button.on em{color:#a9d4ff}
#plist u{display:block;height:5px;border-radius:9px;background:#2a2e36;margin-top:7px;overflow:hidden;text-decoration:none} #plist u s{display:block;height:100%;border-radius:9px;background:linear-gradient(90deg,#4fa06d,#8fe0a8)}
#plist .pts{margin:2px 0 8px 33px} #plist .pts button{padding:6px 9px;border-radius:9px;font-size:13.5px;line-height:1.35;gap:8px;color:#b9c1cc}
#plist .pts i{flex:none;width:17px;height:17px;margin-top:1px;border-radius:50%;display:grid;place-items:center;font:700 9.5px system-ui,sans-serif;border:1.5px solid #4a515d;box-sizing:border-box;color:var(--dim)}
#plist .pts .done i{background:#1f3a29;border-color:#2f6b45;color:var(--green)} #plist .pts .failed i{background:#3a2222;border-color:#8a3a3a;color:#ff9b9b} #plist .pts .isnow i{border-color:var(--blue);color:#a9d4ff}
#plist .pts .isnow{color:#e4f1ff;font-weight:600} #plist .pts .on{color:#fff} .pempty{padding:26px 14px;color:var(--dim);font-size:14px;line-height:1.5}
#pinfo{overflow:auto;min-height:0;padding:20px 24px 44px} #pinfo>*{max-width:1100px;box-sizing:border-box}
#pinfo h2{font-size:24px;line-height:1.28;margin:4px 0 8px;overflow-wrap:anywhere} #pinfo .plead{font-size:16px;line-height:1.55;color:#ccd4de;margin:0 0 4px;overflow-wrap:anywhere}
#pinfo .tile{padding:11px 13px;border-radius:13px} #pinfo .tile b{font-size:20px} #pinfo .tile small{font-size:12.5px;margin-top:2px}
.pc{margin-top:14px;padding:14px 16px 15px;border-radius:14px;background:#171b21;border:1px solid var(--line);box-shadow:0 2px 8px #0003}
#qscore{margin:2px 0 6px} .qsc{padding:10px 12px 4px;border:1px solid var(--line);border-radius:12px;background:#00000026}
.qsch{font-size:13px;font-weight:600;color:#e6ebf2;margin-bottom:2px} .qsch small{font-weight:400;color:var(--dim)}
.psc{display:flex;gap:16px;align-items:flex-start;padding:4px 0 10px} .psc+.psc{border-top:1px solid var(--line);padding-top:14px}
.psc>b{flex:none;min-width:74px;text-align:center;font-size:30px;line-height:1;padding:12px 8px;border-radius:14px;background:#1a1e25;border:1px solid var(--line);font-variant-numeric:tabular-nums} .psc>b small{font-size:13px;color:var(--dim);font-weight:500}
.psc .hi{color:var(--green)} .psc .mid{color:var(--amber)} .psc .lo{color:#ff9b9b} .psc>div{min-width:0} .psc ul{list-style:none;margin:8px 0 0;padding:0;font-size:13.5px;line-height:1.5} .psc li.g{color:#a8d8b0} .psc li.b{color:#e9b9a6}
.pscf{color:var(--dim);font-size:12.5px;border-top:1px solid var(--line);padding-top:9px}
.srev{margin:7px 0 0} .srev>summary{cursor:pointer;color:#8fc4ff;font-size:12.5px;user-select:none} .srev[open]>summary{margin-bottom:4px} .srev .psc{padding:8px 0} .srev .psc+.psc{padding-top:10px} .srev .psc>b{min-width:50px;font-size:21px;padding:7px 5px} .srev strong{font-size:13px} .srev .ptx{font-size:13px;margin:3px 0 0}
.plv pre{margin:0;height:min(52vh,520px);overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px;line-height:1.5;color:#c9d2dc;background:#101318;border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.plv.busy{border-color:#3d5a78} .plv.busy h3 i{animation:pulse 1.6s ease-in-out infinite}
.pc h3{display:flex;align-items:baseline;gap:8px;margin:0 0 9px;font-size:16px} .pc h3 i{font-style:normal} .pc h3 small{margin-left:auto;font-size:12px;font-weight:400;color:var(--dim)}
.ptx{font-size:15px;line-height:1.6;color:#c9d1db;white-space:pre-wrap;overflow-wrap:anywhere} .ptx.sm{font-size:13.5px;line-height:1.5} .phint{font-size:12.5px;color:var(--dim);margin:-3px 0 9px}
.ptk{width:100%;display:flex;gap:12px;align-items:flex-start;text-align:left;padding:11px 12px;margin-top:7px;border-radius:12px;background:#1c2027;border:1px solid var(--line);color:var(--text);cursor:pointer}
.ptk:hover{border-color:#46566c;background:#20252d} .ptk>i{flex:none;width:26px;height:26px;border-radius:50%;display:grid;place-items:center;font:700 12px system-ui,sans-serif;background:#23272f;border:2px solid #3f4550;color:var(--dim);box-sizing:border-box}
.ptk.done>i{background:#1f3a29;border-color:#2f6b45;color:var(--green)} .ptk.failed>i{background:#3a2222;border-color:#8a3a3a;color:#ff9b9b} .ptk.isnow{border-color:var(--blue)} .ptk.isnow>i{background:#26364a;border-color:var(--blue);color:#dcebff}
.ptk .b{flex:1;min-width:0;overflow-wrap:anywhere} .ptk .b b{display:block;font-size:15px;line-height:1.35} .ptk .s{display:block;font-size:13.5px;line-height:1.5;color:#a9b3bf;margin-top:3px} .ptk .c{display:flex;flex-wrap:wrap;gap:6px;margin-top:7px} .ptk .c:empty{display:none}
.ptk .go{flex:none;align-self:center;color:var(--dim);font-size:20px}
.pmore>summary{margin:0;font-size:14.5px;line-height:1.5} .pmore .ptx{margin-top:9px;padding-top:9px;border-top:1px solid var(--line)}
.pwish{font-size:14px;line-height:1.5;color:#c9d1db;padding:7px 0} .pwish+.pwish{border-top:1px solid var(--line)} .pwish b{display:block;font-size:12.5px;color:var(--dim)} .pwish small{display:block;color:#ffb38a}
.pcrumb{font-size:13px;padding:4px 11px;border-radius:9px;background:#26364a;color:#a9d4ff;text-align:left;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer}
.mstat{flex:none} .mstat.s-failed{background:#3a2222;color:#ff9b9b}
.pback{display:none;padding:7px 13px;margin-bottom:12px;background:#232a35;border:1px solid #3a4454;font-size:14px}
#pinfo .tlr{width:100%;display:grid;grid-template-columns:44px minmax(0,1.3fr) minmax(0,1fr) 128px;align-items:center;gap:10px;padding:6px 8px;border-radius:9px;background:none;color:var(--text);font-size:13.5px;text-align:left;cursor:pointer} #pinfo .tlr:hover{background:#20252d}
#pinfo .tlt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:860px){
  #plan{grid-template-columns:minmax(0,1fr)} #ptree{border-right:0;padding:12px 0 0 12px} #plist .pm>button{padding:10px 9px;font-size:15px} #plist .pts button{padding:9px;font-size:14.5px}
  #plan:not(.read) #pinfo,#plan.read #ptree{display:none} .pback{display:block} #pinfo{padding:12px 13px 40px} #pinfo h2{font-size:20px} #pinfo .plead{font-size:15px}
  .pc{padding:12px 12px 13px} .pc h3 small{display:none} #pinfo .tlr{grid-template-columns:38px minmax(0,1fr) auto} #pinfo .tlr .tlb{display:none} .ptk .go{display:none}
}
.goal{margin-bottom:10px} .goal summary{margin-top:0}
.goal .why{max-height:45vh;overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px;font-size:13.5px}
.note{border-left:3px solid #6b5720;background:#211d12;border-radius:0 8px 8px 0;padding:6px 9px;margin-top:6px;font-size:13px;color:#e3dcc6}
.note.major,.note.important,.note.critical{border-left-color:var(--red);background:#251718}
.note b{font-size:11.5px;color:var(--dim);font-weight:600;display:block;margin-bottom:2px}
.note i{display:block;color:#b9c1cc;margin-top:4px;font-style:normal}
.mtop{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.mnum{font:700 13px system-ui,sans-serif;background:#26364a;color:var(--blue);padding:3px 9px;border-radius:8px}
.mstat{font-size:12.5px;padding:3px 9px;border-radius:99px;background:#2a2e36;color:var(--dim)}
.mstat.s-approved{background:#1f3a29;color:var(--green)} .mstat.s-proposed{background:#3d3418;color:var(--amber)}
.mstat.s-done{background:#26364a;color:var(--blue)}
.mredo{margin-left:auto;font:inherit;font-size:12.5px;padding:4px 11px;border-radius:99px;border:1px solid var(--line);background:none;color:var(--dim);cursor:pointer;white-space:nowrap}
.mredo:hover{color:var(--text);border-color:var(--dim)}
.mgb{display:flex;flex-wrap:wrap;gap:8px;margin-top:11px} .mgb button{padding:9px 15px;font-size:14px;border-radius:10px} .mgb button:disabled{opacity:.45;cursor:not-allowed}
.mgc{margin:6px 0 0;padding:8px 10px;border-radius:9px;background:#101318;border:1px solid var(--line);font:12.5px/1.5 ui-monospace,Consolas,monospace;color:#c4d3e2;white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto}
.mgr{margin-top:8px;padding:9px 11px;border-radius:10px;background:#1c2027;border:1px solid var(--line);border-left:3px solid #3f4550;font-size:14px;overflow-wrap:anywhere}
.mgr>b{font-weight:600} .mgr>small{color:var(--dim);margin-left:8px;white-space:nowrap} .mgr summary{margin:5px 0 0;font-size:12.5px}
.mgr.ok{border-left-color:var(--green)} .mgr.failed{border-left-color:var(--red)} .mgr.running{border-left-color:var(--blue)} .mgr.stopped{border-left-color:var(--amber)}
.mgr.running>b::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--blue);margin-right:8px;animation:pulse 1.4s ease-in-out infinite}
.gopt.armed{border-color:var(--amber);background:#3d3418} .gopt:disabled{opacity:.5}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:7px;margin-top:12px}
.tile{transition:border-color .2s} .tile:hover{border-color:#3a4150}
.tile{background:#1b1f26;border:1px solid var(--line);border-radius:11px;padding:8px 10px;min-width:0}
.tile b{display:block;font:700 17px system-ui,sans-serif;color:var(--text);white-space:nowrap}
.tile small{display:block;font-size:11.5px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile.eta b{color:#a9d4ff} .tile.usd b{color:#a9d4ff}
.trow .dur{margin-left:auto;flex:none;font-size:12px;color:var(--dim);white-space:nowrap;padding-left:6px}
details.tcard:not([open])>summary .tt{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
details.tcard:not([open]){padding-top:9px;padding-bottom:9px}
.tcard.pend{opacity:.6} .tcard.pend.nxt{opacity:.92;border-style:dashed}
.chip.next{background:#26364a;color:#a9d4ff}
.now{margin-top:9px;padding:8px 10px;border-radius:9px;background:#16202c;border:1px solid #2b4560;font-size:13px;display:flex;gap:8px;align-items:baseline}
.now .ph{flex:none;font-weight:700;color:#a9d4ff} .now .w{min-width:0;color:#c9d1db;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tcard.flash{animation:tflash 1.4s ease-out} @keyframes tflash{0%{box-shadow:0 0 0 3px var(--blue)}100%{box-shadow:0 0 0 0 transparent}}
.prog{height:8px;border-radius:4px;background:#2a2e36;overflow:hidden}
.prog>div{height:100%;background:linear-gradient(90deg,var(--green),#9be3b0);border-radius:4px}
.pdesc{color:var(--dim);font-size:13.5px;margin-top:6px}
details summary{cursor:pointer;color:var(--blue);font-size:14px;margin-top:10px;list-style:none}
details summary::-webkit-details-marker{display:none}
details summary::before{content:"▸ ";} details[open] summary::before{content:"▾ ";}
.why{color:#b9c1cc;font-size:14px;white-space:pre-wrap;margin-top:6px}
.sect{font:700 17px system-ui,sans-serif;color:var(--text);margin:20px 2px 8px;display:flex;justify-content:space-between;align-items:baseline}
.sect small{font-weight:400;font-size:13px;color:var(--dim)}
.tcard{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:11px 12px;margin-bottom:8px}
.tcard.cur{border-color:var(--blue);box-shadow:0 0 0 1px var(--blue) inset}
.tcard.done{opacity:.9} .tcard.failed{border-color:#6a2c2c} .tcard.split{opacity:.75;border-style:dashed}
.trow{display:flex;gap:9px;align-items:baseline}
.tic{flex:none;width:1.4em;text-align:center}
.tid{flex:none;font:600 12.5px ui-monospace,Consolas,monospace;color:var(--dim)}
.tt{font-weight:600;font-size:15.5px;line-height:1.35}
.tcard.cur .tt{color:var(--blue)}
.tmeta{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 0 calc(1.4em + 9px)}
.chip{font-size:12px;padding:2px 8px;border-radius:99px;background:#262a31;color:#b9c1cc}
.chip.cloud{background:#1e3247;color:#a9d4ff} .chip.live{background:#1f3a29;color:var(--green)}
.chip.warn{background:#3d3418;color:var(--amber)}
.tdone{color:#b9c1cc;font-size:13.5px;margin:8px 0 0 calc(1.4em + 9px)}
.tcard details{margin-left:calc(1.4em + 9px)} .tcard details summary{font-size:13px;margin-top:6px}
.tcard pre{padding:6px 0 0;font-size:12.5px;color:#b9c1cc}
.mrow{display:flex;gap:9px;align-items:baseline;padding:8px 2px;border-top:1px solid var(--line);font-size:14.5px}
.mrow .mn{flex:none;font:600 12.5px ui-monospace,Consolas,monospace;color:var(--dim);width:2.6em}
.mrow.cur{color:var(--blue);font-weight:600}
@keyframes pulse{50%{opacity:.35}} .pulse{animation:pulse 1.6s ease-in-out infinite}
#p-live.on{display:flex;flex-direction:column;overflow:hidden}
.lbox{position:relative;min-height:0;overflow:auto;-webkit-overflow-scrolling:touch}
#lb-think{flex:none;height:33%;background:#181a1f}
#lnow{display:none!important;flex:none;align-items:center;gap:7px;flex-wrap:wrap;padding:7px 10px;background:#1b2028;border-bottom:1px solid var(--line);font-size:13px}
#lnow .ph{font-weight:700;padding:3px 10px;border-radius:99px;background:#262a31;color:#c9d1db;white-space:nowrap}
#lnow .ph.prompt{background:#1e3247;color:#a9d4ff} #lnow .ph.think{background:#2c2440;color:#cdb8ff}
#lnow .ph.say{background:#1f3a29;color:var(--green)} #lnow .ph.tool,#lnow .ph.wait{background:#3d3418;color:var(--amber)}
#lnow .ph.run::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:currentColor;margin-right:6px;vertical-align:1px;animation:pulse 1.4s ease-in-out infinite}
#lnow .c{color:var(--dim);white-space:nowrap} #lnow .c b{color:var(--text);font-weight:600}
#lnow .ctx{display:inline-flex;align-items:center;gap:5px;margin-left:auto;color:var(--dim);white-space:nowrap}
#lnow .bar{width:40px;height:6px;border-radius:3px;background:#2a2e36;overflow:hidden}
#lnow .bar i{display:block;height:100%;background:linear-gradient(90deg,#6fd08c,#9be3b0)}
#lnow .bar.hi i{background:linear-gradient(90deg,#e0b44a,#f0cf73)} #lnow .bar.max i{background:linear-gradient(90deg,#e06a6a,#ff9b9b)}
.tgrp{margin:5px 0;border:1px solid #23212d;border-radius:10px;background:#15161b;transition:border-color .2s}
.tgrp[open]{border-color:#3a3352;background:#17161f}
.tgrp>summary{display:flex;align-items:center;gap:8px;margin:0;padding:6px 10px;color:var(--dim);font-size:12.5px;cursor:pointer;border-radius:10px}
.tgrp>summary:hover{background:#1d1c26}
.tgrp>summary::before{content:none!important}
.tgrp>summary .pv{order:5;flex:1;min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;font-style:italic;color:#8a83a3}
.tgrp[open]>summary .pv{visibility:hidden}
.tgrp>.gb{padding:0 6px 6px}
.tgrp>summary b{color:#c9b8f0;font-weight:700} .tgrp>summary .t{font:12px ui-monospace,Consolas,monospace}
.tgrp>summary .n{order:6;flex:none;padding:1px 8px;border-radius:99px;background:#262a31;color:#b9b0d4;font-size:11.5px}
.tgrp:not([open])>summary .n::after{content:" ›"} .tgrp.empty{display:none}
.cblk{margin:4px 0 6px 4px;padding:5px 0;border:1px solid #2e2a3d;border-radius:9px;background:#121317;overflow-x:auto}
.cblk .lr{padding:0 10px} #lthink .cblk .k-think{border-left:0;margin-left:0;padding-left:10px}
#lthink .cblk .k-think .tx{white-space:pre}
#tail-think .tx::after,#tail-act .tx::after{content:"▍";color:var(--blue);margin-left:1px;animation:pulse 1s steps(2) infinite}
.tdet>summary{margin:0;padding:0;color:inherit;font-size:inherit;position:relative}
.tdet>summary::before{content:none!important}
.tdet>summary::after{content:"›";position:absolute;right:2px;top:3px;color:var(--dim);transition:transform .15s}
.tdet[open]>summary::after{transform:rotate(90deg)} .tdet>summary .tx{padding-right:14px}
.tdb{margin:3px 0 7px 1.7em;border:1px solid var(--line);border-radius:9px;background:#121317;overflow:hidden}
.tdb .h{padding:5px 10px;font-size:12px;color:var(--dim);border-bottom:1px solid #ffffff10}
.tdb .sc{max-height:45vh;overflow:auto}
.tdb pre{margin:0;padding:6px 10px;width:max-content;min-width:100%;box-sizing:border-box;font:11.5px/1.45 ui-monospace,"Cascadia Mono",Consolas,monospace;white-space:pre;color:#cfd6df}
.tdb pre .dd{color:#ff9b9b;background:#ff6b6b14;display:block} .tdb pre .da{color:#8fe0a8;background:#5fd08c14;display:block}
.tdb pre .dc{color:#7d8590;display:block} .tdb .dd0{color:#ff9b9b} .tdb .da0{color:#8fe0a8}
#lthink .cblk .k-think.fence .tx{color:#6f6888;font-size:11.5px}
.tdb .more{padding:4px 10px 6px;font-size:12px;color:var(--dim)}
.k-tool .cmd{display:block;margin-top:1px;font:12px ui-monospace,Consolas,monospace;color:var(--dim);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.turn .th .tn{font-size:12px;color:var(--dim)} .turn .th .el{font:12px ui-monospace,Consolas,monospace;color:var(--green)}
#lb-act{flex:1}
#lrow{flex:1;min-height:0;display:flex}
#lcol{flex:1;min-width:0;display:flex;flex-direction:column;overflow:hidden}
#lvsplit{position:relative;z-index:4;flex:none;width:18px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;
  background:var(--panel);border-left:1px solid var(--line);border-right:1px solid var(--line);
  cursor:col-resize;touch-action:none;user-select:none;-webkit-user-select:none;-webkit-tap-highlight-color:transparent}
/* invisible grab zone around the knob: catches a finger 22px to each side (only there, so the
   'N linjer ›' chips and to-do boxes beside the bar stay tappable) */
#lvsplit::before{content:"";position:absolute;top:50%;height:170px;transform:translateY(-50%);left:-22px;right:-22px}
/* the knob: a fat pill with grip lines, easy to see and hit */
#lvsplit .vg{position:relative;width:16px;height:72px;border-radius:9px;flex:none;background:#3a414c;border:1px solid #59616d;
  box-shadow:0 2px 8px #0007;
  background-image:linear-gradient(90deg,transparent 4px,#8c95a2 4px 5.5px,transparent 5.5px 8.5px,#8c95a2 8.5px 10px,transparent 10px)}
#lvsplit:active .vg,#lvsplit.drag .vg{background-color:#2b4a6b;border-color:var(--blue);transform:scaleX(1.25)}
#lvsplit.drag{background:#2a3340}
#lvsplit .vb{display:none;writing-mode:vertical-rl;font-size:12.5px;color:#c9d1db;white-space:nowrap}
/* closed: wider strip, the whole strip is a tap target; the grab zone stays off the screen edge
   (Android's back gesture lives there), so tap to open, then drag the knob */
#lrow.tdclosed #lvsplit{width:34px;cursor:pointer} #lrow.tdclosed #lvsplit .vb{display:block}
#lrow.tdclosed #lvsplit::before{left:-26px;right:0}
#lrow.tdclosed #lb-todo{display:none}
#lb-todo{flex:none;width:32%;min-width:0;background:#16181d;container-type:inline-size}
@container (max-width:250px){ .tdsec>summary .src,.ti .cn,.tdsec>summary .pc{display:none} .ti{padding:7px 6px;gap:7px}
  details.ti>summary{padding:7px 6px;gap:7px} details.ti ul{margin-left:20px;padding-left:10px} #todo{padding:4px 5px 20px;font-size:13.5px} }
#lb-todo .lhead{background:#1a1d23}
#tdn{font-size:12px;font-weight:700;padding:1px 9px;border-radius:99px;background:#1f3a29;color:var(--green)} #tdn:empty{display:none}
#todo{padding:4px 7px 20px;font-size:14px}
.tdsec{margin:4px 0 10px}
.tdsec>summary{list-style:none;display:flex;align-items:center;gap:6px;margin:0;padding:7px 3px 5px;color:var(--dim);font-size:12.5px;cursor:pointer}
.tdsec>summary::-webkit-details-marker{display:none} .tdsec>summary::before{content:none!important}
.tdsec>summary b{color:#dfe6ee;font-size:13.5px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tdsec>summary .src{font:11.5px ui-monospace,Consolas,monospace;color:#6c7480;white-space:nowrap}
.tdsec>summary .pc{margin-left:auto;flex:none;padding:1px 8px;border-radius:99px;background:#262a31;color:#b9c1cc;font-size:11.5px;font-weight:600}
.tdsec>summary .pc.all{background:#1f3a29;color:var(--green)}
.tdsec>summary::after{content:"›";flex:none;color:var(--dim);transition:transform .15s;margin-left:4px}
.tdsec[open]>summary::after{transform:rotate(90deg)}
.tdbar{height:4px;border-radius:2px;background:#2a2e36;margin:0 3px 5px;overflow:hidden}
.tdbar i{display:block;height:100%;border-radius:2px;background:linear-gradient(90deg,#4fb873,#6fd08c);transition:width .4s}
.tdl{border:1px solid var(--line);border-radius:11px;background:var(--panel);overflow:hidden}
.ti{display:flex;align-items:flex-start;gap:8px;padding:7px 8px;line-height:1.38}
details.ti{display:block;padding:0} details.ti>summary{list-style:none;display:flex;align-items:flex-start;gap:8px;margin:0;padding:7px 8px;color:inherit;font-size:inherit;cursor:pointer}
details.ti>summary::-webkit-details-marker{display:none} details.ti>summary::before{content:none!important}
.tdl>.ti+.ti{border-top:1px solid #ffffff0d}
.ti .ck{flex:none;width:16px;height:16px;margin-top:1px;border-radius:50%;border:2px solid #4f5662;display:grid;place-items:center;
  font:normal 800 10px/1 system-ui,sans-serif;color:#10301b}
.ti.done .ck{background:var(--green);border-color:var(--green)} .ti.done .ck::before{content:"✓"}
.ti.done .tx2{color:#8d96a2}
.ti.now{background:#1b2636} .ti.now .ck{border-color:var(--blue);box-shadow:0 0 0 3px #7cc4ff22}
.ti.now .ck::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--blue);animation:pulse 1.4s ease-in-out infinite}
.ti.now .tx2{color:#e4f1ff;font-weight:600}
#lb-todo.stop .ti.now .ck::before{animation:none}
.ti.plain .ck{display:none} .ti.plain .nn{color:#c4a7ff;min-width:1.3em}
.ti.skip .tx2{text-decoration:line-through;color:#6c7480} .ti.skip .ck{border-style:dashed}
.ti .nn{flex:none;min-width:1.1em;margin-top:1px;font:600 12px/1.5 ui-monospace,Consolas,monospace;color:#6c7480}
.ti .tx2{flex:1;min-width:0;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
/* the plan read from the thinking can be long: two calm lines per point, numbers as small badges */
.ti.plain .tx2{-webkit-line-clamp:2;font-size:13.5px;color:#c9d1db}
.ti.plain .nn{display:inline-grid;place-items:center;min-width:1.6em;height:1.6em;border-radius:6px;background:#241f33;
  color:#c4a7ff;font-size:11px;line-height:1}
.ti.plain:hover{background:#1c2027}
.ti .tx2 code{font-size:12px;padding:0 4px;border-radius:4px;background:#ffffff0f}
.ti.full .tx2,details.ti[open] .tx2{-webkit-line-clamp:unset} div.ti{cursor:pointer}
.ti .tx2 b{font-weight:700}
.ti code{font:12px ui-monospace,"Cascadia Mono",Consolas,monospace;background:#262a31;border-radius:5px;padding:0 4px;color:#cfd6df}
.ti .sn{flex:none;margin-top:1px;padding:0 7px;border-radius:99px;background:#262a31;color:var(--dim);font-size:11px;line-height:1.6}
details.ti[open] .sn{background:#2e3542;color:#c9d1db}
details.ti ul{margin:0 8px 8px 32px;padding:6px 0 0 12px;border-top:1px dashed #ffffff14;font-size:13px;color:#b9c1cc}
details.ti li{margin:2px 0 4px}
details.ti li::marker{color:#5d6470}
.ti .cn{flex:none;margin-top:2px;font:11px ui-monospace,Consolas,monospace;color:#5d6470}
.tdmore{display:block;width:100%;padding:6px 8px;border:0;background:none;color:var(--dim);font-size:12px;text-align:left;cursor:pointer}
.tdempty{margin:14px 4px;padding:16px 12px;border:1px dashed #3a3f48;border-radius:12px;color:var(--dim);font-size:13.5px;line-height:1.5;text-align:center}
.tdempty b{display:block;font-size:22px;margin-bottom:6px}
.tdnote{margin:6px 4px 0;font-size:11.5px;color:#6c7480;line-height:1.4}
#lsplit{position:static;flex:none;align-items:center;padding:7px 12px;border-top:2px solid var(--line);
  cursor:row-resize;touch-action:none;user-select:none;-webkit-user-select:none}
#lsplit .grip{width:44px;height:5px;border-radius:3px;background:#4a505b;flex:none}
#lsplit.drag{background:#2a3340} #lsplit.drag .grip{background:var(--blue)}
#lsplit>span:first-child,#lsplit>span:last-child{flex:1 1 0;white-space:nowrap} #lsplit>span:last-child{text-align:right}
#lsplit>span:first-child{flex:1 0 auto;padding-right:10px}
.lhead{position:sticky;top:0;z-index:1;display:flex;justify-content:space-between;align-items:center;padding:7px 12px;font-size:15px;font-weight:700;
  color:var(--text);background:var(--panel);border-bottom:1px solid var(--line)}
#lt-n,#la-n{font-size:12.5px;font-weight:400;color:var(--green);animation:pulse 1.6s ease-in-out infinite}
#lthink:empty::before,#lact:empty::before{display:block;padding:18px 6px;color:var(--dim);font-style:italic;text-align:center}
#lthink:empty::before{content:"Ingen overvejelser endnu"} #lact:empty::before{content:"Venter på modellen …"}
.turn{margin:9px 0;border:1px solid var(--line);border-radius:13px;background:var(--panel);overflow:clip}
.turn.on{border-color:#3d5675;box-shadow:0 0 0 1px #3d567555}
.turn .th{display:flex;flex-wrap:wrap;position:sticky;top:0;z-index:2;gap:3px 8px;align-items:center;padding:6px 11px;background:#22262e;font-size:13px;color:#c9b8f0}
.turn .th b{font-weight:700} .turn .th .t{font:12px ui-monospace,Consolas,monospace;color:var(--dim)}
.turn .th .sm{margin-left:auto;color:var(--dim);font-size:12px}
.turn.on .th::after{content:"●";color:var(--green);animation:pulse 1.6s ease-in-out infinite}
.turn .th .tl{order:9;flex:0 0 100%;min-width:0;display:flex;align-items:baseline;white-space:nowrap;color:#c4d3e2}
.turn .th .tl .ic{flex:none;margin-right:6px}
.turn .th .tl .tx{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;font:12.5px ui-monospace,"Cascadia Mono",Consolas,monospace}
.turn .th .tl .tag{margin-right:7px;padding:0 6px;border-radius:6px;background:#1f2a38;color:var(--blue);font-weight:600}
.turn .th .tl .dir{color:var(--dim)} .turn .th .tl b{color:#e6eef7}
.turn .tb{padding:4px 8px 7px}
.turn.on .tb:empty::before{content:"💭 tænker …";display:block;padding:4px 2px;color:var(--dim);font-style:italic;font-size:13.5px}
.turn:not(.on) .tb:empty{display:none}
.turn .lr{grid-template-columns:0 1.7em minmax(0,1fr)} .turn .lr .tm{overflow:hidden}
.turn .tf{display:flex;justify-content:flex-end;margin-top:4px}
.turn .tf span{font-size:12px;color:var(--dim);background:#262a31;border-radius:99px;padding:2px 9px}
.tsep{display:flex;align-items:center;gap:8px;margin:12px 0 6px;color:var(--dim);font-size:12px}
.tsep::before,.tsep::after{content:"";flex:1;border-top:1px dashed #3a3f48}
#lthink .k-think{grid-template-columns:0 0 minmax(0,1fr);column-gap:0;margin-left:4px;padding-left:10px;border-left:2px solid #4b3f6b}
#lthink .k-think .tx{color:#cfc6e6}
#lthink .k-think.code{padding-top:0;padding-bottom:0}
#lthink .k-think.code .tx{font:12.5px/1.45 ui-monospace,"Cascadia Mono",Consolas,monospace;font-style:normal;color:#b8b0d4}
.lbox pre{padding-bottom:16px}
.rows{padding:4px 8px 16px;font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.k-think .tx{color:#c9c2dc;font-style:italic;grid-column:2/4} .k-think .tm,.k-think .ic{display:none}
.lr.k-call{margin-top:8px;padding-top:6px;border-top:1px solid var(--line)} .k-call .tx{color:var(--violet);font-weight:600}
.lr.k-pend .tx{opacity:.75;animation:pulse 1.4s ease-in-out infinite}
.v-sep{color:var(--dim);font-style:normal} .v-tool{color:var(--blue)} .v-say{color:var(--green)}
.v-mark{color:var(--dim)} .v-warn{color:var(--amber)} .v-tail{opacity:.85}
#jump{position:absolute;right:14px;bottom:14px;display:none;border-radius:99px;padding:8px 14px;
  background:var(--blue);color:#0b1420;font-weight:600;box-shadow:0 2px 10px #0008}
footer{display:flex;gap:8px;align-items:center;padding:8px 12px;padding-bottom:max(8px,env(safe-area-inset-bottom));
  border-top:1px solid var(--line);background:var(--panel);font-size:12.5px;color:var(--dim)}
footer .sp{flex:1}
#note{flex:0 1 auto;min-width:0;text-align:left;font:600 15px/1.35 system-ui,sans-serif;color:#ffe08a;background:#3d3418;
  border:1px solid #7a6520;border-radius:10px;padding:7px 12px;cursor:pointer}
#note[hidden]{display:none} #note small{margin-left:8px;font-weight:400;font-size:12px;color:#c9b56a;white-space:nowrap}
#foot{display:flex;flex-wrap:wrap;gap:5px;min-width:0}
/* the three little characters: one for each subagent that works now */
#crew{display:flex;gap:6px;min-width:0;flex:0 1 auto} #crew[hidden]{display:none}
#crew button{display:flex;align-items:center;gap:7px;min-width:0;padding:3px 10px 3px 7px;border-radius:12px;background:#14161a;
  border:1px solid color-mix(in srgb,var(--c) 45%,transparent);text-align:left}
#crew svg{height:34px;width:auto;flex:none;shape-rendering:crispEdges;animation:crew0 .7s steps(2,jump-none) infinite}
#crew .b1 svg{animation:crew1 1.8s ease-in-out infinite} #crew .b2 svg{animation:crew2 2.6s ease-in-out infinite}
#crew .b1 svg{height:47px;margin:-13px 0 0;overflow:visible}   /* his hat sticks out above the button */
#crew .done svg{animation:crewd .45s ease-out 3}
#crew span{min-width:0;font:400 12px/1.25 system-ui,sans-serif;color:var(--dim)}
#crew b{display:block;font-size:12.5px;color:var(--c)} #crew i{display:block;font-style:normal;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@keyframes crew0{from{transform:none}to{transform:translateY(-3px)}}
@keyframes crew1{0%,100%{transform:translateX(-2px) rotate(-5deg)}50%{transform:translateX(2px) rotate(5deg)}}
@keyframes crew2{0%,100%{transform:translateY(2px);opacity:1}50%{transform:translateY(-3px);opacity:.65}}
@keyframes crewd{50%{transform:translateY(-7px) scale(1.08)}}
@media (prefers-reduced-motion:reduce){#crew button svg,.cwp .cwf svg{animation:none!important}}
/* 👾 Crew: a profile for each of them */
#p-crew{padding:14px}
#crewsw{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:14px;max-width:1240px;margin:0 auto 14px}
#crewsw button{display:flex;align-items:center;gap:14px;width:100%;margin:0;padding:12px 16px;border-radius:16px;text-align:left} #crewsw button[hidden]{display:none}
#crewsw span{flex:1;min-width:0} #crewsw b{display:block;font-size:15px} #crewsw small{display:block;margin-top:2px;font-size:12.5px;color:var(--dim)}
#crewsw u{position:relative;flex:none;width:42px;height:24px;border-radius:99px;background:#4a5260;text-decoration:none}
#crewsw u::after{content:"";position:absolute;top:4px;left:4px;width:16px;height:16px;border-radius:50%;background:#dfe5ec;transition:left .15s}
#crewsw .on u{background:#3b82c4} #crewsw .on u::after{left:22px}
#crewsw .sw3{display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px;padding:12px 16px;border-radius:16px;background:#2f343d} #crewsw .sw3[hidden]{display:none}
#crewsw .sw3>span{flex:1 1 200px} #crewsw .sw3 .seg{flex:0 1 auto;margin-left:auto}
#crewsw .sw3 .seg button{display:block;width:auto;flex:none;padding:7px 12px;border-radius:8px;text-align:center;white-space:nowrap}
#crewp{max-width:1240px;margin:0 auto;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:14px}
.cwp{display:flex;flex-direction:column;gap:12px;min-width:0;padding:0 16px 16px;border-radius:16px;overflow:hidden;background:var(--panel);
  border:1px solid color-mix(in srgb,var(--c) 35%,var(--line))}
.cwp.hit{box-shadow:0 0 0 2px var(--c)}
.cwp .cwf{height:236px;margin:0 -16px;padding-bottom:14px;display:flex;align-items:flex-end;justify-content:center;
  background:radial-gradient(circle at 50% 75%,color-mix(in srgb,var(--c) 28%,transparent),transparent 65%),#14161a}
.cwp .cwf svg{width:120px;height:auto;overflow:visible;shape-rendering:crispEdges}
.cwp.on .cwf svg{animation:crew0 .7s steps(2,jump-none) infinite}
.cwp.on.b1 .cwf svg{animation:crew1 1.8s ease-in-out infinite} .cwp.on.b2 .cwf svg{animation:crew2 2.6s ease-in-out infinite}
.cwp h3{margin:0;font-size:21px;color:var(--c)} .cwp h3 small{display:block;font-size:13.5px;font-weight:500;color:var(--dim)}
.cwp q{font-style:italic;quotes:"»" "«"} .cwp p{margin:0;color:var(--dim)}
.cwl{height:9px;border-radius:9px;background:#14161a;overflow:hidden} .cwl i{display:block;height:100%;border-radius:9px;background:var(--c)}
.cwt{font-size:14px} .cwt b{font-size:20px;color:var(--c)}
.cwa{margin-top:-6px;font-size:12.5px;color:var(--dim)} .cwa b{color:var(--text);font-weight:600} .cwa.on{color:var(--c)}
.cwp .cwx{font-size:12.5px;color:var(--dim);margin-top:4px}
.cwn{padding:8px 11px;border-radius:10px;font-size:13.5px;background:color-mix(in srgb,var(--c) 14%,transparent);overflow-wrap:anywhere}
.cwp dl{margin:0;display:grid;grid-template-columns:auto 1fr;gap:4px 12px;font-size:13.5px} .cwp dt{color:var(--dim)} .cwp dd{margin:0}
.cws{display:grid;grid-template-columns:repeat(4,1fr);gap:7px}
.cws span{padding:8px 4px;border-radius:10px;background:#14161a;text-align:center;font-size:11.5px;line-height:1.25;color:var(--dim);min-width:0}
.cws b{display:block;font-size:17px;color:var(--text);white-space:nowrap}
.cwb{display:grid;grid-template-columns:repeat(4,1fr);gap:7px}
.cwb button{padding:7px 2px;border-radius:10px;background:#14161a;border:1px solid color-mix(in srgb,var(--c) 45%,transparent);font-size:11px;line-height:1.2;color:var(--text);min-width:0}
.cwb i{display:block;font-style:normal;font-size:22px;line-height:1.35} .cwb .no{border-color:transparent;color:var(--dim)} .cwb .no i{filter:grayscale(1);opacity:.3}
#log .cri{cursor:pointer}
footer #pause{white-space:nowrap;flex:none}
#fbtn{display:flex;gap:8px;align-items:center;flex:none}
/* phone: the chips stand beside the buttons when there is room for them on one line, else on a line of their own above */
@media (max-width:640px){
  footer{padding:6px 8px;padding-bottom:max(6px,env(safe-area-inset-bottom));gap:6px}
  footer .sp{display:none}
  #foot{flex:1 0 auto;max-width:100%;gap:3px 5px}
  #fbtn{gap:6px;flex-wrap:wrap;justify-content:flex-end;max-width:100%}
  footer{flex-wrap:wrap;justify-content:flex-end} #note{order:-1;flex:0 0 100%;font-size:14px}
  #crew{order:-1;flex:0 0 100%} #crew button{flex:1 1 0;padding:3px 6px;gap:5px} #crew svg{height:28px} #crew .b1 svg{height:38px;margin-top:-10px} #crew span{font-size:11px} #crew i{white-space:normal;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}
  footer #pause{padding:8px 11px;font-size:13.5px}
}
/* wide screens: keep reading width sane instead of stretching cards across the monitor */
@media (min-width:1000px){
  #set{max-width:1240px;margin:0 auto;box-sizing:border-box}
  /* the question sheet and the project picker sit over the same column, not across the whole monitor */
  #q,#pj{left:max(12px,calc((100% - 1240px) / 2));right:max(12px,calc((100% - 1240px) / 2))}
  #jump{right:max(14px,calc((100% - 1240px) / 2 + 14px))}
  #log{max-width:1240px;margin:0 auto}
  /* header, model status and the log filters line up with the log column instead of hugging the left edge */
  header>*,#logbar{max-width:1240px;margin-left:auto;margin-right:auto;box-sizing:border-box}
  footer{padding-left:max(12px,calc((100% - 1240px) / 2));padding-right:max(12px,calc((100% - 1240px) / 2))}
  #lnow{padding-left:max(10px,calc((100% - 1240px) / 2));padding-right:max(10px,calc((100% - 1240px) / 2))}
  /* tool lines use the whole column: one line, cut with … at the edge, the % badge stays visible */
  #log .lr.k-tool .tx{display:flex;align-items:baseline;white-space:nowrap}
  #log .lr.k-tool .tag,#log .lr.k-tool .ctx{flex:none}
  #log .lr.k-tool .tt{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis}
  #lrow{width:100%;max-width:1240px;margin:0 auto;box-sizing:border-box;border-left:1px solid var(--line);border-right:1px solid var(--line)}
}
/* who reviews what, one button for each; the computer has them in the top bar */
#revs{display:none}
#revs button{display:flex;align-items:baseline;gap:6px;width:100%;margin:0;padding:3px 4px;border:0;border-bottom:1px solid #ffffff0d;border-radius:0;
  background:none;font:inherit;text-align:left;white-space:nowrap;color:var(--dim);cursor:pointer}
#revs button:last-child{border-bottom:0}
#revs button:hover,#revs button:focus-visible{background:#ffffff12;border-radius:6px;color:var(--text)}
#revs .rm{display:none}
#revs b{margin-left:auto;min-width:0;overflow:hidden;text-overflow:ellipsis;color:var(--text);font-weight:600}
#revs .off b{color:#6b7380;font-weight:400}
#revs .on,#revs .on b{color:var(--blue)}
#revs .nx b{color:var(--amber)}
/* a wide screen: Live is three equal, columns side by side –
   💭 Overvejelser | 🛠 Handlinger | 📋 To-do. Only the text scrolls. */
@media (min-width:1200px){
  #lrow{max-width:2000px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));grid-template-rows:auto minmax(0,1fr);
    column-gap:12px;row-gap:0;padding:12px;
    border:0!important;background:var(--bg)}
  #lcol{display:contents}
  #lvsplit{display:none!important}
  #lb-think,#lb-act,#lb-todo{min-height:0}
  #lb-think,#lb-act,#lb-todo{height:auto!important;width:auto!important;border:1px solid var(--line);border-radius:12px;
    background:#16181d;box-shadow:0 2px 10px #0004}
  #lb-think{grid-column:1;grid-row:1 / 3}
  #lb-todo{grid-column:3;grid-row:1 / 3;display:block!important}
  #lb-todo .lhead,#lb-think .lhead{background:var(--panel);border-radius:12px 12px 0 0}
  /* Handlinger: its header sits on top of the box like the other two headers, not as a drag bar */
  #lsplit{grid-column:2;grid-row:1;cursor:default;touch-action:auto;
    border:1px solid var(--line);border-radius:12px 12px 0 0;background:var(--panel);font-size:15px;font-weight:700}
  #lsplit .grip{display:none}
  #lb-act{grid-column:2;grid-row:2;border-top:0!important;border-radius:0 0 12px 12px}
}
/* a phone or a narrow window: Live is 🛠 Handlinger alone, 📋 To-do has its own tab (placeBoxes()), and 💭 Overvejelser is not shown,
   except on the phone, where phStart() gives it a tab */
@media not all and (min-width:1200px){
  #lvsplit{display:none!important}
  #lsplit{cursor:default;touch-action:auto;padding:7px 10px;border-top:0;border-bottom:1px solid var(--line)}
  #lsplit .grip{display:none}
  html,body{overscroll-behavior-x:none}
  #lb-think{display:none}
  #lb-act{flex:1}
  #p-todo #lb-todo{width:auto!important;flex:none;height:auto;overflow:visible;background:var(--bg)}
}
/* generic bottom sheet (stop menu, tips, task detail on the phone) */
#gsheet{position:fixed;left:0;right:0;bottom:0;z-index:51;max-height:86vh;display:flex;flex-direction:column;
  padding:8px 0 env(safe-area-inset-bottom);border-radius:22px 22px 0 0;background:#1b1e24;border:1px solid var(--line);border-bottom:0;
  transform:translateY(105%);visibility:hidden;transition:transform .3s cubic-bezier(.2,.9,.3,1),visibility 0s .3s}
#gsheet.show{transform:none;visibility:visible;transition:transform .3s cubic-bezier(.2,.9,.3,1)}
#gsheet .qgrab{background:#3a3f48}
#gsheet .mh{display:flex;align-items:center;padding:0 14px 8px} #gsheet .mh b{font-size:16px}
#gsheet .mh button{margin-left:auto;width:36px;height:36px;padding:0;border-radius:11px}
#gbody{overflow:auto;padding:0 14px 14px}
@media (min-width:700px){ #gsheet{left:50%;right:auto;width:640px;transform:translate(-50%,105%)} #gsheet.show{transform:translate(-50%,0)} }
.gopt{display:flex;gap:12px;align-items:flex-start;width:100%;padding:12px;margin:0 0 8px;border-radius:13px;text-align:left;
  background:var(--bg);border:1px solid var(--line);color:var(--text)}
.gopt .gi{font-size:20px;line-height:1.2;flex:none}
.gopt b{display:block;font-size:15px} .gopt small{display:block;color:var(--dim);font-size:12.5px;margin-top:2px}
.gopt.on{border-color:var(--blue);background:#1c2430}
.gopt .gt{display:flex;gap:8px;align-items:center;margin-top:8px}
.gopt input[type=time]{font:inherit;font-size:15px;padding:6px 9px;border-radius:9px;border:1px solid var(--line);background:#14161a;color:var(--text);color-scheme:dark}
.gnote{font-size:12.5px;color:var(--dim);margin:6px 2px 10px}
.ich{margin:16px 2px 4px;font-size:13px;font-weight:600;color:var(--dim)} .icl{margin:0}
.icl>div{display:flex;gap:12px;padding:8px 2px;border-top:1px solid #ffffff0f} .icl>div:first-child{border-top:0}
.icl dt{flex:none;width:26px;font-size:18px;line-height:1.25;text-align:center} .icl dd{margin:0;min-width:0;font-size:14.5px;line-height:1.45}
#tipt,#wisht,#ptipq,#causet{width:100%;box-sizing:border-box;font:inherit;font-size:15px;padding:10px 12px;border-radius:12px;border:1px solid var(--line);
  background:var(--bg);color:var(--text);resize:vertical;min-height:78px}
.gbtn{width:100%;padding:11px;border-radius:12px;font-size:15px;font-weight:600}
.jb{padding:10px 12px;margin:0 0 7px;border-radius:12px;background:#16181d;border:1px solid var(--line)} .jb .jt{display:flex;gap:10px;align-items:flex-start}
.jb .jt i{flex:none;width:20px;font-style:normal;font-size:17px;line-height:1.3} .jb .jt b{flex:1;min-width:0;font-size:14.5px;line-height:1.4;overflow-wrap:anywhere}
.jb .js{flex:none;font-size:12px;padding:2px 9px;border-radius:99px;background:#2a2e36;color:var(--dim)} .jb .js.on{background:#1f3a29;color:var(--green)} .jb .js.q{background:#3d3418;color:var(--amber)}
.jb .jm,.jb details{margin:3px 0 0 30px;font-size:12.5px;color:var(--dim)} .jb summary{cursor:pointer}
.jb pre{margin:5px 0 0;padding:8px 10px;border-radius:9px;background:#101318;border:1px solid var(--line);font:12px/1.5 ui-monospace,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto}
#jobsb{white-space:nowrap}
#tipl h4,.gsec{margin:14px 2px 6px;font-size:13px;color:var(--dim);font-weight:600}
.ptipbox{margin-bottom:12px}
.ptipbox .gbtn{margin-top:8px}
.ptipbtns{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.ptipbtns .gbtn{flex:1 1 200px;width:auto;margin-top:0}
.ptipmsg{margin-top:8px;padding:8px 10px;border-radius:9px;background:#141b24;border:1px solid var(--line);font-size:13.5px;line-height:1.4;white-space:pre-wrap;overflow-wrap:anywhere}
#cause textarea{margin-top:4px;min-height:150px} #cause ul{margin:6px 0 0;padding-left:20px;font-size:13.5px;line-height:1.45;overflow-wrap:anywhere} #causebox{border-top:1px solid var(--line);padding-top:4px}
.ptipmsg .ptiplbl{display:block;color:var(--dim);font-size:12px;margin-bottom:3px}
#ptip{margin-top:8px}
.tipr{display:flex;gap:9px;align-items:flex-start;padding:9px 10px;margin:0 0 6px;border-radius:11px;background:#16181d;border:1px solid var(--line)}
.tipr .tx3{flex:1;min-width:0;font-size:14px;white-space:pre-wrap;overflow-wrap:anywhere}
.tipr .ts{display:block;font-size:12px;color:var(--dim);margin-top:3px}
.tipr .ts.no{color:var(--red)} .tipr .ts.seen{color:var(--green)} .tipr .ts.wait{color:var(--amber)}
.tipr button{flex:none;padding:3px 9px;border-radius:8px;font-size:12px}
footer #tipb,footer #wishb{flex:none;white-space:nowrap;position:relative}
footer #wishb .bd{position:absolute;top:-5px;right:-5px;min-width:17px;height:17px;border-radius:9px;background:#e7c84a;color:#1b1e24;
  font:700 11px/17px system-ui,sans-serif;text-align:center;padding:0 4px}
@media (max-width:480px){footer #wishb .wl{display:none}}
.wishr .ts.plan{color:#8cc4ff} .wishr .ts.done{color:var(--green)} .wishr .ts.def{color:#ffb38a}
#wisht{min-height:104px}
#goalt{width:100%;box-sizing:border-box;height:min(56vh,560px);font:inherit;font-size:15px;line-height:1.55;padding:10px 12px;border-radius:12px;border:1px solid var(--line);background:var(--bg);color:var(--text);resize:vertical} #goals:disabled{opacity:.45}
.wbtns{display:flex;gap:8px;flex-wrap:wrap} .wbtns .gbtn{flex:1 1 220px;width:auto}
.gbtn.ask{background:#2b2740;color:#d9ccff;border:1px solid #4a4270} .gbtn.ask:disabled{opacity:.6}
#wishd .wd{margin:10px 0 4px;padding:11px 12px;border-radius:12px;background:#1b1927;border:1px solid #433b66}
#wishd .wd h5{margin:0 0 6px;font-size:13px;color:#cbbcff} #wishd .wd p{margin:0;font-size:14.5px;line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere}
#wishd .wd h6{margin:10px 0 3px;font-size:12.5px;color:var(--dim)} #wishd .wd ul{margin:0;padding-left:19px;font-size:13.5px;line-height:1.5}
#wishd .wd .q{color:var(--amber)} #wishd .wdb{display:flex;gap:7px;flex-wrap:wrap;margin-top:11px} #wishd .wdb button{padding:7px 13px;font-size:13.5px}
.wishr .wb{display:flex;flex-direction:column;gap:5px;flex:none}
#gbody h4.wh{margin:14px 0 7px}
.lr.look{cursor:pointer} .lr.look u{text-underline-offset:3px;text-decoration-color:#ffffff40} .lr.look:hover u{text-decoration-color:currentColor}
.lkp{color:var(--dim);font:12.5px ui-monospace,"Cascadia Mono",Consolas,monospace;word-break:break-all;margin-bottom:9px}
.lki a{display:block} .lki img{display:block;max-width:100%;max-height:56vh;margin:0 auto;border:1px solid var(--line);border-radius:9px;background:#0c0e11}
.lki.many{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:7px}
.lkt{white-space:pre-wrap;word-break:break-word;font-size:14px;line-height:1.5} .lkn{color:var(--dim);font-size:13.5px;margin-top:10px}
footer #tipb .bd{position:absolute;top:-5px;right:-5px;min-width:17px;height:17px;border-radius:9px;background:var(--amber);color:#1b1e24;
  font-size:11px;font-weight:700;line-height:17px;text-align:center;padding:0 3px;box-sizing:border-box}
footer #pause.set{background:#3d3418;border-color:#6b5720;color:var(--amber)}
footer #pause.go{background:#16351f;border-color:#2f6b3d;color:#7ee2a0}
.bent summary .bre{flex:none;display:grid;place-items:center;width:30px;height:30px;margin:0 6px 0 auto;padding:0;border-radius:50%;border:1px solid var(--line);background:#1c2028;color:var(--dim);cursor:pointer;margin:0}
.bent summary .bre:hover{color:var(--blue);border-color:#3b5f8a;background:#1c2634}
.bent summary .bre.spin svg{animation:bspin .9s linear infinite} @keyframes bspin{to{transform:rotate(360deg)}}
.bcase .h .bdel{margin-left:6px;padding:2px 7px;font-size:13px;line-height:1.3;background:transparent;border:1px solid transparent;border-radius:7px;color:var(--dim);cursor:pointer;flex:none}
.bcase .h .bdel:hover{border-color:#5a2a2a;color:#ff9b9b}
.bcase .h .bdel.arm{background:#4a1d1d;border-color:#8a3333;color:#ffb3b3}
/* morning card */
#rep{display:none;margin:8px 10px 0;padding:11px 13px 12px;border-radius:14px;border:1px solid #4a3f2a;
  background:linear-gradient(135deg,#2a2418,#1d2026 60%);box-shadow:0 2px 12px #0005}
#rep.show{display:block}
#rep .rh{display:flex;align-items:center;gap:8px} #rep .rh b{font-size:15.5px}
#rep .rh button{margin-left:auto;width:32px;height:32px;padding:0;border-radius:10px;flex:none}
#rep .rh button.rmore+button{margin-left:6px}
#rep.min .rp{display:none} #rep.min{padding-bottom:8px}
#rep .rc{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 2px}
#rep .rc span{font-size:12.5px;padding:2px 9px;border-radius:99px;background:#262a31;color:#d0d7e0}
#rep .rc .ok{background:#1f3a29;color:var(--green)} #rep .rc .bad{background:#3a2222;color:#ffb3b3}
#rep .rc .ask{background:#3d3418;color:var(--amber)}
#rep .rp{margin-top:8px;font-size:13.5px} #rep .rp>b{display:block;margin-bottom:2px}
#rep .rp div{color:#c9d1db;padding-left:2px} #rep .rp .why{color:var(--dim);font-size:12.5px;padding-left:18px}
@media (min-width:1000px){ #rep{max-width:1216px;margin-left:auto;margin-right:auto} }
/* task detail (desktop: right column of Log; phone: bottom sheet) */
.tsm span.tdl{cursor:pointer;background:#1e3247;color:#a9d4ff}
.tsm span.tdl:hover{background:#26405c}
#tdpane{display:none}
.tdh{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.tdh .tid2{font:700 12.5px ui-monospace,Consolas,monospace;padding:1px 7px;border-radius:6px;background:#26364a;color:var(--blue)}
.tdh b{font-size:15.5px}
.tdc{display:flex;flex-wrap:wrap;gap:5px;margin:8px 0 4px}
.tdc span{font-size:12px;padding:1px 8px;border-radius:99px;background:#262a31;color:#b9c1cc}
.tdc .ok{background:#1f3a29;color:var(--green)} .tdc .bad{background:#3a2222;color:#ffb3b3} .tdc .run{background:#1e3247;color:#a9d4ff}
.tdd{margin:8px 0;border:1px solid var(--line);border-radius:11px;background:#16181d;overflow:hidden}
.tdd>summary{padding:8px 11px;font-size:13.5px;font-weight:600;cursor:pointer;margin:0}
.tdd>summary .st{font-weight:400;color:var(--dim)}
.tdd>.in{padding:0 10px 10px}
.tdd pre.tout{margin:0;max-height:46vh;overflow:auto;font:11.5px/1.45 ui-monospace,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;color:#cfd6df}
.tdd .note{margin:6px 0}
.tdv{margin:10px 0 8px;padding:10px 13px;border-radius:12px;border:1px solid var(--line);border-left:4px solid #59616d;background:#1b1f26}
.tdv>b{font-size:16px} .tdv p{margin:3px 0 0;font-size:14px;line-height:1.5;color:#ccd4de} .tdv .tdc{margin:8px 0 0}
.tdv.ok{border-left-color:var(--green);background:#17231c} .tdv.ok>b{color:var(--green)} .tdv.bad{border-left-color:var(--red);background:#251718} .tdv.bad>b{color:#ffb3b3} .tdv.run{border-left-color:var(--blue);background:#182330} .tdv.run>b{color:#a9d4ff}
.tsts{border:1px solid var(--line);border-radius:12px;overflow:hidden}
.tst{display:grid;grid-template-columns:20px 62px minmax(0,1fr);gap:8px;align-items:baseline;padding:7px 11px;font-size:13.5px} .tst+.tst{border-top:1px solid var(--line)}
.tst span{color:#c9d1db;overflow-wrap:anywhere} .tst em{font-style:normal;color:#ffb3b3} .tst>i,.tpt>i{font-style:normal;font-weight:700;text-align:center;color:var(--dim)}
.tst.ok>i,.tpt.ok>i{color:var(--green)} .tst.bad>i,.tpt.bad>i{color:var(--red)} .tst.warn>i,.tpt.warn>i{color:var(--amber)} .tst.now>i{color:var(--blue)}
.tds{margin-top:16px} .tds h4{margin:0 0 6px;font-size:14px;color:#e6ebf2} .tds h4 small{margin-left:8px;font-weight:400;color:var(--dim)}
.tpt{display:grid;grid-template-columns:18px minmax(0,1fr);gap:6px;font-size:13px;line-height:1.45;padding:2px 0} .tpt span{color:#c9d1db;overflow-wrap:anywhere}
.ttr{border-left:3px solid #59616d;padding:4px 0 4px 10px;margin:6px 0;font-size:13.5px} .ttr small{display:block;color:var(--dim);font-size:12px}
.ttr.ok{border-left-color:var(--green)} .ttr.bad{border-left-color:var(--red)} .ttr.warn{border-left-color:var(--amber)} .ttr.now{border-left-color:var(--blue)}
.tdempty{color:var(--dim);font-size:13.5px;padding:18px 6px;text-align:center}
/* plan: timeline */
.gax{position:relative;height:16px;margin:8px 0 2px 46px;font-size:11px;color:var(--dim)}
.gax span{position:absolute;transform:translateX(-50%);white-space:nowrap} .gax span:first-child{transform:none} .gax span:last-child{transform:translateX(-100%)}
.grow{display:flex;align-items:center;gap:6px;height:20px}
.grow .gl{width:40px;flex:none;font:600 11.5px ui-monospace,Consolas,monospace;color:var(--dim);text-align:right}
.grow .gt2{position:relative;flex:1;height:12px;border-radius:4px;background:#22252c}
.grow .gb{position:absolute;top:0;bottom:0;min-width:3px;border-radius:3px;background:#2f8a55}
.grow .gb.cl{background:#4a7fc0} .grow .gb.ca{background:#c0763e} .grow .gb.bad{background:#a84444} .grow .gb.skip{background:#555c66}
.grow .gb.now{margin:0;padding:0;border:0;background:repeating-linear-gradient(45deg,#4a7fc0,#4a7fc0 4px,#35618f 4px,#35618f 8px);animation:pulse 1.6s ease-in-out infinite}
.grow .gb.now.lo{background:repeating-linear-gradient(45deg,#2f8a55,#2f8a55 4px,#22663f 4px,#22663f 8px)}
.glg{display:flex;flex-wrap:wrap;gap:10px;margin:8px 0 0 46px;font-size:11.5px;color:var(--dim)}
.glg i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;vertical-align:-1px}
@media (min-width:1200px){
  #p-log.on{display:grid;grid-template-columns:minmax(0,1fr) minmax(400px,40%);grid-template-rows:auto 1fr;column-gap:14px;padding:0 12px}
  #p-log #logbar{grid-column:1;grid-row:1;max-width:none;margin:0}
  #p-log #log{grid-column:1;grid-row:2;max-width:none;margin:0}
  #tdpane{display:block;grid-column:2;grid-row:1 / 3;position:sticky;top:10px;align-self:start;margin-top:10px;
    overflow:auto;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:#16181d;box-shadow:0 2px 10px #0004}
  #rep{max-width:none;margin-left:12px;margin-right:12px}
}
.osec{margin:0 0 18px} .osec h3{font-size:15px;margin:4px 0 6px}
.ogn{font-size:12.5px;color:var(--dim);margin:0 0 6px;line-height:1.4}
.obar{display:flex;align-items:center;gap:10px;margin-top:6px} .obar span{color:var(--dim);font-size:12px;margin-right:auto}
.orules{white-space:pre-wrap;word-break:break-word;background:#14171c;border:1px solid var(--line);border-radius:8px;padding:10px;font:12.5px/1.45 ui-monospace,Consolas,monospace;max-height:55vh;overflow:auto;margin:0}
.olist{display:flex;flex-direction:column;gap:4px;margin-bottom:8px}
.opool-r{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:7px 9px;border-radius:9px;background:#1b2028;border:1px solid #2e3440}
.opool-r small{color:var(--dim);flex:1 1 100%}
.opool-r .obtns{margin-left:auto;display:flex;gap:4px}
.opool-r .obtns button{padding:2px 8px;border-radius:7px;background:#242a33;color:#dfe5ec;border:1px solid #3a4250;cursor:pointer}
.oprow{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;text-align:left;background:#1c2028;border:1px solid var(--line);border-radius:8px;padding:6px 8px;color:var(--text);cursor:pointer;font:inherit}
.oprow span,.oprow small{color:var(--dim);font-size:12px} .oprow.on{border-color:var(--blue)}
/* ---- Dokumentation: file tree and reader ---- */
#docw{height:100%;max-width:1240px;margin:0 auto;display:grid;grid-template-columns:290px minmax(0,1fr);box-sizing:border-box}
#dtree{display:flex;flex-direction:column;min-height:0;border-right:1px solid var(--line);padding:12px 8px 0 12px}
#dtop{display:flex;gap:6px;margin:0 4px 8px 0}
#dfilter{flex:1;min-width:0;box-sizing:border-box;background:#101318;color:var(--text);border:1px solid #303744;border-radius:9px;padding:8px 10px;font:14px system-ui}
#dfilter:focus{outline:none;border-color:#4f82c4;box-shadow:0 0 0 3px rgba(124,196,255,.15)}
#dtop button{flex:none;width:36px;padding:0;border-radius:9px;background:#1c222b;color:#b9c3cf;border:1px solid #303744;cursor:pointer;font-size:15px}
#dlist{flex:1;min-height:0;overflow:auto;padding-bottom:14px}
#dlist,#dread,.md pre,.md .tw{scrollbar-color:#3a4454 transparent;scrollbar-width:thin}
#dlist button{display:flex;align-items:center;gap:7px;width:100%;box-sizing:border-box;padding:5px 8px;border:0;border-left:2px solid transparent;border-radius:7px;background:none;color:#cfd6df;font:13.5px system-ui;text-align:left;cursor:pointer;transition:background .12s}
#dlist button:hover{background:#1c222b} #dlist button.on{background:linear-gradient(90deg,#20385a,#1b2940);border-left-color:var(--blue);color:#fff}
#dlist button span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#dlist button i{flex:none;width:14px;font-style:normal;color:#7f8a98;text-align:center;transition:transform .12s}
#dlist button.dir[aria-expanded="true"] i{transform:rotate(90deg)}
#dlist button.root{margin-top:8px;font-weight:600;color:#e6ebf2} #dlist>button.root:first-child{margin-top:0}
#dlist button small{margin-left:auto;color:#7f8a98;font-size:11.5px;font-weight:400}
#dread{min-width:0;overflow:auto;padding:14px 26px 60px}
#dhead{display:flex;align-items:center;gap:10px;color:#8f9aa8;font-size:12.5px;margin:0 0 16px;padding-bottom:11px;border-bottom:1px solid var(--line)}
#dhead b{color:#eef2f7;font-weight:600;font-size:14px;overflow-wrap:anywhere} #dhead span{margin-left:auto;white-space:nowrap;background:#1b212a;border:1px solid #2a313c;border-radius:20px;padding:3px 10px;color:#9aa6b4}
#dfrom{flex:none;padding:6px 11px;border-radius:8px;background:#20385a;color:#e6ebf2;border:1px solid #3a5a86;font:13px system-ui;cursor:pointer} #dfrom[hidden],.ph #dfrom{display:none}
#dback{display:none;flex:none;padding:6px 11px;border-radius:8px;background:#232a35;color:#e6ebf2;border:1px solid #3a4454;font:13px system-ui;cursor:pointer}
.fl{cursor:pointer;text-decoration:underline;text-decoration-color:#4c6b8f;text-underline-offset:3px} .fl:hover{text-decoration-color:var(--blue)} .fl:focus-visible{outline:2px solid var(--blue);border-radius:4px}
#dbody:has(.src){max-width:none} .src{display:flex;border:1px solid #2a303b;border-radius:10px;background:#101318;overflow:hidden}
.md .src pre{margin:0;border:0;border-radius:0;padding:12px 14px;font:12.8px/1.5 ui-monospace,Consolas,monospace} .md .src pre code{font:inherit;line-height:inherit}
.md .src .sn{flex:none;padding:12px 8px;text-align:right;color:#5d6875;border-right:1px solid #232a35;user-select:none;overflow:hidden} .md .src .st{flex:1;min-width:0}
.md{max-width:860px;font:15px/1.65 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#d9dfe7;overflow-wrap:break-word}
.md h1,.md h2,.md h3,.md h4,.md h5,.md h6{color:#f1f5fa;line-height:1.3;margin:1.5em 0 .5em;font-weight:650;white-space:normal;overflow:visible;text-overflow:clip}
.md h1{font-size:26px} .md h2{font-size:20px;padding-bottom:6px;border-bottom:1px solid #262c36} .md h3{font-size:17px} .md h4,.md h5,.md h6{font-size:15px}
.md>:first-child{margin-top:0} .md p,.md ul,.md ol,.md pre,.md blockquote,.md .tw{margin:0 0 13px} .md ul,.md ol{padding-left:24px}
.md li{margin:3px 0} .md li>p{margin:0 0 6px} .md li>ul,.md li>ol{margin:3px 0} .md li.ck{list-style:none;margin-left:-20px}
.md a{color:#8fc4ff;text-decoration:none;cursor:pointer} .md a:hover{text-decoration:underline} .md .dead{border-bottom:1px dotted #6b7684}
.md code{background:#232a35;border-radius:5px;padding:1px 5px;font:.88em ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
.md pre{background:#101318;border:1px solid #2a303b;border-radius:10px;padding:12px 14px;overflow:auto} .md pre code{background:none;padding:0;font-size:12.8px;line-height:1.5;overflow-wrap:normal;white-space:pre}
.md blockquote{border-left:3px solid #3d74b8;padding:2px 0 2px 14px;color:#aab4c1} .md blockquote>:last-child{margin-bottom:0}
.md .tw{overflow-x:auto} .md table{border-collapse:collapse;font-size:14px} .md th,.md td{border:1px solid #2c333e;padding:7px 11px;text-align:left;vertical-align:top} .md th{background:#1b212a;color:#eef2f7}
.md img{max-width:100%;height:auto;border-radius:8px} .md hr{border:0;border-top:1px solid #2c333e;margin:22px 0}
@media (min-width:1600px){ #docw{max-width:1600px;grid-template-columns:340px minmax(0,1fr)} .md{max-width:960px} }
@media (max-width:760px){
  #docw{grid-template-columns:minmax(0,1fr)} #dtree{border-right:0;padding:10px 10px 0} #dlist button{padding:9px 8px;font-size:15px}
  #docw:not(.read) #dread,#docw.read #dtree{display:none} #dread{padding:12px 14px 50px} #dback{display:block} #dhead span{display:none}
}
#p-orch{padding:12px 14px}
/* Worker-regler: suggestions on top, then the learned rules, the user's own and the fixed ones */
#p-rules{padding:12px 14px}
#rulec{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;align-items:start;max-width:1240px;margin:0 auto}
#rulec .rcol{display:grid;gap:14px;min-width:0}
#rulec section{background:#171b22;border:1px solid #262c36;border-radius:14px;min-width:0;overflow:hidden;font-size:14.5px;line-height:1.45;overflow-wrap:anywhere}
#rulec section.new{background:#211d12;border-color:#6b5720}
#rulec h3{display:flex;align-items:center;gap:8px;margin:0;padding:14px 16px 0;font-size:16px;font-weight:600;color:#e6ebf2} #rulec h3 i{font-style:normal}
#rulec .rs{margin:0;padding:3px 16px 12px;color:#8f9aa8;font-size:13px}
#rulec .rb{padding:0 16px 14px} #rulec small{display:block;margin-top:5px;color:#8f9aa8;font-size:13px}
#rulec details,#rulec .rrow{border-top:1px solid #262c36}
#rulec summary{display:flex;align-items:center;gap:8px;margin:0;padding:12px 16px;cursor:pointer;list-style:none;color:#dbe1e9;font-size:14.5px} #rulec summary::before,#rulec summary::-webkit-details-marker{display:none}
#rulec summary::after{content:"›";margin-left:auto;color:#6d7684;font-size:19px;line-height:1;transition:transform .15s} #rulec details[open]>summary::after{transform:rotate(90deg)}
#rulec summary:hover{background:#ffffff08} #rulec .rm>summary{font-weight:600;flex-wrap:wrap} #rulec .rm details{background:#12151b}
#rulec .rl>summary>span{min-width:0;white-space:pre-line} #rulec .rl .rb{padding-top:0}
#rulec .rt{flex:none;border-radius:8px;padding:1px 8px;background:#262d38;color:#aab4c2;font-size:12px;font-weight:400} #rulec .rt.on{background:#1f3d28;color:#7fd494} #rulec .rt.full{background:#3d3418;color:#f0c674}
#rulec .re{flex:none;font-style:normal;font-size:12px} #rulec .rt.bad{background:#41201f;color:#f2a19b}
#rulec .rm details.e-good{background:#14211a;box-shadow:inset 4px 0 #3f8f57} #rulec .rm details.e-unsure{background:#241c11;box-shadow:inset 4px 0 #c98a2e} #rulec .rm details.e-bad{background:#261617;box-shadow:inset 4px 0 #c4504a}
#rulec .ref{padding:8px 11px;border-radius:8px;background:#ffffff0a;color:#aab4c2} #rulec .ref b{color:#dbe1e9;font-weight:600}
#rulec .lesb{display:flex;flex-wrap:wrap;gap:8px;margin-top:11px} #rulec .lesb button{padding:8px 14px;font-size:14px}
#rulec textarea{display:block;width:100%;box-sizing:border-box;min-height:88px;background:#101318;color:var(--text);border:1px solid #303744;border-radius:8px;padding:9px;font:15px/1.45 system-ui,sans-serif;resize:vertical} #rulec textarea:focus{outline:none;border-color:#4f7bb8}
#rulec .rrow{display:flex;align-items:flex-start} #rulec .rrow details{flex:1;min-width:0;border:0} #rulec .rrow.off summary>span{color:#7d8794}
#rulec .rsw{flex:none;margin:0;padding:10px 16px 10px 4px;border:0;background:none;cursor:pointer} #rulec .rsw u{position:relative;display:block;width:42px;height:24px;border-radius:99px;background:#4a5260}
#rulec .rsw u::after{content:"";position:absolute;top:4px;left:4px;width:16px;height:16px;border-radius:50%;background:#dfe5ec;transition:left .15s} #rulec .rsw[aria-checked=true] u{background:#3b82c4} #rulec .rsw[aria-checked=true] u::after{left:22px}
#rulec .radd{padding:12px 16px;border-top:1px solid #262c36}
#rulec .orules{margin:0 16px 14px;max-height:none;background:#101318;border-color:#2a303b;font-size:12.5px}
@media (min-width:900px){#rulec{grid-template-columns:repeat(2,minmax(0,1fr))} #rulec section.new{grid-column:1 / -1}}
.ovis{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;margin-top:10px}
.ovis button{text-align:left;padding:10px 12px;border-radius:10px;background:#1c222b;border:1px solid #303744;color:var(--text);cursor:pointer;font:14px system-ui}
.ovis button.on{border-color:var(--blue);background:#1b2a44} .ovis button:disabled{opacity:.5;cursor:default} .ovis small{display:block;margin-top:3px;color:var(--dim);font-size:12.5px;line-height:1.4}
/* ---- ⭐ Reviews: the worker's grades, per model and then one by one ---- */
#p-reviews{padding:12px 14px} #rvw{max-width:900px;margin:0 auto}
.rvm{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:8px;margin-bottom:12px}
.rvm button{display:flex;align-items:baseline;gap:10px;text-align:left;padding:9px 12px;border-radius:10px;background:var(--panel);border:1px solid var(--line);color:var(--text);cursor:pointer;font:14px system-ui}
.rvm button.on{border-color:var(--blue);background:#1b2a44} .rvm b{font-size:20px;font-variant-numeric:tabular-nums} .rvm span{flex:1;min-width:0;overflow-wrap:anywhere} .rvm small{color:var(--dim);white-space:nowrap}
.rvm .hi,.rvc .hi{color:var(--green)} .rvm .mid,.rvc .mid{color:var(--amber)} .rvm .lo,.rvc .lo{color:#ff9b9b}
.rvf{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:12px}
.rvf select,.rvf button{padding:7px 11px;border-radius:9px;background:#1c222b;color:var(--text);border:1px solid #303744;font:14px system-ui;cursor:pointer}
.rvf button.on{border-color:var(--blue);background:#1b2a44} .rvf small{margin-left:auto;color:var(--dim);font-size:12.5px}
.rvc{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:8px 14px;margin-bottom:10px} .rvc .psc{padding:4px 0}
.rvc .psc strong small{color:var(--dim);font-weight:400}
.blive{margin:8px 0} .blive .bh{font-size:12.5px;color:var(--dim);margin-bottom:4px}
#bench .brun .blive pre{height:min(60vh,600px);max-height:none;white-space:pre-wrap;word-break:break-word;font-size:12.5px;line-height:1.45;margin:0}
.otag{font-size:11.5px;padding:1px 7px;border-radius:99px;background:#262a31;color:#c4ccd6} .otag.warn{background:#3d3418;color:var(--amber)}
.orow{display:flex;align-items:center;gap:10px;margin:4px 0} .orow label{flex:1;font-size:14px}
.orow input{width:120px;background:#14171c;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 8px;font:14px system-ui}
/* Orchestrator tab: each section is a card; labels sit in a fixed column beside their field */
*{scrollbar-color:#3a4454 transparent;scrollbar-width:thin}   /* thin and dark everywhere; the few hidden ones say so themselves */
#revcard,#orchc{max-width:1240px;margin:0 auto;box-sizing:border-box}
#revcard{display:flex;align-items:center;gap:14px;margin-bottom:14px;background:linear-gradient(100deg,#1b2c44,#171b22 70%);border:1px solid #34557f;border-radius:14px;padding:13px 16px}
#revcard>i{font-style:normal;font-size:24px;flex:none} #revcard>div{flex:1;min-width:0}
#revcard h3{font-size:15px;font-weight:600;color:#e6ebf2;margin:0 0 2px}
#revcard p{font-size:12.5px;color:#9aa6b5;margin:0;line-height:1.45}
#revcard button{flex:none;padding:9px 16px;border-radius:9px;background:#2f5f99;color:#fff;border:1px solid #3d74b8;cursor:pointer;font:600 14px system-ui}
#revcard button:hover{filter:brightness(1.12)}
#orchc{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;align-items:start}
#orchc .o-side{display:grid;gap:14px;min-width:0}
#orchc .osec{background:#171b22;border:1px solid #262c36;border-radius:14px;padding:15px 16px;margin:0;min-width:0;box-shadow:0 2px 10px #0003}
#orchc .osec h3{display:flex;align-items:center;gap:8px;font-size:15px;font-weight:600;color:#e6ebf2;margin:0 0 8px}
#orchc .osec h3 i{font-style:normal;font-size:16px}
#orchc h4{font-size:11.5px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:#7f95b3;margin:16px 0 2px}
#orchc h3+h4{margin-top:4px}
#orchc .ogn{font-size:12.5px;color:#8f9aa8;margin:0 0 10px;line-height:1.5}
#orchc .oset{display:grid;grid-template-columns:minmax(0,1fr) 128px;align-items:center;gap:14px;padding:9px 0;border-bottom:1px solid #222831}
#orchc .oset label{font-size:13.5px;color:#dbe1e9} #orchc .oset small{display:block;font-size:12px;color:#8f9aa8;line-height:1.4;margin-top:2px}
#orchc .oset input,#orchc .oset select,#orchc .oadd input,#orchc .oadd select{width:100%;box-sizing:border-box;background:#101318;color:#e6ebf2;border:1px solid #303744;border-radius:8px;padding:7px 10px;font:14px system-ui}
#orchc .oset input:focus,#orchc .oset select:focus,#orchc .oadd input:focus,#orchc .oadd select:focus{outline:none;border-color:#4f7bb8}
#orchc .onew{margin-top:12px} #orchc .onew label{display:block;font-size:13.5px;color:#cfd6df;margin:0 0 6px}
#orchc .oadd{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
#orchc .oadd input{flex:1 1 160px;width:auto;min-width:0} #orchc .oadd select{flex:0 1 auto;width:auto}
#orchc .oadd button,#orchc .obar button{padding:7px 16px;border-radius:8px;background:#232a35;color:#e6ebf2;border:1px solid #3a4454;cursor:pointer;font:13.5px system-ui}
#orchc .oadd button:hover,#orchc .obar button:not(:disabled):hover{filter:brightness(1.15)}
#orchc .obar{justify-content:flex-end;margin-top:12px}
#orchc .obar button.pri{background:#2f5f99;border-color:#3d74b8;color:#fff}
#orchc .obar button:disabled{opacity:.45;cursor:default}
#orchc .obar span{margin-right:auto}
#orchc .opool-r{background:#101318;border-color:#2a303b;padding:9px 11px;border-radius:10px}
#orchc .opool-r b{font-weight:600;color:#e6ebf2;overflow-wrap:anywhere}
#orchc .opool-r .obtns button{font-size:12px}
#orchc .oprow{background:#101318;border-color:#2a303b} #orchc .oprow:hover{border-color:#3d4a5e} #orchc .oprow.on{border-color:var(--blue);background:#16263a}
#orchc .orules{background:#101318;border-color:#2a303b;font-size:12px;max-height:440px}
#orchc .otag{background:#243044;color:#b9cde6}
#orchc .otag.warn{background:#3d3418;color:#f0c674}
#orchc .opsplit{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
#orchc .opsplit .olist{max-height:220px;overflow:auto;align-content:start} #orchc .opview{min-width:0}
/* two columns: settings beside the image model and the model pool, the prompts below in full width */
@media (min-width:900px){
  #orchc{grid-template-columns:repeat(2,minmax(0,1fr))}
  #orchc .o-prompt{grid-column:1 / -1}
}
/* wide monitor: the prompt opens beside its list */
@media (min-width:1600px){
  #revcard,#orchc{max-width:2000px}
  #orchc .opsplit{grid-template-columns:360px minmax(0,1fr)} #orchc .opsplit .olist{max-height:480px}
}
@media (max-width:600px){#revcard{flex-wrap:wrap} #revcard>div{flex:1 1 200px} #revcard button{width:100%} #orchc .oset{grid-template-columns:minmax(0,1fr) 112px}}
.fc{font-size:12.5px;padding:3px 8px;border-radius:99px;background:#262a31;color:#c4ccd6;white-space:nowrap}
.fc.hi{background:#3d3418;color:var(--amber)} .fc.max{background:#3a2222;color:var(--red)}
.fc.ok{background:#1f3a29;color:var(--green)} .fc.sky{background:#1e3247;color:#a9d4ff}
#set{padding:12px 12px 0}
#setstat{display:flex;gap:10px;align-items:flex-start;padding:12px;border-radius:14px;background:var(--panel);
  border:1px solid var(--line);font-size:14px;line-height:1.4}
#setstat .si{font-size:20px;line-height:1}
#setstat.pend{background:#2b2612;border-color:#5a4b1c;color:var(--amber)} #setstat.ok{border-color:#2d5a3c}
#setstat{display:block} #setstat .sr{display:flex;gap:10px;align-items:flex-start}
#setstat .sx{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 0 30px}
#setstat button.sb{font-size:12.5px;padding:6px 13px;border-radius:99px;color:#d0d7e0;text-align:left} #setstat .sb i{font-style:normal;font-size:10px;color:#8a93a1;margin-left:3px}
.presets{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:12px}
.mmeta span.fg{background:#1f3a29;color:var(--green)} .mmeta span.fy{background:#3d3418;color:var(--amber)}
.mmeta span.fr{background:#3a2222;color:#ff9b9b} .mmeta span.moe{background:#2c2440;color:#cdb8ff}
.mleg{margin:0 4px 8px;padding:8px 10px;border-radius:10px;background:#1b1f26;font-size:12px;color:var(--dim);line-height:1.45}
.mwarm{display:flex;align-items:center;gap:8px;margin-top:8px;font-size:12.5px;color:var(--dim)}
.mwarm button,.sym .wb button{padding:6px 11px;border-radius:9px;font-size:12.5px;background:#2a2e36;color:#e6d3a8}
.mwarm button.armed,.sym .wb button.armed{background:#6a2020;color:#fff}
.mwarm .on{color:var(--green)} .mwarm .ld{color:#a9d4ff}
.sym .wb{display:flex;gap:7px;margin-top:9px;flex-wrap:wrap}
#xp{position:static;display:flex;align-items:center;gap:9px;margin-top:7px;pointer-events:none}
#xpw{flex:1;position:relative;min-width:0}
#xps{display:flex;gap:4px;height:14px;min-width:0;transition:height .3s ease}
#xpt{display:none}
#xp.tst #xps{height:22px}
#xp.tst #xps i{opacity:.55}
#xp.tst #xpt{display:none;align-items:center;justify-content:center;gap:7px;position:relative;margin-bottom:4px;
  font:700 12px system-ui,sans-serif;color:#fff3c4;text-shadow:0 1px 2px #000,0 0 6px #000;white-space:nowrap;overflow:hidden;letter-spacing:.2px}
#xp.tst #xpt small{font:600 11.5px ui-monospace,Consolas,monospace;color:#ffd977}
#xp.tst #xps i.c b{background:repeating-linear-gradient(-45deg,#e0b23c 0 5px,#b88a22 5px 10px);background-size:14px 14px}
/* 3D like the round gauges: a sunken metal rim, a rounded tube inside it and a gloss on top */
#xps i{--f:linear-gradient(180deg,#14171b,#272c34);flex:1;min-width:0;border:2px solid transparent;border-radius:99px;position:relative;overflow:hidden;
  background:var(--f) padding-box,linear-gradient(180deg,#07080a,#2b3037 55%,#59616d) border-box;
  box-shadow:0 2px 4px rgba(0,0,0,.55),0 1px 0 rgba(255,255,255,.06)}
#xps i::after{content:"";position:absolute;inset:0;border-radius:99px;pointer-events:none;
  background:linear-gradient(180deg,rgba(255,255,255,.10),rgba(255,255,255,.02) 45%,transparent 50%);box-shadow:inset 0 2px 3px rgba(0,0,0,.6)}
#xps i:is(.d,.f,.p)::after,#xps i.c b::after{background:linear-gradient(180deg,rgba(255,255,255,.12),rgba(255,255,255,.6) 18%,rgba(255,255,255,.14) 44%,transparent 50%);
  box-shadow:inset 0 -2px 3px rgba(0,0,0,.35)}
#xps i.d{--f:linear-gradient(180deg,#7fdc9c,#4fb072 50%,#2f8250);box-shadow:0 2px 4px rgba(0,0,0,.55),0 0 8px #6fd08c55}
#xps i.s{--f:repeating-linear-gradient(45deg,#3a3f48 0 3px,#2a2f37 3px 6px)}
#xps i.f{--f:linear-gradient(180deg,#d87070,#a34848 50%,#702c2c)}
#xps i.p{--f:repeating-linear-gradient(45deg,#4a5566 0 4px,#3a4250 4px 8px)}
#xps i.c{--f:linear-gradient(180deg,#121c29,#263a53);box-shadow:0 2px 4px rgba(0,0,0,.55),0 0 0 1px #6cb4ff66,0 0 8px #6cb4ff33}
#xps i.c b::after{content:"";position:absolute;inset:0;border-radius:99px}
#xps i.c b{position:absolute;left:0;top:0;bottom:0;min-width:10px;border-radius:99px;background:repeating-linear-gradient(-45deg,#6cb4ff 0 5px,#4d8fd6 5px 10px);
  background-size:14px 14px;animation:xpmove 1s linear infinite;transition:width 1.2s ease;min-width:4px}
@keyframes xpmove{to{background-position:14px 0}}
#xps i.pop{animation:xppop 1.4s ease-out}
@keyframes xppop{0%{transform:scaleY(2.2);box-shadow:0 0 14px #8fe0a8}100%{transform:none}}
#xpn{flex:none;font:700 11.5px ui-monospace,Consolas,monospace;color:var(--green);letter-spacing:.3px}
#xpn small{color:var(--dim);font-weight:400}
#xp:empty,#xp.none{display:none}
#notec{margin-top:12px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--line)}
#notec:empty{display:none}
#notec .syh{display:flex;justify-content:space-between;align-items:baseline;font:700 14px system-ui,sans-serif;margin-bottom:4px}
#notec .syh small{font-weight:400;font-size:11.5px;color:var(--dim)}
#notec textarea{box-sizing:border-box;width:100%;min-height:96px;margin-top:6px;background:#14161a;color:var(--text);border:1px solid var(--line);border-radius:10px;padding:8px;font:inherit;resize:vertical}
#push{margin-top:12px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--line)}
#push:empty{display:none}
#push .syh{display:flex;justify-content:space-between;align-items:baseline;font:700 14px system-ui,sans-serif;margin-bottom:8px}
#push .syh small{font-weight:400;font-size:11.5px;color:var(--dim)}
#push .pst{font-size:12.5px;color:var(--dim);line-height:1.45;margin-bottom:8px}
#push .pst b{color:var(--text)} #push .pst code{font-size:12px;background:#262a31;padding:1px 5px;border-radius:5px}
.prow{display:flex;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--line)}
.prow:first-of-type{border-top:0}
.prow .pi{font-size:17px;width:22px;text-align:center}
.prow .pt{flex:1;min-width:0;font-size:14px}
.prow .pt small{display:block;font-size:12px;color:var(--dim);margin-top:1px}
.prow.dis{opacity:.45}
.sw{flex:none;position:relative;width:44px;height:26px;border-radius:13px;background:#3a3f48;border:0;cursor:pointer;transition:background .15s}
.sw::after{content:"";position:absolute;top:3px;left:3px;width:20px;height:20px;border-radius:50%;background:#cfd6df;transition:left .15s}
.sw.on{background:#2f7d4f} .sw.on::after{left:21px;background:#fff}
.pbox{margin-top:6px;padding:10px;border-radius:11px;background:#1b1f26;border:1px solid var(--line)}
.ptimes{display:flex;align-items:center;gap:8px;margin:8px 0 2px;font-size:13.5px}
.ptimes input{flex:1;min-width:0;padding:7px 8px;border-radius:9px;border:1px solid var(--line);background:#14161a;color:var(--text);font:600 15px system-ui,sans-serif;color-scheme:dark}
.pseg{display:flex;gap:6px;margin-top:8px}
.pseg button{flex:1;padding:8px 6px;border-radius:9px;border:1px solid var(--line);background:#14161a;color:var(--dim);font-size:12.5px;line-height:1.3}
.pseg button.on{border-color:#4d86c9;background:#1c2a3d;color:var(--text)}
.pnote{font-size:12px;color:var(--dim);margin-top:7px;line-height:1.4}
.pnow{display:inline-block;margin-left:6px;font-size:11.5px;padding:1px 8px;border-radius:99px;background:#2a2547;color:#c9bcff}
.ptest{display:flex;align-items:center;gap:10px;margin-top:10px}
.ptest button{padding:9px 14px;border-radius:10px;border:1px solid #3c5f8a;background:#1c2a3d;color:var(--text);font-weight:600;font-size:14px}
.ptest button:disabled{opacity:.5}
.ptest span{font-size:12.5px;color:var(--dim)}
.plog{margin-top:6px}
.plog div{display:grid;grid-template-columns:auto auto 1fr;gap:8px;align-items:baseline;padding:4px 0;font-size:12.5px}
.plog .tm{font:11.5px ui-monospace,Consolas,monospace;color:var(--dim)}
.plog .m{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#c9d1db}
.plog .off .m,.plog .held .m{color:var(--dim)}
#push h4{margin:14px 0 4px;font:600 12.5px system-ui,sans-serif;color:var(--dim);text-transform:uppercase;letter-spacing:.4px}
#spend{margin-top:12px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--line);
  --s-worker:#338ced;--s-review:#e76624;--s-plan:#00a888}
#spend:empty{display:none}
#spend .syh{display:flex;justify-content:space-between;align-items:baseline;font:700 14px system-ui,sans-serif;margin-bottom:9px}
#spend .syh small{font-weight:400;font-size:11.5px;color:var(--dim)}
#spend .tiles3{display:grid;grid-template-columns:repeat(3,1fr);gap:7px}
#spend .tl{padding:8px 9px;border-radius:11px;background:#1b1f26;border:1px solid var(--line)}
#spend .tl b{display:block;font:700 18px system-ui,sans-serif;font-variant-numeric:tabular-nums}
#spend .tl small{font-size:11.5px;color:var(--dim)}
#spend .run{margin-top:8px;font-size:12.5px;color:var(--dim);line-height:1.45}
#spend .run b{color:var(--text)}
#spend h4{margin:14px 0 6px;font:600 12.5px system-ui,sans-serif;color:var(--dim);text-transform:uppercase;letter-spacing:.4px}
.sleg{display:flex;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--dim);margin-bottom:6px}
.sleg i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.schart{position:relative;display:flex;align-items:flex-end;justify-content:flex-end;gap:2px;height:96px;padding-top:4px;border-bottom:1px solid #3a3f48}
.schart .bc{flex:1;max-width:30px;height:100%;display:flex;flex-direction:column;justify-content:flex-end;gap:2px;cursor:pointer;min-width:0}
.schart .bc i{display:block;width:100%}
.schart .bc i:first-child{border-radius:3px 3px 0 0}
.schart .bc.sel{outline:1px solid #5b6472;outline-offset:1px;border-radius:3px}
.schart .bc.today i{box-shadow:inset 0 0 0 1px rgba(255,255,255,.35)}
.sax{display:flex;justify-content:space-between;font-size:11px;color:var(--dim);margin-top:4px}
.stip{min-height:18px;margin-top:6px;font-size:12.5px;color:var(--text)}
.stip small{color:var(--dim)}
.sprow{display:grid;grid-template-columns:minmax(42px,auto) 1fr auto;align-items:center;gap:10px;padding:5px 0;font-size:13px}
.sprow .lb{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:170px}
.sprow .lb small{color:var(--dim)}
.sprow .tk{height:8px;border-radius:4px;background:#2a2e36;overflow:hidden}
.sprow .fl{display:flex;gap:2px;height:100%;min-width:4px}
.sprow .fl i{display:block;height:100%}
.sprow .fl i:last-child{border-radius:0 4px 4px 0}
.sprow .v{font-weight:600;font-size:13px;font-variant-numeric:tabular-nums;white-space:nowrap;text-align:right;min-width:52px}
#mstat{margin-top:12px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--line)}
#mstat:empty{display:none}
#mstat .syh{display:flex;justify-content:space-between;align-items:baseline;font:700 14px system-ui,sans-serif;margin-bottom:4px}
#mstat .syh small{font-weight:400;font-size:11.5px;color:var(--dim)}
#mstat .sub{font-size:12px;color:var(--dim);margin-bottom:8px;line-height:1.4}
.mst{padding:9px 10px;border-radius:11px;background:#1b1f26;border:1px solid var(--line);margin-top:7px}
.mst .mn{display:flex;gap:7px;align-items:baseline;font-weight:600;font-size:14px;flex-wrap:wrap}
.mst .mn small{margin-left:auto;font-weight:400;font-size:11.5px;color:var(--dim);white-space:nowrap}
.mst .ch{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}
.mst .ch span{font-size:11.5px;padding:1px 8px;border-radius:99px;background:#262a31;color:#c9d1db}
.mst .ch .g{background:#1f3a29;color:var(--green)} .mst .ch .y{background:#3d3418;color:var(--amber)} .mst .ch .r{background:#3a2222;color:#ff9b9b}
.mst .sb{display:flex;height:6px;border-radius:3px;overflow:hidden;background:#2a2e36;margin-top:7px}
.mst .sb i{display:block;height:100%} .mst .sb .ok{background:linear-gradient(90deg,#4fb072,#8fe0a8)} .mst .sb .no{background:#6a2c2c}
.mst.best{border-color:#2f6b45} .mst .crown{font-size:11px;padding:1px 7px;border-radius:99px;background:#1f3a29;color:var(--green);font-weight:600}
#bench{margin-top:12px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--line)}
#bench:empty{display:none}
#bench .syh{display:flex;justify-content:space-between;align-items:baseline;font:700 14px system-ui,sans-serif;margin-bottom:4px}
#bench .syh small{font-weight:400;font-size:11.5px;color:var(--dim)}
#bench .sub{font-size:12px;color:var(--dim);margin-bottom:8px;line-height:1.4}
.bseg{display:inline-flex;border:1px solid var(--line);border-radius:10px;overflow:hidden;margin:4px 0 8px}
.bseg button{padding:6px 14px;font-size:13px;background:#1b1f26;color:var(--dim);border:0}
.bseg button.on{background:#26364a;color:#e6eef8;font-weight:600}
.brow{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.brow select{flex:1 1 220px;min-width:0;padding:8px 10px;border-radius:10px;background:#1b1f26;color:var(--text);border:1px solid var(--line);font-size:14px}
.brow button{padding:8px 13px;border-radius:10px;font-size:13.5px;background:#26364a;color:#e6eef8;border:1px solid #2e5478}
.brow button.full{background:#2c2440;border-color:#4a3c70;color:#e2d8ff}
.brow button:disabled{opacity:.45}
.bhint{font-size:12px;color:var(--dim);margin-top:6px;line-height:1.4}
.brun{margin-top:10px;padding:10px;border-radius:11px;background:#1b2028;border:1px solid #2e5478}
.brun .bt{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;font-size:13.5px}
.brun .bt b{color:#cfe6ff} .brun .bt .el{margin-left:auto;color:var(--dim);font-size:12px}
.brun .bp{display:flex;gap:3px;margin:7px 0 6px} .brun .bp i{flex:1;height:6px;border-radius:3px;background:#2a2f37}
.brun .bp i.d{background:linear-gradient(90deg,#4fb072,#8fe0a8)} .brun .bp i.c{background:repeating-linear-gradient(-45deg,#3b5f88 0 5px,#2a4562 5px 10px);background-size:14px 14px;animation:xpmove 1.2s linear infinite}
.brun .ph{font-size:13px;color:#dfe5ec}
@media (max-width:640px){.brun .blog{height:300px}}
.brun .blog{margin-top:7px;height:172px;overflow:hidden;display:flex;flex-direction:column-reverse;font:11.5px/1.45 ui-monospace,Consolas,monospace;color:#9fb0c2;white-space:pre-wrap;word-break:break-word}
.brun .blog>div{flex:none}
.brun pre{margin:7px 0 0;max-height:120px;overflow:auto;font:11.5px/1.45 ui-monospace,Consolas,monospace;color:#9fb0c2;white-space:pre-wrap;word-break:break-word}
.brun .bs{margin-top:8px;padding:6px 12px;border-radius:9px;font-size:12.5px;background:#3a2222;color:#ffc9c9;border:1px solid #6a2c2c}
.bboard{margin-top:12px}
#speed{margin-top:12px}
#speed1{margin-top:12px;padding:12px;border-radius:13px;background:#1b2028;border:1px solid var(--line)}
#speed1 h4{margin:0;font-size:15px} #speed1 .s1r{display:flex;gap:8px;margin-top:10px} #speed1 select{flex:1;min-width:0}
#speed1 .s1r button{flex:none} #speed1 .s1n{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;margin-top:12px}
#speed1 .s1run{display:flex;align-items:center;gap:12px;margin-top:12px;padding:12px;border-radius:11px;background:#16243a;border:1px solid #2e5478}
#speed1 .s1run>span{flex:1;min-width:0} #speed1 .s1run b{display:block;font-size:15px} #speed1 .s1run small{color:var(--dim);font-size:12.5px}
#speed1 .s1run button{flex:none} #speed1 .s1run time{font-variant-numeric:tabular-nums;font-weight:600}
#speed1 .spin{flex:none;width:30px;height:30px;border-radius:50%;border:4px solid #2e5478;border-top-color:var(--blue);animation:s1spin .9s linear infinite}
@keyframes s1spin{to{transform:rotate(360deg)}}
#speed1 .s1n b{font-size:30px;line-height:1.1} #speed1 .s1v{font-weight:600} #speed1 .up{color:#7ee2a0} #speed1 .dn{color:#ff9b9b} #speed1 .eq{color:#d0d7e0}
.sptab{margin-top:10px;display:flex;flex-direction:column;gap:8px}
.sprow{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(60px,1fr) auto;gap:4px 10px;align-items:center}
.sprow small{grid-column:1/-1;color:var(--dim);font-size:12px}
.spn{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.spbar{height:8px;background:var(--line);border-radius:4px;overflow:hidden}
.spbar i{display:block;height:100%;background:linear-gradient(90deg,#4caf50,#8bc34a)}
#bench{overflow-anchor:none}
.bcols{display:grid;grid-template-columns:1fr 1fr;gap:12px;align-items:start}
.bcol h5{margin:0 0 4px;font-size:13px;color:#dfe5ec}
.bsort{font-size:12.5px;color:var(--dim);margin:2px 0 8px}
.bsort select{background:#262a31;color:#dfe5ec;border:1px solid var(--line);border-radius:8px;padding:3px 6px}
.bmore{margin:8px 0 0;width:100%;background:#262a31;border:1px solid var(--line);color:#c9d1db;border-radius:9px;padding:6px;font-size:12.5px}
@media (max-width:700px){.bcols{grid-template-columns:1fr}.bviewsel{display:inline-block!important}.bcols[data-view="loc"] .bcol-cloud{display:none}.bcols[data-view="cloud"] .bcol-loc{display:none}}
.bviewsel{display:none}
.bboard h4{margin:0 0 6px;font-size:13.5px;color:#dfe5ec}
.bent{border:1px solid var(--line);border-radius:11px;background:#1b1f26;margin-top:6px;overflow:hidden}
.bent>summary{list-style:none;display:grid;grid-template-columns:1.6em minmax(0,1fr) auto auto;gap:8px;align-items:center;padding:8px 10px;cursor:pointer}
.bent>summary::-webkit-details-marker{display:none} .bent>summary::before{content:none!important}
.bent .rk{font-weight:700;color:var(--dim);text-align:center} .bent.r1 .rk{color:#f2c14e}
.bent .nm{min-width:0} .bent .nm b{font-size:14px;overflow-wrap:anywhere} .bent .nm .ch{display:flex;flex-wrap:wrap;gap:4px;margin-top:4px}
.bpv{font-size:11.5px;font-weight:600;padding:1px 7px;border-radius:99px;background:#2c2540;color:#c9b6ff;white-space:nowrap}
.bent .ch span{font-size:11.5px;padding:1px 7px;border-radius:99px;background:#262a31;color:#c9d1db}
.bent .ch .b1{font:inherit;font-size:11.5px;line-height:inherit;margin:0;padding:1px 7px;border:0;border-radius:99px;background:#262a31;color:#c9d1db;cursor:pointer}
.bent .ch .b1:hover,.bent .ch .b1:focus-visible{box-shadow:0 0 0 1px currentColor} .bent .ch .b1.arm{background:#26364a;color:var(--blue);box-shadow:0 0 0 1px currentColor}
@media (max-width:700px){.bent .nm .ch{gap:6px} .bent .ch .b1{font-size:12.5px;padding:5px 10px}}   /* room for a finger */
.bent .ch .bnow{background:#26364a;color:var(--blue)} .bent summary .bre.busy{color:var(--blue);border-color:#3b5f8a}
.bent .ch .g{background:#1f3a29;color:var(--green)} .bent .ch .y{background:#3d3418;color:var(--amber)} .bent .ch .r{background:#3a2222;color:#ff9b9b}
.bent .sc{font:700 20px system-ui,sans-serif;text-align:right;min-width:2.6em} .bent .sc small{display:block;font-size:10.5px;font-weight:400;color:var(--dim)}
.bent .sc.g{color:var(--green)} .bent .sc.y{color:var(--amber)} .bent .sc.r{color:#ff9b9b}
.bent .bd{padding:4px 10px 10px;border-top:1px solid var(--line)}
.bcase{padding:8px 0;border-bottom:1px dashed #2a2f37} .bcase:last-child{border-bottom:0}
.bcase .h{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;font-size:13px} .bcase .h b{color:#dfe5ec} .bcase .h .s{margin-left:auto;font-weight:700}
.bcase .cm{font-size:12.5px;color:#c4ccd6;margin-top:4px;line-height:1.45}
.bcase .js{display:flex;flex-wrap:wrap;gap:4px;margin-top:5px} .bcase .js span{font-size:11px;padding:1px 7px;border-radius:99px;background:#262a31;color:#aeb7c2}
.bcase button{margin-top:6px;padding:4px 10px;border-radius:8px;font-size:12px;background:#262a31;color:#c9d1db;border:1px solid var(--line)}
.bplan{margin-top:6px;font-size:12.5px} .bplan .t{padding:5px 0;border-top:1px solid #262a31} .bplan .t b{color:var(--blue);margin-right:5px}
.bplan .t small{display:block;color:var(--dim);font:11.5px ui-monospace,Consolas,monospace;margin-top:2px;overflow-wrap:anywhere}
#sysc{margin-top:12px;padding:12px;border-radius:14px;background:var(--panel);border:1px solid var(--line)}
#sysc:empty{display:none}
#sysc .syh{display:flex;justify-content:space-between;align-items:baseline;font:700 14px system-ui,sans-serif;margin-bottom:9px}
#sysc .syh small{font-weight:400;font-size:11.5px;color:var(--dim)}
.syg{display:grid;grid-template-columns:1fr 1fr;gap:7px}
.syt{display:flex;gap:9px;align-items:center;padding:8px 10px;border-radius:11px;background:#1b1f26;border:1px solid var(--line);min-width:0}
.syt .i{font-size:20px;flex:none} .syt b{display:block;font:700 17px system-ui,sans-serif;white-space:nowrap}
.syt small{display:block;font-size:11.5px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.syt.good b{color:var(--green)} .syt.mid b{color:var(--amber)} .syt.low b{color:var(--red)}
.sybar{margin-top:9px} .sybar .l{display:flex;justify-content:space-between;font-size:12px;color:var(--dim);margin-bottom:3px}
.sybar .l b{color:#d0d7e0;font-weight:600}
.sybar .t{height:8px;border-radius:4px;background:#2a2e36;overflow:hidden;display:flex}
.sybar .t i{display:block;height:100%;background:linear-gradient(90deg,#6fd08c,#9be3b0)}
.sybar .t i.hi{background:linear-gradient(90deg,#e0b44a,#f0cf73)} .sybar .t i.max{background:linear-gradient(90deg,#e06a6a,#ff9b9b)}
.sybar .t i.calm{background:linear-gradient(90deg,#4d8fd6,#8fc4ff)} .syt b .tc{font-size:13px;font-weight:600;color:var(--dim)}
.sym .mn{flex-wrap:wrap}
.sybar .t i.cpu{background:repeating-linear-gradient(45deg,#6b5720 0 5px,#5a4a1c 5px 10px)}
.sym{margin-top:10px;padding:9px 10px;border-radius:11px;background:#1b1f26;border:1px solid var(--line)}
.sym .mn{display:flex;gap:7px;align-items:baseline;font-weight:600;font-size:14px}
.sym .mn span{margin-left:auto;font-weight:400;font-size:11.5px;color:var(--dim);white-space:nowrap}
.sym .warn{margin-top:7px;font-size:12.5px;color:var(--amber);line-height:1.35}
.sym .ok{margin-top:7px;font-size:12.5px;color:var(--green)}
#setdiff{display:none;margin:12px 0 0;padding:10px 12px;border-radius:12px;background:#1c2430;border:1px solid #2e4a6a;font-size:13.5px}
#setdiff.show{display:block} #setdiff b{display:block;font-size:12.5px;color:var(--blue);margin-bottom:5px}
#setdiff div{display:flex;gap:7px;align-items:baseline;padding:3px 0;border-top:1px solid #ffffff0d}
#setdiff div:first-of-type{border-top:0} #setdiff .k{flex:1;min-width:0;color:#c9d1db}
#setdiff .o{color:var(--dim);text-decoration:line-through} #setdiff .n2{color:#cfe3ff;font-weight:600}
#setstat .saved{margin:8px 0 0 30px;font-size:12px;color:var(--dim)}
.preset{display:flex;flex-direction:column;align-items:flex-start;gap:3px;padding:11px 10px;border-radius:14px;text-align:left;
  background:var(--panel);border:1px solid var(--line);color:var(--text)}
.preset .pi{font-size:22px} .preset b{font-size:14px} .preset small{font-size:11.5px;color:var(--dim);line-height:1.3}
.preset.on{border-color:var(--blue);background:#1c2430;box-shadow:0 0 0 1px #3d5675 inset}
.mpick{display:flex;align-items:center;gap:8px;width:100%;padding:10px 12px;border-radius:11px;text-align:left;
  background:var(--bg);border:1px solid var(--line);color:var(--text)}
.mpick .nm{font-weight:600;font-size:14.5px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mpick .ar{margin-left:auto;color:var(--dim);flex:none}
.mmeta{display:flex;flex-wrap:wrap;gap:5px;margin-top:4px}
.mmeta span{font-size:11.5px;padding:1px 7px;border-radius:99px;background:#262a31;color:#b9c1cc}
.mmeta .think{background:#1f2f42;color:#9fc9ff} .mmeta .pr.low{background:#1f3a29;color:var(--green)} .mmeta .pr.high{background:#3a2222;color:#ff9b9b} .mmeta .pr.usd{background:#3d3418;color:var(--amber)}
.mmeta .live{background:#1f3a29;color:var(--green)} .mmeta .miss{background:#3a2222;color:#ffb3b3} .mmeta .std{background:#2a2e36;color:var(--dim)}
#mback{position:fixed;inset:0;z-index:50;background:#000a;opacity:0;pointer-events:none;transition:opacity .25s}
#mback.show{opacity:1;pointer-events:auto}
#msheet{position:fixed;left:0;right:0;bottom:0;z-index:51;max-height:80vh;display:flex;flex-direction:column;
  padding:8px 0 env(safe-area-inset-bottom);border-radius:22px 22px 0 0;background:#1b1e24;border:1px solid var(--line);border-bottom:0;
  transform:translateY(105%);visibility:hidden;transition:transform .3s cubic-bezier(.2,.9,.3,1),visibility 0s .3s}
#msheet.show{transform:none;visibility:visible;transition:transform .3s cubic-bezier(.2,.9,.3,1)}
#msheet .qgrab{background:#3a3f48}
#msheet .mh{display:flex;align-items:center;padding:0 14px 8px} #msheet .mh b{font-size:16px}
#msheet .mh button{margin-left:auto;width:36px;height:36px;padding:0;border-radius:11px}
#msearch{margin:0 14px 8px;font:inherit;font-size:15px;padding:9px 12px;border-radius:11px;border:1px solid var(--line);background:var(--bg);color:var(--text)}
#mlist{overflow:auto;padding:0 8px 12px}
.mopt{display:flex;gap:11px;align-items:flex-start;width:100%;padding:10px 8px;border-radius:12px;background:none;text-align:left;color:var(--text)}
.mopt .rd{flex:none;width:20px;height:20px;margin-top:1px;border-radius:50%;border:2px solid #4a505b}
.mopt.on{background:#1c2430} .mopt.on .rd{border-color:var(--blue);box-shadow:inset 0 0 0 4px #1c2430;background:var(--blue)}
.mopt .nm{font-weight:600;font-size:14.5px;word-break:break-all}
.sgh{display:flex;align-items:center;gap:8px;font:700 17px system-ui,sans-serif;margin:22px 2px 8px}
.scard{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.srow{padding:12px 13px;border-top:1px solid var(--line);border-left:3px solid transparent}
.srow:first-child{border-top:0}
.srow.chg{border-left-color:var(--blue);background:#1c2430}
.slab{display:flex;align-items:center;gap:8px;font-weight:600;font-size:15px}
.slab .ico{width:1.4em;text-align:center}
.slab .dflt{margin-left:auto;font-weight:400;font-size:12px;color:var(--dim)}
.shelp{color:var(--dim);font-size:12.5px;margin:3px 0 9px calc(1.4em + 8px)}
.seg{display:flex;background:var(--bg);border:1px solid var(--line);border-radius:11px;padding:3px;gap:3px}
.seg button{flex:1;min-width:0;padding:8px 4px;border-radius:8px;background:none;color:var(--dim);font-size:13.5px;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.seg button.on{background:#2b3a4f;color:var(--text);font-weight:600;box-shadow:0 0 0 1px #3d5675 inset}
.seg button.on.std{background:#2a2e36;color:#c4ccd6;box-shadow:none}
@media (max-width:560px){ .seg.many{flex-wrap:wrap} .seg.many button{flex:1 0 30%} }   /* full names on a phone */
#set select{width:100%;font:inherit;font-size:14.5px;padding:10px;border-radius:11px;border:1px solid var(--line);
  background:var(--bg);color:var(--text)}
.step{display:flex;gap:6px;align-items:center}
.step button{width:44px;flex:none;font-size:18px;padding:7px 0}
.step input{flex:1;min-width:0;text-align:center;font:inherit;font-size:15px;padding:9px;border-radius:11px;
  border:1px solid var(--line);background:var(--bg);color:var(--text)}
.sreset{display:block;margin:18px auto 6px;background:none;color:var(--dim);text-decoration:underline;font-size:13.5px}
#setbar{position:sticky;bottom:0;display:flex;gap:8px;align-items:center;margin:14px -12px 0;padding:10px 12px;
  background:rgba(29,32,38,.96);border-top:1px solid var(--line);backdrop-filter:blur(6px)}
#setbar .n{flex:1;color:var(--dim);font-size:13.5px} #setbar.dirty .n{color:var(--blue);font-weight:600}
#setbar button:disabled{opacity:.45}
#toast{position:fixed;left:50%;bottom:70px;transform:translateX(-50%);background:#333a44;color:var(--text);
  padding:9px 14px;border-radius:10px;display:none;max-width:90%;font-size:14px}
/* 📍 Lige nu and 🗺️ Det store billede, on the computer's Hjem */
.ibox{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 14px;font-size:14px;line-height:1.45;overflow-wrap:anywhere}
.ibox h2{font-size:15px;margin:0 0 6px;display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.ibox h2 small{font-weight:400;font-size:11.5px;color:var(--dim)}
.ibox h3{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);margin:11px 0 3px}
.ibox p{margin:0} .ibox ul{list-style:none;margin:0;padding:0}
.ibox li{padding:2px 0 2px 22px;position:relative} .ibox li i{position:absolute;left:0;font-style:normal}
.ibox .ist{display:inline-block;border-radius:99px;padding:3px 11px;font-weight:700;background:#262a31;color:#c9d1db;margin-right:8px}
.ibox .ist.green{background:#1f3a29;color:var(--green)} .ibox .ist.amber{background:#3d3418;color:var(--amber)}
.ibox .ist.red{background:#3a2222;color:var(--red)}
.ibox.ask{background:#2b2612;border-color:#5a4b1c}
/* who is working: the planner's brain and the worker's gear, dimmed while they rest */
.agents{display:grid;grid-template-columns:1fr 1fr;gap:10px;flex:none}
.ag{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 6px 10px;text-align:center;color:#7d8694;min-width:0}
.ag svg{width:96px;height:96px;display:block;margin:0 auto;fill:none;stroke:currentColor;stroke-width:4;stroke-linecap:round;stroke-linejoin:round}
.ag b{display:block;margin-top:6px;font-size:17px;letter-spacing:.03em;white-space:nowrap}
.ag small{display:block;font-size:12px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-height:1.45em}
.ag:not(.on){opacity:.35}
.ag.on{border-color:currentColor;box-shadow:0 0 18px -4px currentColor}
.ag.on.plan{color:#c4a7ff} .ag.on.review{color:#7cc4ff} .ag.on.tip{color:#f2c14e} .ag.on.work{color:#6fd08c}
.ag.on.brain svg{animation:agpulse 2.4s ease-in-out infinite}
.ag.on.work svg{animation:agspin 6s linear infinite}
@keyframes agpulse{0%,100%{opacity:.45;transform:scale(.94);filter:none}50%{opacity:1;transform:scale(1.04);filter:drop-shadow(0 0 9px currentColor)}}
@keyframes agspin{to{transform:rotate(360deg)}}

/* ================================================================ ✨ the 3D look on every tab, like the round gauges
   Light and shadow only: no size, no padding and no colour is set here, so nothing moves and every state keeps its own colour.
   The gloss is an inset shadow and not a background, or each state (.on, .run, .err …) would need a gradient of its own.
   A new bubble, button, card or track gets the look by standing in the right list. */
:root{
  --s-bub:inset 0 1px 0 rgba(255,255,255,.24),inset 0 7px 7px -5px rgba(255,255,255,.16),inset 0 -3px 4px -1px rgba(0,0,0,.38),0 2px 4px rgba(0,0,0,.45);
  --s-btn:inset 0 1px 0 rgba(255,255,255,.2),inset 0 14px 12px -10px rgba(255,255,255,.13),inset 0 -3px 5px -1px rgba(0,0,0,.36),0 3px 7px rgba(0,0,0,.45);
  --s-in:inset 0 2px 5px rgba(0,0,0,.45),0 1px 1px rgba(0,0,0,.3);
  --s-card:inset 0 1px 0 rgba(255,255,255,.08),inset 0 26px 24px -24px rgba(255,255,255,.07),0 4px 11px rgba(0,0,0,.34);
  --s-win:inset 0 1px 0 rgba(255,255,255,.17),inset 0 44px 40px -34px rgba(255,255,255,.08),inset 0 -1px 0 rgba(255,255,255,.05),0 0 46px rgba(0,0,0,.75);
  --s-well:inset 0 2px 4px rgba(0,0,0,.6),inset 0 -1px 0 rgba(255,255,255,.07);
  --s-tube:inset 0 1px 1px rgba(255,255,255,.5),inset 0 -2px 2px rgba(0,0,0,.35);
  --s-tag:inset 0 1px 0 rgba(255,255,255,.16),inset 0 -2px 2px -1px rgba(0,0,0,.3),0 1px 2px rgba(0,0,0,.35);
  --s-disc:inset 0 2px 2px rgba(255,255,255,.45),inset 0 -2px 3px rgba(0,0,0,.35),0 1px 3px rgba(0,0,0,.55)}
/* bubbles: small, rounded, with a word or a number in them */
.pill,#hpw span.pw,.lr .rn,#hnow .hph,#lnow .ph,.who,.chip,.mstat,.fc,.otag,.pnow,.bpv,#tdn,.mst .crown,.mst .ch span,.mmeta span,.bent .ch span,.bent .ch .b1,.bcase .js span,
.turn .tf span,.tsm span:not(.wm),.tdc span,.ti .sn,.tdsec>summary .pc,.tgrp>summary .n,.ibox .ist,#rep .rc span,#qtask .cs span,#qbtns .rtag,#logbar .seg .c,
#dhead span:not(:empty),#rulec .rt,#dkmenu u,.phl>button u,#phnav u,footer .bd,.ph #fbtn .bd,.mnum,#phnav .on i{box-shadow:var(--s-bub)}
/* the small marks in the log (read, grep, 54%): there can be thousands, so one light shadow */
.k-tool .tag,.k-astep .tag,.turn .th .tl .tag,#hnow .hact .tag,.lr .ctx,.k-task .tid{box-shadow:var(--s-tag)}
/* buttons: they stand out, and go in when pressed */
button.pri,button.warn,#fbtn button,#crew button,#jump,#note,#other,#plnow,#pjnew button,.pjr .b button,.fcr button,#qmin,#qpill,#qrecent button,#qbtns button,#logbar>button,
.dk #revs button,#dkmenu .on,#phbar .bk,#phbar .sg.on,.seg button.on,#logbar .seg button.on,.seg button.on.std,.bseg button.on,.cwb button,#crewsw>button,.opool-r .obtns button,#orchc .oadd button,#orchc .obar button,
#dtop button,#dfrom,#dback,.ovis button,.rvm button,.rvf button,#revcard button,.mwarm button,.sym .wb button,.pseg button,.ptest button,.brow button,.bmore,.bcase button:not(.bdel),
.step button,#setbar button,.mpick,.phc#phms,.mredo,.bent summary .bre,#rep button,.micw>.mic,#rulec .radd button,#rulec .lesb button{box-shadow:var(--s-btn)}
:is(button.pri,button.warn,#fbtn button,#crew button,#jump,#pjnew button,.pjr .b button,#qrecent button,#qbtns button,#logbar button,.dk #revs button,#dkmenu .on,.cwb button,#dtop button,#dback,
.ovis button,.rvm button,.rvf button,#revcard button,.ptest button,.brow button,.bmore,.step button,#setbar button,.mpick):not(:disabled):active{box-shadow:var(--s-in)}
/* cards: a light top edge and a soft shadow under them */
#hnow,.phc,.ibox,.ag,.cwp,#crewsw .sw3,.scard,.tile,.tcard,.turn,.tdl,.ptk,.mgr,.rvc,#rulec section,#revcard,.tdv,#setstat,#notec,#push,#spend,#mstat,#bench,#speed1,#sysc,
.mst,.bent,.syt,.sym,.pbox,#spend .tl,.preset,#plist .pov,.src,.phl{box-shadow:var(--s-card)}
.preset.on{box-shadow:0 0 0 1px #3d5675 inset,var(--s-btn)}
/* wells: what is written in, and the tracks that something moves in */
.seg,.bseg,#logbar .seg,#lq,#msearch,#dfilter,#pfind,.step input,.brow select,.rvf select,#set select,#notec textarea,#rulec textarea,.ptimes input,.qin textarea,#tipt,#wisht,#goalt,.orow input,#orchc .oset input,#orchc .oset select,#orchc .oadd input,#orchc .oadd select,.cws span,.cwl,
#hnow .hwt .wb,#hnow .bar,#lnow .bar,#plist u,.prog,.tdbar,.mst .sb,.spbar,.sybar .t,.sprow .tk,.brun .bp i,.grow .gt2,#pinfo .tlb,.upl .upb,
.sw,#crewsw u,#rulec .rsw u,#hpw .sky u{box-shadow:var(--s-well)}
/* what fills a track, and the round knobs and marks */
#plist u s,.prog>div,.tdbar i,.sybar .t i,#hnow .hwt .wb i,#pinfo .tlb i,.grow .gb{box-shadow:var(--s-tube)}
.sw::after,#crewsw u::after,#rulec .rsw u::after,#hpw .sky u::after,.ti.done .ck,#plist .pd,.ptk>i{box-shadow:var(--s-disc)}
/* the windows that open on top: the window itself, then what is in it. A row in a list is flat until it is the chosen one */
#pj,#q,#qpick .qb,#gsheet,#msheet{box-shadow:var(--s-win)}
.jb .js,#qpick .qo .pr,#qprev .pt span,#qtask .id{box-shadow:var(--s-bub)}
.gopt,.gbtn,#gsheet .mh button,#msheet .mh button,#pj h2 button,.ptipbtns button,.tipr button,#wishd .wdb button,#qadv .ask,#qadv .row button,.qin button,.fbp button,.fbf button,.rev .rf button,.rev .rup,.rev .rgo,
#qpick .qo.cur,.mopt.on,.fbr.on,#toast{box-shadow:var(--s-btn)}
:is(.gopt,.gbtn,#gsheet .mh button,#msheet .mh button,.tipr button,#wishd .wdb button,#qadv .ask,#qadv .row button,.qin button,.fbp button,.fbf button,.rev .rf button,.rev .rup,.rev .rgo):not(:disabled):active{box-shadow:var(--s-in)}
.pjr,.jb,.tipr,.ptipmsg,#wishd .wd,#qprev,#qtask,#qadv .box,.fb:not(:empty),.upl:not(:empty),#qsent{box-shadow:var(--s-card)}
.pjr.cur{box-shadow:inset 3px 0 0 var(--blue),var(--s-card)}
.rev input[type=text],.rev textarea,.rev select,#ptipq,#causet,.gopt input[type=time],.fcr pre,.jb pre,.df,#qctx pre,.mopt .rd{box-shadow:var(--s-well)}
.qgrab{box-shadow:var(--s-tube)}
/* the menu and the top are the frame around it all */
#dkside{box-shadow:inset -1px 0 0 rgba(255,255,255,.04),3px 0 12px rgba(0,0,0,.28)} .dk header,.ph header{box-shadow:inset 0 1px 0 rgba(255,255,255,.05),0 3px 10px rgba(0,0,0,.28)}
@media (forced-colors:active){ :root{--s-bub:none;--s-btn:none;--s-in:none;--s-card:none;--s-win:none;--s-well:none;--s-tube:none;--s-tag:none;--s-disc:none} }
/* ================================================================ 📱 the phone's own dashboard
   Everything here is under html.ph, which only a phone gets (the script below), so the computer's page is not touched.
   phStart() moves the status card, gauges, progress bar, crew and buttons into the Hjem tab; the tabs are at the bottom. */
.ph header{padding:8px 12px;padding-top:max(8px,env(safe-area-inset-top))}
.ph header .row{min-height:32px} .ph h1#pjbtn{font-size:18px} .ph header .pill{font-size:12.5px;padding:4px 11px}
.ph header #atm{padding:4px 8px}
.ph #phst{flex:1 1 0;text-align:right;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--dim)}
.ph body[data-ph="home"] #phst{visibility:hidden}
.ph footer{display:none}
.ph #jump{bottom:12px} .ph #toast{bottom:calc(var(--phn,62px) + 14px)} .ph #qpill{bottom:calc(var(--phn,62px) + 12px)}
#phnav{flex:none;display:flex;background:var(--panel);border-top:1px solid var(--line);padding:4px 4px max(4px,env(safe-area-inset-bottom))}
#phnav button{flex:1 1 0;min-width:0;display:flex;flex-direction:column;align-items:center;gap:1px;padding:5px 0;border:0;border-radius:12px;background:none;
  color:var(--dim);font:500 11.5px/1.3 system-ui,sans-serif;position:relative}
#phnav i{font-style:normal;font-size:20px;line-height:26px;width:52px;border-radius:99px;filter:grayscale(.7);opacity:.75;transition:background .15s}
#phnav .on{color:#fff;font-weight:700} #phnav .on i{background:#2f4a69;filter:none;opacity:1}
#phnav u{position:absolute;top:3px;left:calc(50% + 11px);min-width:17px;height:17px;padding:0 4px;border-radius:9px;background:#e7c84a;color:#1b1e24;font:700 11px/17px system-ui,sans-serif;text-align:center;text-decoration:none}
#phnav u:empty{display:none}
/* the line over a tab: ‹ Mere, or the three views of the work */
#phbar{flex:none;display:flex;gap:6px;align-items:center;padding:7px 10px;border-bottom:1px solid var(--line);background:var(--bg)}
#phbar[hidden]{display:none}
#phbar b{font-size:16px} #phbar .bk{padding:7px 13px 7px 10px;border-radius:99px;font-size:14.5px;background:#262b33;margin-right:5px}
#phbar .sg{flex:1;padding:8px 0;border-radius:10px;border:1px solid transparent;background:none;color:var(--dim);font-size:14px}
#phbar .sg.on{background:#22303f;border-color:#3d5b7c;color:#fff;font-weight:600} #phbar .sg[data-p="think"]{flex:1.45}
#phbar .au{flex:none;padding:5px 9px;border-radius:99px;border:1px solid var(--line);background:none;color:var(--dim);font-size:12px} #phbar .au.on{border-color:#2f6b46;color:var(--green)}
.ph #p-think.on{display:flex;flex-direction:column;overflow:hidden} .ph #p-think #lb-think{display:block;flex:1;height:auto}
.ph #plnow{flex-wrap:wrap;gap:3px 11px;padding:10px 14px} .ph #plnow span{order:1;flex:1 0 100%;font-size:14.5px}   /* its words get a line of their own */
/* Hjem */
#p-home,#p-more{padding:10px 10px 18px}
#p-home>*{margin:0 0 10px;max-width:none}
/* the phone's Home tab reads a little larger: zoom scales text, rings and buttons together, so nothing needs its own size */
@media (max-width:640px){ #p-home{zoom:1.12} }
.phc{border:1px solid var(--line);border-radius:16px;background:var(--panel);padding:12px 14px}
.ph #hnow{padding:13px 14px 12px;border-radius:16px;margin-top:0}
.ph #hnow .hph{max-width:100%} .ph #hnow #hdo{margin-bottom:12px}
.ph #hnow .hact{white-space:normal;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow-wrap:anywhere}
.ph #rings{position:static;transform:none;justify-content:space-around;gap:6px;padding:11px 0 0;border-top:1px solid #ffffff12}
.ph .hring{width:64px;height:64px;margin-bottom:19px}
.ph #ctxg,.ph #planng,.ph #vramg{display:block} .ph #ramg,.ph #gpug,.ph #tmpg{display:none}   /* also when the phone lies down */
.ph .hring b{font-size:16px;padding:0} .ph #rings .hring small{bottom:-19px;left:-14px;right:-14px;font-size:11.5px;letter-spacing:.02em;color:var(--dim)}
.ph #phms{display:block;width:100%;text-align:left;font:inherit;color:var(--text)}
.ph #phms .t{display:flex;gap:9px;align-items:baseline;font-weight:650;font-size:15.5px;line-height:1.35} .ph #phms .t span{flex:1;min-width:0}
.ph #phms .t i{flex:none;font-style:normal;color:var(--dim);font-weight:400}
.ph #phms .r{display:flex;gap:9px;margin-top:8px;font-size:14px;line-height:1.35} .ph #phms .r em{flex:0 0 54px;font-style:normal;color:var(--dim)} .ph #phms .r span{min-width:0}
.ph #xp{margin:11px 0 0} .ph #xpn{font-size:12.5px} .ph #xpn small+small{display:none}
.ph #crew:not([hidden]){display:flex;flex-wrap:wrap} .ph #crew button{flex:1 1 40%;padding:6px 9px;background:var(--panel)} .ph #crew span{font-size:12px}
.ph #note{width:100%} .ph #note[hidden]{display:none}
.ph #fbtn{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;max-width:none}
.ph #fbtn button{margin:0;min-height:52px;padding:6px 4px;border-radius:14px;font-size:13.5px;line-height:1.3;white-space:normal;word-spacing:100vw}   /* the icon always stands over the word */
.ph #fbtn button.long,.ph #fbtn button.armed{word-spacing:normal} .ph #fbtn .wl{display:inline}
.ph #fbtn button{position:relative} .ph #fbtn .bd{position:absolute;top:-5px;right:-3px;min-width:19px;height:19px;padding:0 4px;border-radius:10px;background:#e7c84a;color:#1b1e24;font:700 12px/19px system-ui,sans-serif;text-align:center}
.ph #fbtn #jobsb{grid-column:1/-1;min-height:42px;word-spacing:normal}
.ph #fbtn #pause.go{background:#16351f;border-color:#2f6b3d;color:#7ee2a0}
.ph #fbtn:has(#kill[style*="none"]){grid-template-columns:repeat(3,minmax(0,1fr))}
.ph #rep:empty{display:none} .ph .cwp .cwf{height:176px}
#phlog h3{display:flex;margin:0 0 5px;font-size:14px;color:var(--dim);font-weight:600} #phlog h3 button{margin-left:auto;padding:2px 10px;border:0;background:none;color:var(--blue);font-size:13.5px}
#phlog p{display:grid;grid-template-columns:41px 21px minmax(0,1fr);margin:0;padding:5px 0;font-size:13.5px;line-height:1.35;border-top:1px solid #ffffff0d}
#phlog p time{color:var(--dim);font-size:12px;line-height:18px;font-variant-numeric:tabular-nums}
#phlog p span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere}
#phlog .bad span{color:#ffb0b0} #phlog .ok span{color:#a8d8b0}
/* Mere */
#p-more h3{margin:14px 6px 7px;font-size:13px;font-weight:600;color:var(--dim)} #p-more h3:first-child{margin-top:4px}
.phl{padding:0;overflow:hidden}
.phl>button{display:flex;align-items:center;gap:12px;width:100%;margin:0;padding:13px 14px;border:0;border-top:1px solid #ffffff0f;border-radius:0;background:none;color:var(--text);text-align:left;font:16px/1.3 system-ui,sans-serif}
.phl>button:first-child{border-top:0} .phl>button>i{flex:none;width:26px;font-style:normal;font-size:20px;text-align:center}
.phl>button span{flex:1;min-width:0} .phl>button small{display:block;color:var(--dim);font-size:13px} .phl>button::after{content:"›";color:#5c6370;font-size:20px}
.phl>button[role=switch]::after{content:"";flex:none;width:42px;height:24px;border-radius:99px;background:radial-gradient(circle at 12px 50%,#dfe5ec 8px,transparent 9px),#4a5260}
.phl>button[role=switch][aria-checked=true]::after{background:radial-gradient(circle at 30px 50%,#fff 8px,transparent 9px),#3b82c4}
.phl>button u{flex:none;min-width:20px;padding:0 6px;border-radius:99px;background:#e7c84a;color:#1b1e24;font:700 12px/20px system-ui,sans-serif;text-align:center;text-decoration:none} .phl>button u:empty{display:none}
.ph #hpw{display:flex;flex-direction:column;align-items:stretch;gap:8px;margin:0;padding:0;font-size:15px;overflow:visible} .ph #hpw:empty{display:none}
.ph #hpw .ar{display:none} .ph #hpw .lb{display:inline;flex:0 0 62px} .ph #hpw .pwc{align-items:stretch;gap:6px}
.ph #hpw button.pw{width:100%;max-width:none;min-height:48px;padding:8px 14px;border-radius:14px;gap:8px;box-sizing:border-box} .ph #hpw button.pw b{min-width:0;overflow:hidden;text-overflow:ellipsis}
.ph #hpw .pw>i{margin-left:auto;font-size:13px} .ph #hpw .pw .tps{margin-left:auto;font-size:13px} .ph #hpw .pw .tps+i{margin-left:0}
.ph #hpw .sky u{width:42px;height:24px;margin-left:auto} .ph #hpw .sky u::after{top:4px;left:4px;width:16px;height:16px} .ph #hpw .sky.on u::after{left:22px}
.ph #hpw:has(.pnext){padding:0;margin:0} .ph #hpw button.pw.pnext{position:static;min-height:36px;font-size:13.5px}
/* the other tabs: less in them than on the computer */
.ph #lnow,.ph #lfold{display:none!important}
.ph #set{padding-top:10px}
/* ================================================================ 🖥 the computer's own dashboard
   Everything here is under html.dk, which every screen but a phone gets (the script below), so the phone's page is not touched.
   dkStart() builds the menu on the left and Hjem, and moves the page's own elements into them; .phc and .phl come from the phone. */
.dk body{flex-direction:row}
#dkmain{flex:1;min-width:0;display:flex;flex-direction:column}
#dkside{flex:none;width:228px;display:flex;flex-direction:column;gap:12px;padding:14px 12px 12px;background:var(--panel);border-right:1px solid var(--line)}
#dkproj{display:flex;align-items:center;flex-wrap:wrap;gap:7px 8px;padding:0 4px}
.dk h1#pjbtn{max-width:100%;font-size:19px}
#dkmenu{flex:1;min-height:0;overflow-y:auto;scrollbar-width:none}
#dkmenu button{position:relative;display:flex;align-items:center;gap:11px;width:100%;margin:0 0 3px;padding:9px 11px;border:1px solid transparent;border-radius:11px;background:none;
  color:var(--dim);font:500 15px/1.3 system-ui,sans-serif;text-align:left;cursor:pointer;transition:background .15s,color .15s}
#dkmenu i{flex:none;width:24px;font-style:normal;font-size:18px;text-align:center}
#dkmenu span{flex:1;min-width:0}
#dkmenu button:hover{color:var(--text);background:#262b33}
#dkmenu .on{color:#fff;font-weight:600;background:linear-gradient(180deg,#34506f,#263a52);border-color:#4f7ba6}
#dkmenu .on:hover{background:linear-gradient(180deg,#34506f,#263a52)}
#dkmenu .in{color:var(--text)}   /* Mere, while one of its pages is open */
#dkmenu u{flex:none;min-width:19px;padding:0 5px;border-radius:99px;background:#e7c84a;color:#1b1e24;font:700 11.5px/19px system-ui,sans-serif;text-align:center;text-decoration:none}
#dkmenu u:empty{display:none}
#dksub{margin:2px 0 0 21px;padding-left:8px;border-left:1px solid var(--line)} #dksub[hidden]{display:none}
#dksub button{padding:7px 9px;font-size:14px;gap:8px} #dksub i{width:20px;font-size:15px}
#dkmenu .t{display:none}
.dk footer{flex:none;flex-direction:column;align-items:stretch;gap:9px;padding:12px 0 0;background:none}
.dk footer .sp{display:none}
.dk #crew:not([hidden]){flex-direction:column} .dk #crew button{margin:0}
.dk #fbtn{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.dk #fbtn button{margin:0;padding:10px 6px;font-size:14px;white-space:normal}
.dk #fbtn:has(#kill[style*="none"]) #pause,.dk #fbtn #jobsb{grid-column:1 / -1}
.dk #jump{right:18px} .dk #toast{bottom:22px} .dk #qpill{bottom:16px}
/* the top: the models, the numbers of the task, and what happens now */
.dk header{padding:11px 16px 12px} .dk header>*{max-width:none}
.dk header .row{min-height:34px} .dk #foot{margin-left:auto;flex:none;flex-wrap:nowrap} .dk body[data-dk="home"] #foot{display:none}
.dk #note{flex:none;margin:10px 16px 0} .dk #note[hidden]{display:none}
.dk #hnow{display:flex;align-items:center;gap:12px;min-height:58px;margin-top:9px;padding:5px 322px 5px 14px}
.dk #hnow .hn1{flex:none;flex-wrap:nowrap} .dk #hnow .hdo{flex:1;margin:0;flex-wrap:nowrap}
.dk #hnow .hwhim{flex:none} .dk #hnow .hwt{flex:none;margin:0} .dk #hnow .hwt .wb{width:120px}
.dk #planng{display:block}
.dk #rings{gap:6px} .dk .hring{width:46px;height:46px} .dk .hring b{font-size:12px;padding-bottom:6px}
.dk .hring small,.dk #ctxg small{bottom:9px;font-size:6.5px;letter-spacing:.02em}
/* on Hjem the same card is big, and the gauges have their names below */
.dk body[data-dk="home"] #hnow{display:block;min-height:112px;padding:17px 510px 14px 18px}
.dk body[data-dk="home"] #hnow .hph{font-size:21px;padding:4px 14px} .dk body[data-dk="home"] #hnow .hc{font-size:15px}
.dk body[data-dk="home"] #hnow .hdo{margin-top:12px;font-size:17px} .dk body[data-dk="home"] #hnow .hwhim{font-size:15.5px}
.dk body[data-dk="home"] #hnow .hwt{margin-top:9px} .dk body[data-dk="home"] #hnow .hwt .wb{width:auto}
.dk body[data-dk="home"] #rings{right:18px;gap:14px;transform:translateY(calc(-50% - 9px))}
.dk body[data-dk="home"] .hring{width:66px;height:66px} .dk body[data-dk="home"] .hring b{font-size:16px;padding:0}
.dk body[data-dk="home"] #rings .hring small{bottom:-19px;left:-10px;right:-10px;font-size:11px;letter-spacing:.03em}
/* Hjem */
.dk #p-home{padding:14px 16px 22px} .dk #p-home>*{margin:0 0 14px}
#dkgrid{display:grid;grid-template-columns:var(--w0,minmax(0,1fr)) 14px var(--w1,minmax(0,1fr)) 14px var(--w2,minmax(0,1fr));align-items:start}
.dkc,.dkc>#infobR,.dkc>#infobL{display:flex;flex-direction:column;min-width:0} .dkc>#infobL{gap:14px}
.dkc .phc,.dkc .ibox{margin:0;padding:14px 16px;border-radius:16px}
.dkc>div:empty{display:none}
.dk #phms{display:block;width:100%;text-align:left;font:inherit;color:var(--text);cursor:pointer;transition:border-color .15s} .dk #phms:hover{border-color:#4f7ba6}
.dk #phms .t{display:flex;gap:9px;align-items:baseline;font-weight:650;font-size:16.5px;line-height:1.35} .dk #phms .t span{flex:1;min-width:0}
.dk #phms .t i{flex:none;font-style:normal;color:var(--dim);font-weight:400}
.dk #phms .r{display:flex;gap:9px;margin-top:9px;font-size:14.5px;line-height:1.4} .dk #phms .r em{flex:0 0 62px;font-style:normal;color:var(--dim)} .dk #phms .r span{min-width:0}
.dk #xp{margin:12px 0 2px} .dk #xpn small+small{display:none}
.dk .agents{gap:14px} .dk .ag{border-radius:16px}
/* in the top bar on every tab: the job above, the model below; a line of their own when the window is narrow */
.dk header .row{flex-wrap:wrap} #dkl{display:contents}
/* the countdown: in the middle, and it keeps its place while hidden, so nothing beside it jumps */
.dk header #atm{order:1;margin:0 auto;min-width:158px;padding:5px 16px;font-size:20px;font-weight:700;line-height:1.25;text-align:center}
.dk header #atm:not(.lo):not(.out){color:var(--text)} .dk header #atm[hidden]{display:block;visibility:hidden}
.dk #revs{order:2} .dk header .row #foot{order:3}
@media (min-width:2400px){   /* room for the exact middle; the models and the reviewers stay together on the left */
  .dk header .row{display:grid;grid-template-columns:minmax(max-content,1fr) auto minmax(max-content,1fr)}
  #dkl{display:flex;align-items:center;gap:8px;grid-area:1/1} .dk #revs{flex-wrap:nowrap}
  .dk header #atm{grid-area:1/2;margin:0} .dk header .row #foot{grid-area:1/3}
}
.dk #revs{display:flex;flex-wrap:wrap;gap:6px;min-width:0}
.dk #revs button{flex-direction:column;align-items:flex-start;gap:1px;width:auto;max-width:190px;padding:3px 11px 4px;border:1px solid #343b47;border-radius:10px;background:#1c2028;font-size:12.5px;line-height:1.25}
.dk #revs button:hover,.dk #revs button:focus-visible{border-color:#5b6b80;border-radius:10px;background:#2a313c}
.dk #revs span:first-child{font-size:10.5px} .dk #revs b{margin:0;max-width:100%}
/* turned off with a right-click: a red disc with a black bar over the button */
.dk #revs .no{position:relative;padding-right:46px}   /* the name stays readable */
.dk #revs .no::before,.dk #revs .no::after{content:"";position:absolute;right:7px;top:50%;pointer-events:none}
.dk #revs .no::before{width:32px;height:32px;margin-top:-16px;border-radius:50%;background:#e5383b;box-shadow:0 0 0 1.5px #14161a}
.dk #revs .no::after{width:32px;height:6px;margin-top:-3px;background:#000;transform:rotate(-45deg)}
.dk #revs .rm{display:inline} .dk #revs .rp{display:none} .dk #revs .on{border-color:var(--blue)}
@media (max-width:1499px){
  #dkgrid{grid-template-columns:var(--w0,minmax(0,1fr)) 14px var(--w1,minmax(0,1fr))}
  #dkgrid>.dkz~.dkz{display:none}
  #dkgrid .dkc:last-child{grid-column:1 / -1;display:grid;grid-template-rows:auto 14px;grid-auto-flow:column;grid-auto-columns:minmax(0,1fr);column-gap:14px;align-items:start}
}
/* the windows can be dragged: .v stands between two columns, .h under a window on Hjem. .sz: this window has a height of its own */
.dk .dkz{display:flex;justify-content:center;align-items:flex-start;touch-action:none;outline:0}
.dk .dkz i{border-radius:9px;background:#566173;opacity:.5;transition:background .15s,opacity .15s}
.dk .dkz:hover i,.dk .dkz:focus-visible i,.dk .dkz.drag i{background:var(--blue);opacity:1}
.dk .dkz.v{align-self:stretch;cursor:col-resize} .dk .dkz.v i{position:sticky;top:34vh;width:4px;height:46px}
.dk .dkz.h{flex:none;height:14px;align-items:center;cursor:row-resize} .dk .dkz.h i{width:46px;height:4px}
.dkc>.sz{overflow:auto} .dkc>.sz>.ibox:first-child{flex:1 1 0;min-height:0;overflow:auto} .dkc>.sz>.ibox+.ibox{flex:none}
.dkc>.agents.sz{overflow:visible} .dkc>.agents.sz .ag{display:flex;flex-direction:column;min-height:0;overflow:hidden}
.dkc>.agents.sz svg{flex:1 1 0;min-height:0;width:100%} .dkc>.agents.sz b,.dkc>.agents.sz small{flex:none;max-width:100%}
@media (min-width:1200px){
  .dk #lrow{max-width:var(--lw,2000px);padding-right:0;column-gap:0;grid-template-columns:var(--w0,minmax(0,1fr)) 12px var(--w1,minmax(0,1fr)) 12px var(--w2,minmax(0,1fr)) 12px}
  .dk #lsplit,.dk #lb-act{grid-column:3} .dk #lb-todo{grid-column:5}
  .dk #lrow>.dkz{grid-row:1 / 3;grid-column:2} .dk #lrow>.dkz.z1{grid-column:4} .dk #lrow>.dkz.z2{grid-column:6}
  .dk #p-log.on{column-gap:0;grid-template-columns:var(--w0,minmax(0,1fr)) 14px var(--w1,minmax(400px,40%))}
  .dk #tdpane{grid-column:3} .dk #p-log>.dkz{grid-column:2;grid-row:1 / 3;position:sticky;top:10px;align-self:start;margin-top:10px}
}
@media (max-width:1199px){ .dk #lrow>.dkz,.dk #p-log>.dkz{display:none} }
/* Mere */
.dk #p-more{padding:18px} .dk #p-more>*{max-width:1080px;margin-left:auto;margin-right:auto} .dk #p-more h3{font-size:14px}
.dk .phl{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;background:var(--line)}
.dk .phl>button{padding:16px 18px;border:0;background:var(--panel);cursor:pointer} .dk .phl>button:hover{background:#262b33}
.dk .phl>button:last-child:nth-child(odd){grid-column:1 / -1}
.dk #set{padding-top:14px}
/* a narrow window: the menu becomes a strip of icons */
@media (max-width:1199px){
  #dkside{width:92px;padding:12px 7px 9px} #dkproj{justify-content:center;padding:0} .dk h1#pjbtn{font-size:13.5px;justify-content:center}
  #dkmenu button{flex-direction:column;gap:1px;padding:6px 2px;font-size:12px;text-align:center} #dkmenu i{line-height:24px} #dkmenu span{flex:none;max-width:100%}
  #dkmenu button.t{display:flex} #dkmenu u{position:absolute;top:3px;right:12px}
  #dksub{margin:0;padding:3px 0;border:solid var(--line);border-width:1px 0} #dksub button{padding:5px 0} #dksub span{display:none}
  .dk #crew button{justify-content:center;padding:4px} .dk #crew span{display:none}
  .dk #fbtn{grid-template-columns:1fr;gap:6px} .dk #fbtn button{padding:8px 2px;font-size:12.5px} .dk footer #wishb .wl{display:inline}
  .dk #foot{display:none}
}
@media (max-width:1099px){
  .dk body #ramg,.dk body #tmpg,.dk body #gpug{display:none}
  .dk #hnow{padding-right:172px} .dk body[data-dk="home"] #hnow{padding-right:270px}
}
@media (max-width:899px){
  #dkgrid{grid-template-columns:minmax(0,1fr)} #dkgrid>.dkz{display:none} #dkgrid .dkc:last-child{display:flex}
  .dk #hnow .hwhim{display:none}
}
/* a low window: everything in the menu is still there, but closer together, and the crew stands side by side */
@media (max-height:860px){
  #dkside{gap:8px;padding-top:10px} #dkmenu button{margin:0 0 1px;padding-top:6px;padding-bottom:6px} #dksub button{padding-top:4px;padding-bottom:4px}
  .dk footer{gap:7px;padding-top:8px} .dk #fbtn{gap:6px} .dk #fbtn button{padding:7px 6px}
  .dk #crew:not([hidden]){flex-direction:row} .dk #crew button{flex:1 1 0;justify-content:center;padding:2px 4px} .dk #crew span{display:none}
}
@media (max-width:1199px) and (max-height:860px){
  #dkmenu button{padding:3px 2px;font-size:11px} #dkmenu i{font-size:16px;line-height:20px} #dkmenu u{top:1px}
  .dk #fbtn button{padding:6px 2px;font-size:12px} .dk #crew svg{height:20px} .dk #crew .b1 svg{height:26px;margin-top:-6px}
}
</style>
<script>
// The phone has a dashboard of its own (📱 at the end of the script). The choice is made before anything is drawn.
const PH_MQ = matchMedia("(pointer:coarse) and (max-width:760px),(pointer:coarse) and (max-height:500px)");
const phIs = () => PH_MQ.matches || /Android.*Mobile|iPhone/.test(navigator.userAgent);
let phWas = null;   // the tab from before a reload
try { phWas = sessionStorage.getItem("orchPane"); } catch (e) {}
const PH = phIs();
document.documentElement.classList.toggle("ph", PH);
// Every other screen gets the computer's (🖥 after the phone's).
document.documentElement.classList.toggle("dk", !PH);
</script></head><body>
<header>
  <div class="row"><h1 id="pjbtn" title="Skift projekt"><span>@@PROJECT@@</span></h1><span id="pill" class="pill">…</span><button type="button" id="atm" class="pill" hidden></button><span id="hpw"></span><span id="pjq"></span></div>
  <button type="button" id="plnow" hidden></button>
  <div id="hnow"><div class="hn1"><span class="hph" id="hph">Henter status …</span><span class="hc" id="hnt"></span>
    <span class="hc" id="hel"></span><span class="hctx" id="hctx"></span></div>
    <div class="hdo" id="hdo"><span class="hact" id="hact"></span><span class="hwhim" id="hwhim"></span></div>
    <div class="hwt" id="hwt"></div>
    <div id="rings"><div class="hring off" id="ctxg" title="Workerens kontekst"><svg viewBox="0 0 44 44"><circle class="gt" cx="22" cy="22" r="18"/><circle class="gv" id="ctxv" cx="22" cy="22" r="18"/></svg><i class="arc"></i><b id="ctxp">–</b><small>WORKER</small></div><div class="hring off" id="planng" title="Planlæggerens kontekst"><svg viewBox="0 0 44 44"><circle class="gt" cx="22" cy="22" r="18"/></svg><i class="arc"></i><b id="plannp">–</b><small>PLANNER</small></div><div class="hring" id="vramg" title="Grafikkortets hukommelse"><svg viewBox="0 0 44 44"><circle class="gt" cx="22" cy="22" r="18"/><circle class="gv" id="vramv" cx="22" cy="22" r="18"/></svg><i class="arc"></i><b id="vramp">–</b><small>VRAM</small></div><div class="hring" id="ramg" title="Arbejdshukommelse (RAM)"><svg viewBox="0 0 44 44"><circle class="gt" cx="22" cy="22" r="18"/><circle class="gv" id="ramv" cx="22" cy="22" r="18"/></svg><i class="arc"></i><b id="ramp">–</b><small>RAM</small></div><div class="hring" id="gpug" title="Grafikkort"><svg viewBox="0 0 44 44"><circle class="gt" cx="22" cy="22" r="18"/><circle class="gv" id="gpuv" cx="22" cy="22" r="18"/></svg><i class="arc"></i><b id="gpup">–</b><small>GPU</small></div><div class="hring" id="tmpg" title="Grafikkortets temperatur"><svg viewBox="0 0 44 44"><circle class="gt" cx="22" cy="22" r="18"/><circle class="gv" id="tmpv" cx="22" cy="22" r="18"/></svg><i class="arc"></i><b id="tmpp">–</b><small>TEMP</small></div></div></div>
  <div id="revs" aria-label="Hvem der gennemgår arbejdet"></div>
  <div id="xp" class="none"><div id="xpw"><span id="xpt"></span><div id="xps"></div></div><span id="xpn"></span></div>
</header>
<div id="info" hidden><div class="agents" id="agB"></div><div id="infobR"></div><div id="infobL"></div></div>
<div id="qback"></div>
<div id="pjback"></div>
<div id="pj" role="dialog" aria-label="Projekter"><h2>Projekter <button id="pjx" aria-label="Luk">✕</button></h2><div id="pjnew"><button id="addbtn">➕ Tilføj projekt</button><button id="revbtn">🔬 Reverse engineer et program</button></div><div id="pjl">Henter …</div></div>
<button id="qpill">❓ <span>Venter på dig</span></button>
<div id="q" role="dialog" aria-label="Spørgsmål fra orchestratoren">
  <span class="qgrab"></span>
  <div class="qhead"><div class="qic" id="qic">❓</div><div style="min-width:0"><div class="qt" id="qtt">Orchestratoren venter på dig</div>
    <div id="qsub"></div></div><button id="qmin" title="Skjul (svar senere)">▾</button></div>
  <div id="qadv"></div>
  <div id="qtask" style="display:none"></div>
  <div id="qpush"></div>
  <div id="qtext"></div>
  <div id="qprev" style="display:none"></div>
  <div id="qscore" style="display:none"></div>
  <details id="qctx"><summary>📋 Hvad skete der</summary><div class="rows"></div></details>
  <details id="qdiff" style="display:none"><summary>🧾 Ændringer</summary><div class="dfs"></div></details>
  <button id="qplan" style="display:none">📋 Se planen</button>
  <div class="qact"><div id="qbtns"></div>
  <div id="qrecent"></div>
  <div class="qin"><textarea id="qin" rows="1" placeholder="… eller skriv et svar" enterkeyhint="send"></textarea>
    <button id="qmic" title="Indtal svaret">🎤</button><button class="pri" id="qsend" title="Send">➤</button></div>
  <div id="qinx"></div>
  <div id="qsent"><span class="spin"></span><span id="qsentt">Sendt</span></div></div>
</div>
<div id="rep"></div>
<button id="other"><span></span><b>👁 Vis</b></button>
<nav hidden><button data-p="log" class="on">Log</button><button data-p="live">Live</button><button data-p="todo">📋 To-do</button><button data-p="plan">Plan</button><button data-p="orch">Orchestrator</button><button data-p="rules">Worker-regler</button><button data-p="reviews">⭐ Reviews</button><button data-p="docs">Dokumentation</button><button data-p="crew">👾 Crew</button><button data-p="set">⚙</button></nav>
<main>
  <div class="pane on" id="p-log"><div id="logbar"><span class="seg"><button data-f="all">Alle</button><button data-f="imp">Vigtige</button>
    <button data-f="err">Fejl<b class="c" id="lcw" title="Advarsler"></b><b class="c bad" id="lce" title="Fejl"></b></button></span><input id="lq" placeholder="Søg i loggen …" autocomplete="off" enterkeyhint="search">
    <span class="n" id="logn"></span><button id="lfold" title="Fold alle opgaver sammen eller ud">⇕</button><button id="lsb" title="Søg">🔍</button></div><div id="log"></div><div id="tdpane"></div></div>
  <div class="pane" id="p-live">
    <div id="lnow"><span class="ph" id="lph">–</span><span class="c" id="lnt"></span><span class="c" id="lel"></span><span class="ctx" id="lctx"></span></div>
    <div id="lrow"><div id="lcol">
    <div class="lbox" id="lb-think"><div class="lhead"><span>💭 Overvejelser</span><span id="lt-n"></span></div><div id="lthink" class="rows"></div></div>
    <div class="lhead" id="lsplit" title="Træk op/ned · dobbelttryk = standard"><span>🛠 Handlinger</span><span class="grip"></span><span id="la-n"></span></div>
    <div class="lbox" id="lb-act"><div id="lact" class="rows"></div></div>
    </div><div id="lvsplit" title="Træk til venstre/højre · tryk = vis/skjul"><span class="vg"></span><span class="vb" id="tdvb">📋 to-do</span></div>
    <div class="lbox" id="lb-todo"><div class="lhead"><span>📋 To-do</span><span id="tdn"></span></div><div id="todo"></div></div></div>
  </div>
  <div class="pane" id="p-todo"></div>
  <div class="pane" id="p-plan"><div id="plan"><div id="ptree"></div><div id="pinfo"></div></div></div>
  <div class="pane" id="p-docs"><div id="docw">
    <div id="dtree"><div id="dtop"><input id="dfilter" type="search" placeholder="Find en fil …" aria-label="Find en fil"><button id="dfold" title="Luk eller åbn alle mapper" aria-label="Luk eller åbn alle mapper">⇕</button></div><div id="dlist">Henter …</div></div>
    <div id="dread"><div id="dhead"><button id="dfrom" hidden></button><button id="dback">‹ Filer</button><b id="dname"></b><span id="dmeta"></span></div><div id="dbody" class="md"></div></div></div></div>
  <div class="pane" id="p-orch">
    <div id="revcard"><i>🔬</i><div><h3>Reverse engineering</h3><p>Vælg et program på pc'en eller telefonen, og skriv, hvad du vil vide om det. Værktøjet vælges automatisk: Ghidra, REA, ILSpy, jadx eller 7-Zip.</p></div><button id="revbtn2">Vælg et program</button></div>
    <div id="orchc"></div></div>
  <div class="pane" id="p-rules"><div id="rulec"></div></div>
  <div class="pane" id="p-reviews"><div id="rvw"></div></div>
  <div class="pane" id="p-crew"><div id="crewsw"><button type="button" data-sw="scout" role="switch" hidden><span><b>🧩 Spejder før store opgaver</b><small></small></span><u></u></button><div class="sw3" data-sw="subagents" hidden><span><b>🤝 Workerens egne subagenter</b><small></small></span><div class="seg" role="group" aria-label="Workerens egne subagenter"><button type="button" data-v="0">Fra</button><button type="button" data-v="1">Samme model</button><button type="button" data-v="cloud">☁ Sky</button></div></div><button type="button" data-sw="auto_cause" role="switch" hidden><span><b>🔎 Find årsagen af sig selv</b><small></small></span><u></u></button></div><div id="crewp"></div></div>
  <div class="pane" id="p-set"><div id="set"><div id="setstat"><span class="si">⏳</span><span>Henter indstillinger …</span></div>
    <div id="sysc" data-g="sys"></div><div id="push" data-g="sys"></div><div id="spend" data-g="sys"></div><div id="mstat" data-g="sys"></div><div id="bench" data-g="test"></div><div id="speed1" data-g="test"></div><div id="speed" data-g="test"></div><div class="presets" id="presets" data-g="run"></div><div id="setform" data-g="run"></div><div id="notec" data-g="run"></div><div id="setdiff"></div><button class="sreset" id="setreset">Nulstil alt til standard</button>
    <div id="setbar"><span class="n">Ingen ændringer</span><button id="setundo" disabled>Fortryd</button>
      <button class="pri" id="setsave" disabled>Gem</button></div></div></div>
  <button id="jump">↓ nyeste</button>
</main>
<footer><div id="foot">–</div><button id="note" type="button" hidden></button><div id="crew" hidden></div><span class="sp"></span><div id="fbtn"><button id="jobsb" title="Se de programmer, der arbejder i baggrunden, for eksempel Ghidra og test">🧰 I gang lige nu</button><button id="wishb" title="Ønsk en ny funktion: planlæggeren tager den med i næste milepæl">💡 Ønske</button><button id="tipb" title="Send en besked til workeren">📝 Tip</button><button class="warn" id="pause">⏸ Pause</button><button class="warn" id="kill" style="display:none">⛔ Nødstop</button></div></footer>
<div id="toast"></div>
<div id="mback"></div>
<div id="gsheet"><span class="qgrab"></span><div class="mh"><b id="gtitle"></b><button id="gclose">✕</button></div><div id="gbody"></div></div>
<div id="msheet"><span class="qgrab"></span><div class="mh"><b id="mtitle">Vælg model</b><button id="mclose">✕</button></div>
  <input id="msearch" placeholder="Søg model …" autocomplete="off"><div id="mlist"></div></div>
<script>
try { sessionStorage.removeItem("orchRetry"); } catch (e) {}
const $ = s => document.querySelector(s);
const MAXCH = 400000;   // keep the page light on the phone
let logPos = -1, liveName = "", livePos = -1, state = null, pane = "log", fails = 0, lastAsked = null;
const follow = {log: true, live: true};
const lfollow = {think: true, act: true};
// Live text is split by the section markers the proxy writes: "--- tænker ---" goes to the
// top box, "--- skriver ---" / "--- værktøjskald ---" and the call markers to the bottom one.
// Every line becomes a row (time | symbol | text) like in the Log tab.
let lmode = "act", lcarry = "", lsay = false, lagent = "", lagentWas = "";   // lagent: the subagent whose model call is shown now; lagentWas: whose the last one was
const LMARK = /^(--- (tænker|skriver|værktøjskald) ---|={5} .*={5}|#{5} .*#{5}|Live: .*)$/;
function nowTool(tx){   // "glob  android/gradle.properties" from a live tool row
  const tg = tx.querySelector(".tag"), rest = [...tx.childNodes].filter(n => n !== tg).map(n => n.textContent).join("");
  return (tg ? `<b>${esc(tg.textContent.trim())}</b> ` : "") + esc(rest.replace(/\s+/g, " ").trim());
}
function lrow(c, tm, ic, html, id){
  return `<div${id ? ` id="${id}"` : ""} class="lr ${c}"><span class="tm">${tm}</span><span class="ic">${ic}</span><span class="tx">${html}</span></div>`;
}
function escPath(s){ return esc(s).replace(/([\\\/])/g, "$1<wbr>"); }
// Strip the project folder from paths: "C:\…\Proj\a\b.py" -> "a\b.py", and the folder itself
// ("grep … C:\…\Proj") -> "." — case-insensitive, both slash styles. Keeps user names off screen.
let ROOT_RE = null;
function stripRoot(s){ s = String(s == null ? "" : s);
  if (!ROOT) return s;
  if (!ROOT_RE) { const b = ROOT.replace(/[\\\/]+$/, ""), q = x => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    ROOT_RE = new RegExp(`(?:${q(b)}|${q(b.replace(/\\/g, "/"))})(?:[\\\\/]+|(?=$|[\\s"'\`),;:\\]]))`, "gi"); }
  return s.replace(ROOT_RE, m => /[\\\/]$/.test(m) ? "" : "."); }
function relp(s){ return stripRoot(s); }
// A file the worker opened: its name opens the file (srcOpen). Only a plain path inside the project; hidden folders are closed.
function fileOk(p){ return /^[^:*?"<>|{}…]*[^\\\/:*?"<>|{}…]\.\w+$/.test(p) && !/^[\\\/]{2}|(^|[\\\/])\./.test(p); }
function fileLink(p, line, plain){   // p: relative to the project; plain: as the text around it
  const m = p.replace(/^[\\\/]/, "").match(/^(.*[\\\/])?([^\\\/]*)$/), name = plain ? esc(p) : `<span class="dir">${escPath(m[1] || "")}</span><b>${esc(m[2])}</b>`;
  return fileOk(p) ? `<a class="fl" role="link" tabindex="0" title="Vis filen" data-file="${encodeURIComponent(p.replace(/^[\\\/]/, "").replace(/\\/g, "/"))}"${line ? ` data-line="${+line}"` : ""}>${name}</a>` : name;
}
// Text with the project's files as links: a path with a folder in it ("se findings/e2e.txt", "src/a.py:12"), not a bare name.
function fileText(s){
  let h = "", at = 0; s = stripRoot(s);
  for (const m of s.matchAll(/(?<![\p{L}\p{N}_.:\\\/@-])((?:[\p{L}\p{N}_.@+-]+[\\\/])+[\p{L}\p{N}_.@+-]*\.[A-Za-z]\w{0,9})(?![\p{L}\p{N}_\\\/])(?:(?::|"?, line )(\d+))?/gu)) {
    if (!fileOk(m[1])) continue;
    h += esc(s.slice(at, m.index)) + fileLink(m[1], m[2], true); at = m.index + m[1].length;
  }
  return h + esc(s.slice(at));
}
function nlines(s){ return String(s || "").split("\n").length; }
function toolRow(line, id){
  const r = toolRow0(line, id), m = line.match(/^\[[\w.-]+\]\s*(\{[\s\S]*)$/);
  let a = null; try { a = m && JSON.parse(m[1]); } catch (e) {}
  const w = waitSecs(a);
  return r && w ? r.replace(/<div(?=[^>]*class="lr k-tool)/, `<div data-wait="${w}"`) : r;   // the row may sit inside <details>
}
function waitSecs(a){   // the longest the tool will wait, in seconds (job_output, sleep, pwsh with a timeout …)
  if (!a || typeof a !== "object") return 0;
  let v = 0;
  if (+a.timeout_ms) v = +a.timeout_ms / 1000;
  else if (+a.timeout_s || +a.timeout_seconds) v = +(a.timeout_s || a.timeout_seconds);
  else if (+a.timeout) v = +a.timeout > 3600 ? +a.timeout / 1000 : +a.timeout;
  else if (+a.seconds || +a.duration) v = +(a.seconds || a.duration);
  else if (typeof a.command === "string") { const c = a.command.match(/Start-Sleep\s+(?:-s(?:econds)?\s+)?(\d+)/i); if (c) v = +c[1]; }
  return v >= 20 ? Math.round(v) : 0;
}
function toolRow0(line, id){
  const m = line.match(/^\[([\w.-]+)\]\s*(\{[\s\S]*)$/);
  if (!m) return null;
  let a = null; try { a = JSON.parse(m[2]); } catch (e) {}
  const re = reTool(m[1], a ? a.command || a.file_path || a.path : m[2]);
  if (a) waitTool(liveWait, m[1], a.command || "", a.run_in_background);
  const name = re ? re.tag : m[1], ic = re ? re.i : TOOLICON[name.toLowerCase()] || "🔧";
  let txt;
  if (!a) txt = id ? "…" : relp(m[2]);
  else if (a.command) txt = re ? re.t : a.command;
  else if (name === "wait_agent") txt = waitText(liveWait, a.timeout_ms / 1000);
  else if (a.prompt && a.description) txt = a.description;   // a subagent; its whole task is in the details
  else if (a.pattern) txt = a.pattern + (a.path ? "   i " + (relp(a.path) || ".") : "");
  else if (a.file_path || a.path) {
    const fp = relp(a.file_path || a.path).replace(/^[\\\/]+/, ""), pm = fp.match(/^(.*[\\\/])?([^\\\/]*)$/);
    let ex = "";
    if (a.offset || a.limit) ex += `linje ${a.offset || 1}${a.limit ? "–" + ((a.offset || 1) + a.limit - 1) : ""}`;
    if (a.old_string != null) { const O = String(a.old_string).split("\n"), N = String(a.new_string || "").split("\n");
      let p = 0; while (p < O.length && p < N.length && O[p] === N[p]) p++;
      let s = 0; while (s < O.length - p && s < N.length - p && O[O.length - 1 - s] === N[N.length - 1 - s]) s++;
      ex += `<span class="dl">−${O.length - p - s}</span> <span class="ad">+${N.length - p - s}</span>`; }
    else if (a.content != null) ex += `${nlines(a.content)} linjer`;
    return tdet(lrow("k-tool mono" + (id ? " k-pend" : ""), "", ic, `<span class="tag ${toolCls(name)}">${esc(name)}</span>` +
      `${pm[2] ? fileLink(fp, a.offset) : `<b>${esc(fp)}</b>`}${ex ? ` <span class="ex">${ex}</span>` : ""}`, id), a, id);
  } else txt = relp(m[2]);
  if (a && a.command && a.description) return tdet(lrow("k-tool" + (id ? " k-pend" : ""), "", ic,
    `<span class="tag ${toolCls(name)}">${esc(name)}</span>${esc(a.description)}<span class="cmd">${esc(String(a.command).split("\n")[0])}</span>`, id), a, id);
  return tdet(lrow("k-tool mono" + (id ? " k-pend" : ""), "", ic, `<span class="tag ${toolCls(name)}">${esc(toolName(name))}</span>${esc(txt)}`, id), a, id);
}
function clip(s, n){ const L = String(s).split("\n"); return [L.slice(0, n), L.length - n]; }
function tdet(row, a, id){   // tap a finished tool call to see what it did
  if (!a || id) return row;
  let body = "";
  const pre = (lines, cls) => lines.map(l => `<span class="${cls}">${esc(l) || " "}</span>`).join("");
  if (a.old_string != null) {   // unchanged lines at the start and end are shown dimmed as context
    const O = String(a.old_string).split("\n"), N = String(a.new_string || "").split("\n");
    let p = 0; while (p < O.length && p < N.length && O[p] === N[p]) p++;
    let s = 0; while (s < O.length - p && s < N.length - p && O[O.length - 1 - s] === N[N.length - 1 - s]) s++;
    const ctxA = O.slice(Math.max(0, p - 3), p), ctxB = O.slice(O.length - s, O.length - s + 3);
    const [o, om] = clip(O.slice(p, O.length - s).join("\n"), 60), [n, nm] = clip(N.slice(p, N.length - s).join("\n"), 80);
    const rm = O.length - p - s, ad = N.length - p - s;
    body = `<div class="h">ændring · <span class="dd0">−${rm}</span> <span class="da0">+${ad}</span>${p + s ? ` · ${p + s} uændrede` : ""}</div>` +
      `<div class="sc"><pre>${p > 3 ? `<span class="dc">⋯</span>` : ""}${pre(ctxA, "dc")}${rm ? pre(o, "dd") : ""}${ad ? pre(n, "da") : ""}` +
      `${pre(ctxB, "dc")}${s > 3 ? `<span class="dc">⋯</span>` : ""}</pre></div>` +
      (om > 0 || nm > 0 ? `<div class="more">… ${Math.max(om, 0) + Math.max(nm, 0)} linjer mere</div>` : "");
  } else if (a.content != null) {
    const [c, cm] = clip(a.content, 80);
    body = `<div class="h">ny fil · ${nlines(a.content)} linjer</div><div class="sc"><pre>${pre(c, "da")}</pre></div>` + (cm > 0 ? `<div class="more">… ${cm} linjer mere</div>` : "");
  } else if (a.command) {
    body = `<div class="h">kommando${a.timeoutMs ? ` · timeout ${Math.round(a.timeoutMs / 60000)} min` : ""}</div><div class="sc"><pre>${esc(relp(a.command))}</pre></div>`;
  } else if (a.file_path || a.path) return row;
  else body = `<div class="sc"><pre>${esc(relp(JSON.stringify(a, null, 1)).slice(0, 2000))}</pre></div>`;
  return `<details class="tdet"><summary>${row}</summary><div class="tdb">${body}</div></details>`;
}
function lline(line, mode, id){   // one text line in the current section
  if (mode === "think") {
    if (!line.trim()) return `<div class="lr blank"></div>`;
    if (/^\s*```/.test(line)) return lrow("k-think code fence", "", "", esc(line.trim().replace(/^```/, "") || "⋯"), id);
    const code = /^\s{4,}\S/.test(line) || /[{};]\s*$/.test(line) || /^\s*(function|var|let|const|def|class|import|return|if|for|\}|\/\/|#)\b/.test(line);
    if (code) return lrow("k-think code", "", "", esc(line.replace(/^\s+/, m => " ".repeat(Math.min(m.length, 16) / 2))), id);
    // prose: `code` as small code, a leading "1." as a number
    const prose = esc(line).replace(/`([^`]{1,120})`/g, "<code>$1</code>").replace(/^(\s*)(\d{1,2}[.)])\s/, '$1<span class="num">$2</span> ');
    return lrow("k-think", "", "", prose, id);
  }
  if (!line.trim()) return "";
  const t = toolRow(line.trim(), id); if (t) return t;
  if (/⚠/.test(line)) return lrow("k-warn", "", "⚠️", esc(line.replace(/^\s*⚠\uFE0F?\s?/, "")), id);
  const ic = lsay && !id ? "💬" : ""; if (!id) lsay = false;
  // a model answering in JSON (plans, reviews): show it as quiet code, and lift out the readable fields
  if (/^\s*[\[{]|"\s*:\s*["\[{\d]|^\s*"[\w ]+"\s*:|^\s*[}\]],?\s*$/.test(line)) {
    const hl = esc(line).replace(/(?:&quot;|")(severity|file|problem|scenario|fix|title|summary|id|test|goal_complete|rationale)(?:&quot;|")\s*:/g,
      '<span class="jk">$1</span>: ').replace(/\},\s*\{/g, '},<br>{');
    return lrow("k-say k-json", "", ic, hl, id);
  }
  return lrow("k-say", "", ic, esc(line), id);
}
let liveTps = 0;   // tok/s of the worker's last model call, from the live file
let lturn = null, lthk = null, lphase = "idle", lt0 = "", lstat = {}, lwait0 = null, lcalls = true;   // lwait0: when the tool started; lcalls: the call asked for a tool   // current call's card / thinking group
function lcount(){   // the tool count and newest tool call in the current card's header; run at every insert, so a card
  if (!lturn || !lturn.isConnected) return;   // still gets them when the next one starts in the same chunk of text
  const t = lturn.parentElement, n = lturn.querySelectorAll(".k-tool").length;
  if (!n) return;
  t.dataset.tools = n;
  let e = t.querySelector(".th .tn");
  if (!e) { t.querySelector(".th .sm").insertAdjacentHTML("beforebegin", `<span class="tn"></span>`); e = t.querySelector(".th .tn"); }
  e.textContent = "🔧 " + n;
  lhead(t);
}
function lput(which, html){
  if (!html) return;
  const el = $(which === "think" ? "#lthink" : "#lact");
  if (which === "act") { (lturn && lturn.isConnected ? lturn : el).insertAdjacentHTML("beforeend", html); lcount(); }
  else {   // runs of code lines in the thinking go into one code box
    const tgt = lthk && lthk.isConnected ? lthk : el, tp = document.createElement("template");
    tp.innerHTML = html;
    for (const n of [...tp.content.children]) {
      const last = tgt.lastElementChild, inBlk = last && last.classList.contains("cblk");
      if (n.classList.contains("code") || (inBlk && n.classList.contains("blank"))) {
        if (inBlk) last.appendChild(n);
        else { const k = document.createElement("div"); k.className = "cblk"; k.appendChild(n); tgt.appendChild(k); }
      } else tgt.appendChild(n);
    }
    if (tgt !== el) tgt.parentElement.classList.remove("empty");
  }
  while (el.childElementCount > 1500) el.firstElementChild.remove();
}
function rmTails(){
  ["think","act"].forEach(w => { const t = document.getElementById("tail-"+w); if (!t) return;
    const p = t.parentElement; t.remove(); if (p.classList.contains("cblk") && !p.childElementCount) p.remove(); });
}
function hms(t){ const m = String(t).match(/(\d+):(\d+):?(\d+)?/); return m ? +m[1] * 3600 + +m[2] * 60 + +(m[3] || 0) : null; }
function lclock(){
  const d = new Date(), now = d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds(), t = hms(lt0);
  if (t == null) return "";
  const s = (now - t + 86400) % 86400; return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
}
const LPH = {prompt: "📥 læser prompten", think: "💭 tænker", say: "✍️ skriver", tool: "🔧 bruger et værktøj", wait: "⚙️ kører værktøj", idle: "⏳ venter"};
// "📥 læser prompten", and for a subagent "📥 BitCruncher læser prompten": the same name as on its rows in the log. Between
// two of its calls its tools run, and it is still the one at work.
function phaseText(ph){
  const t = LPH[ph] || LPH.idle, i = t.indexOf(" "), a = lagent || (ph === "wait" && agentAt(lagentWas) ? lagentWas : "");
  return a ? t.slice(0, i + 1) + agentName(a) + t.slice(i) : t;
}
function lnow(){
  const run = !!(state && state.running), ph = run ? lphase : "stop", e = $("#lph");
  e.className = "ph " + ph + (run && ph !== "idle" ? " run" : "");
  e.textContent = run ? phaseText(lphase) : state && state.finished ? "🏁 færdigt" : "⏹ stoppet";
  const tn = lturn && lturn.isConnected ? lturn.parentElement : null;
  $("#lnt").innerHTML = tn ? `🤖 <b>#${tn.dataset.n}</b>` + (tn.dataset.tools > 0 ? ` · 🔧 ${tn.dataset.tools}` : "") : "";
  $("#lel").innerHTML = run && lt0 && lphase !== "idle" ? `⏱ <b>${lclock()}</b>` : "";
  const c = lstat.ctx;
  $("#lctx").title = c ? `kontekst ${c[1]}k af ${c[2]}k` + (lstat.tps ? ` · ${lstat.tps} tok/s` : "") : "";
  $("#lctx").innerHTML = run && c ? `<span class="bar ${+c[3] >= 85 ? "max" : +c[3] >= 70 ? "hi" : ""}"><i style="width:${Math.min(100, +c[3])}%"></i></span>kontekst ${c[3]}%` : "";
  agentJobs();
  const on = document.querySelector("#lact .turn.on .el"); if (on) on.textContent = run ? "⏱ " + lclock() : "";
}
setInterval(() => { if (pane === "live") lnow(); }, 1000);
let hsub = "";
function hlog(){   // what the orchestrator itself is doing, from its newest log lines: [phase, label, tip, text]
  let gate = "";   // the newest result while a milestone's tests run again after its documentation
  for (let i = logLines.length - 1; i >= 0 && i > logLines.length - 200; i--) {
    const l = logLines[i];
    if (/worker arbejder \.\.\./.test(l)) continue;   // heartbeats say nothing about what it is doing
    const g = l.match(/^\[[\d:]+\]\s+gate (M\d+\.T\d+): (bestået|FEJLEDE)/);
    if (g) { gate = gate || `Senest: ${g[1]} ${g[2].toLowerCase()}`; continue; }
    if (/kører milepælens gate igen/.test(l)) {
      const t0 = hms(l), d = new Date(), el = (d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds() - t0 + 86400) % 86400;
      return ["test", `🧪 tester milepælen · ⏱ ${mmss(el)}`, "Milepælens tests køres igen, efter at dokumentationen er skrevet", gate || "Kører milepælens tests igen"]; }
    if (/milepælens gate er stadig grøn|milepæl dokumenteret/.test(l)) return null;
    if (/Giver workeren karakter/.test(l)) return ["plan", "⭐ bedømmer workeren", "", "Giver workeren karakter for milepælen"];
    if (/⇄ testen (bestod|fejlede|afbrudt)|▸ |» |▶ |modelkald|✔ .* bestået/.test(l)) return null;
    if (/⇄ worker bad om testkørsel/.test(l)) return ["test", "🧪 tester uden sandkasse", l.replace(/^\[[\d:]+\]\s*⇄\s*/, "")];
    if (/^\[[\d:]+\]\s+test: /.test(l)) return ["test", "🧪 kører testen", l.replace(/^\[[\d:]+\]\s+test:\s*/, "")];
    if (/Dokumenterer milepælen|Planlægger næste milepæl|review af|Milepæls-review/i.test(l)) return ["plan", "🧠 planlægger", l.replace(/^\[[\d:]+\]\s*/, "")];
  }
  return null;
}
function hlast(sel){   // newest non-empty line in a live box
  const rows = document.querySelectorAll(sel + " .lr:not(.blank) .tx");
  for (let i = rows.length - 1; i >= 0 && i > rows.length - 6; i--) { const t = rows[i].textContent.trim(); if (t) return t; }
  return "";
}
// What the worker is doing, in plain words, from its newest tool call.
const HDOC = /(^|[\\\/])(docs|findings)[\\\/]|\.(md|txt)$|HANDOVER|analyse/i, HTEST = /(^|[\\\/_])tests?([\\\/_.]|$)|_test\.|test_/i;
function hdoing(tag, txt){
  tag = (tag || "").toLowerCase(); const t = txt || "", re = reTool(tag, t);
  if (re) tag = re.tag;
  if (tag === "ghidra") return "Slår op i Ghidra";
  if (tag === "rea") return "Læser REA's overblik";
  if (tag === "read") return HDOC.test(t) ? "Læser projektinformation" : HTEST.test(t) ? "Læser testene" : "Læser kode";
  if (tag === "edit") return HDOC.test(t) ? "Dokumenterer fund" : HTEST.test(t) ? "Retter testene" : "Retter kode";
  if (tag === "write") return HDOC.test(t) ? "Skriver dokumentation" : HTEST.test(t) ? "Skriver tests" : "Skriver kode";
  if (/^(grep|glob|ls|list)$/.test(tag)) return "Leder rundt i projektet";
  if (/^(fetch|web)/.test(tag)) return "Slår noget op på nettet";
  if (/^(todo|task)$/.test(tag)) return "Holder styr på sin huskeliste";
  if (/^subagent/.test(tag)) return "Sender en subagent af sted";
  if (tag === "wait_agent" || tag === "venter") return "Holder pause og venter";
  if (/^job_/.test(tag)) return /output|status|wait/.test(tag) ? "Venter på et baggrundsjob" : "Styrer et baggrundsjob";
  if (/^(pwsh|powershell|bash|shell)$/.test(tag)) {
    if (/koer_test|bridge/i.test(t)) return "Beder om en testkørsel";
    if (/\buntil\b|Start-Sleep|\bsleep \d/i.test(t)) return "Venter på et baggrundsjob";
    if (/\bgit\b/i.test(t)) return "Kigger i git-historikken";
    if (/esphome/i.test(t)) return "Bygger firmware med ESPHome";
    if (/gradle/i.test(t)) return "Bygger appen";
    if (/pip install|npm (i|install)\b|venv/i.test(t)) return "Installerer værktøjer";
    if (/pytest|unittest|\btest|node --test/i.test(t)) return "Kører tests";
    if (/py_compile|--check|lint|ruff/i.test(t)) return "Tjekker koden for fejl";
    if (/Get-Content|Select-String|\bcat\b|\brg\b|grep|Get-ChildItem|\bls\b|dir\b/i.test(t)) return "Læser filer med PowerShell";
    return tag === "bash" ? "Kører en kommando" : "Bruger PowerShell";
  }
  return tag ? "Bruger " + tag : "Bruger et værktøj";
}
// A little humour under the status, like "noodling" in the Claude app. Changes every ~7 s.
const HWHIM = {
  think: ["funderer", "gruber", "spekulerer", "tænker så det knager", "kløer sig i nakken", "vender den lige en gang til", "stirrer ud i luften",
    "lægger hovedet i blød", "filosoferer", "tygger på det", "sover lige på det", "spørger gummiandem", "tæller på fingrene", "lytter til hjernecellerne",
    "kigger op i loftet", "regner baglæns", "grubler over livet", "lader tankerne vandre", "hører de små grå arbejde", "stryger sig over skægget"],
  prompt: ["bladrer", "sluger teksten", "læser med lup", "tager briller på", "skimmer", "suger til sig", "læser det med småt", "slikker på fingeren og bladrer",
    "pudser brillerne", "læser højt for sig selv", "finder læselampen frem", "sætter sig godt til rette"],
  say: ["formulerer", "finpudser", "sætter ord sammen", "skriver med sirlig hånd", "spidser blyanten", "dypper pennen", "sletter og skriver igen",
    "leder efter det rigtige ord", "skriver på skrivemaskinen", "slår op i ordbogen", "retter stavefejl"],
  tool: ["fifler", "pusler", "roder rundt", "skruer lidt", "klodser", "nørder", "piller ved det", "hamrer løs", "lodder", "strammer bolte", "smører tandhjul",
    "trykker på knapper", "drejer på potentiometeret", "måler med multimeteret", "skifter en sikring", "leder efter den 10'er nøgle", "finder gaffatapen frem",
    "slår på maskinen", "skruer bagbeklædningen af", "vikler kabler ud", "blæser støv af printet", "tjekker loddeklatter", "puster i patronen",
    "bytter om på ledningerne", "spoler kassettebåndet tilbage", "justerer antennen", "prøver at slukke og tænde", "taster løs", "vrider knapper",
    "rager i skuffen med stumper", "slår op i manualen", "bander stille"],
  test: ["krydser fingre", "holder vejret", "venter spændt", "bider negle", "tæller til ti", "beder en stille bøn", "kigger væk", "trommer med fingrene",
    "holder øje med dioderne", "lytter efter mærkelige lyde", "lukker øjnene", "banker under bordet", "tjekker om det ryger", "håber på det bedste"],
  plan: ["tegner på en serviet", "brygger planer", "lægger kabale", "flytter post-its", "sætter kaffe over", "ruller tegningerne ud", "sliber blyanten",
    "tegner diagrammer", "laver en huskeseddel", "skriver på tavlen", "kigger i krystalkuglen", "læser kaffegrums"],
  idle: ["trækker vejret", "strækker sig", "henter kaffe", "samler tankerne", "ryster benene", "kigger ud ad vinduet", "fløjter lidt", "smører en mad"]
};
let hwKey = "", hwWord = "", hwAt = 0;
function hwhim(ph){
  const pool = HWHIM[ph === "wait" ? "tool" : ph]; if (!pool) return "";
  const now = Date.now();
  if (ph !== hwKey || now - hwAt > 7000) {
    let w; do { w = pool[Math.floor(Math.random() * pool.length)]; } while (pool.length > 1 && w === hwWord);
    hwKey = ph; hwWord = w; hwAt = now;
  }
  return hwWord + " …";
}
// Claude Code as worker does not run through the live proxy, so its newest step is read from the log.
function cstep(){
  for (let i = logLines.length - 1; i >= 0 && i > logLines.length - 400; i--) {
    const l = logLines[i];
    const m = l.match(/^\[(\d+):(\d+):(\d+)\]\s+(?:▸ ([^:]+)(?:: (.*))?$|▶ )/);
    if (!m) { if (/^=====|🟠 Claude Code: |✔ .* bestået|✘ /.test(l)) return null; continue; }   // null: the attempt is over
    const d = new Date(); let el = d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds() - (+m[1] * 3600 + +m[2] * 60 + +m[3]);
    if (el < -300) el += 86400;   // past midnight; a small minus is only two clocks that differ
    return {tag: (m[4] || "").trim(), txt: m[5] || "", el: Math.max(0, el)};
  }
  return null;
}
const HWAIT = /^(venter|wait_agent|job_output)$/;
function waitsFor(){   // what the worker waits for when it is not a test: a subagent that has not answered yet, or a job of its own
  const over = new Set();
  for (let i = logLines.length - 1; i >= 0 && i > logLines.length - 400; i--) {
    const l = logLines[i], m = l.match(/🧩 subagent (\S+) (startet|færdig)/);
    if (/^\[[\d:]+\]\s*▶ /.test(l)) break;
    if (m && m[2] === "færdig") over.add(m[1]);
    else if (m && !over.has(m[1])) return "Venter på sin subagent";
  }
  return "Venter på et baggrundsjob";
}
// The subagents as three small characters: in the bottom bar while they work, and on their rows in the log. Drawn here as
// pixels: a letter is a colour.
const CREW = [
  {name: "BitCruncher", c: "#7db7ff", px: ["...HHHHHH...", "..HHHHHHHH..", "..HSSSSSSH..", "..SSKSSKSS..", "..SSKSSKSS..", "..SSSSSSSS..", "...SSMMSS...",
    "..TTTTTTTT..", ".STTYTTYTTS.", ".S.TTTTTT.S.", "...PPPPPP...", "...PP..PP...", "..KKK..KKK.."],
   pal: {H: "#8a4b22", S: "#f2bd8c", K: "#1b1e24", M: "#c0504d", T: "#3f8cff", Y: "#ffd84d", P: "#5566aa"},
   say: {think: "indlæser næste bane", read: "loader en fil", find: "leder efter mønter", run: "trykker A+B", write: "bygger blokke", web: "warper ud på nettet", other: "er i gang", done: "1UP! Færdig"}},
  {name: "J-Rod", c: "#6fe08a", emoji: "👽",
   say: {think: "modtager signaler", read: "scanner jordboernes fil", find: "søger intelligent liv", run: "tænder traktorstrålen", write: "skriver til hjemplaneten", web: "aflytter jordens net", other: "undersøger", done: "Mission fuldført"}},
  {name: "Boo", c: "#cdb4ff", px: ["....LLLL....", "..LLLLLLLL..", ".LLLLLLLLLL.", ".LLWWLLWWLL.", ".LLWKLLWKLL.", ".LLWKLLWKLL.", ".LLLLLLLLLL.",
    ".LPLLKKLLPL.", ".LLLLKKLLLL.", ".LLLLLLLLLL.", ".LLLLLLLLLL.", ".LL.LLLL.LL.", ".L...LL...L."],
   pal: {L: "#cdb4ff", W: "#ffffff", K: "#1b1e24", P: "#ff9ec4"},
   say: {think: "svæver og tænker", read: "spøger i en fil", find: "kigger gennem vægge", run: "rasler med kæderne", write: "skriver med usynligt blæk", web: "hjemsøger nettet", other: "spøger", done: "Bøh! Færdig"}}];
const CREW_DO = [[/^(read|read_image)$/, "read"], [/^(grep|glob|ls|list)$/, "find"], [/^(pwsh|bash|powershell|shell)$/, "run"],
  [/^(write|edit|apply_patch)$/, "write"], [/^web/, "web"]];
const CREW_DONE_MS = 7000;
let crewOn = {}, crewHtml = "";   // subagent name -> {slot, title, what, tool, done}
// The run writes the character after the subagent's name: "agent-1/J-Rod". k is null in logs from before that.
function crewIs(name){
  const m = String(name).match(/^(.+)\/([^\/]+)$/), k = m ? CREW.findIndex(b => b.name === m[2]) : -1;
  return k < 0 ? {n: name, k: null} : {n: m[1], k};
}
const crewHat = level => Math.min(2.5 + (level - 1) * .8, 12);   // J-Rod's tinfoil hat grows with his level
function crewSvg(b, hat = 0){
  if (b.emoji) return `<svg viewBox="0 ${-hat} 12 ${13 + hat}" aria-hidden="true"><text x="6" y="11.2" font-size="11" text-anchor="middle" ` +
    `font-family="'Segoe UI Emoji','Apple Color Emoji','Noto Color Emoji',sans-serif">${b.emoji}</text>` + (hat ? `<g shape-rendering="auto">` +
    [["2,3 4.4,3.5 5.6,", "#aeb7c2"], ["4.4,3.5 7.2,3.5 5.6,", "#eef2f6"], ["7.2,3.5 10,3 5.6,", "#8b95a3"]].map(([p, f]) =>
      `<polygon points="${p}${(3 - hat).toFixed(2)}" fill="${f}"/>`).join("") +
    `<polygon points="1.2,3.1 4.4,2.7 7.2,3 10.8,2.8 10.2,4 6.8,4.3 4,4.1 1.7,4.2" fill="#cfd6de"/></g>` : "") + "</svg>";
  return `<svg viewBox="0 0 12 13" aria-hidden="true">` + b.px.map((r, y) => [...r].map((p, x) => p === "." ? "" :
    `<rect x="${x}" y="${y}" width="1.03" height="1.03" fill="${b.pal[p]}"/>`).join("")).join("") + "</svg>";
}
// The attempt is over, and its subagents with it. So is the scout when the run has told how it went: one that was stopped never says "færdig".
const CREW_END = /^=====|^\[[\d:]+\]\s*(▶ |worker brugte |worker stoppet |✔ .* bestået|🧩 (ingen oversigt |spejderen fejlede |spejderens oversigt er med ))/;
// Which character a subagent has is decided here alone, from each whole log line in turn, so the log and the bar agree.
let crewBusy = {}, crewWho = {};   // subagent name -> place in CREW: those at work now; the newest for every name
// The live file knows only the job ("spejder"), the log also the character ("spejder/Boo"): job -> its name in the log, in this attempt.
let crewJob = {};
const agentAt = job => crewJob[job] in crewBusy;   // is it at work now?
function agentName(job){ const b = CREW[crewWho[crewJob[job]]]; return b ? b.name : "subagent " + job; }
function agentJobs(){   // rows written before the log had told who it is
  document.querySelectorAll(".who[data-job]").forEach(e => { if (crewJob[e.dataset.job]) { e.textContent = agentName(e.dataset.job); e.removeAttribute("data-job"); } });
}
function crewNote(line){
  if (/^=====|^\[[\d:]+\]\s*▶ /.test(line)) crewJob = {};
  if (CREW_END.test(line)) { crewBusy = {}; return; }
  const m = line.match(/🧩 subagent (\S+) (startet|fortsætter|færdig|▸)/);
  if (!m) return;
  const said = crewIs(m[1]).k;
  crewJob[crewIs(m[1]).n] = m[1];
  if (said != null) crewWho[m[1]] = crewBusy[m[1]] = said;
  else if (!(m[1] in crewBusy)) {   // an older log: the first free one
    const free = CREW.map((_, i) => i).filter(i => !Object.values(crewBusy).includes(i)), was = crewWho[m[1]];
    const k = m[2] !== "startet" && free.includes(was) ? was : free[0];   // one that goes on is still the same
    if (k == null) { delete crewWho[m[1]]; return; }
    crewWho[m[1]] = crewBusy[m[1]] = k;
  }
  if (m[2] === "færdig") delete crewBusy[m[1]];
}
function crewRead(lines){   // the subagents at work, from the log; empty when the attempt is over
  let on = {};
  for (const l of lines) {
    if (CREW_END.test(l)) { on = {}; continue; }
    const m = l.match(/🧩 subagent (\S+) (startet|fortsætter|færdig|▸)(?::\s*|\s*)(.*)/);
    if (!m) continue;
    if (m[2] === "færdig") { delete on[m[1]]; continue; }
    const a = on[m[1]] = on[m[1]] || {title: "", what: "think", tool: "", slot: crewWho[m[1]]};
    if (m[2] === "startet") a.title = m[3];
    if (m[2] === "▸") { const t = m[3].split(":")[0].trim().toLowerCase();
      a.tool = m[3]; a.what = (CREW_DO.find(d => d[0].test(t)) || [0, "other"])[1]; }
  }
  return on;
}
function crewStep(on, now){   // one that just got done says so for a moment, unless a new one needs its character
  const next = {}, busy = Object.values(on).map(a => a.slot);
  for (const [n, a] of Object.entries(crewOn))
    if (!on[n] && !busy.includes(a.slot) && now - (a.done || now) < CREW_DONE_MS) next[n] = {...a, done: a.done || now};
  for (const [n, a] of Object.entries(on)) if (a.slot != null) next[n] = {...a, title: a.title || (crewOn[n] || {}).title || "", done: 0};
  return crewOn = next;
}
function crewDraw(){
  const e = $("#crew"), run = state && state.running;
  if (!run) crewOn = {};
  const l = run ? Object.entries(crewStep(crewRead(logLines), Date.now())).sort((a, b) => a[1].slot - b[1].slot) : [];
  const q = s => esc(s).replace(/"/g, "&quot;"), h = l.map(([n, a]) => { const b = CREW[a.slot];
    return `<button type="button" class="b${a.slot}${a.done ? " done" : ""}" style="--c:${b.c}" data-n="${q(n)}" title="${q(`${b.name} er subagent ${crewIs(n).n}${a.title ? ": " + a.title : ""}`)}">` +
      `${crewSvg(b, b.emoji && crewData ? Math.min(crewHat(crewData[a.slot].level), 4) : 0)}<span><b>${b.name}</b><i>${esc(b.say[a.done ? "done" : a.what])}</i></span></button>`; }).join("");
  if (h === crewHtml) return;
  crewHtml = e.innerHTML = h; e.hidden = !h;
  crewLoad();   // someone came, did something or left: the numbers may be new
  document.documentElement.style.setProperty("--fh", document.querySelector("footer").offsetHeight + "px");
  e.querySelectorAll("button").forEach(x => x.onclick = () => { const a = crewOn[x.dataset.n]; if (a) crewOpen(a.slot); });
}
// ---------------------------------------------------------------- 👾 Crew: the profiles, only for fun
let crewData = null, crewBusyLoad = false, crewHit = -1;
async function crewLoad(){
  if (crewBusyLoad) return;
  crewBusyLoad = true;
  try {
    const r = await fetch("/api/crew", {cache: "no-store"}), was = crewData;
    if (r.ok) { crewData = (await r.json()).crew;
      if (was) crewData.forEach((p, i) => { if (p.level > was[i].level) toast(`🎉 ${p.name} er steget til level ${p.level}: ${p.title}`); }); }
  } catch (e) {}
  crewBusyLoad = false;
  if (pane === "crew") crewPage();
}
function crewOpen(k){   // from a character in the bottom bar or the log
  crewHit = k; setTimeout(() => { crewHit = -1; if (pane === "crew") crewPage(); }, 3000);   // framed for a moment
  document.querySelector('nav button[data-p="crew"]').click();
  const c = $("#cw" + k); if (c) c.scrollIntoView({block: "start", behavior: "smooth"});
}
function crewAgo(at){   // "42 s", "5 min", "2 t 14 min", "3 dage" since an epoch time in seconds
  const n = Math.max(0, Math.floor(Date.now() / 1000 - at)), m = Math.floor(n / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
  return n < 60 ? `${n} s` : m < 60 ? `${m} min` : h < 24 ? `${h} t${m % 60 ? ` ${m % 60} min` : ""}` : d === 1 ? "1 dag" : `${d} dage`;
}
function crewSince(s, now){   // the small timer under the name: at work now, last called, or last used (older numbers have no call time)
  if (now) return `<div class="cwa on">🟢 På arbejde nu</div>`;
  const at = s.called || (s.last && s.last.at), what = s.called ? "Sidst kaldt" : "Sidst brugt";
  if (!at) return `<div class="cwa">⏱ Aldrig kaldt endnu</div>`;
  const when = new Date(at * 1000).toLocaleString("da-DK", {dateStyle: "medium", timeStyle: "short"});
  return `<div class="cwa" title="${esc(`${what} ${when}`)}">⏱ ${what} for <b>${crewAgo(at)}</b> siden</div>`;
}
function crewCard(p, k){
  const b = CREW[k], s = p.stats, num = n => Number(n || 0).toLocaleString("da-DK"), l = s.last;
  const now = Object.entries(crewOn).find(([, a]) => a.slot === k && !a.done), time = n => n < 60 ? `${n} s` : `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
  const nums = [[num(s.done), "løst"], [num(s.failed), "fejlet"], [num(s.caught), "gange taget på fersk gerning"], [s.fast == null ? "–" : time(s.fast), "hurtigste opgave"],
    [num(s.reads), "filer åbnet"], [num(s.searches), "søgninger"], [num(s.tokens), "tokens skrevet"], [num(s.night), "nattevagter"]];
  return `<section class="cwp b${k}${now ? " on" : ""}${crewHit === k ? " hit" : ""}" id="cw${k}" style="--c:${b.c}"><div class="cwf">${crewSvg(b, b.emoji ? crewHat(p.level) : 0)}</div>` +
    `<h3>${esc(p.name)}<small>Level ${p.level} · ${esc(p.title)}</small></h3>` + crewSince(s, now) +
    `<div class="cwt">Har været på arbejde <b>${num(s.started)}</b> ${s.started === 1 ? "gang" : "gange"}</div>` +
    `<div><div class="cwl"><i style="width:${Math.round(100 * (s.done - p.from) / (p.next - p.from))}%"></i></div><div class="cwx">${p.next - s.done === 1 ? "1 opgave" : `${num(p.next - s.done)} opgaver`} til level ${p.level + 1}</div></div>` +
    (now ? `<div class="cwn">🟢 <b>På arbejde nu:</b> ${esc(now[1].title || crewIs(now[0]).n)}${now[1].tool ? `<br>${esc(now[1].tool.slice(0, 120))}` : ""}</div>` : "") +
    `<q>${esc(p.motto)}</q><p>${esc(p.bio)}</p><dl>${p.facts.map(([a, t]) => `<dt>${esc(a)}</dt><dd>${esc(t)}</dd>`).join("")}</dl>` +
    `<div class="cws">${nums.map(([n, t]) => `<span><b>${n}</b>${t}</span>`).join("")}</div>` +
    `<div class="cwb">${p.badges.map(x => `<button type="button" class="${x.got ? "" : "no"}" title="${esc(x.how)}" data-how="${esc(`${x.icon} ${x.name}: ${x.how}${x.got ? " ✔" : ""}`)}"><i>${x.icon}</i>${esc(x.name)}</button>`).join("")}</div>` +
    (l ? `<div class="cwx">Seneste opgave: ${l.ok ? "✅" : "❌"} ${esc(l.title || "ukendt")}${l.project ? ` · ${esc(l.project)}` : ""} · ${new Date(l.at * 1000).toLocaleString("da-DK", {dateStyle: "medium", timeStyle: "short"})}</div>`
       : `<div class="cwx">Har ikke været på opgave endnu.</div>`) + "</section>";
}
let crewPageHtml = "";
const CREW_SW = {   // setting: [what the toast calls it, text when on, text when off]
  scout: ["🧩 Spejderen", "Til: en hjælper finder stederne i koden, før workeren går i gang. Workeren venter imens. Kun når workeren kører i skyen: med en lokal model sendes den ikke ud.", "Fra: workeren går i gang med det samme og finder selv stederne."],
  subagents: ["🤝 Subagenter", "Samme model: workeren må selv sende hjælpere ud, som læser og søger for den. Med en lokal worker deler de grafikkortet, og det gør den langsommere.",
    "Fra: workeren læser og søger selv alt.", "Sky: en lokal workers hjælpere læser og søger i skyen, op til 3 ad gangen, mens den selv arbejder videre. De filer, de læser, bliver sendt til skyen.",
    "Sky er valgt, men skyen er slået fra under ⚙, så hjælperne bruger workerens egen model."],
  auto_cause: ["🔎 Find årsagen af sig selv", "Til: er den samme del af testen fejlet 3 gange i træk, leder Claude efter årsagen, mens workeren arbejder videre. Sikre svar sendes til workeren, og du får besked om de usikre.", "Fra: Claude leder kun, når du trykker på knappen under Tip."]};
function crewSwDraw(){
  for (const b of $("#crewsw").children) {
    const k = b.dataset.sw, on = state ? state[k] : null, sky = k === "subagents" && on && state.subagents_sky;
    b.hidden = on == null; if (b.hidden) continue;
    if (k === "subagents") for (const x of b.querySelectorAll("[data-v]")) {
      const me = x.dataset.v === (on ? sky ? "cloud" : "1" : "0"); x.classList.toggle("on", me); x.setAttribute("aria-pressed", me);
    } else { b.classList.toggle("on", on); b.setAttribute("aria-checked", on); }
    const s = b.querySelector("small"), t = CREW_SW[k][sky ? sky === "off" ? 4 : 3 : on ? 1 : 2]; if (s.textContent !== t) s.textContent = t;
  }
}
$("#crewsw").addEventListener("click", async e => {
  const b = e.target.closest("[data-sw]"); if (!b) return;
  if (b.dataset.sw === "subagents") {
    const x = e.target.closest("[data-v]"); if (!x || x.classList.contains("on")) return;
    const v = x.dataset.v; x.disabled = true;
    if (await saveSwitch({subagents: v})) {
      if (state) { state.subagents = v !== "0"; state.subagents_sky = v === "cloud" ? "on" : null; }   // the server knows if the cloud is off
      crewSwDraw(); toast(`🤝 Subagenter: ${x.textContent}${state && state.running ? " fra næste forsøg eller opgave" : ""}`);
    }
    x.disabled = false; return;
  }
  const k = b.dataset.sw, on = !b.classList.contains("on");
  b.disabled = true;
  if (await saveSwitch({[k]: on ? "1" : "0"})) { if (state) state[k] = on; crewSwDraw(); toast(`${CREW_SW[k][0]} er slået ${on ? "til" : "fra"}${state && state.running ? " fra næste forsøg eller opgave" : ""}`); }
  b.disabled = false;
});
function crewPage(){
  crewSwDraw();
  const h = crewData ? crewData.map(crewCard).join("") : `<div class="sub">Henter profilerne …</div>`;
  if (h !== crewPageHtml) $("#crewp").innerHTML = crewPageHtml = h;
}
$("#crewp").addEventListener("click", e => { const b = e.target.closest("[data-how]"); if (b) toast(b.dataset.how); });
$("#log").addEventListener("click", e => { const c = e.target.closest(".cri"); if (c) { e.stopImmediatePropagation(); crewOpen(+c.dataset.k); } }, true);
setInterval(() => { if (pane === "crew") crewPage(); }, 1000);
crewLoad();
setInterval(() => { if (state) crewDraw(); }, 1000);
// Each drawing is on the page once; the log's rows only point to it, for there can be thousands of them.
document.body.insertAdjacentHTML("beforeend", `<svg width="0" height="0" style="position:absolute" aria-hidden="true">` + CREW.map((b, i) =>
  crewSvg(b).replace("<svg", `<symbol id="crew${i}"`).replace("</svg>", "</symbol>")).join("") + "</svg>");
const crewIcon = k => `<svg class="cri" data-k="${k}" viewBox="0 0 12 13" role="img" aria-label="${CREW[k].name}"><title>${CREW[k].name}</title><use href="#crew${k}"/></svg>`;
function hnow(){
  const s = state, card = $("#hnow"); if (!s || !card) return;
  const run = !!s.running, t = curTask(s), lg = run ? hlog() : null;
  let ph, label, act = "", actHtml = null, tip = "", fun = true, cs = null;
  if (s.question) { ph = "ask"; label = "❓ venter på dig"; act = $("#qtt") ? $("#qtt").textContent : ""; fun = false; }
  else if (!run && s.finished) { ph = "fin"; label = "🏁 færdigt"; act = "Planlæggeren vurderer, at målet er nået" + (s.finished.reason ? ": " + s.finished.reason : ""); tip = act; fun = false; }
  else if (!run) { ph = "stop"; label = "⏹ stoppet"; act = "Orchestratoren kører ikke · " + (s.stop_reason || "ingen årsag registreret"); fun = false; }
  else if (lphase === "idle" && !xpTest() && !lg && (s.run && s.run.worker === "claude" || t && t.claude) && (cs = cstep())) {
    ph = "tool"; label = "🟠 Claude arbejder"; tip = cs.txt;
    act = (cs.tag ? hdoing(cs.tag, cs.txt) : "Læser opgaven") + ` · ${ago(cs.el)} siden ${cs.tag ? "sidste skridt" : "start"}`;
  }
  else if (xpTest()) {   // the worker's or the orchestrator's own sandbox-less test: shown in the header, with elapsed time
    const xt = xpTest(), d = new Date(), now = d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds();
    let el = xt.t0 == null ? null : now - xt.t0; if (el != null && el < 0) el += 86400;
    ph = "test"; tip = xt.label; label = "🧪 Tester" + (el != null ? ` · ⏱ ${Math.floor(el / 60)}:${String(el % 60).padStart(2, "0")}` : "");
    act = /workeren venter/.test(xt.label) ? "Workeren venter på testen" : "Kører opgavens test";   // short: a phone cuts the rest
  }
  else if (xpDone()) { const r = xpDone(); ph = "test"; label = r.ok ? "✔ Test bestod" : "✘ Test fejlede"; act = "Test uden for sandkassen er slut"; }
  else if (lg && lphase === "idle") { [ph, label, tip] = lg; act = lg[3] || (ph === "test" ? "Tester uden for sandkassen" : "Planlægger næste skridt"); }
  else {
    ph = lphase; label = phaseText(lphase);
    const lt = [...document.querySelectorAll("#lact .k-tool .tx")].pop();
    if (lagent && ph !== "tool") act = agentName(lagent) + (ph === "say" ? " skriver sit svar" : " arbejder for workeren");
    else if (ph === "think") act = "Overvejer næste skridt";
    else if (ph === "say") act = "Skriver sit svar";
    else if (ph === "prompt") act = "Læser opgaven og samtalen indtil nu";
    else if (ph === "tool" || ph === "wait") { const tg = lt && lt.querySelector(".tag");
      act = hdoing(tg && tg.textContent.trim(), lt ? lt.textContent.replace(/\s+/g, " ").trim() : ""); }
    else { act = "Mellem to skridt"; tip = lastBeat().replace(/^\[[\d:]+\]\s*/, ""); }
    // The big card echoes the worker's latest tool call — the exact file or command, like the compact rows —
    // instead of a vague phrase. Drop the context badge; the ring already shows it. A wait says nothing there:
    // tell what it waits for, and nothing about it when it is over.
    const lw = lt && lt.querySelector(".tag");
    if (lw && HWAIT.test(lw.textContent.trim())) { if (ph === "tool" || ph === "wait") act = waitsFor(); }
    else if (lt) { const c = lt.cloneNode(true); c.querySelectorAll(".ctx").forEach(x => x.remove());
      actHtml = `<span class="k-tool">${c.innerHTML}</span>`; if (!tip) tip = lt.textContent.replace(/\s+/g, " ").trim(); }
  }
  card.className = ph;
  const e = $("#hph"); e.className = "hph" + (run && !["idle", "stop", "ask"].includes(ph) ? " run" : ""); e.textContent = hcap(label);
  const tn = run && lturn && lturn.isConnected ? lturn.parentElement : null;
  $("#hnt").innerHTML = tn && !lg ? `🤖 <b>#${tn.dataset.n}</b>` + (tn.dataset.tools > 0 ? ` · 🔧 ${tn.dataset.tools}` : "") : "";
  $("#hel").innerHTML = run && lt0 && lphase !== "idle" ? `⏱ <b>${lclock()}</b>` : "";
  const c = lstat.ctx;
  $("#hctx").innerHTML = run && c ? `<span class="bar ${+c[3] >= 85 ? "max" : +c[3] >= 70 ? "hi" : ""}"><i style="width:${Math.min(100, +c[3])}%"></i></span>kontekst ${c[3]}%` : "";
  $("#hctx").title = c ? `kontekst ${c[1]}k af ${c[2]}k` + (lstat.tps ? ` · ${lstat.tps} tok/s` : "") : "";
  { const g = $("#ctxg"), on = !!(run && c), p = on ? Math.min(100, +c[3]) : 0;   // context ring beside VRAM and GPU
    if (g) { g.classList.toggle("off", !on); g.classList.toggle("hi", on && p >= 70 && p < 85); g.classList.toggle("max", on && p >= 85);
      $("#ctxp").textContent = on ? Math.round(p) + "%" : "–";
      hset("ctx", p);
      g.title = on ? `Workerens kontekst: ${c[1]}k af ${c[2]}k tokens` + (lstat.tps ? ` · ${lstat.tps} tok/s` : "") : "Workerens kontekst (ingen model i gang)"; } }
  hplan(s, run);
  plannerNow(s.planner_busy);
  if (actHtml != null) $("#hact").innerHTML = actHtml; else $("#hact").textContent = hcap(act);
  $("#hdo").title = (t ? t.id + " " + (t.title || "") : hsub) + (tip ? "\n" + tip : "");
  const wh = $("#hwhim"); wh.textContent = fun ? hwhim(ph) : ""; wh.className = "hwhim" + (ph === "idle" ? " plain" : "");
  hwait(run && ph === "wait");
}
function mmss(s){ s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }
// The big button at the top of every tab: purple while the planner works, yellow while a reviewer does.
const RVB = {test: ["🧪", "TEST REVIEW"], report: ["📄", "RAPPORT REVIEW"], milestone: ["🔎", "MILEPÆL REVIEW"], fail: ["🩹", "FEJL REVIEW"], worker: ["⭐", "WORKER REVIEW"],
  guard: ["🛡️", "SNYDVAGT"], finish: ["🏁", "FÆRDIG-TJEK"], "": ["🔎", "REVIEW"]};
let plBtn = null, plBtnAt = 0;   // what the last poll said, and when the work started
function plannerNow(busy){
  const e = $("#plnow"), rv = !!busy && busy.kind === "review";
  if (busy !== plBtn) { plBtn = busy; plBtnAt = busy ? Date.now() - busy.seconds * 1000 : 0; }
  e.hidden = !busy; if (!busy) return;
  const k = revKind(busy), [icon, name] = rv ? RVB[k] : ["🧠", "PLANLÆGGER"], text = busy.text.replace(/^review \((.*?)\)?$/, "$1");
  e.className = rv ? "rv" : "";
  e.title = `${rv ? "En reviewer" : "Planlæggeren"} arbejder lige nu. Tryk for at se mere.`;
  e.innerHTML = `<i>${icon}</i><b>${name}</b><span>${k === "finish" ? "Holder målet op mod projektet" : esc(hcap(text))}</span><u>⏱ ${mmss((Date.now() - plBtnAt) / 1000)}</u>`;
}
function hwait(on){   // a bar that fills up while the worker waits on a tool with a known time limit
  const e = $("#hwt"); if (!e) return;
  const rows = on ? document.querySelectorAll("#lact .k-tool") : [], lt = rows.length ? rows[rows.length - 1] : null;
  const tot = lt ? +lt.dataset.wait || 0 : 0;
  if (!tot || lwait0 == null) { if (e.innerHTML) { e.innerHTML = ""; e.className = "hwt"; } return; }
  const d = new Date(), now = d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds();
  const el = (now - lwait0 + 86400) % 86400, p = Math.min(100, el / tot * 100), over = el > tot;
  if (!e.firstChild) e.innerHTML = `<span class="wb"><i></i></span><span class="wt"></span>`;
  e.className = "hwt" + (over ? " over" : "");
  e.querySelector("i").style.width = p.toFixed(1) + "%";
  e.querySelector(".wt").innerHTML = over ? `⏳ ${mmss(el)}<small>(over ${mmss(tot)}, afslutter)</small>`
    : `⏳ ${mmss(el)} / ${mmss(tot)}<small>venter højst ${tot >= 120 ? Math.round(tot / 60) + " min" : tot + " sek"}</small>`;
  e.title = "Værktøjet venter højst så længe. Er jobbet færdigt før, går workeren videre med det samme.";
}
setInterval(hnow, 1000);
// How long the worker's attempt may still take: in the header, so it is there on every tab. ×2 = the second attempt.
function clockLeft(s, at){ const c = s && s.clock; return !c ? null : Math.max(0, c.left - (c.paused ? 0 : (at - s.clockAt) / 1000)); }
function clockDraw(){
  const e = $("#atm"), c = state && state.clock, left = clockLeft(state, Date.now());
  e.hidden = left == null; if (left == null) return;
  e.textContent = `${c.paused ? "⏸" : "⏳"} ${mmss(left)}${c.n > 1 ? " ×" + c.n : ""}`;
  e.className = "pill" + (left <= 300 ? " out" : left <= 1200 ? " lo" : "");
  e.title = `Forsøg ${c.n}: ${mmss(left)} tilbage af ${c.limit} min.` + (c.paused ? " Uret står stille, mens testen gennemgås." : "") +
    " Når tiden er gået, stoppes workeren. Det, den har lavet, bliver liggende.";
}
$("#atm").onclick = () => toast($("#atm").title);
setInterval(clockDraw, 1000);
$("#plnow").onclick = async () => {
  const open = plBtn && {"færdig-tjek": finishOpen, "gennemgår ændringer": reviewOpen}[plBtn.text];
  if (open) {   // these two have a window of their own
    await pjLoad();
    const p = pjData && pjData.projects.find(x => x.current); if (p) return open(p.id, p.name);
  }
  pPick({k: "o"}); (PH ? phGo : dkGo)("plan");   // the words of the others are shown live on the Plan tab
};
// ---------------------------------------------------------------- project picker
let pjData = null;
const PJS = {run: ["🟢", "kører", "run"], ask: ["❓", "venter på dig", "ask"], stop: ["⏹", "stoppet", "off"], fin: ["🏁", "færdigt", "fin"]};
const FCV = {yes: ["✅", "Projektet er færdigt"], user: ["✅", "Færdigt, på nær det kun du kan gøre"], look: ["⚠", "Ser færdigt ud, men se på de gule punkter"], no: ["❌", "Projektet er ikke færdigt"]};
let pjArch = false;     // is the list of archived projects open? The list is drawn again every 5 s
async function pjLoad(){
  try { pjData = await (await fetch("/api/projects")).json(); } catch (e) { return; }
  const q = pjData.queue, ln = pjData.line || [];
  $("#pjq").textContent = q ? `⏳ ${q.name} starter efter ${q.after_name}` : ln.length ? `⏳ Kø: ${ln.map(x => x.name).join(" → ")}` : "";
  otherShow();
  if (!$("#pj").classList.contains("show")) return;
  $("#pjl").innerHTML = pjData.projects.map(p => {
    const fin = p.finish || {}, idle = p.status === "stop" && !p.queued && !p.line;
    const [ic, tx, cls] = p.status === "stop" && fin.finished ? PJS.fin : PJS[p.status] || PJS.stop;
    const st = p.pause ? (PH ? "⏹ stop" : "⏸ pause") + " efter opgaven" : tx;
    const btns = [];
    // Changed outside the orchestrator since the last run: only "Review og vis" can be pressed until the plan is reviewed
    const o = p.outside, lock = !!o && o.status !== "done", off = lock ? ` disabled title="Projektet er ændret uden om orkestratoren. Tryk Review og vis først"` : "";
    if (o) btns.push(`<button class="rv" data-a="review">${o.status === "working" ? "⏳ Review i gang …" : o.status === "done" ? "🔍 Se review" : "🔍 Review og vis"}</button>`);
    if (!p.current) btns.push(`<button data-a="select"${off}>👁 Vis</button>`);
    const runs = pjData.projects.find(x => x.status !== "stop"), busy = !!runs;
    if (p.status === "stop" && !p.queued && !p.line) btns.push(busy ? `<button disabled title="Kun ét projekt kan køre ad gangen">🔒 ${esc(runs.name)} kører</button>`
                                                                    : `<button class="go" data-a="start"${off}>▶ Start</button>`);
    if (idle && (fin.finished || p.all_done || fin.check)) btns.push(`<button class="rv" data-a="finish">${fin.check === "working" ? "⏳ Færdig-tjek i gang …" : fin.check ? "🏁 Se færdig-tjek" : "🏁 Færdig-tjek"}</button>`);
    if (idle && busy && !fin.finished) btns.push(`<button data-a="lineadd"${off || ` title="Starter af sig selv, når det kørende projekt stopper"`}>➕ Kø</button>`);
    if (p.line > 1) btns.push(`<button data-a="lineup" title="Tidligere i køen">⬆</button>`);
    if (p.line) btns.push(`<button data-a="linerm">✕ Ud af køen</button>`);
    if (p.queued) btns.push(`<button data-a="uncue">✕ Fortryd kø</button>`);
    if (p.status !== "stop") btns.push(p.pause ? `<button data-a="unpause">▶ Fortryd ${PH ? "stop" : "pause"}</button>`
                                               : `<button class="pz" data-a="pause">${PH ? "⏹ Stop" : "⏸ Pause"}</button>`);
    if (idle) btns.push(`<button class="ar" data-a="archive" title="Læg projektet væk. Filer og karakterer bevares, og det kan hentes frem igen">📦 Arkivér</button>`,
      `<button class="rm" data-a="remove" title="Fjern projektet helt fra listen, eller slet det">🗑 Slet</button>`);
    return `<div class="pjr${p.current ? " cur" : ""}" data-id="${p.id}" data-name="${esc(p.name)}">
      <div class="t"><span class="n">${esc(p.name)}</span><span class="pill ${cls}">${ic} ${st}</span></div>
      <div class="m">${esc(p.ms)}${p.all_done && p.status === "stop" && !fin.finished ? " · ✅ milepæl færdig" : ""}${p.queued ? " · ⏳ i kø" : ""}${p.line ? ` · ⏳ nr. ${p.line} i køen` : ""}</div>
      <div class="s">${esc(p.title)}</div>
      <div class="s">Sidst aktiv: ${esc(p.last || "ukendt")}</div>
      ${FCV[fin.check] ? `<div class="s">${FCV[fin.check].join(" ")}</div>` : ""}
      ${o ? `<div class="o${lock ? "" : " ok"}">${lock ? "⚠" : "✅ Reviewet:"} Ændret uden om orkestratoren siden sidste kørsel${outCount(o.commits, o.files)}</div>` : ""}
      <div class="b">${btns.join("")}</div></div>`;
  }).join("") || "Ingen projekter.";
  const ar = pjData.archived || [];
  if (ar.length) $("#pjl").insertAdjacentHTML("beforeend", `<details class="pja"${pjArch ? " open" : ""}><summary>📦 Arkiverede (${ar.length})</summary>` + ar.map(p =>
    `<div class="pjr" data-id="${p.id}" data-name="${esc(p.name)}"><div class="t"><span class="n">${esc(p.name)}</span></div>
      <div class="s">${cnt(p.milestones, "milepæl", "milepæle")} færdige · arkiveret ${esc(p.ago)}</div>
      <div class="b"><button data-a="unarchive">↩ Hent frem</button><button class="rm" data-a="remove" style="margin-left:auto">🗑 Slet</button></div></div>`).join("") + `</details>`);
  const ad = $("#pjl .pja"); if (ad) ad.ontoggle = () => { pjArch = ad.open; };
}
// Another project than the one shown here is running or waiting for an answer: say so, one tap shows it.
// (Which project a browser shows is its own choice, so a run started elsewhere does not switch it.)
function otherShow(){
  const o = pjData.projects.filter(p => !p.current && p.status !== "stop");
  const p = o.find(x => x.status === "ask") || (pjData.projects.some(x => x.current && x.status !== "stop") ? null : o[0]);
  const e = $("#other"); e.classList.toggle("show", !!p);
  if (!p) return;
  e.classList.toggle("ask", p.status === "ask"); e.dataset.id = p.id;
  e.querySelector("span").textContent = p.status === "ask" ? `❓ ${p.name} venter på dit svar` : `🟢 ${p.name} kører`;
}
$("#other").addEventListener("click", async () => {
  try { await post("/api/select", {id: $("#other").dataset.id}); location.reload(); } catch (e) { toast("Fejl: " + e.message); }
});
function pjOpen(on){ $("#pj").classList.toggle("show", on); $("#pjback").classList.toggle("show", on); if (on) pjLoad(); }
$("#pjbtn").addEventListener("click", () => pjOpen(true));
$("#pjx").addEventListener("click", () => pjOpen(false));
$("#pjback").addEventListener("click", () => pjOpen(false));
$("#pjl").addEventListener("click", async ev => {
  const b = ev.target.closest("button"), row = ev.target.closest(".pjr"); if (!b || !row) return;
  const id = row.dataset.id, name = row.dataset.name, a = b.dataset.a;
  b.disabled = true;
  try {
    if (a === "select") { await post("/api/select", {id}); location.reload(); return; }
    if (a === "review") { await reviewAndShow(id, name); return; }
    if (a === "pause") { await post("/api/project-pause", {id}); toast(`${name} stopper, når opgaven er færdig`); }
    if (a === "unpause") { await post("/api/project-pause", {id, cancel: true}); toast("Pausen er fortrudt"); }
    if (a === "uncue") { await post("/api/start-cancel", {}); toast("Køen er fortrudt"); }
    if (a === "lineadd") { await post("/api/line", {id, action: "add"}); toast(`⏳ ${name} starter af sig selv, når det kørende projekt stopper`); }
    if (a === "linerm") { await post("/api/line", {id, action: "remove"}); toast(`${name} er taget ud af køen`); }
    if (a === "lineup") { await post("/api/line", {id, action: "up"}); }
    if (a === "remove") { await removeProject(id, name); }
    if (a === "finish") { await finishOpen(id, name); }
    if (a === "archive") { await archiveProject(id, name); return; }
    if (a === "unarchive") { await post("/api/project-archive", {id, on: false}); toast(`↩ ${name} er på listen igen`); }
    if (a === "start" && !await startAndShow(id, name)) { b.disabled = false; return; }
  } catch (e) { toast("Fejl: " + e.message); }
  b.disabled = false; pjLoad();
});
async function archiveProject(id, name){
  await post("/api/project-archive", {id, on: true});
  toast(`📦 ${name} er arkiveret. Du finder det nederst i projektlisten`);
  if (id === PAGE_PID) setTimeout(() => location.reload(), 1200); else pjLoad();
}
async function startAndShow(id, name, again){
  const r = await startProject(id, name, again);
  if (!r) return false;
  if (r.queued) toast(`⏳ ${name} starter, når ${r.after} har holdt pause`);
  else { toast(`▶ ${name} startes i et nyt vindue på pc'en`); await post("/api/select", {id}); setTimeout(() => location.reload(), 2500); }
  return true;
}
// ---------------------------------------------------------------- 🔍 review before start
// The project was changed outside the orchestrator since its last run: the planner compares the open tasks and
// the milestones with those changes, and the server lets the project start when that is done.
const outCount = (c, f) => { const l = [c ? cnt(c, "commit", "commits") : "", f ? cnt(f, "fil, der ikke er committet", "filer, der ikke er committet") : ""].filter(Boolean); return l.length ? ": " + l.join(" og ") : ""; };
async function reviewAndShow(id, name){
  const p = pjData.projects.find(x => x.id === id);
  if (!p || !p.outside || !["working", "done"].includes(p.outside.status)) await post("/api/project-review", {id});
  if (id !== PAGE_PID) {      // show the project, and the review on top of it
    sessionStorage.setItem("orchReview", JSON.stringify([id, name]));
    await post("/api/select", {id}); location.reload(); return;
  }
  reviewOpen(id, name);
}
let orvT = null;
const ORV = {ok: ["✅ passer", 1], adjust: ["✏️ skal justeres"], done: ["☑️ måske allerede lavet"], drop: ["🚫 overflødig"], obsolete: ["🚫 passer ikke længere"], unknown: ["❔ ikke vurderet"]};
async function reviewOpen(id, name, d){
  clearTimeout(orvT); pjOpen(false);
  if (!d) {
    try { const r = await fetch("/api/project-review?id=" + encodeURIComponent(id), {cache: "no-store"}); d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
    catch (e) {
      if (gKind === "outrev") orvT = setTimeout(() => { if (gKind === "outrev") reviewOpen(id, name); }, 5000); else toast("Fejl: " + e.message);
      return;
    }
  }
  const r = d.review || {}, who = {claude: "Claude", deepseek: "DeepSeek", local: "Den lokale planlægger", nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go"}[r.planner] || "Planlæggeren";
  const v = x => { const [t, ok] = ORV[x] || ORV.unknown; return `<span class="v${ok ? " ok" : ""}">${t}</span>`; };
  const more = (n, l) => n > l.length ? `<div>… og ${n - l.length} mere</div>` : "";
  const changes = d.status ? `<details class="orvd"><summary>Ændret siden sidste kørsel${outCount(d.n_commits, d.n_files) || ": projektet står på en anden commit"}</summary>` +
    d.commits.map(c => `<div>${esc(c.hash)} ${esc(c.subject)}</div>`).join("") + more(d.n_commits, d.commits) + d.files.map(f => `<div>✎ ${esc(f)}</div>`).join("") + more(d.n_files, d.files) + `</details>` : "";
  const again = gOpt("again", "🔁", "Kør reviewet igen", "Planlæggeren læser ændringerne og opgaverne på ny");
  let h;
  if (!d.status) h = `<div class="gnote">Der er ikke ændret noget uden om orkestratoren siden sidste kørsel.</div>` + gOpt("start", "▶", "Start", "Projektet kan startes");
  else if (d.status === "working") h = `<div class="orvw"><span class="spin"></span><span>${esc(who)} sammenligner opgaverne og milepælene med ændringerne …</span></div>` + changes +
    `<div class="gnote">Du kan lukke vinduet imens. Resultatet ligger under projektet i listen.</div>`;
  else if (d.status === "needed") h = `<div class="gnote">Projektet er ændret uden om orkestratoren siden sidste kørsel. Opgaverne og milepælene skal gennemgås, før det kan startes.</div>` + changes +
    gOpt("again", "🔍", "Start reviewet", "Planlæggeren sammenligner planen med ændringerne");
  else if (d.status === "error") h = `<div class="gnote">⚠ ${esc(who)} kunne ikke lave reviewet: ${esc(r.error || "")}</div>` + changes +
    gOpt("again", "🔁", "Prøv igen", "Bliver det ved, så vælg en anden planlægger under ⚙");
  else {
    const fix = r.tasks.filter(t => t.note && ["adjust", "done", "drop"].includes(t.verdict)).length;
    h = `<div class="orv">${esc(r.summary)}</div>` + changes +
      (r.milestone ? `<div class="orv">${v(r.milestone.verdict)}<b>🏁 Milepælen</b>${r.milestone.note ? `<small>${esc(r.milestone.note)}</small>` : ""}</div>` : "") +
      r.tasks.map(t => `<div class="orv">${v(t.verdict)}<b>${esc(t.id)}</b> ${esc(t.title)}${t.note ? `<small>${esc(t.note)}</small>` : ""}</div>`).join("") +
      r.earlier.map(x => `<div class="orv"><b>⚠ ${esc(x.milestone)}</b><small>${esc(x.problem)}</small></div>`).join("") +
      (fix ? gOpt("tips", "📝", r.tips_sent ? "Workeren får rettelserne med" : "Giv rettelserne videre til workeren", r.tips_sent ? "De ligger som tips på opgaverne" : `${cnt(fix, "opgave får", "opgaver får")} reviewets besked med, når den køres. Planen ændres ikke`, !!r.tips_sent) : "") +
      gOpt("start", "▶", "Start", "Reviewet er færdigt, så projektet kan startes") + again;
  }
  const body = $("#gbody"), keep = gKind === "outrev" && body.querySelector("details[open]");
  openG("outrev", `🔍 Review: ${name}`, h);
  if (keep && body.querySelector("details")) body.querySelector("details").open = true;
  body.querySelectorAll(".gopt").forEach(b => b.onclick = async () => {
    body.querySelectorAll(".gopt").forEach(x => x.disabled = true);
    try {
      if (b.dataset.r === "start") { if (await startAndShow(id, name)) closeG(); else if (gKind === null) reviewOpen(id, name); return; }
      const n = await post("/api/project-review", b.dataset.r === "tips" ? {id, tips: true} : {id});
      if (gKind === "outrev") reviewOpen(id, name, n);
    } catch (e) { toast("Fejl: " + e.message); if (gKind === "outrev") reviewOpen(id, name); }
  });
  if (d.status === "working") orvT = setTimeout(() => { if (gKind === "outrev") reviewOpen(id, name); }, 2500);
}
// ---------------------------------------------------------------- 🏁 is the project finished?
// The planner's own word, and the check: facts, the newest milestone's test, and one model that holds the goal up against them.
let fcT = null;
const FCI = {ok: "✅", warn: "⚠", bad: "❌", info: "ℹ️", met: "✅", missing: "❌", user: "👤", unsure: "❔"};
const FCS = {met: "", missing: "mangler", user: "kun du kan gøre det", unsure: "kan ikke afgøres"};
const FCW = {claude: "Claude", deepseek: "DeepSeek", local: "Den lokale planlægger", nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go"};
const fcRow = (ic, text, more = "") => `<div class="fcr"><i>${ic}</i><div>${text}${more}</div></div>`;
const fcMin = s => s == null ? "" : s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`;
function finishTest(t){
  if (!t) return "";
  if (t.status === "none") return fcRow("⚠", "Projektet har ingen bestået test at køre");
  const out = `<details><summary>Se kommando og output</summary><pre>${esc(t.command || "")}\n\n${esc(t.out || "(intet output)")}</pre></details>` +
    (t.changed && t.changed.length ? `<small>Testen skrev i ${cnt(t.changed.length, "fil", "filer")}: ${t.changed.map(esc).join(", ")}</small>` : "");
  return fcRow({ok: "✅", failed: "❌"}[t.status] || "⏹", `Den afsluttende test (M${+t.number}) ${{ok: "bestod", failed: "fejlede"}[t.status] || "blev stoppet"}${t.seconds != null ? ` · ${fcMin(t.seconds)}` : ""}`, out);
}
function finishHtml(d){
  const c = d.check, f = d.finished, busy = c && c.status === "working";
  let h = f ? `<div class="gnote">🏁 ${esc(FCW[f.planner] || "Planlæggeren")} vurderede d. ${new Date(f.at * 1000).toLocaleDateString("da-DK", {day: "numeric", month: "long"})}, at målet er nået${f.reason ? ":" : ". Begrundelsen blev ikke gemt dengang."}</div>` +
    (f.reason ? `<div class="orv">${esc(f.reason)}</div>` : "") : "";
  if (busy) h += `<div class="orvw"><span class="spin"></span><span>${{facts: "Samler fakta …", test: "Kører den afsluttende test", judge: "En AI holder målet op mod projektet"}[c.step] || "Arbejder"}` +
    `${c.step === "facts" ? "" : ` · ${fcMin(Math.max(0, c.now - ((c.step === "test" ? c.test_at : c.judge_at) || c.started)))}`}</span></div>` +
    `<div class="gnote">${c.step === "test" ? `<code>${esc(c.testing || "")}</code><br>` : ""}Du kan lukke vinduet imens. Resultatet ligger under projektet i listen.</div>`;
  else if (c && c.status === "error") h += `<div class="gnote">⚠ ${esc(c.error || "Tjekket gik galt")}</div>`;
  else if (c && c.status === "stopped") h += `<div class="gnote">⏹ Det sidste tjek blev stoppet, før det var færdigt.</div>`;
  if (c && c.status === "done") {
    const [ic, tx] = FCV[c.verdict] || FCV.look;
    h += `<div class="fcv ${esc(c.verdict || "")}"><b>${ic} ${tx}</b>${c.summary ? `<p>${esc(c.summary)}</p>` : ""}</div>` +
      (c.stale ? `<div class="gnote">⚠ Projektet er ændret siden tjekket, så det kan være forældet.</div>` : "");
  }
  if (c && c.facts) h += `<div class="fch">Fakta</div>` + finishTest(c.test) + c.facts.map(r => fcRow(FCI[r.level] || "", esc(r.text),
    r.items.length ? `<details><summary>Se ${r.items.length > 1 ? "listen" : "mere"}</summary>${r.items.map(x => `<div>${esc(x)}</div>`).join("")}</details>` : "")).join("");
  if (c && c.points) h += `<div class="fch">Målet, vurderet af ${esc(c.by || "en AI")}. Det er et skøn, for den har ikke læst koden</div>` + c.points.map((p, i) =>
    fcRow(FCI[p.status] || "", `<b>${esc(p.point)}</b>${FCS[p.status] ? ` · ${FCS[p.status]}` : ""}`, (p.note ? `<small>${esc(p.note)}</small>` : "") +
      (p.wish ? `<button data-fw="${i}"${p.wished ? " disabled" : ""} title="${esc(p.wish).replace(/"/g, "&quot;")}">${p.wished ? "✔ Er et ønske" : "💡 Lav til ønske"}</button>` : ""))).join("");
  else if (c && c.judge_error) h += `<div class="fch">Målet</div>` + fcRow("⚠", "Ingen AI har holdt målet op mod projektet", `<small>${esc(c.judge_error)}</small>`);
  h += `<div style="height:12px"></div>`;
  if (busy) return h + gOpt("stop", "⏹", "Stop tjekket", "Der bliver ikke ændret noget");
  if (d.running) return h + `<div class="gnote">Projektet kører. Tjekket kan laves, når det er stoppet.</div>`;
  return h + (c && c.judge_error && d.judge_only ? gOpt("judge", "🔁", "Prøv AI-vurderingen igen", "Testen køres ikke igen") : "") +
    gOpt("start", "🏁", c ? "Kør færdig-tjekket igen" : "Kør færdig-tjek", (d.test ? `Kører <code>${esc(d.test)}</code>, samler fakta` : "Samler fakta") + ", og en AI holder målet op mod projektet") +
    gOpt("wish", "💡", "Skriv et nyt ønske", "Så er der noget at lave igen, og projektet kan startes") +
    gOpt("archive", "📦", "Arkivér projektet", "Det forsvinder fra listen. Filer og karakterer bevares, og det kan hentes frem igen") +
    (f ? gOpt("again", "▶", "Planlæg alligevel", "Planlæggeren bliver spurgt igen. Er der ikke kommet noget nyt, siger den nok det samme") : "");
}
async function finishOpen(id, name, d){
  clearTimeout(fcT); pjOpen(false);
  const again = ms => { fcT = setTimeout(() => { if (gKind === "finish") finishOpen(id, name); }, ms); };
  if (!d) {
    try { const r = await fetch("/api/project-finish?id=" + encodeURIComponent(id), {cache: "no-store"}); d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
    catch (e) { if (gKind === "finish") again(5000); else toast("Fejl: " + e.message); return; }
  }
  const body = $("#gbody"), top = body.scrollTop, same = gKind === "finish", open = same ? [...body.querySelectorAll("details")].map(x => x.open) : [];
  openG("finish", `🏁 Er ${name} færdigt?`, finishHtml(d));
  if (same) { body.querySelectorAll("details").forEach((x, i) => { if (open[i]) x.open = true; }); body.scrollTop = top; }
  const act = async f => {
    body.querySelectorAll("button").forEach(x => x.disabled = true);
    try { const n = await f(); if (n && gKind === "finish") finishOpen(id, name, n); }
    catch (e) { toast("Fejl: " + e.message); if (gKind === "finish") finishOpen(id, name); }
  };
  body.querySelectorAll("[data-fw]").forEach(b => b.onclick = () => act(async () => {
    const n = await post("/api/project-finish", {id, action: "wish", point: +b.dataset.fw}); toast("💡 Ønsket er gemt og kommer med, når projektet startes"); return n; }));
  body.querySelectorAll(".gopt").forEach(b => b.onclick = () => act(async () => {
    const k = b.dataset.r;
    if (k === "archive") { await archiveProject(id, name); closeG(); return null; }
    if (k === "again") { if (await startAndShow(id, name, true)) closeG(); else if (gKind === null) finishOpen(id, name); return null; }
    if (k === "wish") {
      if (id === PAGE_PID && state) { $("#wishb").click(); return null; }
      sessionStorage.setItem("orchWish", "1"); await post("/api/select", {id}); location.reload(); return null;
    }
    return post("/api/project-finish", {id, action: k});
  }));
  if (d.check && d.check.status === "working") again(2500);
}
setInterval(() => { if (!document.hidden) pjLoad(); }, 5000);
pjLoad();
// Choices where the first press only arms a button and the second one does it
function armGopts(ask, run){
  let armed = null, at = 0;
  $("#gbody").querySelectorAll(".gopt").forEach(b => { const label = b.querySelector("b"), txt = label.textContent; b.onclick = async () => {
    if (armed !== b) {
      $("#gbody").querySelectorAll(".gopt.armed").forEach(x => { x.classList.remove("armed"); x.querySelector("b").textContent = x.dataset.txt; });
      armed = b; at = Date.now(); b.dataset.txt = txt; b.classList.add("armed"); label.textContent = ask(b); return;
    }
    if (Date.now() - at < 600) return;
    $("#gbody").querySelectorAll(".gopt").forEach(x => x.disabled = true);
    await run(b, label);
  }; });
}
const gOpt = (k, ic, b, sub, off) => `<button class="gopt" data-r="${k}"${off ? " disabled" : ""}><span class="gi">${ic}</span><span style="flex:1;min-width:0"><b>${b}</b><small>${sub}</small></span></button>`;
async function removeProject(id, name){
  const r = await fetch("/api/project-remove?id=" + encodeURIComponent(id), {cache: "no-store"}), d = await r.json();
  if (!r.ok) throw new Error(d.error || r.status);
  const mb = d.size / 1048576, size = mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : mb >= 1 ? Math.round(mb) + " MB" : "under 1 MB";
  const warn = [d.uncommitted ? `${cnt(d.uncommitted, "ændring", "ændringer")}, der ikke er committet` : "", d.unpushed ? `${cnt(d.unpushed, "commit", "commits")}, der ikke er pushet` : "",
    d.remote ? "" : "ingen kopi på GitHub eller et andet sted, som git kender"].filter(Boolean);
  pjOpen(false);
  openG("rmproj", `🗑 Slet ${name}`, `<div class="gnote">${esc(d.path)}<br>${d.more ? "Mindst " : ""}${cnt(d.files, "fil", "filer")}, ${size}</div>` +
    gOpt("0", "📋", "Fjern kun fra listen", "Alle filer bliver liggende, men projektets karakterer til modellerne tæller ikke længere med. Arkivér det i stedet, hvis de skal") +
    gOpt("1", "🗑", "Slet også mappen", d.why_not ? esc(d.why_not) + ", så den kan ikke slettes herfra" : "Hele mappen lægges i Papirkurven på pc'en, og derfra kan den gendannes", !!d.why_not) +
    (warn.length && !d.why_not ? `<div class="gnote">⚠ Mappen har ${warn.join(" og ")}.</div>` : ""));
  armGopts(b => b.dataset.r === "1" ? "⚠ Tryk igen for at slette mappen" : "Tryk igen for at fjerne fra listen", async (b, label) => {
    label.textContent = b.dataset.r === "1" ? "Flytter til Papirkurven …" : "Fjerner …";
    try {
      await post("/api/project-remove", {id, files: b.dataset.r === "1"});
      toast(b.dataset.r === "1" ? `🗑 ${name} ligger i Papirkurven` : `${name} er fjernet fra listen`);
      closeG(); if (id === PAGE_PID) setTimeout(() => location.reload(), 1200); else pjOpen(true);
    } catch (e) { closeG(); toast("Fejl: " + e.message); }
  });
}
// ---------------------------------------------------------------- ➕ add a project: a folder on the PC or a GitHub repository
let addT = null, addRoot = "", addNr = 0;      // addNr: a slow answer must not draw over what the sheet shows now
const addGoals = {};                           // what was typed per folder, kept when the sheet is closed
const addDraw = html => { clearTimeout(addT); $("#gbody").innerHTML = `<div class="rev">${html}<div class="rerr" id="aperr"></div></div>`; $("#gbody").scrollTop = 0; return ++addNr; };
const addOn = nr => gKind === "addp" && nr === addNr;
const addErr = e => { const x = $("#aperr"); if (x) x.textContent = "✘ " + e.message; };
const addBack = () => `<button type="button" id="apback">‹ Tilbage</button>`;
async function addGet(path){ const r = await fetch(path, {cache: "no-store"}), d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); return d; }
async function addOpen(){
  pjOpen(false); openG("addp", "➕ Tilføj projekt", ""); const nr = addDraw(`<div class="gnote">Henter …</div>`);
  let d; try { d = await addGet("/api/project-add"); } catch (e) { if (addOn(nr)) addErr(e); return; }
  if (!addOn(nr)) return;
  try { addRoot = localStorage.orchAddRoot || d.root; } catch (e) { addRoot = d.root; }
  if (d.job.state === "working") addClone(d.job); else addMenu(d.root);
}
function addMenu(root){
  addDraw(gOpt("dir", "📁", "Fra computeren", "Find projektets mappe på pc'en") + `<div class="fb" id="apfb"></div>` +
    gOpt("gh", "🐙", "Fra din GitHub", "Vælg et af dine egne repositories, så hentes det til pc'en"));
  const [dir, gh] = $("#gbody").querySelectorAll(".gopt");
  dir.onclick = () => { $("#aperr").textContent = ""; fbOpen("#apfb", root, false, addCheck); };
  gh.onclick = addGithub;
}
async function addGithub(){
  const nr = addDraw(`<div class="gnote">Henter listen fra GitHub …</div>${addBack()}`);
  $("#apback").onclick = addOpen;
  let l; try { l = (await addGet("/api/project-add/github")).repos; } catch (e) { if (addOn(nr)) { $("#gbody .gnote").remove(); addErr(e); } return; }
  if (!addOn(nr)) return;
  addDraw(`${addBack()}<label for="apfind">Dine repositories (${l.length})</label><input type="text" id="apfind" placeholder="Søg …" spellcheck="false">
    <div id="aplist"></div><div class="gnote apath" id="apdest"></div><button type="button" id="aproot">📂 Hent til en anden mappe</button><div class="fb" id="apfb"></div>`);
  $("#apback").onclick = addOpen;
  const dest = () => { $("#apdest").textContent = `Hentes til sin egen mappe i ${addRoot}`; };
  const list = () => {
    const q = $("#apfind").value.trim().toLowerCase(), hit = l.filter(r => (r.repo + " " + r.text).toLowerCase().includes(q));
    $("#aplist").innerHTML = hit.map(r => `<button type="button" class="fbr apr" data-r="${esc(r.repo)}"${r.listed ? " disabled" : ""}><i>${r.private ? "🔒" : "🌐"}</i><span>${esc(r.repo.split("/")[1])}${r.archived ? " (arkiveret)" : ""}${r.text ? `<small>${esc(r.text)}</small>` : ""}</span>${r.listed ? "<em>på listen</em>" : r.path ? "<em>på pc'en</em>" : ""}</button>`).join("") || `<div class="gnote">Ingen repositories passer.</div>`;
    $("#aplist").querySelectorAll("button").forEach(b => b.onclick = async () => {
      const r = l.find(x => x.repo === b.dataset.r);
      if (r.path) return addCheck(r.path);
      $("#aplist").querySelectorAll("button").forEach(x => x.disabled = true); $("#aperr").textContent = "";
      const at = addNr;
      try { const d = await post("/api/project-add/clone", {repo: r.repo, root: addRoot}); if (addOn(at)) addClone(d.job); }
      catch (e) { if (addOn(at)) { list(); addErr(e); } }
    });
  };
  $("#apfind").oninput = list; dest(); list();
  $("#aproot").onclick = () => fbOpen("#apfb", addRoot, false, p => { addRoot = p; try { localStorage.orchAddRoot = p; } catch (e) {} dest(); });
}
function addClone(j){
  if (j.state === "done") return addCheck(j.path);
  if (j.state === "error") { addDraw(addBack()); $("#apback").onclick = addGithub; return addErr(new Error(j.message)); }
  const nr = addDraw(`<div class="rs">⏳ Henter ${esc(j.repo)} … ${j.pct ? j.pct + " %" : ""}</div><div class="gnote">Du kan lukke vinduet. Det hentes videre på pc'en, og du finder det igen under ➕ Tilføj projekt.</div>`);
  const next = async () => {
    let d; try { d = await addGet("/api/project-add"); } catch (e) { if (addOn(nr)) addT = setTimeout(next, 3000); return; }
    if (!addOn(nr)) return;
    if (d.job.state) addClone(d.job); else { addDraw(addBack()); $("#apback").onclick = addGithub; addErr(new Error("Websiden blev genstartet imens. Se på listen, om projektet nåede at blive hentet.")); }
  };
  addT = setTimeout(next, 1000);
}
async function addCheck(path){
  const nr = addDraw(`<div class="gnote">Undersøger mappen …</div>`);
  let d; try { d = await post("/api/project-add/check", {path}); }
  catch (e) { if (addOn(nr)) { addDraw(`<div class="gnote apath">${esc(path)}</div>${addBack()}`); $("#apback").onclick = addOpen; addErr(e); } return; }
  if (!addOn(nr)) return;
  if (d.listed) return addDone(d, "er allerede på listen");
  addDraw(`${addBack()}<div class="rs">📁 <b>${esc(d.name)}</b></div><div class="gnote apath">${esc(d.path)}${d.github ? ` · 🐙 ${esc(d.github)}` : ""}</div>` + (d.plan
    ? `<div class="gnote">Mappen har allerede en plan${d.milestones ? ` med ${cnt(d.milestones, "milepæl", "milepæle")}` : ""}. Projektet fortsætter, hvor det slap.</div>`
    : `<label for="apgoal">Hvad skal der laves i projektet?</label><textarea id="apgoal" rows="7" maxlength="100000" placeholder="Fx: Ret fejlene i søgningen, og lav en side med indstillinger. Det skal stadig køre på Windows."></textarea>
      <div class="gnote">Planlæggeren deler det op i milepæle, og du godkender hver af dem. Målet kan rettes senere på fanen Plan.</div>
      <div class="gnote">${d.git ? "Målet og planen gemmes i mappen .orch og committes i projektet. Dine andre ændringer røres ikke." : "Mappen er ikke et git-projekt endnu. Den bliver til et, og filerne i den bliver committet. Det sker kun på pc'en, og intet sendes til GitHub."}</div>`) +
    `<button type="button" class="pri rgo" id="apgo">➕ Tilføj til listen</button>`);
  $("#apback").onclick = addOpen;
  const g = $("#apgoal"); if (g) { g.value = addGoals[d.path] || ""; g.oninput = () => { addGoals[d.path] = g.value; }; }
  $("#apgo").onclick = async e => {
    const b = e.target, at = addNr; b.disabled = true; b.textContent = "Tilføjer …"; $("#aperr").textContent = "";
    try { const r = await post("/api/project-add", {path: d.path, goal: g ? g.value : ""}); delete addGoals[d.path]; pjLoad(); if (addOn(at)) addDone(r, "er på listen"); else toast(`✅ ${r.name} er på listen`); }
    catch (x) { if (addOn(at)) { b.disabled = false; b.textContent = "➕ Tilføj til listen"; addErr(x); } else toast("Fejl: " + x.message); }
  };
}
function addDone(d, text){
  addDraw(`<div class="rs">✅ <b>${esc(d.name)}</b> ${text}</div><div class="gnote">Åbn projektet først, hvis du vil vælge planlægger og worker, før det starter.</div>
    <button type="button" class="pri rgo" id="apshow">👁 Vis projektet</button><button type="button" class="rgo" id="apstart">▶ Start med det samme</button>`);
  $("#apshow").onclick = async () => { try { await post("/api/select", {id: d.id}); location.reload(); } catch (e) { addErr(e); } };
  $("#apstart").onclick = async e => { e.target.disabled = true; try { if (!await startAndShow(d.id, d.name) && $("#apstart")) $("#apstart").disabled = false; } catch (x) { addErr(x); e.target.disabled = false; } };
}
$("#addbtn").addEventListener("click", addOpen);
// ---------------------------------------------------------------- 🔬 reverse engineering
let revT = null, revSeen = "";
const revKeep = {file: "", note: "", question: "", name: "", local: false, root: null, planner: null, plannerLocal: "", worker: null, workerLocal: "", rules: null, seenErr: null};   // survives a redraw of the sheet
// An error is about the files it was made with, so it goes away when other files are chosen. A new job has a new time, so its error shows.
let revJob = null;   // the job on the sheet
const revErr = j => j && j.state === "error" && j.at !== revKeep.seenErr ? `<div class="rerr">✘ ${esc(j.message)}</div>` : "";
function revNewFiles(){ if (revJob && revJob.state === "error") revKeep.seenErr = revJob.at; const e = $("#gbody .rerr"); if (e) e.remove(); }
// Start a project. Only one runs at a time: does another one run, it can be paused first. null = regretted.
let startPick = null;
async function startProject(id, name, again){
  let d;
  try { return await post("/api/start", {id, again: !!again}); }
  catch (e) { d = e.data || {}; if (d.review) { reviewOpen(id, name); return null; } if (d.finished) { finishOpen(id, name); return null; } if (!d.busy) throw e; }
  const how = await new Promise(done => {
    const o = (k, ic, b, sub) => `<button class="gopt" data-h="${k}"><span class="gi">${ic}</span><span style="flex:1;min-width:0"><b>${b}</b><small>${sub}</small></span></button>`;
    openG("start", `▶ Start ${name}`, `<div class="gnote">${esc(d.busy)} kører, og kun ét projekt kan køre ad gangen.</div>` +
      o("after_pause", "⏸", `Sæt ${esc(d.busy)} på pause først`, `${esc(name)} starter, når opgaven, der kører nu, er committet`));
    startPick = done;
    $("#gbody").querySelectorAll(".gopt").forEach(b => b.onclick = () => { startPick = null; closeG(); done(b.dataset.h); });
  });
  return how ? post("/api/start", {id, again: !!again, [how]: true}) : null;
}
// 📂 The page's own file browser, for when the page is not open on the PC itself (phone, Tailscale).
// A second press on Browse closes it. done(path) gets the chosen folder, or a list of files, or {folder} for a whole folder: a press takes one,
// Ctrl+click (or a press on the icon, for a phone) marks several, also across folders.
async function fbOpen(sel, start, files, done){
  const box = $(sel), was = box.innerHTML;
  document.querySelectorAll(".fb").forEach(x => x.innerHTML = ""); if (was) return;
  const join = (a, b) => a.replace(/\\$/, "") + "\\" + b, mb = n => n < 1048576 ? Math.max(1, Math.round(n / 1024)) + " kB" : Math.round(n / 1048576) + " MB";
  const marked = new Set();
  const show = async path => {
    let l; try { l = await post("/api/reverse/list", {path, files}); } catch (e) { toast(e.message); return; }
    const row = (k, p, ic, n, x) => `<button type="button" class="fbr" data-k="${k}" data-p="${esc(p)}"><i>${ic}</i><span>${esc(n)}</span>${x ? `<small>${x}</small>` : ""}</button>`;
    box.innerHTML = `<div class="fbp">${l.places.map(p => `<button type="button" data-k="dir" data-p="${esc(p.path)}">${esc(p.name)}</button>`).join("")}<button type="button" data-k="new">➕ Ny mappe</button></div>` +
      `<div class="fbf" data-new hidden><input type="text" maxlength="100" placeholder="Navn på den nye mappe" spellcheck="false"><button type="button" class="pri" data-k="make">Opret</button></div>` +
      `<div class="fbh">${esc(l.path)}</div><div class="fbl">` + (l.up ? row("dir", l.up, "⬆️", "Op til mappen over") : "") +
      l.dirs.map(n => row("dir", join(l.path, n), "📁", n)).join("") + l.files.map(f => row("file", join(l.path, f.name), "📄", f.name, mb(f.size))).join("") +
      (!l.dirs.length && !l.files.length ? `<div class="gnote">${files ? "Ingen mapper eller programmer her." : "Ingen undermapper her."}</div>` : "") + `</div>` +
      (files ? `<div class="gnote">Tryk på et program for at vælge det. ${matchMedia("(pointer:coarse)").matches ? "Tryk på 📄 for at vælge flere." : "Ctrl+klik for at vælge flere."}</div><div class="fbf" data-many hidden><button type="button" class="pri" data-k="many"></button><button type="button" data-k="none">Fravælg alle</button></div><div class="fbf"><button type="button" data-k="whole">📁 Vælg hele mappen</button></div>` : `<div class="fbf"><button type="button" class="pri" data-k="pick">✔ Vælg denne mappe</button></div>`);
    const nw = box.querySelector("[data-new]"), inp = nw.querySelector("input"), mk = nw.querySelector("button");
    inp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); mk.click(); } };
    const mark = () => {
      box.querySelectorAll('[data-k="file"]').forEach(b => { const on = marked.has(b.dataset.p); b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); b.querySelector("i").textContent = on ? "☑️" : "📄"; });
      const many = box.querySelector("[data-many]"); if (many) { many.hidden = !marked.size; many.querySelector("button").textContent = `✔ Vælg ${cnt(marked.size, "fil", "filer")}`; }
    };
    mark();
    box.querySelectorAll("button").forEach(b => b.onclick = e => {
      if (b.dataset.k === "file" && (e.ctrlKey || e.metaKey || marked.size || e.target.tagName === "I")) { if (!marked.delete(b.dataset.p)) marked.add(b.dataset.p); return mark(); }
      if (b.dataset.k === "none") { marked.clear(); return mark(); }
      if (b.dataset.k === "whole") { box.innerHTML = ""; return done({folder: l.path}); }
      if (b.dataset.k === "many") { box.innerHTML = ""; return done([...marked]); }
      if (b.dataset.k === "dir") return show(b.dataset.p);
      if (b.dataset.k === "new") { nw.hidden = !nw.hidden; if (!nw.hidden) inp.focus(); return; }
      if (b.dataset.k === "make") {
        b.disabled = true;
        post("/api/reverse/mkdir", {path: l.path, name: inp.value}).then(r => { toast("📁 Mappen er oprettet"); return show(r.path); })
          .catch(e => { toast(e.message); b.disabled = false; });
        return;
      }
      box.innerHTML = ""; done(b.dataset.k === "pick" ? l.path : [b.dataset.p]);
    });
    box.scrollIntoView({block: "nearest"});
  };
  await show(start);
}
// 📱 A program from the phone's own storage. It is sent in pieces, so a short break or a locked screen only costs one piece.
let revUp = null;   // the transfer: {name, size, sent, id, stop, wait, done, error, nr, of}; several files are sent one after the other
const revSending = () => !!revUp && !revUp.done && !revUp.error;
function revUpDraw(){
  const box = $("#rvups"), u = revUp; if (!box) return;
  $("#rvup").disabled = revSending(); if ($("#rvupd")) $("#rvupd").disabled = revSending();
  if (!u) { box.innerHTML = ""; return; }
  const mb = n => (n / 1048576).toFixed(n < 10485760 ? 1 : 0).replace(".", ","), pct = Math.floor(100 * u.sent / u.size);
  box.innerHTML = u.error ? `<div class="upt"><span>✘ ${esc(u.name)}: ${esc(u.error)}</span></div>`
    : u.done ? `<div class="upt"><span>✅ ${u.of > 1 ? u.of + " filer" : esc(u.name)} er sendt til pc'en (${mb(u.total)} MB)</span></div>`
    : `<div class="upt"><span>${u.of > 1 ? `Fil ${u.nr} af ${u.of}: ` : ""}${esc(u.name)}</span><button type="button">Annuller</button></div><div class="upb"><i style="width:${pct}%"></i></div>
      <div class="gnote">${u.wait ? "Ingen forbindelse. Prøver igen …" : `${pct} % · ${mb(u.sent)} af ${mb(u.size)} MB. Hold siden åben imens.`}</div>`;
  const b = box.querySelector("button"); if (b) b.onclick = () => { u.stop.abort(); revUp = null; revUpDraw(); };
}
async function revSendAll(files, note = ""){   // all or nothing: a stop or an error also removes the files already sent
  const stop = new AbortController(), paths = [], ids = [], total = files.reduce((n, f) => n + f.size, 0);
  for (let i = 0; i < files.length; i++) {
    const u = {name: files[i].name, size: files[i].size, total, sent: 0, id: "", stop, nr: i + 1, of: files.length}, path = await revSend(files[i], u);
    if (!path) { ids.forEach(id => post("/api/reverse/upload-cancel", {id}).catch(() => {})); return; }
    paths.push(path); ids.push(u.id);
  }
  revUp.done = true; revKeep.file = revKeep.sent = paths.join("\n"); revNewFiles();
  const e = $("#rvfile"); if (e) { e.value = revKeep.file; e.oninput(); $("#rvnote").textContent = note; }
  revKeep.note = note;
  revUpDraw(); toast("📱 " + (files.length > 1 ? files.length + " filer" : files[0].name) + " er sendt til pc'en");
}
const revFound = (n, found) => n < found ? `📁 ${found} programmer i mappen. De ${n} vigtigste er valgt.` : `📁 ${cnt(n, "program", "programmer")} fundet i mappen.`;
// A folder on this device: the PC picks the programs from the file names and the start of each file, and only those are sent.
async function revSendFolder(list, d){
  const path = f => f.webkitRelativePath || f.name, start = async (f, n) => { let s = ""; for (const b of new Uint8Array(await f.slice(0, n).arrayBuffer())) s += String.fromCharCode(b); return s; };
  let l = list.filter(f => f.size && !path(f).split("/").some(p => /^[.$]/.test(p))), known = l.filter(f => d.types.some(t => f.name.toLowerCase().endsWith(t)));
  if (!known.length) for (const f of l.slice(0, 5000)) if (await start(f, 4) === "\0\0\x03\xf3") known.push(f);   // Amiga programs have no file extension
  if (known.length > d.folder_max) throw new Error(`Der er over ${d.folder_max} programfiler i mappen. Vælg en mindre mappe.`);
  const rows = []; for (const f of known) rows.push([path(f), f.size, btoa(await start(f, d.head))]);
  const r = await fetch("/api/reverse/upload-pick", {method: "POST", headers: {"Content-Type": "application/octet-stream", "X-Orch": "1"}, body: JSON.stringify(rows)}), j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || "Fejl " + r.status);
  await revSendAll(j.paths.map(p => known.find(f => path(f) === p)), revFound(j.paths.length, j.found));
}
async function revSend(file, u){   // the path on the PC, or "" when it was stopped or failed
  const off = u.stop.signal; revUp = u;
  revUpDraw();
  let fails = 0, path = "";
  try {
    if (!file.size) throw new Error("Filen er tom");
    while (!path) {
      try {
        const r = await fetch("/api/reverse/upload?" + new URLSearchParams({name: u.name, total: u.size, offset: u.sent, id: u.id}),
          {method: "POST", headers: {"Content-Type": "application/octet-stream", "X-Orch": "1"}, body: file.slice(u.sent, u.sent + 4194304), signal: off});
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw Object.assign(new Error(j.error || "Fejl " + r.status), {final: r.status < 500});
        if (!j.id) throw new Error("Uventet svar");
        u.id = j.id; u.sent = j.size; path = j.path; fails = 0; u.wait = false;
      } catch (e) {
        if (off.aborted) break;
        if (e.final) throw e;
        if (++fails > 40) throw new Error("Forbindelsen til pc'en blev væk. Vælg filen igen.");
        u.wait = true; revUpDraw();
        await new Promise(k => setTimeout(k, Math.min(5000, 1000 * fails)));
      }
      if (off.aborted) break;
      revUpDraw();
    }
  } catch (e) { u.error = e.message; }
  if (!path) { if (u.id) post("/api/reverse/upload-cancel", {id: u.id}).catch(() => {}); if (!off.aborted) revUpDraw(); return ""; }
  if (off.aborted) { post("/api/reverse/upload-cancel", {id: u.id}).catch(() => {}); return ""; }
  return path;
}
async function revOpen(){ pjOpen(false); revSeen = ""; openG("rev", "🔬 Reverse engineer et program", `<div class="gnote">Henter …</div>`); revPoll(); }
async function revPoll(){
  clearTimeout(revT);
  if (gKind !== "rev") return;
  let d; try { d = await (await fetch("/api/reverse")).json(); } catch (e) { revT = setTimeout(revPoll, 3000); return; }
  if (gKind !== "rev") return;
  const j = d.job, key = JSON.stringify([j, d.tools.map(t => t.ok)]);
  if (key !== revSeen) { revSeen = key; revDraw(d); }
  if (j && j.state === "working") revT = setTimeout(revPoll, 1500);
}
function revDraw(d){
  const j = revJob = d.job, box = $("#gbody"), work = j && j.state === "working";
  if (work) {
    box.innerHTML = `<div class="rev">${j.steps.map((s, i) => `<div class="rs${i < j.steps.length - 1 ? " old" : ""}">${i < j.steps.length - 1 ? "✔" : "⏳"} ${esc(s)}</div>`).join("")}
      <div class="gnote">Du kan lukke vinduet. Arbejdet fortsætter på pc'en.</div></div>`;
    return;
  }
  const ready = j && j.state === "done" && j.what === "create" && !revKeep.again;
  if (ready) {
    box.innerHTML = `<div class="rev"><div class="rs">✅ <b>${esc(j.name)}</b> er klar</div>
      <div class="gnote">Planlæggeren foreslår først en plan, som du godkender. Svaret ender i findings\\svar.md i projektet.</div>
      <button class="pri rgo" id="rvstart">▶ Start analysen</button><button class="rgo" id="rvagain">🔬 Vælg et andet program</button></div>`;
    $("#rvagain").onclick = () => { revKeep.again = true; if (revKeep.sent && revKeep.file === revKeep.sent) { revKeep.file = revKeep.sent = ""; revUp = null; }   // deleted after the analysis was set up
      revDraw(d); };
    $("#rvstart").onclick = async e => {
      e.target.disabled = true;
      try {
        const r = await startProject(j.id, j.name);
        if (!r) return revOpen();
        await post("/api/select", {id: j.id});
        toast(r.queued ? `⏳ ${j.name} starter, når ${r.after} har holdt pause` : `▶ ${j.name} startes i et nyt vindue på pc'en`);
        setTimeout(() => location.reload(), 2500);
      } catch (x) { toast("Fejl: " + x.message); e.target.disabled = false; }
    };
    return;
  }
  box.innerHTML = `<div class="rev">${revErr(j)}
    <div class="rsec">📦 Programmet</div>
    <label for="rvfile">Program (flere: én sti pr. linje)</label>
    <div class="rf"><textarea id="rvfile" rows="1" wrap="off" placeholder="C:\\sti\\til\\program.exe" spellcheck="false"></textarea><button id="rvbrowse">📂 ${d.here ? "Browse" : "På pc'en"}</button></div><div class="fb" id="rvfb1"></div>
    ${d.here ? `<button type="button" class="rup" id="rvdir">📁 Vælg en mappe</button>` : ""}
    <div class="gnote" id="rvnote"></div>
    ${d.here ? "" : `<button type="button" class="rup" id="rvup">${matchMedia("(pointer:coarse)").matches ? "📱 Vælg fra telefonen" : "💻 Vælg fra denne computer"}</button><input type="file" id="rvupf" multiple hidden>${matchMedia("(pointer:coarse)").matches ? "" : `<button type="button" class="rup" id="rvupd">📁 Vælg en mappe fra denne computer</button><input type="file" id="rvupdf" webkitdirectory hidden>`}<div class="upl" id="rvups"></div>`}
    <div class="gnote">exe, dll, msi, apk, jar, zip, adf (Amiga) … Programmet bliver kun læst, aldrig startet eller installeret. Vælg flere filer med Ctrl+klik; de bliver til ét projekt og skal være af samme slags. I en mappe findes programmerne automatisk, og du kan rette listen bagefter.</div>
    <div class="rsec">❓ Dit spørgsmål</div>
    <label for="rvq">Hvad vil du gerne vide?</label>
    <textarea id="rvq" placeholder="Fx: Hvordan beregner programmet …?"></textarea>
    <div class="rsec">📁 Hvor projektet skal ligge</div>
    <label for="rvname">Projektnavn (valgfrit)</label><input type="text" id="rvname" spellcheck="false">
    <label for="rvroot">Arbejdsmappe</label>
    <div class="rf"><input type="text" id="rvroot" list="rvroots" placeholder="${esc(d.root)}" spellcheck="false"><datalist id="rvroots">${d.roots.map(r => `<option value="${esc(r)}">`).join("")}</datalist><button id="rvfolder">📂 Browse</button></div><div class="fb" id="rvfb2"></div>
    <div class="gnote" id="rvdest"></div>
    <div class="rsec">🧠 Modeller og regler</div>
    <div class="gnote">I listerne herunder: 64k, 256k eller 1M er, hvor mange tokens modellen kan rumme. ⚡ er farten i den seneste hastighedstest. ⭐ er en workers gennemsnitskarakter (antal milepæle i parentes).</div>
    <label for="rvplan">Planlægger</label><select id="rvplan"></select>
    <div class="gnote" id="rvplnote"></div>
    <label for="rvwork">Worker</label><select id="rvwork"></select>
    <div class="gnote" id="rvwknote"></div>
    <label for="rvrules">Ekstra regler til workeren (valgfrit)</label>
    <textarea id="rvrules" maxlength="4000" placeholder="Fx: Brug kun ILSpy-kildekoden. Brug ikke REA. Skriv korte svar."></textarea>
    <div class="gnote">Sættes ind i hver opgave, sammen med de faste regler herunder. Kan rettes senere på siden Worker-regler.</div>
    <label>📜 Workerens faste regler</label><pre class="orules">${esc(d.rules)}</pre>
    <label class="revl"><input type="checkbox" id="rvlocal"> Brug kun den lokale model, så intet af koden sendes til skyen</label>
    <button class="pri rgo" id="rvgo">🔬 Gør klar til analyse</button>
    <div class="rsec">🧰 Værktøjer</div>
    <label>Vælges automatisk efter filtypen</label>
    ${d.tools.map(t => `<div class="rt">${t.ok ? "✅" : t.optional ? "➖" : "⚠️"}<span>${esc(t.label)}<small>${esc(t.use)}${t.ok ? "" : " · fra " + esc(t.source)}</small></span>${t.ok ? "" : `<button data-t="${esc(t.id)}">⬇ Hent</button>`}</div>`).join("")}</div>`;
  if (revKeep.root == null) { try { revKeep.root = localStorage.orchRevRoot || d.root; } catch (e) { revKeep.root = d.root; } }
  const slug = t => t.replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "program";   // as slug() in reverse.py
  const files = () => revKeep.file.split("\n").map(x => x.trim()).filter(Boolean);
  const dest = () => { $("#rvfile").rows = Math.min(8, revKeep.file.split("\n").length); const stem = (files()[0] || "").replace(/"/g, "").split(/[\\/]/).pop().replace(/(.)\.[^.]*$/, "$1"), root = (revKeep.root.trim() || d.root).replace(/"/g, "").replace(/[\\/]+$/, "");
    $("#rvdest").textContent = `Projektet får sin egen mappe: ${root}\\${revKeep.name.trim() ? slug(revKeep.name) : stem ? slug("re-" + stem) : "re-<program>"}. Findes arbejdsmappen ikke, bliver den oprettet.`; };
  if (revKeep.rules == null) { try { revKeep.rules = localStorage.orchRevRules || ""; } catch (e) { revKeep.rules = ""; } }
  const f = {rvrules: "rules", rvfile: "file", rvq: "question", rvname: "name", rvroot: "root"};
  for (const id in f) { const e = $("#" + id); e.value = revKeep[f[id]]; e.oninput = () => { revKeep[f[id]] = e.value; if (id === "rvfile") { $("#rvnote").textContent = revKeep.note = ""; revNewFiles(); } dest(); }; }
  dest();
  const setFiles = (l, note = "") => { if (l.folder) return setFolder(l.folder); revKeep.file = l.join("\n"); revKeep.note = note; revNewFiles(); if ($("#rvfile")) { $("#rvfile").value = revKeep.file; $("#rvnote").textContent = note; dest(); } };
  const setFolder = async path => { $("#rvnote").textContent = "Finder programmerne i mappen …";
    try { const r = await post("/api/reverse/folder", {path}); setFiles(r.paths, revFound(r.paths.length, r.found)); }
    catch (x) { if ($("#rvnote")) $("#rvnote").textContent = "✘ " + x.message; } };
  $("#rvnote").textContent = revKeep.note;
  const setRoot = p => { revKeep.root = p; if ($("#rvroot")) { $("#rvroot").value = p; dest(); } };
  $("#rvfolder").onclick = async e => {
    if (!d.here) return fbOpen("#rvfb2", revKeep.root, false, setRoot);   // Windows' own dialog only opens on the PC
    e.target.disabled = true;
    try { const r = await post("/api/reverse/browse", {folder: true, start: revKeep.root}); if (r.path) setRoot(r.path); }
    catch (x) { toast("Fejl: " + x.message); }
    e.target.disabled = false;
  };
  const lc = $("#rvlocal"), ps = $("#rvplan"), op = (v, t, star) => {   // name · (a worker's average score) · context · newest speed test
    const m = v === "deepseek" ? "deepseek-flash" : v.replace(/^(claude|nvidia|gemini|opencode|local):/, ""), c = ctxTxt((d.contexts || {})[m]);
    return `<option value="${esc(v)}">${esc([t, / \d+k$/.test(t) ? "" : c, speedTxt((d.speed || {})[m])].filter(Boolean).concat(star === true ? scoreTxt(d.scores, v.startsWith("claude:") ? "claude-" + m : m) || [] : []).join(" · "))}</option>`; };
  const opw = (v, t) => op(v, t, true);
  if (revKeep.planner == null) { try { revKeep.planner = localStorage.orchRevPlanner || "deepseek"; } catch (e) { revKeep.planner = "deepseek"; } }
  const ws = $("#rvwork"), locs = d.dsh.length ? d.dsh.map(m => ["local:" + m, "🖥 " + niceModel(m)]) : [["local", "🖥 Lokal model"]];
  const localP = () => (locs.find(l => /^local:qwen4-35b-64k\b/.test(l[0])) || locs[0])[0];   // the orchestrator's own default
  const drawP = () => {
    const lo = lc.checked, has = v => [...ps.options].some(o => o.value === v);
    ps.innerHTML = (lo ? "" : op("deepseek", "☁ DeepSeek") + `<optgroup label="Claude (dit abonnement)">${[["opus", "Opus"], ["sonnet", "Sonnet"], ["haiku", "Haiku"]].map(([k, n]) => op("claude:" + k, "🟠 Claude · " + n)).join("")}</optgroup>` +
      `<optgroup label="NVIDIA (gratis)">${d.nvidia.map(m => op("nvidia:" + m, "☁ " + niceModel(m))).join("")}</optgroup><optgroup label="Google Gemini (gratis kvote)">${d.gemini.map(m => op("gemini:" + m, "☁ " + niceModel(m))).join("")}</optgroup><optgroup label="OpenCode Go (abonnement)">${d.opencode.map(m => op("opencode:" + m, "☁ " + niceModel(m))).join("")}</optgroup>`) +
      `<optgroup label="Lokal (dit grafikkort)">${locs.map(l => op(...l)).join("")}</optgroup>`;
    if (lo) { if (!has(revKeep.plannerLocal)) revKeep.plannerLocal = has(revKeep.planner) ? revKeep.planner : localP(); }
    else if (!has(revKeep.planner)) revKeep.planner = revKeep.planner === "local" ? localP() : "deepseek";   // a remembered model that is gone
    favOptions(ps);
    ps.value = lo ? revKeep.plannerLocal : revKeep.planner;
  };
  const drawW = () => {   // with "only the local model" the list holds nothing else
    const lo = lc.checked, has = v => [...ws.options].some(o => o.value === v);
    ws.innerHTML = (lo ? "" : opw("deepseek", "☁ DeepSeek Flash") + `<optgroup label="Claude (dit abonnement)">${opw("claude:opus", "🟠 Claude · Opus")}${opw("claude:haiku", "🟠 Claude · Haiku")}</optgroup>` +
      `<optgroup label="NVIDIA (gratis)">${d.nvidia.map(m => opw("nvidia:" + m, "☁ " + niceModel(m))).join("")}</optgroup><optgroup label="Google Gemini (gratis kvote)">${d.gemini.map(m => opw("gemini:" + m, "☁ " + niceModel(m))).join("")}</optgroup><optgroup label="OpenCode Go (abonnement)">${d.opencode.map(m => opw("opencode:" + m, "☁ " + niceModel(m))).join("")}</optgroup>`) +
      `<optgroup label="Lokal (dit grafikkort)">${locs.map(l => opw(...l)).join("")}</optgroup>`;
    if (lo) { if (!has(revKeep.workerLocal)) revKeep.workerLocal = has(revKeep.worker) ? revKeep.worker : locs[0][0]; }
    else if (!has(revKeep.worker)) revKeep.worker = "deepseek";
    favOptions(ws);
    ws.value = lo ? revKeep.workerLocal : revKeep.worker;
    noteW();
  };
  const noteW = () => { const v = ws.value;
    $("#rvwknote").textContent = "Undersøger koden og løser opgaverne i planen. " + (v.startsWith("claude") ? "Bruger dit abonnement, og Claude kører uden sandkasse."
      : v.startsWith("nvidia") ? "Gratis, men modellerne kan være langsomme eller nede." : v.startsWith("gemini") ? "Gratis kvote med loft pr. minut og dag, og Google må bruge indholdet til at forbedre deres produkter." : v.startsWith("opencode") ? "Bruger dit Go-abonnement, som har loft pr. 5 timer, uge og måned." : v.startsWith("local") ? "Kører på dit grafikkort." : "Koster lidt API-kredit."); };
  if (revKeep.worker == null) { try { revKeep.worker = localStorage.orchRevWorker || "deepseek"; } catch (e) { revKeep.worker = "deepseek"; } }
  ws.onchange = () => { revKeep[lc.checked ? "workerLocal" : "worker"] = ws.value; noteW(); };
  const plan = () => { drawP(); drawW();
    $("#rvplnote").textContent = "Læser programmets overblik og dit spørgsmål og laver planen. En lokal planlægger får altid 64k. " + (lc.checked ? "Kun lokale modeller, så intet sendes til skyen." : "Du kan skifte senere under ⚙ → Kørsel."); };
  ps.onchange = () => { revKeep[lc.checked ? "plannerLocal" : "planner"] = ps.value; };
  lc.checked = revKeep.local; lc.onchange = () => { revKeep.local = lc.checked; plan(); };
  plan();
  $("#rvbrowse").onclick = async e => {
    if (!d.here) return fbOpen("#rvfb1", files()[0] || "", true, setFiles);
    e.target.disabled = true;
    try { const r = await post("/api/reverse/browse", {}); if (r.paths.length) setFiles(r.paths); }
    catch (x) { toast("Fejl: " + x.message); }
    e.target.disabled = false;
  };
  if (d.here) $("#rvdir").onclick = async e => {
    e.target.disabled = true;
    try { const r = await post("/api/reverse/browse", {folder: "programs", start: (files()[0] || "").replace(/[\\/][^\\/]*$/, "")}); if (r.path) await setFolder(r.path); }
    catch (x) { toast("Fejl: " + x.message); }
    e.target.disabled = false;
  };
  if (!d.here && $("#rvupd")) {
    const dir = $("#rvupdf");
    $("#rvupd").onclick = () => dir.click();
    dir.onchange = async () => { const l = [...dir.files]; dir.value = ""; if (!l.length) return;
      $("#rvupd").disabled = true; $("#rvnote").textContent = "Finder programmerne i mappen …";
      try { await revSendFolder(l, d); if ($("#rvnote") && $("#rvnote").textContent.startsWith("Finder")) $("#rvnote").textContent = ""; } catch (x) { if ($("#rvnote")) $("#rvnote").textContent = "✘ " + x.message; }
      if ($("#rvupd")) $("#rvupd").disabled = revSending(); };
  }
  if (!d.here) {
    const pick = $("#rvupf");
    $("#rvup").onclick = () => pick.click();
    pick.onchange = () => { const l = [...pick.files]; pick.value = ""; if (l.length > 20) toast("Vælg højst 20 filer"); else if (l.length) revSendAll(l); };
    revUpDraw();
  }
  const go = async (path, body, b) => {
    b.disabled = true;
    try { await post(path, body); revKeep.again = false; revSeen = ""; revPoll(); } catch (x) { toast("Fejl: " + x.message); b.disabled = false; }
  };
  $("#rvgo").onclick = e => { if (revSending()) { toast("Vent, til filerne er sendt til pc'en"); return; }
    try { localStorage.orchRevRoot = revKeep.root.trim(); localStorage.orchRevPlanner = revKeep.planner; localStorage.orchRevWorker = revKeep.worker; localStorage.orchRevRules = revKeep.rules.trim(); } catch (x) {}
    go("/api/reverse/create", {files: files(), question: revKeep.question, name: revKeep.name, local: revKeep.local, root: revKeep.root.trim(), planner: ps.value, worker: ws.value, rules: revKeep.rules.trim()}, e.target); };
  box.querySelectorAll("button[data-t]").forEach(b => b.onclick = () => go("/api/reverse/install", {tool: b.dataset.t}, b));
}
$("#revbtn").addEventListener("click", revOpen);
$("#revbtn2").addEventListener("click", revOpen);
function hcap(t){ return String(t || "").replace(/\p{L}/u, c => c.toUpperCase()); }   // first letter upper case, after any emoji

// Hold skærmen tændt (Screen Wake Lock). Kræver https, dvs. Tailscale-adressen.
let wakeLock = null;
const wakeWanted = () => { try { return localStorage.orchWake === "1"; } catch (e) { return false; } };
async function wakeOn(){
  if (!("wakeLock" in navigator)) { toast(isSecureContext ? "Browseren kan ikke holde skærmen tændt"
      : "Skærm tændt virker kun via https (Tailscale-adressen)"); return false; }
  if (wakeLock || document.visibilityState !== "visible") return !!wakeLock;
  try { wakeLock = await navigator.wakeLock.request("screen");
        wakeLock.addEventListener("release", () => { wakeLock = null; });
  } catch (e) { wakeLock = null; try { localStorage.orchWake = "0"; } catch (e2) {}
                toast("Kunne ikke holde skærmen tændt: " + e.message); }
  return !!wakeLock;
}
async function wakeToggle(){
  if (wakeWanted()) { try { localStorage.orchWake = "0"; } catch (e) {}
    if (wakeLock) await wakeLock.release().catch(() => {}); wakeLock = null; toast("Skærmen må slukke igen"); }
  else { try { localStorage.orchWake = "1"; } catch (e) {} if (await wakeOn()) toast("Skærmen holdes tændt, mens siden er åben"); }
}
// Låsen slippes, når siden skjules; tag den igen, når den vises.
document.addEventListener("visibilitychange", () => { if (wakeWanted() && document.visibilityState === "visible") wakeOn(); });
if (wakeWanted()) wakeOn();
function lgrpN(){   // line count in the current thinking group's header
  if (!lthk || !lthk.isConnected) return;
  const n = lthk.querySelectorAll(".lr:not(.blank)").length;
  lthk.parentElement.querySelector("summary .n").textContent = n + (n === 1 ? " linje" : " linjer");
  // a preview of the first thought, so a folded round says what it was about
  const pv = lthk.parentElement.querySelector("summary .pv"), first = lthk.querySelector(".lr:not(.blank) .tx");
  if (pv && first) pv.textContent = first.textContent.trim().slice(0, 160);
}
$("#lthink").addEventListener("click", e => { const s = e.target.closest(".tgrp>summary"); if (s) s.parentElement.dataset.user = "1"; });
function ltail(){
  rmTails();
  if (lcarry && !/^(-{1,3}|={1,5}|#{1,5}|Live:?)/.test(lcarry.trim()))
    lput(lmode, lline(lcarry, lmode, "tail-" + lmode));
}
function lhead(card){   // the card's newest tool call in its header, so it is seen without scrolling
  const row = [...card.querySelectorAll(".tb .k-tool")].pop();
  if (!row) return;
  const tx = row.querySelector(".tx").cloneNode(true);
  tx.querySelectorAll(".cmd,.ctx,wbr").forEach(x => x.remove());
  const dir = tx.querySelector(".dir");     // a long folder is cut to its last part, so the file name stays in view
  if (dir && dir.textContent.length > 28) dir.textContent = "…/" + (dir.textContent.split(/[\\\/]/).filter(Boolean).pop() || "") + "/";
  let head = card.querySelector(".th .tl");
  if (!head) { card.querySelector(".th").insertAdjacentHTML("beforeend", `<span class="tl"></span>`); head = card.querySelector(".th .tl"); }
  head.innerHTML = `<span class="ic">${row.querySelector(".ic").innerHTML}</span>`;
  head.appendChild(tx);
  head.title = tx.textContent.replace(/\s+/g, " ").trim();
}
function lscroll(){
  [["think","#lb-think"],["act","#lb-act"]].forEach(([w,id]) => { if (lfollow[w]) { const b=$(id); b.scrollTop=b.scrollHeight; } });
}
function liveFeed(text, reset){
  if (reset) { $("#lthink").innerHTML = ""; $("#lact").innerHTML = ""; lmode = "act"; lcarry = ""; lsay = false; lturn = null; lthk = null; lphase = "idle"; lt0 = ""; lwait0 = null; lagent = lagentWas = ""; liveWait = {on: "", test: false}; }
  if (text) {
    rmTails();
    const lines = (lcarry + text.replace(/\r/g, "")).split("\n");
    lcarry = lines.pop();
    const buf = {think: "", act: ""};
    const flush = () => { lput("think", buf.think); lput("act", buf.act); buf.think = buf.act = ""; };
    for (const line of lines) {
      const m = LMARK.test(line.trim()) ? line.trim() : null;
      let mm;
      if (!m) { const w = /⚠ \[proxy\]|\[proxy[:\]]/.test(line) ? "act" : lmode; buf[w] += lline(line, w); continue; }
      if (m === "--- tænker ---") { lmode = "think"; lphase = "think"; continue; }
      if (m === "--- skriver ---") { lmode = "act"; lsay = true; lphase = "say"; continue; }
      if (m === "--- værktøjskald ---") { lmode = "act"; lphase = "tool"; lcalls = true; continue; }
      if ((mm = m.match(/^={5} modelkald #(\d+) kl\. ([\d:]+)\s*(?:\((.*?)\))?\s*={5}$/))) {
        flush(); lgrpN();
        const tb = $("#lthink"), ag = (mm[3] || "").match(/^🧩 subagent ([^\s:]+): (.*) · (prompt [^·]*)$/u);
        lagent = lagentWas = ag ? ag[1] : "";
        const who = ag ? "🧩" : "🤖", about = ag ? `<span class="who" data-job="${esc(ag[1])}">${esc(ag[1])}</span><span class="job">${esc(ag[2])}</span>` : "";
        // a call that gave way to another one before it had said anything comes again with its header
        { const old = [...$("#lact").querySelectorAll(`.turn[data-n="${mm[1]}"]`)].pop();
          if (old && old.dataset.t === mm[2] && !old.querySelector(".tb").childElementCount) {
            old.remove(); const g = [...tb.querySelectorAll(`.tgrp.empty[data-n="${mm[1]}"]`)].pop(); if (g) g.remove(); } }
        if (lfollow.think) tb.querySelectorAll(".tgrp[open]").forEach(g => { if (!g.dataset.user) g.open = false; });
        tb.insertAdjacentHTML("beforeend", `<details class="tgrp empty${ag ? " agent" : ""}" data-n="${mm[1]}" open><summary><span>${who}</span><b>#${mm[1]}</b>` +
          `${ag ? `<span class="who" data-job="${esc(ag[1])}">${esc(ag[1])}</span>` : ""}<span class="t">${esc(mm[2])}</span><span class="pv"></span><span class="n"></span></summary><div class="gb"></div></details>`);
        lthk = tb.lastElementChild.querySelector(".gb");
        while (tb.childElementCount > 300) tb.firstElementChild.remove();
        const box = $("#lact"); box.querySelectorAll(".turn.on").forEach(t => { t.classList.remove("on"); const e = t.querySelector(".el"); if (e) e.textContent = ""; });
        box.insertAdjacentHTML("beforeend", `<div class="turn on${ag ? " agent" : ""}" data-n="${mm[1]}" data-t="${esc(mm[2])}" data-tools="0"><div class="th"><span>${who}</span><b>${ag ? "subagent" : "modelkald"} #${mm[1]}</b>` +
          `${about}<span class="t">${esc(mm[2])}</span><span class="el"></span><span class="sm">${esc((ag ? ag[3] : mm[3] || "").replace(/^prompt\s*/, "prompt "))}</span></div><div class="tb"></div></div>`);
        lturn = box.lastElementChild.querySelector(".tb"); lt0 = mm[2]; lphase = "prompt"; lwait0 = null; lcalls = false;
        while (box.childElementCount > 400) box.firstElementChild.remove();
        lmode = "act"; continue; }
      if ((mm = m.match(/^={5} slut:?\s*(.*?)\s*={5}$/))) {
        { const r = mm[1].match(/\((\d+) tok\/s\)/), o = mm[1].match(/^(\d+) tokens på ([\d.]+) min/);   // the worker's speed on its last call
          if (r) liveTps = +r[1];
          else if (o && +o[1] >= 200 && +o[2] >= 0.1) liveTps = -Math.round(+o[1] / (+o[2] * 60)); }   // older proxy: rough, from whole minutes (shown with ≈)
        buf.act += `<div class="tf"><span>📊 ${esc(mm[1])}</span></div>`; flush();
        if (lturn) { const t = lturn.parentElement; t.classList.remove("on"); const e = t.querySelector(".el"); if (e) e.textContent = ""; }
        { const t0 = hms(lt0), dm = (mm[1].match(/på ([\d.]+) min/) || [])[1];   // the tool starts when the call ends
          lwait0 = t0 == null ? null : (t0 + Math.round(+(dm || 0) * 60)) % 86400; }
        // a call that asked for no tool was the last word (the planner, a review, the worker's result): nothing runs after it.
        // When a subagent has answered, the worker itself still waits for its tool.
        lmode = "act"; lphase = lcalls || lagent ? "wait" : "idle"; lagent = ""; continue; }
      if (/^#{5}/.test(m)) { flush(); lgrpN(); lturn = null; lthk = null; lphase = "idle"; lt0 = "";
        continue; }   // the "Live:" line right after it names the task
      if (/^Live: /.test(m)) {
        const t = m.replace(/^#+\s*|\s*#+$/g, "").replace(/^Live:\s*/, "");
        const tm = (t.match(/kl\. (\d\d:\d\d(?::\d\d)?)/) || [])[1] || "";
        flush(); lgrpN(); lturn = null; lthk = null; lphase = "idle";
        const r = lrow("k-start", tm, "🚀", esc(t.replace(/\s*kl\. \d\d:\d\d(:\d\d)?/, "")));
        buf.think += r; buf.act += r; continue; }
      buf.act += lrow("k-dim", "", "", esc(m.replace(/^=+\s*|\s*=+$/g, ""))); lmode = "act";
    }
    lput("think", buf.think); lput("act", buf.act); lgrpN();
  }
  ltail(); lnow();
  lscroll();
}

function toast(t){ const e=$("#toast"); e.textContent=t; e.style.display="block";
  clearTimeout(toast.h); toast.h=setTimeout(()=>e.style.display="none", 3500); }

function cls(line){
  if (/✘|fejl|Traceback|Error|FAILED|exit [1-9]/i.test(line)) return "l-err";
  if (/⚠|advarsel|LOOP/.test(line)) return "l-warn";
  if (/✔|bestået|committet|PASS/i.test(line)) return "l-ok";
  if (/▸/.test(line)) return "l-tool";
  if (/worker arbejder|mellem modelkald/.test(line)) return "l-beat";
  if (/^\s*(\[[\d:]+\]\s*)?»/.test(line)) return "l-say";
  return "";
}
function esc(s){ return s.replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }
function colorize(text){
  return text.split("\n").map(l => { const c = cls(l); return c ? `<span class="${c}">${esc(l)}</span>` : esc(l); }).join("\n");
}
function append(id, text, reset, color){
  const el = $("#"+id), box = el.parentElement;
  if (reset) el.innerHTML = "";
  if (!text) return;
  text = text.replace(/\r/g, "");
  el.insertAdjacentHTML("beforeend", color ? colorize(text) : esc(text));
  if (el.innerHTML.length > MAXCH) {   // drop the oldest part
    const t = el.textContent; el.innerHTML = color ? colorize(t.slice(-MAXCH/2)) : esc(t.slice(-MAXCH/2));
  }
  if (follow[id]) box.scrollTop = box.scrollHeight;
}

// ---------------------------------------------------------------- log rows
// Each console line becomes a row: time | symbol | text, so wrapped text stays in its column.
let logCarry = "", logLines = [];
const PAGE_VER = "@@VER@@";
// The project this page was drawn for. With no project chosen, the server follows whichever
// project is running; if that changes, the name, log and live offsets all belong to another
// project, so redraw the page instead of mixing them.
const PAGE_PID = "@@PID@@";
let verAsked = false;
function verBusy(){   // don't reload under the user's fingers
  const a = document.activeElement;
  if (a && /^(TEXTAREA|INPUT|SELECT)$/.test(a.tagName) && a.value) return true;
  if ($("#qin") && $("#qin").value.trim()) return true;
  if ($("#setsave") && !$("#setsave").disabled) return true;
  return $("#msheet").classList.contains("show") || $("#gsheet").classList.contains("show");
}
function verReload(){
  if (verBusy()) { if (!verAsked) { verAsked = true; toast("✨ Ny version af siden – genindlæses når du er færdig"); } return; }
  try { sessionStorage.setItem("orchPane", phLogMine ? "live" : pane); sessionStorage.setItem("orchVer", "1"); } catch (e) {}
  location.reload();
}
const ROOT = @@ROOT@@;   // the project folder; stripped from paths so lines stay short
const TOOLICON = {pwsh:"💻", powershell:"💻", bash:"💻", shell:"💻", read:"📖", edit:"✏️", write:"📝",
  grep:"🔍", glob:"🗂️", ls:"🗂️", list:"🗂️", fetch:"🌐", web:"🌐", task:"🧩", todo:"📋",
  subagent:"🧩", subagent_fork:"🧩", wait_agent:"⏳", list_agents:"🧩"};
// The worker also uses wait_agent as a plain pause, e.g. while a test runs, so it must not look like a subagent at work.
function toolName(name){ return name === "wait_agent" ? "venter" : name; }
// What a pause is for, kept while the lines are drawn one by one: what the worker started last (w.on) and, in the Log,
// whether its test is still running (w.test).
const WAITS_ON = {test: "på testresultat ", agent: "på en subagent ", job: "på et baggrundsjob "};
function waitNote(w, line){   // a line of the Log
  let m;
  if (/^▶ /.test(line)) { w.on = ""; w.test = false; }
  else if (/^⇄ worker bad om test/.test(line)) { w.on = "test"; w.test = true; }
  else if (/^⇄ testen (bestod|fejlede|afbrudt)/.test(line)) w.test = false;
  else if (/^🧩 subagent \S+ startet/u.test(line)) w.on = "agent";
  else if (/^🧩 subagent \S+ færdig/u.test(line)) { if (w.on === "agent") w.on = w.test ? "test" : ""; }
  else if ((m = line.match(/^▸ ([\w.-]+): ?(.*)$/))) waitTool(w, m[1], m[2], !w.test);
}
function waitTool(w, name, arg, job){   // job: a command that is not the test may be what it waits for
  if (/koer_test\.py/.test(arg)) w.on = "test";
  else if (/^subagent/.test(name)) w.on = "agent";
  else if (job && /^(pwsh|powershell|bash|shell)$/.test(name)) w.on = "job";
}
function waitText(w, secs){
  const s = secs || 30;   // dsh waits 30 s when the worker gives no time
  return (WAITS_ON[w.on] || "") + "op til " + (s < 60 ? `${Math.round(s)} s` : `${String(Math.round(s / 6) / 10).replace(".", ",")} min`);
}
let logWait = {on: "", test: false}, liveWait = {on: "", test: false};
// Ghidra and REA in a reverse engineering project get their own mark. The worker reaches Ghidra through
// tools\ghidra.py and REA through its finished overview, so both would otherwise look like any pwsh or read.
function reTool(name, txt){
  txt = String(txt || ""); const sh = /^(pwsh|powershell|bash|shell|cmd)$/i.test(name);
  if (sh && /ghidra\.py["']?\s+(functions|strings|search|info|decompile|import)\b/i.test(txt))
    return {i: "🐉", tag: "ghidra", t: txt.replace(/^\s*(?:&\s*)?(?:python|py)[\w.]*\s+(?:-X\s*\S+\s+|-\w+\s+)*["']?[^\s"']*ghidra\.py["']?\s+/i, "")};
  if ((sh || /^(read|grep)$/i.test(name)) && /rea-overview\.txt/i.test(txt) || sh && /^\s*(?:&\s*)?rea(\.cmd)?\s/i.test(txt))
    return {i: "🧬", tag: "rea", t: txt};
  return null;
}
function kind(t){
  let m, re;
  if ((m = t.match(/^▸\s*([\w.-]+):\s?([\s\S]*)$/)))
    return (re = reTool(m[1], m[2])) ? {i: re.i, c: "k-tool mono", tag: re.tag, t: re.t} : {i: TOOLICON[m[1].toLowerCase()] || "🔧", c: "k-tool mono", tag: toolName(m[1]), t: m[2]};
  // a subagent: its start and answer, or one of its own tool calls ("🧩 subagent agent-1 ▸ read: a.py")
  if ((m = t.match(/^🧩\s*subagent (\S+) ▸ ([\w.-]+): ?([\s\S]*)$/u))) return {i:"", c:"k-agent k-astep mono", who:m[1], tag:m[2], t:m[3]};
  if ((m = t.match(/^🧩\s*(?:subagent (\S+?)(:?) )?([\s\S]*)$/u))) return {i:"🧩", c:"k-agent", who:m[1], t:m[3]};
  if ((m = t.match(/^»\s*RESULTAT:\s?(.*)$/))) return {i:"🏁", c:"k-say k-res", t:resText(m[1])};
  const sym = [["»","💬","k-say"],["☁","☁️","k-cloud"],["◆","🔬","k-cloud"],["⇄","🔁","k-bridge"],["▶","▶️","k-task"],
    ["✔","✅","k-ok"],["✘","❌","k-err"],["⚠","⚠️","k-warn"],["❗","❗","k-warn"],["·","•","k-fix"],
    ["→","↳","k-fix"],["⏸","⏸️","k-warn"],["↻","🔄","k-dim"],["⚙","⚙️","k-dim"],["❓","❓","k-ask"],
    ["🛡","🛡️","k-cloud"],["🟠","🟠","k-cloud"],["💰","💰","k-warn"],["💡","💡","k-plan"],["🔀","🔀","k-warn"],["👁","👁️","k-bridge"],["📝","📝","k-bridge"],["🎓","🎓","k-plan"],["ℹ","ℹ️","k-dim"]];
  for (const [s, i, c] of sym) if (t.startsWith(s)) return {i, c, t: t.slice(s.length).replace(/^\uFE0F?\s?/, "")};
  if (/^test:\s/.test(t)) return {i:"🧪", c:"k-test mono", tag:"test", t: t.slice(5).trim()};
  if (/^(Testkørsel|kører test)/i.test(t)) return {i:"🧪", c:"k-test mono", t};
  if (/worker arbejder|mellem modelkald/.test(t)) return {i:"⏳", c:"k-dim", t: t.replace(/^worker arbejder \.\.\. \d+ min · (?=venter på )/, "")};
  if (/^(review kostede|deepseek: \d|worker brugte|worker fik|\(i alt)/i.test(t)) return {i:"📊", c:"k-dim", t};
  if (/^(planlægning|planlægger|DeepSeek-planner|Claude-planner|lokal planlægger)/i.test(t)) return {i:"🧠", c:"k-plan", t};
  if (/^(Test-review|Rapport-review|Review af milepælen|test-reviewet|reviewet|(Milepæl-review|Fejl-review|Karakter til workeren|Snydvagt):)/i.test(t)) return {i:"🔎", c:"k-cloud", t};
  if (/^(Worker:|Push-beskeder|Cloud-|Live-visning|dsh-worker bruger)/.test(t)) return {i:"⚙️", c:"k-dim", t};
  if (/^\[\w\] /.test(t) || /\? \[\w\]/.test(t) || /\[\w\] [^\[]+\/ \[\w\]/.test(t)) return {i:"❓", c:"k-ask", t};
  if (/^={3,}.*={3,}$/.test(t)) return {i:"🚀", c:"k-start", t: t.replace(/^=+\s*|\s*=+$/g, "")};
  if (/^færdig når:/.test(t)) return {i:"", c:"k-dim", t};
  const old = cls(t);
  return {i:"", c: old === "l-err" ? "k-err" : old === "l-ok" ? "k-ok" : old === "l-warn" ? "k-warn" : "", t};
}
let logCtxLast = -99, logMin = "";   // logMin: the minute shown last; the same minute is not repeated on every row
// The worker's result often arrives as ```json { "summary": "…" }: show just the summary.
function resText(t){
  const raw = String(t).replace(/^\s*```(?:json)?\s*/i, "").replace(/\s*```\s*$/, "");
  const sm = raw.match(/"summary"\s*:\s*"((?:[^"\\]|\\.)*)"?/);
  if (sm) return sm[1].replace(/\\n/g, " ").replace(/\\"/g, '"').replace(/\\\\/g, "\\");
  return raw;
}
function toolCls(t){
  t = String(t).toLowerCase();
  return /^(read|glob|grep|ls|list|find|search)$/.test(t) ? "t-read" : /^(edit|write|multiedit|apply_patch|patch)$/.test(t) ? "t-edit"
       : /^(pwsh|bash|shell|powershell|cmd)$/.test(t) ? "t-run" : t === "ghidra" ? "t-gh" : t === "rea" ? "t-rea" : "t-oth";
}
// Whose row it is. The job alone ("spejder") read as a kind of tool call, so the rows of an agent carry its name.
function whoTag(k, cb){
  if (!k.who) return "";
  const job = esc(crewIs(k.who).n);
  if (!cb) return `<span class="who">${k.tag ? "" : "agent · "}${job}</span>`;
  return `<b class="crn" style="color:${cb.c}">${cb.name}</b>` + (k.tag ? "" : `<span class="who">agent · ${job}</span>`);
}
// "billede a\b.png beskrevet af qwen (3 s) #1a2b3c4d": the id is the kept copy; older lines have none.
function lookOf(t){
  const m = t.match(/^(billede|video) (.+) (beskrevet af .+?)(?: #([0-9a-f]{8}))?$/);
  return m && (m[4] || m[1] === "billede") ? {id: m[4] || "", path: m[2], html: `${m[1]} <u>${esc(m[2])}</u> ${esc(m[3])}`} : null;
}
function logRow(line){
  line = line.replace(/\r/g, "");
  if (!line.trim()) return `<div class="lr blank"></div>`;
  let tm = "", body = line, m = line.match(/^\[(\d\d:\d\d:\d\d)\]\s?(.*)$/);
  if (m) { tm = m[1]; body = m[2]; }
  const ind = body.length - body.trimStart().length;
  const k = kind(body.trim());
  let txt = k.t, ctx = "";
  const cm = txt.match(/\s*\[kontekst (\d+k)\/(\d+k) = (\d+)%\]\s*$/);
  if (cm) { txt = txt.slice(0, cm.index); const p = +cm[3];
    // the context share only shows when it moved: 22 %, 22 %, 22 % on every row is noise
    if (Math.abs(p - logCtxLast) >= 3 || p >= 70) {
      logCtxLast = p;
      ctx = `<span class="ctx${p >= 85 ? " max" : p >= 70 ? " hi" : ""}" title="kontekst ${cm[1]}/${cm[2]}">${p}%</span>`;
    } }
  if (k.c.startsWith("k-task")) logCtxLast = -99;
  waitNote(logWait, body.trim());
  if (k.tag === "venter") txt = waitText(logWait, +(txt.match(/op til (\d+) s/) || [])[1]);
  const pad = !tm && ind > 3 ? ` style="padding-left:${Math.min(ind - 3, 6) * 0.3}em"` : "";
  txt = stripRoot(txt);
  let html = esc(txt), extra = "", attr = "";
  const lk = k.i === "👁️" && lookOf(txt);
  if (lk) { html = lk.html; extra = " look"; attr = ` role="button" tabindex="0" title="Se billedet" data-look="${lk.id}" data-path="${encodeURIComponent(lk.path)}"`; }
  if (k.tag && /^(read|edit|write|grep|glob|ls|list|rea)$/i.test(k.tag)) {
    const pm = txt.match(/^[\\\/]?((?:[^\s\\\/]+[\\\/])*)([^\s\\\/]+)$/);
    if (pm) html = `<span class="dir">${escPath(pm[1])}</span><b>${esc(pm[2])}</b>`;
  }
  if (k.tag && /^(read|edit|multiedit|write|apply_patch|grep)$/i.test(k.tag)) {   // a patch can name several files
    const ps = /^apply_patch$/i.test(k.tag) ? txt.split(", ") : [txt];
    if (ps.some(fileOk)) html = ps.map(p => fileLink(p)).join(", ");
  }
  if (k.c.startsWith("k-task")) {
    const tm2 = txt.match(/^(M\d+\.T\d+)\s+(.*?)(\s*\((forsøg \d+)\))?(?:\s*(☁|🛠|🟠)\s*(.+))?$/u);
    if (tm2) html = `<span class="tid">${esc(tm2[1])}</span>${esc(tm2[2])}${tm2[4] ? `<span class="try">${esc(tm2[4])}</span>` : ""}` +
      "";   // the model is shown on the chip row (.tsm .wm)
  }
  if (tm && ind <= 1 && /^k-(ok|err|warn)/.test(k.c)) extra = " bn";
  const hm = tm.slice(0, 5), beat = /worker arbejder|mellem modelkald/.test(body), again = hm && hm === logMin;
  if (hm && !beat) logMin = hm;   // a heartbeat row is replaced later, so it must not carry the minute alone
  const cr = k.who ? crewWho[k.who] : null, cb = CREW[cr];   // the subagent's character: its name on every row, its job where it starts and ends
  return `<div class="lr ${k.c}${extra}${tm ? "" : " cont"}"${attr}><span class="tm${again ? " rep" : ""}">${hm}<i>${tm.slice(5)}</i></span><span class="ic">${cb ? crewIcon(cr) : k.i}</span>` +
    `<span class="tx"${pad}>${whoTag(k, cb)}${k.tag ? `<span class="tag ${toolCls(k.tag)}">${esc(k.tag)}</span><span class="tt">${html}</span>` : html}${ctx}</span></div>`;
}
// Start-up blocks and review reports are folded into cards; everything else is a row.
let logGrp = null, curSec = null, logCnt = {w: 0, e: 0};
let curModel = "";    // the same worker's model name, as the speed test writes it
let curWorker = "";   // the current task's worker, from its start line in the log (icon + model)
function secClose(except){   // fold finished task sections the user has not opened themselves
  document.querySelectorAll("#log .tsec[open]").forEach(d => { if (d !== except && !d.dataset.user && $("#log").className !== "f-err") d.open = false; });
}
// "qwen4-35b-256k:latest" -> "Qwen4 35B · 256k", "deepseek-flash" -> "DeepSeek Flash"
function niceModel(m){
  let ctx = "";
  const parts = String(m || "").trim().replace(/:latest$/, "").replace(/^[^/:]+\//, "").split(/[-_:]/).filter(Boolean).map(w => {
    if (/^\d+k$/i.test(w)) { ctx = w.toLowerCase(); return ""; }
    if (/^\d+(\.\d+)?b$/i.test(w)) return w.toUpperCase();
    if (/^deepseek$/i.test(w)) return "DeepSeek";
    if (/^glm$/i.test(w)) return "GLM";
    if (/^mimo$/i.test(w)) return "MiMo";
    if (/^v\d/i.test(w)) return w.toUpperCase();
    return w.charAt(0).toUpperCase() + w.slice(1);
  }).filter(Boolean);
  return parts.join(" ") + (ctx ? " · " + ctx : "");
}
function tsecs(t){ const m = t.match(/^(\d\d):(\d\d):(\d\d)$/); return m ? +m[1] * 3600 + +m[2] * 60 + +m[3] : null; }
const CFG_RE = /^(Worker:|Push-beskeder|Live-visning|Cloud-review|Cloud-worker|(?:DeepSeek|NVIDIA|Gemini|OpenCode Go)-planner bruger|Claude-planner|Lokal planlægger bruger|dsh-worker bruger|⚙|↻|python .*orchestrator\.py live)/i;
// Why the task's card ends without a result when the same task starts again: a line in the log says that the model never
// answered or was too slow. Then nobody sent the work back.
function cutWhy(body, was){
  if (/^🔀 .+ svarer ikke \(/u.test(body)) return "🔀 modellen svarede ikke";
  if (/^🔀 .+ er for langsom \(/u.test(body)) return "🔀 modellen var for langsom";
  if (/^⚠ workeren kom ikke i gang/u.test(body)) return "⚠ kom ikke i gang";
  return was || "";
}
function logPlace(el, line){
  const raw = line.replace(/\r/g, ""), m = raw.match(/^\[(\d\d:\d\d:\d\d)\]\s?(.*)$/);
  const tm = m ? m[1] : "", body = (m ? m[2] : raw).trim();
  let sm;
  // a task starts: everything until the next task (or a restart) goes into its section
  if (tm && /^▶\s*M\d+\.T\d+/.test(body)) {
    logGrp = null;
    const id = (body.match(/M\d+\.T\d+/) || [""])[0], tr = +((body.match(/\(forsøg (\d+)\)/) || [])[1] || 1);
    if (curSec) { const p = curSec.el; p.classList.remove("run");
      if (!p.matches(".ok,.fail")) { const again = curSec.id === id; p.classList.add(again ? "retry" : "stop");
        p.querySelector(".tsm .st").textContent = again ? curSec.why || "↻ sendt tilbage" : "⏹ afbrudt";
        if (again) p.querySelector("summary .ic").textContent = !curSec.why ? "↩️" : curSec.why.startsWith("🔀") ? "🔀" : "⚠️"; } }
    const wm = body.match(/\s(☁|🛠|🟠)\s*(\S.*)$/), wk = wm ? wm[2].match(/^(dsh)\s*·\s*/i) : null;
    const wnm = niceModel(wk ? wm[2].slice(wk[0].length) : wm ? wm[2] : "");
    const wnh = `<b>${esc(wnm)}</b>`;
    const was = curWorker;
    curWorker = wm ? `${wm[1]} ${wnm}` : "";
    curModel = wm ? wm[2].slice(wk ? wk[0].length : 0).trim() : "";
    if (curWorker !== was) liveTps = 0;   // a new attempt with the same model keeps the last measurement
    const wl = wm ? `<span class="wm" title="${esc(wm[2])}">${wm[1]} Worker ${wnh}</span>` : "";
    logMin = "";
    el.insertAdjacentHTML("beforeend", `<details class="tsec run" open><summary>${logRow(line)}` +
      `<div class="tsm"><span class="st">▶ i gang</span>${tr > 1 ? `<span class="tr">🔁 forsøg ${tr}</span>` : ""}<span class="tn">🔧 0</span><span class="tdl" data-t="${esc(id)}" title="Ændringer, testoutput og review">🧾 detaljer</span>${wl}</div></summary><div class="sb"></div></details>`);
    logMin = "";   // the card's first row shows the time again
    const d = el.lastElementChild;
    curSec = {el: d, body: d.querySelector(".sb"), t0: tsecs(tm), tools: 0, id};
    secClose(d); return;
  }
  const tgt = curSec ? curSec.body : el;
  if ((sm = body.match(/^={3,}\s*(\S+)\s+(\d\d:\d\d):\d\d\s+orchestrator startet.*={3,}$/))) {
    if (curSec) { curSec.el.classList.remove("run");
      if (!curSec.el.matches(".ok,.fail")) curSec.el.querySelector(".tsm .st").textContent = "⏹ afbrudt"; }
    curSec = null;
    el.insertAdjacentHTML("beforeend", `<details class="lgrp g-start"><summary><span>🚀</span><span class="st">Startet ${esc(sm[2])}</span>` +
      `<span class="sm">indstillinger</span><span class="ar">›</span></summary><div class="gb"></div></details>`);
    logGrp = {kind: "start", body: el.lastElementChild.querySelector(".gb"), n: 0}; return;
  }
  if ((sm = body.match(/^((?:Test|Rapport)-review af [\w.]+|Review af milepælen[^:]*):\s?(.*)$/))) {
    tgt.insertAdjacentHTML("beforeend", `<details class="lgrp g-rev"><summary><span>🔎</span><span class="st">${esc(sm[1])}</span>` +
      `<span class="sm">ingen fund</span><span class="ar">›</span></summary><div class="gb"></div></details>`);
    logGrp = {kind: "rev", el: tgt.lastElementChild, body: tgt.lastElementChild.querySelector(".gb"), n: 0};
    logGrp.body.insertAdjacentHTML("beforeend", logRow(sm[2])); return;
  }
  if (logGrp) {
    const keep = logGrp.kind === "start" ? (!body || CFG_RE.test(body)) : (!tm && body !== "" ? true : !tm && !body);
    if (keep) {
      if (body) { logGrp.body.insertAdjacentHTML("beforeend", logRow(raw));
        if (logGrp.kind === "rev" && body.startsWith("·")) { logGrp.n++;
          logGrp.el.querySelector(".sm").textContent = logGrp.n + " fund"; } }
      return;
    }
    logGrp = null;
  }
  let html = logRow(line);
  if (curSec) {
    if (tm) curSec.why = cutWhy(body, curSec.why);
    if (/^\s*▸ /.test(body) || /^▸/.test(body)) { curSec.tools++; curSec.el.querySelector(".tn").textContent = "🔧 " + curSec.tools; }
    const fin = tm && body.match(/^(✔|✘)\s*(M\d+\.T\d+)/);
    if (fin && fin[2] === curSec.id) {
      const ok = fin[1] === "✔", s = curSec.el, t1 = tsecs(tm);
      s.classList.remove("run"); s.classList.add(ok ? "ok" : "fail");
      s.querySelector("summary .ic").textContent = ok ? "✅" : "❌";
      s.querySelector(".tsm .st").textContent = ok ? "✓ bestået" : "✕ fejlet";
      if (curSec.t0 != null && t1 != null) { const wmEl = s.querySelector(".tsm .wm");   // keep the model name last
        (wmEl || s.querySelector(".tsm")).insertAdjacentHTML(wmEl ? "beforebegin" : "beforeend",
          `<span>⏱ ${dur(((t1 - curSec.t0) + 86400) % 86400)}</span>`); }
    }
  }
  if (tm && /k-err/.test(html.slice(0, 40))) logCnt.e++;
  if (tm && /k-warn/.test(html.slice(0, 40))) logCnt.w++;
  if (/worker arbejder|mellem modelkald/.test(body)) {   // keep only the newest heartbeat in a row
    html = html.replace('class="lr ', 'class="lr hb ');
    const last = tgt.lastElementChild; if (last && last.classList.contains("hb")) last.remove();
  }
  // The same call or remark over and over (a worker asking again and again) is one row with a counter.
  const key = tm && /^[▸»] /.test(body) ? body.replace(/\s*\[kontekst [^\]]*\]\s*$/, "") : "";
  if (key) {
    const rows = [];
    for (let r = tgt.lastElementChild; r && rows.length < 2; r = r.previousElementSibling) if (!r.classList.contains("hb")) rows.push(r);
    const waiting = r => /^▸ (wait_agent|job_output)\b/.test(r.dataset.key || "");
    const same = rows[0] && rows[0].dataset.key === key ? rows[0]
      : rows[1] && rows[1].dataset.key === key && (waiting(rows[0]) || waiting(rows[1])) ? rows[1] : null;
    if (same) {
      same.dataset.n = (+same.dataset.n || 1) + 1;
      if (!same.querySelector(".rn")) same.querySelector(".tx").insertAdjacentHTML("beforeend", ` <b class="rn"></b>`);
      same.querySelector(".rn").textContent = "×" + same.dataset.n;
      return;
    }
  }
  tgt.insertAdjacentHTML("beforeend", html);
  if (key) tgt.lastElementChild.dataset.key = key;
}
function logCount(){
  [["#lcw", logCnt.w], ["#lce", logCnt.e]].forEach(([id, n]) => { const e = $(id); e.textContent = n; e.classList.toggle("on", n > 0); });
  $("#log").dataset.bad = logCnt.w + logCnt.e;
  if (!$("#logbar").classList.contains("srch")) $("#logn").textContent = "";
}
$("#lfold").onclick = () => {   // fold all task cards, or unfold them when all are folded
  const all = [...document.querySelectorAll("#log .tsec")], open = !all.some(d => d.open);
  all.forEach(d => { d.open = open; d.dataset.user = "1"; });
};
$("#logn").onclick = () => setLogFilter("err");
$("#log").addEventListener("click", e => { const s = e.target.closest(".tsec>summary"); if (s) s.parentElement.dataset.user = "1"; });
$("#log").addEventListener("click", e => {   // not while text is being selected
  const r = e.target.closest(".lr.k-tool"); if (r && !String(getSelection())) r.classList.toggle("full");
});
$("#log").addEventListener("click", e => { const r = e.target.closest(".lr.look"); if (r && !String(getSelection())) lookOpen(r.dataset.look, decodeURIComponent(r.dataset.path)); });
$("#log").addEventListener("keydown", e => { if ((e.key === "Enter" || e.key === " ") && e.target.matches(".lr.look")) { e.preventDefault(); e.target.click(); } });
$("#lsb").onclick = () => {
  const bar = $("#logbar"), on = !bar.classList.toggle("srch");
  if (on) { $("#lq").value = ""; logSearch(); logCount(); } else { $("#lq").focus(); $("#logn").textContent = ""; }
  $("#lsb").textContent = on ? "🔍" : "✕";
};
$("#lq").addEventListener("input", () => logSearch());
function logSearch(){
  const q = $("#lq").value.trim().toLowerCase(); let n = 0;
  document.querySelectorAll("#log .lr").forEach(r => {
    if (r.closest("summary")) return;
    const hit = !q || r.textContent.toLowerCase().includes(q);
    r.classList.toggle("nohit", !hit);
    if (q && hit) { n++; const s = r.closest(".tsec"); if (s) s.open = true; const g = r.closest(".lgrp"); if (g) g.open = true; }
  });
  if (q) $("#logn").textContent = n + " fund";
}
function setLogFilter(f){
  $("#log").className = f === "all" ? "" : "f-" + f;
  if (f === "err") document.querySelectorAll("#log .tsec").forEach(d => d.open = true);
  else if (curSec) secClose(curSec.el);
  document.querySelectorAll("#logbar [data-f]").forEach(b => b.classList.toggle("on", b.dataset.f === f));
  try { localStorage.orchLogF = f; } catch (e) {}
  if (follow.log) { const b = $("#p-log"); b.scrollTop = b.scrollHeight; }
}
document.querySelectorAll("#logbar [data-f]").forEach(b => b.onclick = () => setLogFilter(b.dataset.f));
setLogFilter((() => { try { return localStorage.orchLogF || "all"; } catch (e) { return "all"; } })());
function logFeed(text, reset){
  const el = $("#log"), box = el.parentElement;
  if (reset) { el.innerHTML = ""; logCarry = ""; logLines = []; crewBusy = {}; crewWho = {}; logWait = {on: "", test: false}; logGrp = null; curSec = null; logCnt = {w: 0, e: 0}; }
  const old = document.getElementById("logtail"); if (old) old.remove();
  if (text) {
    const lines = (logCarry + text.replace(/\r/g, "")).split("\n");
    logCarry = lines.pop();
    if (lines.length) {
      for (const ln of lines) { crewNote(ln); logPlace(el, ln); }
      logLines = logLines.concat(lines).slice(-400);
      while (el.childElementCount > 2500) el.firstElementChild.remove();
    }
  }
  if (logCarry.trim()) (curSec ? curSec.body : el).insertAdjacentHTML("beforeend", logRow(logCarry).replace('<div class="lr', '<div id="logtail" class="lr'));
  logCount();
  if ($("#lq").value.trim()) logSearch();
  if (follow.log) box.scrollTop = box.scrollHeight;
}

function ago(s){ s = Math.max(0, s|0); return s < 90 ? s+" s" : s < 5400 ? Math.round(s/60)+" min" : (s/3600).toFixed(1)+" t"; }

function lastBeat(){
  const lines = logLines;
  for (let i = lines.length-1; i >= 0 && i > lines.length-300; i--)
    if (/worker arbejder|planlægger|modelkald|kører test|Testkørsel/i.test(lines[i])) return lines[i].trim();
  return "";
}

// quick switch of planner or worker from the header; saved now, used from the next task
let lastRun = null;
// The worker's speed in the header. The proxy times only calls that write for 3 seconds or more, and a fast model with
// short answers (Gemini Flash Lite) hardly ever does that; then the model's newest speed test is shown, marked ≈.
let spdRes = [], spdAt = 0;
function spdLoad(){
  if (Date.now() - spdAt < 600000) return;
  spdAt = Date.now();
  fetch("/api/speed", {cache: "no-store"}).then(r => r.json()).then(d => { spdRes = d.results || []; }).catch(() => {});
}
function workerSpeed(log, live, model, res){   // {v, tip} or null
  const v = log ? parseFloat(String(log).replace(",", ".")) : live;
  if (v) return {v: Math.abs(v), about: v < 0, tip: "Workerens senest målte hastighed" + (v < 0 ? " (omtrentlig)" : "")};
  const id = m => String(m || "").replace(/:latest$/, ""), x = model && (res || []).find(r => id(r.model) === id(model)), n = x && x.now;
  return n && n.tps ? {v: n.tps, about: true, tip: `Fra hastighedstesten ${String(n.time || "").slice(0, 16)}. Modellens svar er for korte til at måle, mens den arbejder`} : null;
}
function priceTag(m, o, cls){   // what a cloud model costs, as a small mark after its name ("" = nothing to say)
  const g = (o.go_prices || {})[m], usd = n => "$" + String(n).replace(".", ",");
  if (g) return !g.mark ? "" : `<span class="${cls} ${g.mark}" title="${usd(g.in)} ind og ${usd(g.out)} ud pr. mio. tokens. Go-abonnementet rækker til ca. ${g.calls.toLocaleString("da-DK")} kald på 5 timer">${g.mark === "low" ? "billigst" : "dyrest"}</span>`;
  return ((o.cloud_models || {}).deepseek || []).includes(m) ? `<span class="${cls} usd" title="Betales med din DeepSeek-kredit">koster kredit</span>` : "";
}
const ctxTxt = k => !k ? "" : k >= 1000 ? Math.round(k / 1024) + "M" : k + "k";
function speedTxt(n){   // a model's newest speed test in a few words ("" = never tested)
  if (!n || !n.time) return "";
  const d = new Date(n.time.replace(" ", "T")), e = n.error || "";
  return (n.tps ? `⚡ ${n.tps < 10 ? n.tps.toFixed(1).replace(".", ",") : Math.round(n.tps)} tok/s` : /^Svarer ikke/.test(e) ? "svarede ikke" : /^Nede/.test(e) ? "nede" : "fejlede") +
    (d.toDateString() !== new Date().toDateString() ? ` · ${d.getDate()}/${d.getMonth() + 1}` : "");
}
function scoreTxt(scores, m){   // a worker model's average score over its milestones ("" = none yet)
  const x = (scores || {})[String(m || "").replace(/:latest$/, "")];
  return x ? `⭐ ${String(x.avg).replace(".", ",")} (${x.n})` : "";
}
// ❤️ Favourites: the models with a heart, "provider:model". They are kept on the PC, the same for every project and device,
// and stand at the top of every model list. A local model with the cloud as its helper is a choice of its own (local+sky).
let favs = [];
async function favLoad(){ try { const j = await (await fetch("/api/favorites", {cache: "no-store"})).json(); if (Array.isArray(j.favorites)) favs = j.favorites; } catch (e) {} }
function favKey(who, m){ m = String(m || "").replace(/:latest$/, ""); return who && m ? who + ":" + m : ""; }
function favHeart(key){   // "" as key: a choice that is not a model, with nothing but the room for the heart
  const on = favs.includes(key), t = on ? "Fjern fra favoritter" : "Gør til favorit, så den står øverst i listerne";
  return !key ? "<i></i>" : `<button type="button" class="fv${on ? " on" : ""}" data-fav="${esc(key)}" aria-pressed="${on}" aria-label="${t}" title="${t}">${on ? "♥" : "♡"}</button>`;
}
function favClicks(box, draw){   // the list is drawn again with the row kept under the finger; a list at its top shows its new favourite
  box.querySelectorAll("button.fv").forEach(b => b.onclick = async () => {
    const key = b.dataset.fav, on = !favs.includes(key);
    try { favs = (await post("/api/favorite", {model: key, on})).favorites; } catch (e) { toast("Fejl: " + e.message); return; }
    const top = box.scrollTop, h = box.scrollHeight; draw(); box.scrollTop = top ? top + box.scrollHeight - h : 0;
    toast(on ? "❤️ Favorit: står nu øverst i listerne" : "Ikke længere favorit");
  });
}
function favOptions(sel){   // a plain <select> cannot have hearts, but it shows the favourites first
  const has = v => favKey(...(v === "deepseek" ? [v, "deepseek-flash"] : [v.split(":")[0], v.split(":").slice(1).join(":")])), all = [...sel.options];
  const mine = favs.map(k => all.find(o => has(o.value) === k)).filter(Boolean); if (!mine.length) return;
  const g = document.createElement("optgroup"); g.label = "❤️ Favoritter"; g.append(...mine.map(o => { const c = o.cloneNode(true), p = o.value.split(":")[0]; if (/^(nvidia|gemini|opencode)$/.test(p)) c.textContent += " · " + PLN[p]; return c; })); sel.prepend(g);
}
favLoad();
const isStrata = m => /^(strata|neutrino)-/.test(m || "");   // the models in strata_server.py: their own server, not Ollama
// The graphics card holds one of them, so planner and worker can only use the same one.
function strataInUse(st, lastRun){
  const cl = st.cloud || (lastRun && lastRun.cloud_only ? "only" : "auto");
  const w = st.worker !== "claude" && cl !== "only" && isStrata(st.dsh_model) ? st.dsh_model : "";
  const p = st.planner === "local" && isStrata(st.local_model) ? st.local_model : "";
  return {worker: w, planner: p};
}
async function qpOpen(kind){
  if (!setData) { try { setData = await (await fetch("/api/settings", {cache:"no-store"})).json(); } catch (e) { toast("Kunne ikke hente indstillinger"); return; } }
  const o = setData.options || {}, st = setData.settings || {}, nv = (o.cloud_models || {}).nvidia || [], gm = (o.cloud_models || {}).gemini || [], go = (o.cloud_models || {}).opencode || [], items = [];
  const g = t => items.push({g: t}), add = (label, ch, cur, note) => items.push({label, ch, cur, note});
  const rev = /^rev:/.test(kind) ? kind.slice(4) : "";
  if (rev) items.push(...revItems(rev, st, o, lastRun));
  else if (kind === "planner") {
    const p = st.planner || (lastRun && lastRun.planner) || "deepseek";
    g("Sky");
    add("☁ DeepSeek", {planner: "deepseek"}, p === "deepseek", "fik 87 i testen");
    for (const [k, n] of [["opus", "Opus"], ["sonnet", "Sonnet"], ["haiku", "Haiku"]])
      add("🟠 Claude · " + n, {planner: "claude", claude_model: k}, p === "claude" && (st.claude_model || "") === k, "abonnement");
    g("NVIDIA");
    for (const m of nv) add("☁ " + niceModel(m), {planner: "nvidia", nvidia_planner_model: m}, p === "nvidia" && (st.nvidia_planner_model || "") === m);
    g("Google Gemini (gratis kvote)");
    for (const m of gm) add("☁ " + niceModel(m), {planner: "gemini", gemini_planner_model: m}, p === "gemini" && (st.gemini_planner_model || "") === m);
    g("OpenCode Go (abonnement)");
    for (const m of go) add("☁ " + niceModel(m), {planner: "opencode", opencode_planner_model: m}, p === "opencode" && (st.opencode_planner_model || "deepseek-v4.1-flash") === m);
    g("Lokal");
    const lm = (o.strata || []).concat((o.ollama || []).filter(m => !/embed/i.test(m))), base = m => String(m || "").replace(/:latest$/, ""), lcur = base(st.local_model || "qwen4-35b-64k");
    const used = strataInUse(st, lastRun).worker;
    for (const m of lm) {
      add("🖥 " + niceModel(m), {planner: "local", local_model: m}, p === "local" && base(m) === lcur);
      if (used && isStrata(m) && m !== used) items[items.length - 1].off = "Workeren bruger " + niceModel(used).replace(/ · \d+k\b/, "");
    }
    if (!lm.length) add("🖥 Lokal model", {planner: "local"}, p === "local", st.local_model ? niceModel(st.local_model) : "");   // Ollama does not answer
  } else if (kind === "cloud") {
    const claude = (st.worker || (lastRun && lastRun.worker)) === "claude";
    const cl = st.cloud || (lastRun && lastRun.cloud_only ? "only" : lastRun && lastRun.no_cloud ? "off" : "auto"), pr = st.cloud_provider || "deepseek", cm = cloudModelOf(st);
    g("Hvornår skyen bruges");
    if (claude) {
      add("☁ Til reviews", {cloud: "auto"}, cl !== "off", "Claude laver opgaverne");
      add("🚫 Slet ikke", {cloud: "off"}, cl === "off");
    } else {
      add("☁ Til alle opgaver", {cloud: "only"}, cl === "only", "kun sky");
      add("🖥 Når den lokale model fejler", {cloud: "auto"}, cl === "auto", "lokal først");
      add("🔎 Kun til reviews", {cloud: "reviews"}, cl === "reviews", "lokal worker");
      add("🚫 Slet ikke", {cloud: "off"}, cl === "off", "kun lokal");
      const on = cl === "off" || cl === "reviews" ? {cloud: "auto"} : {};   // choosing a cloud model turns the cloud worker on
      for (const [k, n] of [["deepseek", "DeepSeek"], ["nvidia", "NVIDIA"], ["gemini", "Google Gemini (gratis kvote)"], ["opencode", "OpenCode Go (abonnement)"]]) {
        const ms = (o.cloud_models || {})[k] || []; if (ms.length) g("Sky-model · " + n);
        for (const m of ms) add("☁ " + niceModel(m), {...on, cloud_provider: k, cloud_model: m}, pr === k && cm === m);
      }
    }
  } else {
    const onC = (st.worker || (lastRun && lastRun.worker)) === "claude";
    const cl = onC ? "claude" : st.cloud || (lastRun && lastRun.cloud_only ? "only" : "auto"), pr = st.cloud_provider || "deepseek";
    g("Claude Code (alle opgaver, dit abonnement)");
    for (const [k, n, t] of [["opus", "Opus", "stærkest"], ["haiku", "Haiku", "hurtigst"]])
      add("🟠 Claude · " + n, {worker: "claude", claude_worker_model: k}, onC && (st.claude_worker_model || "opus") === k, t);
    g("Sky · DeepSeek (alle opgaver)");
    add("☁ DeepSeek Flash", {worker: "dsh", cloud: "only", cloud_provider: "deepseek", cloud_model: ""}, cl === "only" && pr === "deepseek");
    for (const [k, n, ms] of [["opencode", "OpenCode Go (abonnement, alle opgaver)", go], ["nvidia", "NVIDIA (gratis, alle opgaver)", nv], ["gemini", "Google Gemini (gratis kvote, alle opgaver)", gm]]) {
      if (ms.length) g("Sky · " + n);
      for (const m of ms) add("☁ " + niceModel(m), {worker: "dsh", cloud: "only", cloud_provider: k, cloud_model: m}, cl === "only" && pr === k && cloudModelOf(st) === m);
    }
    // Google Antigravity (the `agy` CLI): its own models, signed in with the Antigravity account, not the Gemini API key above.
    const onA = (st.worker || (lastRun && lastRun.worker)) === "antigravity";
    g("Antigravity (agy, alle opgaver, egen konto)");
    const agyOn = st.agy_model || o.agy_default;
    for (const [m, note] of (o.agy_models || [[o.agy_default || "Gemini Helium (Medium)", ""]]))
      add("◆ " + m, {worker: "antigravity", agy_model: m === o.agy_default ? "" : m}, onA && agyOn === m, note);
    g("Lokal (dit grafikkort)");
    // A local worker must not turn the cloud reviews off by itself. They stay off when the cloud is turned off, and when the
    // planner is local too: then the choice means that everything stays on this PC.
    const skyPlan = (st.planner || (lastRun && lastRun.planner) || "deepseek") !== "local";
    const only = cl === "reviews" || (st.cloud !== "off" && skyPlan) ? "reviews" : "off", revs = only === "off" ? "uden sky-reviews" : "med sky-reviews";
    for (const m of (o.dsh || [])) add("🖥 " + niceModel(m), {cloud: only, worker: "dsh", dsh_model: m}, cl === only && st.dsh_model === m, revs);
    for (const m of (o.dsh || []).slice(0, 3)) add("🖥 " + niceModel(m) + " + sky ved fejl", {cloud: "auto", worker: "dsh", dsh_model: m}, cl === "auto" && st.dsh_model === m, "skyen tager over");
  }
  const plan = strataInUse(st, lastRun).planner;
  if (kind === "worker" && plan) for (const x of items) if (x.ch && isStrata(x.ch.dsh_model) && x.ch.dsh_model !== plan) {
    x.ch = {...x.ch, local_model: x.ch.dsh_model};
    x.note = (x.note ? x.note + " · " : "") + "planlæggeren skifter med";
  }
  const favReady = favLoad();
  let sp = []; try { sp = (await (await fetch("/api/speed", {cache: "no-store"})).json()).results || []; } catch (e) {}
  let wsc = {}; if (kind === "worker") try { const r = await fetch("/api/worker-scores", {cache: "no-store"}); if (r.ok) wsc = await r.json(); } catch (e) {}
  // Antigravity's model: its name as agy lists it, and a short id for favourites and speed tags ("agy-gemini-helium" for the
  // default, as before the choice existed, so an old favourite still works)
  const agyName = ch => ch.agy_model || o.agy_default || "Gemini Helium (Medium)";
  const agySlug = m => m === (o.agy_default || "Gemini Helium (Medium)") ? "agy-gemini-helium"
    : "agy-" + m.toLowerCase().replace(/[()]/g, "").trim().replace(/\s+/g, "-");
  const starOf = ch => { const m = ch.claude_worker_model ? "claude-" + ch.claude_worker_model : ch.worker === "antigravity" ? "antigravity " + agyName(ch) : modelOf(ch), t = scoreTxt(wsc, m), x = wsc[String(m).replace(/:latest$/, "")];
    return t ? ` <span class="st" title="Gennemsnit af ${cnt(x.n, "milepæl", "milepæle")} i alle projekter${!x.judged ? ", regnet ud fra tallene" : x.reviewed ? "" : ", uden reviews at bygge på"}">${t}</span>` : ""; };
  const revM = new Map(items.filter(x => rev && x.ch).map(x => [x.ch, x.m]));
  const modelOf = ch => revM.has(ch) ? revM.get(ch) : ch.worker === "antigravity" ? agySlug(agyName(ch)) : ch.local_model || ch.nvidia_planner_model || ch.gemini_planner_model || ch.opencode_planner_model || ch.dsh_model || ch.cloud_model || ch.claude_model || ch.claude_worker_model || (ch.planner === "deepseek" ? st.deepseek_model || "deepseek-flash" : ch.planner === "local" ? st.local_model : ch.cloud_provider === "deepseek" ? "deepseek-flash" : "");
  const local = ch => ch.planner === "local" || ch.local_model || ch.dsh_model || ch.test_reviewer === "local" || Object.values(ch).some(v => /^local:/.test(v));
  const priceOf = ch => { const t = local(ch) ? "" : priceTag(modelOf(ch), o, "pr"); return t ? " " + t : ""; };
  const ctxOf = ch => {   // context window; a local planner runs with 64k, on Strata with the model's own
    const m = modelOf(ch), k = ch.planner === "local" && !isStrata(m) ? 64 : (o.contexts || {})[m] || +(/-(\d+)k\b/.exec(m || "") || [])[1];
    return m || ch.planner ? `<b class="cx">${ctxTxt(k)}</b>` : "";
  };
  const thinkOf = ch => { const m = modelOf(ch), t = rev ? "" : ch.planner === "local" && isStrata(m) ? "" : thinkTxt(m); return t ? `<span class="tk" title="${esc(thinkTip(m))}">${esc(t)}</span>` : ""; };
  const tag = ch => {   // the model's newest speed test
    const m = modelOf(ch), x = m && sp.find(v => v.model === m), n = x && x.now; if (!n || !n.time) return "";
    const tip = `Hastighedstest ${n.time.slice(0, 16)}` + (n.error ? `: ${n.error}` : "") + (x.usual ? `. Normalt ${Math.round(x.usual)} tok/s` : "");
    return `<em class="${!n.tps ? "bad" : n.tps < 15 ? "slow" : ""}" title="${esc(tip)}">${speedTxt(n)}</em>`;
  };
  const whoOf = x => rev ? x.who : x.ch.worker === "antigravity" ? "antigravity" : x.ch.dsh_model ? (x.ch.cloud === "auto" ? "local+sky" : "local") : x.ch.planner || (x.ch.claude_worker_model ? "claude" : x.ch.cloud_provider);
  for (const x of items) if (x.ch) x.fav = favKey(whoOf(x), modelOf(x.ch));
  const row = (x, i, top) => { const note = x.note || (top && !rev && /^(nvidia|gemini|opencode)$/.test(whoOf(x)) ? PLN[whoOf(x)] : "");   // two providers can have the same model
    return `<div class="fvr"><button class="qo${x.cur ? " cur" : ""}${x.off ? " off" : ""}" data-i="${i}"${x.off ? ' aria-disabled="true"' : ""}><span class="nm">${esc(x.label.replace(/ · \d+k\b/, ""))}${x.cur ? " ✓" : ""}${priceOf(x.ch)}${starOf(x.ch)}${thinkOf(x.ch)}${x.off ? `<span class="why">${esc(x.off)}</span>` : ""}</span><span class="qr">${note ? `<small>${esc(note)}</small>` : ""}${ctxOf(x.ch)}${tag(x.ch) || "<em></em>"}</span></button>${favHeart(x.fav)}</div>`; };
  await favReady;
  const draw = () => {
  const mine = favs.map(k => items.findIndex(x => x.fav === k)).filter(i => i >= 0);
  $("#qpb").innerHTML = `<h3>${{planner: "🧠 Vælg planlægger", cloud: "☁ Vælg, hvordan skyen bruges"}[kind] || (rev ? "🔎 Vælg " + REVS[rev][0].toLowerCase() : "🛠 Vælg worker")}</h3>` +
    `<div class="qn">${state && state.running ? "Gemmes nu og bruges fra næste forsøg eller opgave. Det forsøg, der kører, gøres færdigt først." : "Gemmes nu og bruges, næste gang orchestratoren startes."}${rev ? ` ${REVS[rev][1]}.` : ""} 256k eller 1M er, hvor mange tokens modellen kan rumme${kind !== "planner" && !rev ? " (orchestratoren bruger højst 256k af dem hos sky-modellerne)" : ""}.${rev ? "" : ` 💭 er, hvad ⚙ → ${kind === "planner" ? "Planlægger" : "Worker"}-tænkning kan sættes til hos modellen.`}${go.length ? " Billigst og dyrest gælder OpenCode Go: hvor mange kald abonnementet rækker til." : ""}${sp.length ? " ⚡ er farten i den seneste hastighedstest." : ""}${Object.keys(wsc).length ? " ⭐ er workerens gennemsnitskarakter (antal milepæle i parentes)." : ""}</div>` +
    (mine.length ? `<div class="qg">❤️ Favoritter</div>` + mine.map(i => row(items[i], i, true)).join("") : "") +
    items.map((x, i) => x.g ? `<div class="qg">${esc(x.g)}</div>` : row(x, i)).join("");
  favClicks($("#qpb"), draw);
  $("#qpb").querySelectorAll(".qo").forEach(b => b.onclick = async () => {
    const x = items[+b.dataset.i];
    if (x.off && rev) { toast(x.off + ". Slå den til under Cloud-worker i ⚙, eller vælg en lokal model."); return; }
    if (x.off) { toast(x.off + ". Kun én af de modeller kan være på grafikkortet ad gangen."); return; }
    try {
      const j = await post("/api/settings", {changes: x.ch});
      if (setLoaded && setData) {   // the ⚙ tab is built: show the choice there, and keep what the user has changed but not saved
        const kept = setChanges(); for (const k in x.ch) delete kept[k];
        setData.settings = j.settings; setData.saved = Date.now() / 1000;
        if (state) state.settings_pending = !!state.running;
        buildSettings({...j.settings, ...kept});
      } else setData = null;
      toast(`✔ ${x.label.replace(/^\S+\s/, "")}: gemt, bruges ${state && state.running ? "fra næste forsøg eller opgave" : "ved næste start"}`); }
    catch (e) { toast("Fejl: " + e.message); }
    $("#qpick").classList.remove("on");
  });
  };
  draw(); $("#qpb").scrollTop = 0;
  $("#qpick").classList.add("on");
}
// A switch outside the ⚙ tab: its setting is saved at once. False = not saved (a toast has said why).
async function saveSwitch(changes){
  try {
    const j = await post("/api/settings", {changes});
    if (setLoaded && setData) {   // the ⚙ tab is built: show it there too, and keep what is changed but not saved
      const kept = setChanges(); for (const k in changes) delete kept[k];
      setData.settings = j.settings; setData.saved = Date.now() / 1000; buildSettings({...j.settings, ...kept});
    } else setData = null;
    if (state) state.settings_pending = !!state.running;
    return true;
  } catch (e) { toast("Ikke gemt: " + e.message); return false; }
}
// The "kun sky" switch: on = every task goes to the cloud; off = only the local model, which never costs money.
async function skyToggle(btn){
  const on = !btn.classList.contains("on");
  btn.disabled = true;
  if (await saveSwitch({cloud: on ? "only" : "off"})) {
    btn.classList.toggle("on", on); btn.setAttribute("aria-checked", on);
    if (state) state.sky_only = on;
    toast((on ? "☁ Kun sky er slået til" : "🖥 Kun sky er slået fra: den lokale model laver opgaverne, uden reviews i skyen") +
      (state && state.running ? " fra næste forsøg eller opgave" : ""));
  }
  btn.disabled = false;
}
document.addEventListener("click", e => {
  const k = e.target.closest("#hpw button.sky"); if (k) { skyToggle(k); return; }
  const b = e.target.closest("#hpw button.pw, #setstat button.sb, #revs button, #setform button[data-qp]"); if (b) { qpOpen(b.dataset.qp); return; }
  if (e.target.id === "qpick") $("#qpick").classList.remove("on");
});
document.addEventListener("keydown", e => { if (e.key === "Escape") $("#qpick").classList.remove("on"); });
// A right-click on a reviewer in the header turns it off, or on again.
let revSaving = false;
async function revToggle(role){
  if (revSaving) return;
  revSaving = true;
  try {
    const st = (await (await fetch("/api/settings", {cache: "no-store"})).json()).settings || {};   // as saved now, also from the phone
    const r = ((state && state.reviewers) || []).find(x => x.key === role), name = REVS[role][0], wasOff = revIsOff(role, st);
    if (!wasOff && r && (r.next || r).who === "off") { toast(`${name} er fra, fordi skyen er slået fra. Venstreklik, og vælg en lokal model`); return; }
    if (!await saveSwitch(revFlip(role, st))) return;
    toast((wasOff ? `✔ ${name} er slået til` : role === "guard" ? "🚫 Snydvagtens dommer er slået fra: du bliver selv spurgt" : `🚫 ${name} er slået fra`) +
      (state && state.running ? " fra næste forsøg eller opgave" : ""));
    pollSoon(0);
  } catch (e) { toast("Fejl: " + e.message); }
  finally { revSaving = false; }
}
document.addEventListener("contextmenu", e => {
  const b = e.target.closest("#revs button"); if (b) { e.preventDefault(); revToggle(b.dataset.qp.slice(4)); }
});
// ---------------------------------------------------------------- info panels (computer only)
let infoLast = "";
const BRAIN = `<svg viewBox="0 0 100 100" aria-hidden="true"><path d="M48 16c-6-8-22-6-24 6-11 1-16 13-10 21-8 7-6 21 4 24-2 11 9 19 19 15 3 6 11 6 11-1z"/><path d="M52 16c6-8 22-6 24 6 11 1 16 13 10 21 8 7 6 21-4 24 2 11-9 19-19 15-3 6-11 6-11-1z"/><path d="M24 22c1 7 7 10 13 8M14 43c7-3 13 0 15 6M18 67c3-7 10-9 16-6M37 82c-3-7 0-12 6-13M48 42c-7-1-11 3-11 9M76 22c-1 7-7 10-13 8M86 43c-7-3-13 0-15 6M82 67c-3-7-10-9-16-6M63 82c3-7 0-12-6-13M52 56c7-1 11 3 11 9"/></svg>`;
const GEAR = `<svg viewBox="0 0 100 100" aria-hidden="true"><path d="M43 8h14l3 12 8 3 11-6 10 10-6 11 3 8 12 3v14l-12 3-3 8 6 11-10 10-11-6-8 3-3 12H43l-3-12-8-3-11 6-10-10 6-11-3-8-12-3V49l12-3 3-8-6-11 10-10 11 6 8-3z" transform="translate(0 -6)"/><circle cx="50" cy="50" r="15"/></svg>`;
const AG_NAME = {plan: "PLANLÆGGER", review: "REVIEWER", tip: "TÆNKER"};
const clock = s => Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
// The cards are built once and only changed, so the animations do not start over at every poll.
function agentsDraw(box, busy){
  if (!box.firstElementChild) box.innerHTML = `<div class="ag brain">${BRAIN}<b></b><small></small></div><div class="ag">${GEAR}<b></b><small></small></div>`;
  const [p, w] = box.children, pl = busy.planner, wk = busy.worker;
  const set = (el, cls, name, sub) => { if (el.className !== cls) el.className = cls;
    el.children[1].textContent = name; el.children[2].textContent = sub; el.title = sub; };
  set(p, "ag brain" + (pl ? " on " + pl.kind : ""), pl ? AG_NAME[pl.kind] : "PLANNER", pl ? pl.text + " · " + clock(pl.seconds) : "holder fri");
  set(w, "ag" + (wk ? " on work" : ""), "WORKER", wk ? "arbejder på " + wk.text : "holder fri");
}
// Who reviews what, left of the header on a wide screen. The one at work right now is blue.
const REVS = {test: ["Test reviewer", "Gennemgår nye og ændrede tests"], milestone: ["Milepæl reviewer", "Gennemgår hele milepælens ændringer, når den er færdig"],
  fail: ["Fejl reviewer", "Hjælper workeren, når en test fejler, eller den går i ring"], worker: ["Worker reviewer", "Giver workeren karakter efter hver milepæl"],
  guard: ["Snydvagt", "Afgør, om en mistænkelig ændring må gemmes"], finish: ["Færdig-tjek", "Holder målet op mod det færdige projekt, når du beder om det"]};
const REV_WHO = {off: "fra", calc: "beregnet", you: "dig"};
function revKind(planner){   // what the review that runs now is about: a key in REVS, "report", or "" = none of them
  const t = planner && planner.kind === "review" ? planner.text : "";
  if (/^(review \()?færdig-tjek/.test(t)) return "finish";
  return !/^review \(/.test(t) ? "" : / rapport\)?$/.test(t) ? "report" : /fejlet test|går i ring/.test(t) ? "fail" : / test\)?$/.test(t) ? "test" :
    /^review \((karakter til|regler til|måling af lærte regler)/.test(t) ? "worker" : /^review \(snydvagt/.test(t) ? "guard" : "milestone";
}
const revBusy = planner => { const k = revKind(planner); return k === "report" ? "" : k; };   // which line in the header it belongs to
let revNow = "";
const revWho = r => REV_WHO[r.who] || PLN[r.who] || hcap(r.who);
const revModel = r => r.model ? niceModel(r.model) : revWho(r);
const revOff = r => r.who === "off" || r.who === "you";   // the guard without a judge asks the user
function revsDraw(list){   // a click opens the picker; a choice the run has not taken yet is shown in amber
  const html = (list || []).map(r => {
    const [name, what] = REVS[r.key], n = r.next, x = n || r, a = n ? "→ " : "";
    const now = r.model ? ": " + niceModel(r.model) : r.who === "off" ? " (slået fra)" : "";
    const tip = what + now + (n ? `. Fra næste forsøg eller opgave: ${revModel(n)}` : "") + `. Klik for at vælge, højreklik for at slå ${revOff(x) ? "til" : "fra"}`;
    return `<button type="button" data-qp="rev:${r.key}" class="${n ? "nx" : r.who === "off" ? "off" : r.key === revNow ? "on" : ""}${revOff(x) ? " no" : ""}" title="${esc(tip)}"><span>${name}</span>` +
      `<b><span class="rp">${esc(a + revWho(x))}</span><span class="rm">${esc(a + revModel(x))}</span></b></button>`;
  }).join("");
  const el = $("#revs"); if (el.dataset.h !== html) { el.dataset.h = html; el.innerHTML = html; }
}
// The choices for one reviewer: {g: heading} or {label, ch: settings to save, cur, note, m: model, off: why it cannot be chosen}.
const REV_KEY = {test: "test_reviewer", milestone: "milestone_reviewer", fail: "fail_reviewer", worker: "worker_score", guard: "guard_judge", finish: "finish_judge"};
const REV_ON = {test: "review_tests", milestone: "review_milestone", guard: "guard_auto"};   // jobs with an on/off setting of their own
function revItems(role, st, o, run){
  const items = [], cm = o.cloud_models || {}, key = REV_KEY[role], val = String(st[key] || ""), base = m => String(m || "").replace(/:latest$/, "");
  const noSky = st.cloud ? st.cloud === "off" : !!(run && run.no_cloud), sw = REV_ON[role], on = sw ? {[sw]: "1"} : {};
  const isOff = sw ? st[sw] === "0" : val === (role === "worker" ? "0" : "off");
  const asks = !noSky || (st.planner || (run && run.planner)) !== "local" || (st.worker || (run && run.worker)) === "claude";
  const why = who => !noSky || who === "local" || (who === "claude" && (role === "guard" || ((role === "worker" || role === "finish") && asks))) ? "" : "Skyen er slået fra";
  const row = (who, label, ch, cur, note, m) => items.push({label, ch: {...on, ...ch}, cur: !isOff && cur, note, m: m || "", off: who ? why(who) : ""});
  const tWho = st.test_reviewer || "deepseek", tDef = {claude: "sonnet", nvidia: (cm.nvidia || [])[0], gemini: "gemini-3.8-flash", opencode: "deepseek-v4.1-flash", local: "qwen4-35b-64k"};
  const pick = (...a) => { pickRow(...a); items[items.length - 1].who = a[0]; };   // a model that can be a favourite
  const pickRow = (who, icon, name, m, note) => role === "test"
    ? row(who, `${icon} ${name}`, {test_reviewer: who, [`test_review_${who}_model`]: m}, tWho === who && base(st[`test_review_${who}_model`] || tDef[who]) === base(m), note, m)
    : row(who, `${icon} ${name}`, {[key]: role === "worker" && who === "claude" && m === "sonnet" ? "claude" : `${who}:${m}`},
        base(val) === base(`${who}:${m}`) || (role === "finish" ? who === "claude" && m === "opus" && (val === "claude" || !val) : who === "claude" && m === "sonnet" && (val === "claude" || (role === "worker" && !val))), note, m);
  items.push({g: role === "worker" || role === "finish" ? "DeepSeek" : "Standard"});
  if (role === "guard") row("", "🧠 Samme som planlæggeren", {guard_judge: ""}, !val, "Claude i reserve");
  else row("deepseek", "☁ DeepSeek", role === "test" ? {test_reviewer: "deepseek", test_review_deepseek_model: ""} : {[key]: role === "worker" || role === "finish" ? "deepseek" : ""},
    role === "test" ? tWho === "deepseek" && !st.test_review_deepseek_model : val === "deepseek" || (!val && role !== "worker" && role !== "finish"), "følger modellen i ⚙", st.deepseek_model || "deepseek-flash");
  items.push({g: "Claude (dit abonnement)"});
  for (const [k, n, t] of [["opus", "Opus", role === "finish" ? "standard" : "stærkest"], ["sonnet", "Sonnet", role === "worker" ? "standard" : ""], ["haiku", "Haiku", "hurtigst"]]) pick("claude", "🟠", "Claude · " + n, k, t);
  for (const [k, n] of [["deepseek", "DeepSeek (altid denne model)"], ["nvidia", "NVIDIA (gratis)"], ["gemini", "Google Gemini (gratis kvote)"], ["opencode", "OpenCode Go (abonnement)"]]) {
    if ((cm[k] || []).length) items.push({g: n});
    for (const m of cm[k] || []) pick(k, "☁", niceModel(m), m);
  }
  const lm = role === "fail" ? [] : (o.ollama || []).filter(m => !/embed/i.test(m));
  if (lm.length) items.push({g: "Lokal (koden bliver på pc'en)"});
  for (const m of lm) pick("local", "🖥", niceModel(m), m, role === "guard" ? "kun et råd: du afgør" : "");
  items.push({g: role === "guard" ? "Uden model" : "Slået fra"});
  items.push({label: role === "guard" ? "👤 Spørg altid mig" : "🚫 Fra", ch: sw ? {[sw]: "0"} : {[key]: role === "worker" ? "0" : "off"}, cur: isOff, m: "", note: ""});
  return items;
}
const revIsOff = (role, st) => REV_ON[role] ? st[REV_ON[role]] === "0" : st[REV_KEY[role]] === (role === "worker" ? "0" : "off");
function revFlip(role, st){   // the settings that turn a reviewer off, or on again with the model it had
  const sw = REV_ON[role], key = REV_KEY[role], off = revIsOff(role, st);
  if (sw) return {[sw]: off ? "1" : "0"};
  return off ? {[key]: st[key + "_was"] || "", [key + "_was"]: ""} : {[key]: role === "worker" ? "0" : "off", [key + "_was"]: st[key] || ""};
}
function revChoice(role, st){   // the saved choice in a few words, for ⚙
  const x = revItems(role, st, setData.options || {}, lastRun).find(i => i.cur);
  return x ? x.label.replace(/^\S+\s/, "") : String(st[REV_KEY[role]] || "").replace(/^\w+:/, "") || "Standard";
}
const infoList = (items, icon) => `<ul>${items.map((x, i) => `<li><i>${typeof icon === "function" ? icon(i) : icon}</i>${esc(x)}</li>`).join("")}</ul>`;
const infoPart = (title, html) => html ? `<h3>${title}</h3>${html}` : "";
function infoDraw(d){
  const t = d.text || {}, at = d.at ? new Date(d.at * 1000).toLocaleTimeString("da-DK", {hour: "2-digit", minute: "2-digit"}) : "";
  const note = at ? "forklaret " + at : d.working ? "planneren skriver …" : d.error ? "planneren svarede ikke" : "";
  const min = d.seconds == null ? "" : d.seconds < 5400 ? Math.round(d.seconds / 60) + " min" : (d.seconds / 3600).toFixed(1).replace(".", ",") + " t";
  const vur = d.state !== "red" && d.state !== "off" && t.vurdering ? t.vurdering : d.label;
  const now = `<div class="ibox"><h2>📍 Lige nu <small title="${esc(d.error || "")}">${note}</small></h2>
    <p><span class="ist ${d.state}">${esc(vur)}</span>${[d.attempt ? "forsøg " + d.attempt : "", min].filter(Boolean).join(" · ")}</p>
    ${infoPart("Opgaven" + (d.task ? " (" + esc(d.task) + ")" : ""), d.task ? `<p>${esc(t.opgave || d.title || "")}</p>` : "<p>Ingen opgave i gang.</p>")}
    ${infoPart("Gjort", (t.gjort || []).length ? infoList(t.gjort, "✅") : "")}
    ${infoPart("Mangler", (t.mangler || []).length ? infoList(t.mangler, "⬜") : "")}
    ${infoPart("Døjer med", t.boevler ? `<p>${esc(t.boevler)}</p>` : "")}</div>`;
  const events = (t.siden_sidst || []).length ? t.siden_sidst : d.events;
  const big = `<div class="ibox"><h2>🗺️ Det store billede</h2>
    ${infoPart("Når milepælen er færdig", t.milepael || d.milestone ? `<p>${esc(t.milepael || d.milestone)}</p>` : "")}
    ${infoPart("Siden sidst", events.length ? infoList(events, "•") : "")}
    ${infoPart("Bagefter", d.next.length ? infoList(d.next, i => i + 1 + ".") : "")}</div>
    <div class="ibox${d.state === "red" ? " ask" : ""}"><h2>👤 Skal du gøre noget?</h2><p>${esc(d.action)}</p></div>`;
  agentsDraw($("#agB"), d.busy);
  revNow = revBusy(d.busy.planner); if (state) revsDraw(state.reviewers);
  const all = now + big;
  if (all === infoLast) return;   // redrawing would throw away the scroll position
  infoLast = all;
  $("#infobR").innerHTML = now;
  $("#infobL").innerHTML = big;
}
async function infoPoll(){
  if (PH || document.hidden) return;
  try { const r = await fetch("/api/info", {cache: "no-store"}); if (r.ok) infoDraw(await r.json()); }
  catch (e) {}   // the page's own status poll shows a lost connection
}
setInterval(infoPoll, 5000);
infoPoll();
// The worker chosen but not yet in use, as a short name; "" when the choice has not changed.
function nextWorker(n){
  if (!n) return "";
  const has = k => n.changed.includes(k);
  if (n.worker === "claude") return has("worker") || has("claude_worker_model") ? "🟠 " + niceModel(n.claude_worker_model || "claude") : "";
  if (n.worker === "antigravity") return has("worker") || has("agy_model") ? "◆ " + (n.agy_model || "Antigravity") : "";
  const cloud = () => "☁ " + (n.cloud_model ? niceModel(n.cloud_model) : hcap(n.cloud_provider || "deepseek"));
  const local = () => "🖥 " + (n.dsh_model ? niceModel(n.dsh_model) : "Lokal");
  if (n.cloud === "only") return has("cloud") || has("cloud_model") || has("cloud_provider") || has("worker") ? cloud() : "";
  if (has("dsh_model") || has("worker") || has("cloud")) return local();
  return has("cloud_model") || has("cloud_provider") ? cloud() : "";
}
function fitNext(h){   // at least as wide as the tok/s part of the button above it, wider when the name needs it
  const n = h.querySelector(".pnext"), t = h.querySelector(".pwc .tps");
  if (n && t) n.style.minWidth = Math.max(0, Math.round(t.parentNode.getBoundingClientRect().right - t.getBoundingClientRect().left)) + "px";
}
function render(s){
  lastRun = s.run || lastRun;
  { const h = $("#hpw"), nx = s.running && s.run ? nextWorker(s.worker_next) : "";   // "Planner DeepSeek → Worker Qwen4" in the header
    if (h) { const sky = s.sky_only == null ? "" :
        `<button class="pw sky${s.sky_only ? " on" : ""}" role="switch" aria-checked="${!!s.sky_only}" title="${s.sky_only ? "Alle opgaver går til skyen, og den lokale model bruges ikke. Tryk for kun lokal." : "Opgaverne laves lokalt. Tryk for at sende alle til skyen (kan koste penge)."}">☁ Kun sky <u></u></button>`;
      if (s.running && s.run) {
        const pl = PLN[s.run.planner] || hcap(s.run.planner || "");
        const wk = curWorker || (s.run.worker === "claude" ? "🟠 Claude" : s.run.cloud_only ? "☁ Sky" : "🖥 " + niceModel(s.run.worker || ""));
        h.innerHTML = `<button class="pw" data-qp="planner" title="Skift planlægger (gælder fra næste forsøg eller opgave)">🧠 <span class="lb">Planner</span> <b>${esc(pl)}</b> <i>▾</i></button><span class="ar">→</span>` +
          `<span class="pwc"><button class="pw" data-qp="worker" title="Skift worker (gælder fra næste forsøg eller opgave)">🛠 <span class="lb">Worker</span> <b>${esc(wk)}</b>${(() => { spdLoad(); const x = workerSpeed(lstat && lstat.tps, liveTps, curModel, spdRes);
          return x ? `<span class="tps" title="${esc(x.tip)}">⚡ ${x.about ? "≈" : ""}${Math.round(x.v)} tok/s</span>` : ""; })()} <i>▾</i></button>` +
          (nx && nx !== wk ? `<button class="pw pnext" data-qp="worker" title="Valgt: ${esc(nx)}. Den tages i brug fra næste forsøg eller opgave.">⏳ ${esc(nx)}</button>` : "") + `</span>` + sky;
      } else if (s.picks) {   // stopped: what the next start uses
        const p = savedPicks(s.picks.settings, s.picks, s.run || {});
        const btn = (k, ic, lb, x, tip) => `<button class="pw" data-qp="${k}" title="${tip} (bruges, næste gang projektet startes)">${ic} <span class="lb">${lb}</span> <b>${esc(x)}</b> <i>▾</i></button>`;
        h.innerHTML = btn("planner", "🧠", "Planner", (p.pl === "local" ? "🖥 " : "") + (p.plm ? mDisp((p.pl === "claude" ? "claude-" : "") + p.plm) : PLN[p.pl] || p.pl), "Skift planlægger") +
          `<span class="ar">→</span>` + btn("worker", "🛠", "Worker", (p.wk === "claude" ? "🟠 " : p.cl === "only" ? "☁ " : "🖥 ") + mDisp(p.wm || p.wk), "Skift worker") + sky;
      } else h.innerHTML = sky;
      fitNext(h); } }
  s.clockAt = s.clockAt || Date.now();
  state = s;
  clockDraw();
  revsDraw(s.reviewers);
  gateTold(s.milestone_test);
  const pill = $("#pill");
  if (!s.running) { pill.className = "pill " + (s.finished ? "fin" : "off"); pill.textContent = s.finished ? "🏁 færdigt" : "stoppet"; }
  else if (s.question) { pill.className="pill ask"; pill.textContent="venter på dig"; }
  else if (s.pause_pending) { pill.className="pill ask"; pill.textContent="pauser efter opgaven"; }
  else { pill.className="pill run"; pill.textContent="kører"; }
  const m = s.milestone;
  let sub = m ? `M${m.number}: ${m.title}` : "Ingen milepæl endnu";
  if (m) { const cur = m.tasks.find(t => !["done","failed","skipped","split"].includes(t.status));
    const done = m.tasks.filter(t => t.status==="done").length;
    sub = (cur ? `${cur.id} ${cur.title}` : sub) + ` · ${done}/${m.tasks.length} opgaver`; }
  hsub = sub; hnow();
  // question
  const q = $("#q");
  if (s.question) {
    if (lastAsked !== s.question.asked) {
      lastAsked = s.question.asked; qMin = false;
      buildQuestion(s.question, s);
      if (navigator.vibrate) navigator.vibrate([120, 80, 120]);
    }
    qadvRender(s);
    const wait = s.question.asked ? ago(s.now - s.question.asked) : "";
    $("#qsub").textContent = (curTask(s) && !$("#qtask").dataset.on ? curTask(s).id + " · " : "") + (wait ? "venter i " + wait : "");
    if (!document.title.startsWith("❓")) document.title = "❓ " + document.title;
    $("#qpill span").textContent = $("#qtt").textContent + (wait ? " · " + wait : "");
    document.documentElement.style.setProperty("--fh", document.querySelector("footer").offsetHeight + "px");
    q.classList.toggle("show", !qMin); $("#qback").classList.toggle("show", !qMin); $("#qpill").classList.toggle("show", qMin);
  } else {
    if (q.classList.contains("sent")) toast("✓ Orchestratoren har fået dit svar");
    q.classList.remove("show", "sent"); $("#qback").classList.remove("show"); $("#qpill").classList.remove("show"); lastAsked = null;
    if (document.title.startsWith("❓ ")) document.title = document.title.slice(2);
  }
  // plan (only rebuilt when it changed, so open "details" stay open)
  renderPlan(s);
  // footer
  renderXP(s); renderFoot(s);
  setStat();
  if (pane === "set") renderNote();
  const pb = $("#pause"), sp = s.stop || {}, si = PH ? "⏹" : "⏸";   // the phone calls it Stop
  $("#kill").style.display = s.running ? "" : "none";
  const canStart = !s.running && !!s.pid;
  if (s.running) startClicked = 0;
  const starting = canStart && Date.now() - startClicked < 45000;
  const locked = canStart && !starting && s.other_running;   // only one project runs at a time
  pb.title = locked ? `Kun ét projekt kan køre ad gangen. Stop ${s.other_running} først, eller sæt projektet i kø på projektlisten` : "";
  pb.textContent = starting ? "⏳ Starter …" : locked ? `🔒 ${s.other_running} kører` : canStart ? "▶ Start" : s.pause_pending ? si + " efter opgaven" : sp.mode === "milestone" ? si + " efter milepælen"
    : sp.mode === "time" ? si + " kl. " + (sp.at || "?") : PH ? "⏹ Stop" : "⏸ Pause";
  pb.classList.toggle("set", !canStart && !!(s.pause_pending || sp.mode));
  pb.classList.toggle("go", canStart && !locked);
  pb.dataset.start = canStart ? "1" : "";
  pb.disabled = starting || !!locked || (!s.running && !canStart && !s.pause_pending && !sp.mode);
  const wt = (s.tips || []).filter(t => !t.seen && !t.task_done).length;   // a finished task never gets its tip
  $("#tipb").innerHTML = "📝 Tip" + (wt ? `<span class="bd">${wt}</span>` : "");
  const ww = (s.wishes || []).filter(x => x.status === "waiting").length;
  $("#wishb").innerHTML = `💡<span class="wl"> Ønske</span>` + (ww ? `<span class="bd">${ww}</span>` : "");
  if (gKind === "tip") { tipList(s); ptipRender(s); }
  causeRender(s);     // also when the sheet is closed: it tells when the answer is there
  if (gKind === "wish") { wishList(s); wishDraft(s); }
  const wd = (s.wish_draft || {}).status || "";
  if (wishWas === "working" && wd === "done") toast("✨ Forslaget til dit ønske er klar");
  wishWas = wd;
  if (gKind === "stop") stopMenu(s, true);
  tdAuto(s);
}

let lastDone = null;
function curTask(s){ const m = s.milestone; return m && m.tasks.find(t => !["done","failed","skipped","split"].includes(t.status)); }
function sinceTask(){   // log lines of the current attempt (after the last "▶ M.. " line)
  let i = logLines.length - 1; while (i >= 0 && !/^\[[\d:]+\]\s*▶ /.test(logLines[i])) i--;
  return logLines.slice(Math.max(0, i));
}
let xpKey = "";
function renderXP(s){   // a slim XP bar: one segment per task, the running one fills with time
  const m = s.milestone, n = m ? m.tasks.length : 0, xp = $("#xp");
  if (!n) { xp.classList.add("none"); return; }
  xp.classList.remove("none");
  const done = m.tasks.filter(t => ["done","skipped","split"].includes(t.status)).length, t = curTask(s);
  const cur = s.running ? t : null;
  const key = m.number + ":" + m.tasks.map(x => x === cur ? "c" : x.status[0]).join("");
  if (key !== xpKey) {
    xpKey = key;
    $("#xps").innerHTML = m.tasks.map(x => x === cur ? `<i class="c" title="${esc(x.id)}"><b></b></i>` :
      `<i class="${{done: "d", skipped: "s", failed: "f", split: "p"}[x.status] || ""}" title="${esc(x.id)}${x.status === "split" ? " · delt op i mindre opgaver" : ""}"></i>`).join("");
  }
  const b = $("#xps i.c b");
  if (b) { const p = t && +(t.started || t.began) ? Math.min(0.95, (s.now - +(t.started || t.began)) / 60 / (s.timeout_min || 150)) : 0;
    b.style.width = (p * 100).toFixed(1) + "%"; }
  const ci = cur ? m.tasks.indexOf(cur) + 1 : 0;
  $("#xpn").innerHTML = `${done}<small>/${n} færdige</small>` + (ci ? `<small> · nr. ${ci} i gang</small>` : "");
  $("#xpn").title = cur ? `${cur.id} er opgave nr. ${ci} af ${n} i milepælen` : "";
  if (lastDone !== null && done > lastDone) {   // a task finished: the new segment pops like a level-up
    const segs = $("#xps").children, el = segs[Math.min(done, n) - 1];
    if (el) { el.classList.remove("pop"); void el.offsetWidth; el.classList.add("pop"); }
    if (navigator.vibrate) navigator.vibrate([40, 60, 40]);
  }
  lastDone = done;
  $("#xp").classList.toggle("tst", !!s.running && !!xpTest());   // the label itself is in the header (#hnow)
}
// Is a test running right now? The worker's request through the test bridge (until "⇄ testen …"), or the
// orchestrator's own test after the worker is done (the "test:" line until the next line that is not a heartbeat).
function xpTest(){
  let waits = false;   // the worker's newest step is to wait: then the test it ordered earlier may still be running
  for (let i = logLines.length - 1; i >= 0 && i > logLines.length - 400; i--) {
    const l = logLines[i];
    if (/worker arbejder \.\.\./.test(l)) continue;
    if (/^\[[\d:]+\]\s+▸ (wait_agent|job_output)\b/.test(l)) waits = true;
    if (waits && /^\[[\d:]+\]\s+[▸»] /.test(l)) continue;
    if (/⇄ testen (bestod|fejlede)|^\[[\d:]+\]\s*▶ |afbrudt|⏸/.test(l)) return null;
    if (/⇄ worker bad om testkørsel/.test(l)) return {label: "Kører testen uden for sandkassen (workeren venter på svar)", t0: hms(l)};
    if (/^\[[\d:]+\]\s+test: /.test(l)) return i === logLines.length - 1 || logLines.slice(i + 1).every(x => /worker arbejder \.\.\.|^\s*$/.test(x))
      ? {label: "Kører testen uden for sandkassen", t0: hms(l)} : null;
    if (/^\[[\d:]+\]\s+(▸|»|☁|✔|✘)/.test(l)) return null;
  }
  return null;
}
// The result of the last sandbox-less test ("⇄ testen bestod/fejlede"), shown for 15 s after it ended.
function xpDone(){
  const nowS = (() => { const d = new Date(); return d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds(); })();
  for (let i = logLines.length - 1; i >= 0 && i > logLines.length - 400; i--) {
    const l = logLines[i];
    if (/^\[[\d:]+\]\s*▶ /.test(l)) return null;
    const m = /⇄ testen (bestod|fejlede)/.exec(l);
    if (m) {
      const t = hms(l); let el = t == null ? 999 : nowS - t; if (el < 0) el += 86400;
      return el <= 15 ? {ok: m[1] === "bestod"} : null;
    }
  }
  return null;
}
setInterval(() => { if (state && $("#xp").classList.contains("tst")) renderXP(state); }, 1000);
function renderFoot(s){
  const c = [], t = curTask(s), lines = sinceTask();
  const chip = (txt, cls, tip) => c.push(`<span class="fc ${cls || ""}"${tip ? ` title="${esc(tip)}"` : ""}>${txt}</span>`);
  const ms = s.milestone && s.milestone.tasks || [];
  if (ms.length) { const eta = s.running ? msEta(ms, t, s.now) : 0;   // the milestone first: it must not be scrolled out of sight on a phone
    chip(`✅ ${ms.filter(x => x.status === "done").length}/${ms.length}${eta ? ` · ⏳ ≈ ${dur(eta)}` : ""}`, "ok",
      "milepælens beståede opgaver" + (eta ? " og anslået tid tilbage" : "")); }
  if (s.running && t && t.started) chip(`⏱ ${dur(s.now - t.started)}`, "", "tid på opgaven");
  if (s.running && t && +t.attempts) chip(`🔁 forsøg ${t.attempts}`, +t.attempts > 1 ? "hi" : "", "forsøg på opgaven");
  let ctx = null, tps = null;
  for (const l of lines) { let mm = l.match(/\[kontekst (\d+)k\/(\d+)k = (\d+)%\]/); if (mm) ctx = mm;
    mm = l.match(/\((\d+(?:[.,]\d+)?) tok\/s\)/); if (mm) tps = mm[1]; }
  lstat = {ctx, tps};
  if (s.live && s.running && s.live.age > 120) chip(`📡 ${ago(s.live.age)}`, "hi", "intet nyt fra modellen i et stykke tid");
  $("#foot").innerHTML = c.join("") || "–";
  renderNotice(s);
}
let noticeAt = 0;   // the shown message's time; a tap hides it and everything older
function renderNotice(s){
  const seen = +localStorage.orchNoticeSeen || 0, list = (s.notices || []).filter(n => n.at > seen), e = $("#note");
  e.hidden = !list.length;
  if (!list.length) return;
  if ($("#foot").textContent === "–") $("#foot").textContent = "";   // no dash beside a message
  noticeAt = list[0].at;
  e.innerHTML = `${esc(list[0].msg)}<small>kl. ${hhmm(list[0].at)}${list.length > 1 ? ` · ${list.length - 1} mere` : ""} · ✕</small>`;
  e.title = "Tryk for at skjule";
}
$("#note").onclick = () => { localStorage.orchNoticeSeen = noticeAt; if (state) renderNotice(state); };

const MSTAT = {approved: "i gang", proposed: "venter på godkendelse", done: "færdig", review: "review"};
function shortTitle(t, n){ return String(t || "").replace(new RegExp("^M" + n + "\\s*[–—:-]\\s*"), ""); }
function dur(sec){ sec = Math.max(0, sec | 0); return sec < 3600 ? Math.round(sec / 60) + " min" : (sec / 3600).toFixed(1) + " t"; }
const SEV = {critical: "kritisk", major: "vigtig", important: "vigtig", minor: "mindre"};
function hhmm(ep){ const d = new Date(ep * 1000); return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0"); }
// ---------------------------------------------------------------- 🗺 Plan tab: milestone tree and info window
let pSel = null, pFold = false, pTree = "", pKey = "", pData = null, pHtml = "", pFind = "";   // pSel null = follow the current milestone
const T_ENDED = ["done", "failed", "skipped", "split"];
const T_ICON = {done: "✓", failed: "✕", skipped: "↷", split: "↳"};
const tShort = id => String(id || "").replace(/^M\d+\./, "");
const cnt = (n, one, many) => `${n} ${n === 1 ? one : many}`;
function pWhen(ep){ return new Date(ep * 1000).toLocaleDateString("da-DK", {day: "numeric", month: "short"}) + " kl. " + hhmm(ep); }
function tWork(t, now){   // seconds the worker spent on a task
  if ((t.runs || []).length) return t.runs.reduce((a, r) => a + Math.max(0, (r.t1 != null ? +r.t1 : now || +r.t0) - +r.t0), 0);
  return +t.began && (+t.finished || now) ? Math.max(0, (+t.finished || now) - +t.began) : 0;
}
function firstSentence(t, max){
  t = String(t || "").replace(/\s+/g, " ").trim();
  const m = t.match(/^.{30,}?[.!?](?=\s|$)/); if (m && m[0].length <= max) return m[0];
  return t.length > max ? t.slice(0, max).replace(/\s\S*$/, "") + " …" : t;
}
function tResult(t){   // the worker's own summary, without its JSON and code fences
  const r = resText(String(t || "")).replace(/^[\s\S]*?RESULTAT:\s*/, "").replace(/```\w*|\*\*|`/g, "").trim();
  return /^[{[]/.test(r) ? "" : r;
}
function pCurrent(s){ return s.milestone ? s.milestone.number : null; }
function pPick(sel){
  // choosing the current milestone means "follow it": the window moves on when the next one starts
  pSel = sel.k === "m" && state && sel.n === pCurrent(state) ? null : sel; pFold = false; $("#plan").classList.add("read");
  if (state) renderPlan(state);
  $("#pinfo").scrollTop = 0;
}
function renderPlan(s){
  const m = s.milestone, box = $("#ptree"), ms = s.milestones || [];
  if (!box.firstChild) box.innerHTML = `<div class="pth"><b>Milepæle</b><small></small></div><input id="pfind" placeholder="Find milepæl eller opgave …" autocomplete="off"><div id="plist"></div>`;
  $("#pfind").oninput = e => { pFind = e.target.value.trim().toLowerCase(); renderPlan(state); };
  $("#pfind").style.display = ms.length > 5 || pFind ? "" : "none";
  box.querySelector(".pth small").textContent = ms.length ? `${s.milestones_done} af ${ms.length} færdige` : "";
  const sel = pSel || (m ? {k: "m", n: m.number} : {k: "o"}), cur = s.running ? curTask(s) : null;
  let h = `<button class="pov${sel.k === "o" ? " on" : ""}" data-o="1"><i>🗺️</i><span>Overblik over projektet<small>Målet og alle milepæle samlet</small></span></button>`;
  for (const x of ms.slice().reverse()) {
    const title = shortTitle(x.title, x.number), list = x.list || [], isCur = m && x.number === m.number && x.status !== "done";
    const hits = pFind ? list.filter(t => `${t.id} ${t.title}`.toLowerCase().includes(pFind)) : [];
    if (pFind && !hits.length && !`m${x.number} ${title}`.toLowerCase().includes(pFind)) continue;
    const dn = list.filter(t => t.status === "done").length, end = list.filter(t => T_ENDED.includes(t.status)).length, bad = list.filter(t => t.status === "failed").length;
    const open = pFind ? hits.length > 0 : sel.n === x.number && !pFold;
    const c = x.status === "done" ? "done" : x.status === "proposed" ? "ask" : isCur ? "cur" : "";
    h += `<div class="pm ${c}${open ? " open" : ""}"><button data-m="${x.number}" class="${sel.k === "m" && sel.n === x.number ? "on" : ""}">` +
      `<i class="pd">${c === "done" ? "✓" : c === "ask" ? "?" : c === "cur" && s.running ? "▶" : ""}</i><span><em>M${x.number}</em>${esc(title)}` +
      `<small>${c === "ask" ? "venter på din godkendelse" : `${dn} af ${cnt(list.length, "opgave", "opgaver")}${c === "cur" ? (s.running ? " · i gang" : " · sat på pause") : ""}`}${x.repair >= 0.5 ? " · 🔧 reparation" : ""}${bad ? ` · <b>${bad} fejlet</b>` : ""}</small>` +
      (c === "cur" ? `<u><s style="width:${list.length ? Math.round(end / list.length * 100) : 0}%"></s></u>` : "") + `</span></button>`;
    if (open) h += `<div class="pts">` + (pFind ? hits : list).map(t => { const now = cur && cur.id === t.id;
      return `<button data-t="${esc(t.id)}" data-n="${x.number}" class="${now ? "isnow" : esc(t.status || "")}${sel.k === "t" && sel.id === t.id ? " on" : ""}">` +
        `<i>${now ? "▶" : T_ICON[t.status] || ""}</i><span>${esc(t.title || t.id)}</span></button>`; }).join("") + `</div>`;
    h += `</div>`;
  }
  if (!ms.length) h += `<div class="pempty">Ingen milepæle endnu. ${s.running ? "Planlæggeren er i gang med den første." : "Planlæggeren laver den første, når projektet startes."}</div>`;
  else if (pFind && !h.includes('class="pm ')) h += `<div class="pempty">Intet passer til søgningen.</div>`;
  if (h !== pTree) { pTree = h; $("#plist").innerHTML = h; }
  if (pane === "plan") planInfo(s, sel);
}
// The planner's own words, shown in the Plan tab while it plans (the same live file as the Live tab reads)
const pLive = {name: "", text: "", age: 0, el: null, shown: null, follow: true};
function planLiveFeed(l){
  pLive.text = l.reset || l.name !== pLive.name ? l.text : pLive.text + l.text;
  if (pLive.text.length > 80000) pLive.text = pLive.text.slice(-60000);
  pLive.name = l.name; pLive.age = l.age || 0;
}
function planLiveShow(s){
  const m = s.milestone, t = pLive.text, done = /\n===== slut: |\n\(afbrudt efter /.test(t);
  const working = m && !["proposed", "done"].includes(m.status) && curTask(s);   // the tasks have taken over
  const on = s.running && s.live && /^planner-/.test(pLive.name) && !(done && working) && (!pSel || pSel.k === "o");
  let e = pLive.el;
  if (!on) { if (e) e.remove(); return; }
  if (!e) {
    e = pLive.el = document.createElement("section"); e.className = "pc plv";
    e.innerHTML = `<h3><i>🧠</i><span></span><small></small></h3><pre></pre>`;
    const p = e.querySelector("pre"); p.onscroll = () => { if (p.clientHeight) pLive.follow = p.scrollHeight - p.scrollTop - p.clientHeight < 40; };
  }
  const box = $("#pinfo"), pre = e.querySelector("pre"), top = pre.scrollTop;
  let moved = false;
  if (!box.contains(e)) { const c = box.querySelector(".pc"); c ? c.before(e) : box.append(e); moved = true; }
  const head = t.match(/^Live: (.+) \(([^()]*)\) kl\. /m), i = t.lastIndexOf("--- skriver ---"), words = t.replace(/^#####.*\n/, "").replace(/^\s*Live: .*\n?/, "").trim();
  // the answer is JSON: line breaks and quotes inside its texts are shown as such
  const txt = !words ? "" : i < 0 ? words : (t.slice(0, i).replace(/^\s*Live: .*\n?/, "") + t.slice(i).replace(/\\r?\\n|\\n/g, "\n").replace(/\\"/g, '"')).trim();
  e.querySelector("h3 span").textContent = done ? `${hcap(head ? head[1] : "planlæggeren")}: svaret er færdigt` : (head && /^review/.test(head[1]) ? "Revieweren " : "Planlæggeren ") + (words ? (i < 0 ? "tænker" : "skriver") : "læser opgaven");
  e.querySelector("small").textContent = (head ? niceModel(head[2]) : "") + (!done && pLive.age > 20 ? ` · sidst nyt for ${dur(pLive.age)} siden` : "");
  e.classList.toggle("busy", !done);
  if (txt !== pLive.shown || moved) {
    pLive.shown = txt; pre.textContent = txt || "Det første ord er ikke kommet endnu. En lokal model skal først indlæses og kan være et par minutter om det.";
    pre.scrollTop = pLive.follow ? pre.scrollHeight : top;
  }
}
async function planInfo(s, sel){   // fetches the details when something about the chosen item has changed, and draws them
  const x = (s.milestones || []).find(y => y.number === sel.n), isCur = sel.n === pCurrent(s), now = s.running && curTask(s);
  const row = sel.k === "t" && isCur ? s.milestone.tasks.find(t => t.id === sel.id) : null;
  const key = JSON.stringify(sel.k === "o" ? ["o"] : sel.k === "m" ? ["m", x, isCur && s.milestone, s.milestone_test && s.milestone_test.number === sel.n && s.milestone_test]
    : ["t", sel.id, row || (x && x.list), now && now.id === sel.id && Math.floor(Date.now() / 20000)]);
  if (key !== pKey) {
    pKey = key;
    if (sel.k !== "o") {
      let d = null;
      try { const r = await fetch(sel.k === "m" ? `/api/milestone?n=${sel.n}` : `/api/task?id=${encodeURIComponent(sel.id)}`, {cache: "no-store"});
        d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
      catch (e) { if (pKey === key) { pKey = ""; if (!pData) $("#pinfo").innerHTML = `<div class="pempty">Kunne ikke hente oplysningerne: ${esc(e.message)}</div>`; } return; }
      if (pKey !== key) return;   // something else was chosen meanwhile
      pData = {k: sel.k, d};
    } else pData = {k: "o"};
  }
  if (!pData || pData.k !== sel.k || (sel.k === "m" && pData.d.number !== sel.n) || (sel.k === "t" && pData.d.id !== sel.id)) return;
  const h = `<button class="pback">‹ Milepæle</button>` + (sel.k === "o" ? planOverview(s) : sel.k === "m" ? planMilestone(pData.d, s) : planTask(pData.d, s, sel));
  const e = $("#pinfo");
  if (h !== pHtml) {
    const was = new Map([...e.querySelectorAll("details[data-k]")].map(d => [e.dataset.at + d.dataset.k, d.open]));
    pHtml = h; e.innerHTML = h; e.dataset.at = sel.k + (sel.id || sel.n || "");
    e.querySelectorAll("details[data-k]").forEach(d => { const o = was.get(e.dataset.at + d.dataset.k); if (o !== undefined) d.open = o; });
  }
  planLiveShow(s);
  const live = $("#pnow");
  if (live) { const lt = [...document.querySelectorAll("#lact .k-tool .tx")].pop();
    live.innerHTML = `<span class="ph">${esc(LPH[lphase] || "")}</span><span class="w">${lt ? nowTool(lt) : ""}</span>`; }
}
const pCard = (icon, title, body, sub) => body ? `<section class="pc"><h3><i>${icon}</i>${title}${sub ? `<small>${sub}</small>` : ""}</h3>${body}</section>` : "";
const pTile = (v, label, cls) => `<div class="tile ${cls || ""}"><b>${v}</b><small>${label}</small></div>`;
const pNotes = l => l.map(x => `<div class="note ${esc(x.sev)}"><b>${esc(SEV[x.sev] || x.sev || "fund")}${x.file ? " · " + fileText(x.file) : ""}</b>${fileText(x.problem)}${x.fix ? `<i>→ ${fileText(x.fix)}</i>` : ""}</div>`).join("");
const usdTxt = v => "$" + v.toFixed(v < 0.1 ? 3 : 2);
function planOverview(s){
  const ms = s.milestones || [], L = ms.filter(x => x.work > 0), max = Math.max(1, ...L.map(x => x.work)), m = s.milestone;
  const work = L.reduce((a, x) => a + x.work, 0), usd = ms.reduce((a, x) => a + (x.usd || 0), 0), tasks = ms.flatMap(x => x.list || []);
  const ok = tasks.filter(t => t.status === "done").length, bad = tasks.filter(t => t.status === "failed").length;
  const lead = !ms.length ? "Projektet har ingen milepæle endnu. " + (s.running ? "Planlæggeren er i gang med den første." : "Læs målet igennem, og ret det eller tilføj noget, hvis der mangler noget. Tryk så ▶ Start, og planlæggeren laver den første.") : `${s.milestones_done} af ${cnt(ms.length, "milepæl", "milepæle")} er færdige, og ${ok} af ${cnt(tasks.length, "opgave", "opgaver")} er bestået.` +
    (m && m.status !== "done" ? ` ${s.running ? "Lige nu arbejdes der på" : "Næste skridt er"} M${m.number}: ${shortTitle(m.title, m.number)}.` : "");
  const rows = L.map(x => { const per = x.tasks ? x.attempts / x.tasks : 0;
    return `<button class="tlr" data-m="${x.number}"><span class="tln">M${x.number}</span><span class="tlt">${esc(shortTitle(x.title, x.number))}</span><span class="tlb"><i class="${per >= 2.5 ? "max" : per >= 1.5 ? "hi" : ""}" style="width:${Math.max(2, x.work / max * 100).toFixed(1)}%"></i></span>` +
      `<span class="tlv">${dur(x.work)}${x.usd ? " · " + usdTxt(x.usd) : ""}${x.failed ? " · ⚠ " + x.failed : ""}</span></button>`; }).join("");
  return `<h2>${esc(s.project || "Projektet")}</h2><p class="plead">${esc(lead)}</p><div class="tiles">` + pTile(`${s.milestones_done}/${ms.length}`, "🏁 milepæle færdige") +
    pTile(`${ok}/${tasks.length}`, "✅ opgaver bestået") + pTile(work ? dur(work) : "–", "⏱ arbejdstid i alt") + pTile(usdTxt(usd), "💰 betalt til skyen", "usd") + (bad ? pTile(bad, "❌ opgaver fejlet", "warn") : "") + `</div>` +
    pCard("🎯", `Projektets mål<button class="mredo" data-goal="1">✏️ Ret eller tilføj</button>`, s.goal ? `<details class="pmore" data-k="goal"${s.goal.length < 700 ? " open" : ""}><summary>${esc(firstSentence(s.goal.replace(/^#+\s*/gm, ""), 220))}</summary><div class="ptx">${esc(s.goal)}</div></details>` : `<div class="ptx sm">Der er ikke skrevet noget mål endnu.</div>`) +
    pCard("🔧", "Nyt eller reparation?", pRepair(s, L, work)) +
    pCard("📈", "Milepælene side om side", rows && `<div class="phint">Jo længere bjælke, jo længere tid tog den. Gul og rød betyder mange forsøg pr. opgave.</div>${rows}`);
}
function pRepair(s, L, work){   // how much of the time went to repairing earlier work
  if (!work || L.length < 2) return "";
  const rep = L.reduce((a, x) => a + x.work * (x.repair || 0), 0), p = Math.round(rep / work * 100), n = +s.repair_streak || 0;
  return `<div class="prep"><i style="width:${100 - p}%"></i><u style="width:${p}%"></u></div>` +
    `<div class="phint"><b>${100 - p} % nyt</b> (${dur(work - rep)}) · <b>${p} % reparation</b> (${dur(rep)}). Reparation er rettelser af tests, dokumentation og review-fund fra tidligere milepæle. For ældre milepæle er det gættet ud fra titlen.</div>` +
    (n >= 2 ? `<div class="note important"><b>${n} reparationsmilepæle i træk</b>Projektet flytter sig ikke mod målet. Planlæggeren får besked om at lave noget nyt i næste milepæl; du kan også skrive et 💡 ønske.</div>` : "");
}
// Seconds left of a milestone if the rest goes like the passed tasks did; 0 when there is nothing to go by.
function msEta(ts, cur, now){
  const ok = ts.filter(t => t.status === "done"), left = ts.filter(t => !T_ENDED.includes(t.status)).length;
  const avg = ok.length ? ok.reduce((a, t) => a + tWork(t), 0) / ok.length : 0, curT = cur ? ts.find(t => t.id === cur.id) : null;
  return cur && avg && left ? Math.max(avg * 0.15, avg * left - Math.min(curT ? tWork(curT, now) : 0, avg * 0.9)) : 0;
}
function planMilestone(d, s){
  const ts = d.tasks, n = ts.length, isCur = d.number === pCurrent(s) && d.status !== "done", cur = isCur && s.running ? curTask(s) : null;
  const ok = ts.filter(t => t.status === "done"), bad = ts.filter(t => t.status === "failed" || t.status === "skipped"), again = ok.filter(t => +t.attempts > 1).length;
  const left = ts.filter(t => !T_ENDED.includes(t.status)).length, work = ts.reduce((a, t) => a + tWork(t, cur && cur.id === t.id ? s.now : 0), 0);
  const spent = cur && s.task_spent && s.task_spent.id === cur.id && !+cur.usd ? +s.task_spent.usd || 0 : 0, usd = ts.reduce((a, t) => a + (+t.usd || 0), 0) + spent;
  const tries = ts.reduce((a, t) => a + (+t.attempts || 0), 0), avg = ok.length ? ok.reduce((a, t) => a + tWork(t), 0) / ok.length : 0;
  const eta = msEta(ts, cur, s.now);
  const names = l => l.slice(0, 3).map(t => `“${t.title}”`).join(", ") + (l.length > 3 ? " og flere" : "");
  let lead;
  if (d.status === "done") lead = `Milepælen er færdig${+d.finished ? ` (${pWhen(+d.finished)})` : ""}. ${ok.length === n ? (n === 1 ? "Opgaven bestod" : n === 2 ? "Begge opgaver bestod" : `Alle ${n} opgaver bestod`) : `${ok.length} af ${n} opgaver bestod`}` +
    `${again ? `, og ${again} af dem krævede mere end ét forsøg` : ok.length === n && n > 1 ? " i første forsøg" : ""}.${work ? ` Arbejdet tog ${dur(work)}${usd ? ` og kostede ${usdTxt(usd)}` : ""}.` : ""}`;
  else if (d.status === "proposed") lead = `Planlæggeren foreslår denne milepæl med ${cnt(n, "opgave", "opgaver")}. Den går først i gang, når du har godkendt den.`;
  else lead = `${ok.length} af ${cnt(n, "opgave", "opgaver")} er færdige.` + (cur ? ` Lige nu arbejder workeren på “${cur.title}”${+cur.attempts > 1 ? ` (forsøg ${cur.attempts})` : ""}.` + (eta ? ` Går resten som hidtil, er milepælen færdig ca. kl. ${hhmm(s.now + eta)}.` : "")
    : s.running ? "" : " Kørslen står stille lige nu.");
  if (bad.length) lead += ` ${bad.length === 1 ? "Én opgave" : bad.length + " opgaver"} lykkedes ikke: ${names(bad)}.`;
  const nxt = ts.find(t => t.status === "pending" && !(cur && cur.id === t.id));
  const rows = ts.map(t => {
    const now = cur && cur.id === t.id, w = tWork(t, now ? s.now : 0), c = [];
    if (now) c.push(`<span class="chip live">i gang${w ? " · " + dur(w) : ""}</span>`); else if (t === nxt && isCur) c.push(`<span class="chip next">næste</span>`); else if (w && t.status !== "pending") c.push(`<span class="chip">⏱ ${dur(w)}</span>`);
    if ((s.deleting || []).includes(t.id)) c.push(`<span class="chip warn">🗑 slettes</span>`);
    if (+t.attempts > 1) c.push(`<span class="chip warn">🔁 ${t.attempts} forsøg</span>`);
    if (t.notes.length) c.push(`<span class="chip warn">🔎 ${t.notes.length} fund</span>`);
    if (t.claude) c.push(`<span class="chip">🟠 ${esc(niceModel(t.claude))}</span>`);
    else if (t.cloud) c.push(`<span class="chip cloud">☁ sky</span>`);
    const res = t.status === "done" ? tResult(t.result) : "", sub = res || t.done_when;
    return `<button class="ptk ${now ? "isnow" : esc(t.status || "")}" data-t="${esc(t.id)}" data-n="${d.number}"><i>${now ? "▶" : T_ICON[t.status] || tShort(t.id).replace("T", "")}</i>` +
      `<span class="b"><b>${esc(t.title || t.id)}</b>${sub ? `<span class="s">${res ? "" : "Mål: "}${esc(firstSentence(sub, 230))}</span>` : ""}<span class="c">${c.join("")}</span></span><span class="go">›</span></button>` +
      (now ? `<div class="now" id="pnow"></div>` : "");
  }).join("");
  return `<div class="mtop"><span class="mnum">M${d.number}</span><span class="mstat s-${esc(d.status || "")}">${esc(isCur && d.status === "approved" && !s.running ? "sat på pause" : MSTAT[d.status] || d.status || "")}</span>` +
    (d.status === "proposed" ? "" : d.number === pCurrent(s) ? `<button class="mredo" data-redo="${d.number}" title="Start milepælen forfra">↺ Start forfra</button>`
      : `<button class="mredo" data-redo="${d.number}" title="Bring projektet tilbage til før denne milepæl">⏪ Rul tilbage hertil</button>`) + `</div>` +
    `<h2>${esc(shortTitle(d.title, d.number))}</h2><p class="plead">${esc(lead)}</p>` +
    (d.status === "proposed" ? "" : `<div class="tiles">` + pTile(`${ok.length}/${n}`, "✅ opgaver færdige") + pTile(work ? dur(work) : "–", "⏱ arbejdstid") + (eta ? pTile("≈ " + dur(eta), "⏳ tilbage", "eta") : "") +
      pTile(tries, `🔁 forsøg i alt`, tries - ok.length > 1 ? "warn" : "") + pTile(usdTxt(usd), "💰 betalt til skyen", "usd") + `</div>`) +
    pGate(d, s) +
    pCard("💡", "Hvorfor denne milepæl?", d.rationale ? `<div class="ptx">${esc(d.rationale)}</div>` : "") +
    pCard("📋", "Opgaver", rows, "tryk på en opgave for at læse mere") +
    pCard("🙋", "Dine ønsker", d.wishes.map(w => `<div class="pwish"><b>${w.planned ? "✅ Med i milepælen" : w.later ? "⏳ Ikke plads i denne milepæl" : "⏭ Udsat"}</b>${esc(w.text)}${!w.planned && w.reason ? `<small>${esc(w.reason)}</small>` : ""}</div>`).join("")) +
    pCard("⭐", "Workerens karakter", d.score && (d.score.workers || []).length ? pScore(d.score) : "", d.score ? pScoreBy(d.score) : "") +
    pCard("🧐", "Gennemgang af milepælen", d.review ? (d.review.summary ? `<div class="ptx">${esc(d.review.summary)}</div>` : "") +
      (d.review.findings.length ? `<details class="pmore" data-k="rev"><summary>Se ${cnt(d.review.findings.length, "fund", "fund")}</summary>${pNotes(d.review.findings)}</details>` : "") : "") +
    pCard("🕒", "Tidslinje", gantt(d, s));
}
// 🧪 the milestone's last test (or all its tests) once more, outside the sandbox
const secTxt = n => n < 60 ? `${Math.max(1, Math.round(n))} sek.` : n < 3600 ? `${Math.floor(n / 60)} min ${Math.round(n % 60)} sek.` : dur(n);
const GATE = {ok: "✅ bestod", failed: "❌ fejlede", stopped: "⏹ stoppet", waiting: "venter", running: "kører"};
function pGate(d, s){
  const g = d.gate; if (!g) return "";
  const t = s.milestone_test, busy = t && t.status === "working", mine = busy && t.number === d.number, r = g.run;
  const why = busy && !mine ? `Testen af M${t.number} kører. Vent, til den er færdig.` : s.running && !s.question ? "Projektet arbejder lige nu, og testen ville forstyrre workeren. Sæt det på pause for at køre den." : "";
  const rows = r ? r.items.map(x => `<div class="mgr ${esc(x.status)}"><b>${esc(x.title || x.id)}</b><small>${GATE[x.status] || ""}${x.seconds ? " · " + secTxt(x.seconds) : x.status === "running" && x.at && s.now - x.at >= 60 ? " · " + dur(s.now - x.at) : ""}</small>` +
    (x.out ? `<details class="pmore" data-k="g${esc(r.id + x.id)}"${x.status === "failed" ? " open" : ""}><summary>Se, hvad testen skrev</summary><pre class="mgc">${esc(x.out)}</pre></details>` : "") + `</div>`).join("") : "";
  const ch = r && r.changed || [], bad = r && r.status === "done" && r.items.some(x => x.status === "failed");
  return pCard("🧪", "Milepælens test", `<div class="ptx sm">${d.status === "done" ? "Den sidste test, som milepælen bestod" : "Den seneste test, som milepælen har bestået"}: <b>${esc(g.last.title || g.last.id)}</b></div>` +
    `<details class="pmore" data-k="gcmd"><summary>Se kommandoen</summary><pre class="mgc">${esc(g.last.test)}</pre></details>` +
    `<div class="mgb">${mine ? `<button data-gate="stop">⏹ Stop testen</button>` : `<button class="pri" data-gate="last" data-num="${d.number}"${why ? " disabled" : ""}>▶ Kør den sidste test</button>` +
      (g.count > 1 ? `<button data-gate="all" data-num="${d.number}"${why ? " disabled" : ""}>▶ Kør alle ${g.count} tests</button>` : "")}</div>` +
    (why ? `<div class="note">${why}</div>` : "") + rows +
    (r && r.error ? `<div class="note important"><b>Testen kunne ikke køres</b>${esc(r.error)}</div>` : "") +
    (bad ? `<div class="phint" style="margin:9px 0 0">Testen kører på projektet, som det er nu. Den kan også fejle, fordi en senere milepæl med vilje har ændret noget.</div>` : "") +
    (ch.length ? `<div class="note"><b>Testen ændrede ${cnt(ch.length, "fil", "filer")} i projektet, som ikke er committet</b>${ch.slice(0, 8).map(esc).join("<br>")}${ch.length > 8 ? "<br>…" : ""}</div>` : ""),
    r && r.ended ? "sidst kørt " + pWhen(r.ended) : "kører uden for sandkassen");
}
$("#plan").addEventListener("click", async e => {
  const b = e.target.closest("[data-gate]"); if (!b || b.disabled) return;
  b.disabled = true;
  try {
    const r = await post("/api/milestone-test", b.dataset.gate === "stop" ? {stop: true} : {number: +b.dataset.num, all: b.dataset.gate === "all"});
    if (r.milestone_test && state) { state.milestone_test = r.milestone_test; renderPlan(state); }
    toast(b.dataset.gate === "stop" ? "⏹ Testen stoppes" : "🧪 Testen er startet"); }
  catch (err) { b.disabled = false; toast(err.message); }
});
let gateSeen = "";   // the run seen at work, so the page can tell when it is over
function gateTold(t){
  if (t && t.status === "working") gateSeen = t.id;
  else if (t && t.id === gateSeen) { gateSeen = ""; toast(`${t.status !== "done" ? "⏹" : t.ok ? "✅" : "❌"} Testen af M${t.number} ${t.status !== "done" ? "blev stoppet" : t.ok ? "bestod" : "fejlede"}`); }
}
const pScoreBy = sc => (sc.by ? "bedømt af " + esc(sc.by) : "regnet ud fra tallene") + (sc.reviewed ? "" : " · ingen review af arbejdet");
function pScore(sc){   // the worker model's score for the milestone
  const f = sc.facts || {}, many = (sc.workers || []).length > 1, li = (l, c, i) => (l || []).map(x => `<li class="${c}">${i} ${esc(x)}</li>`).join("");
  return sc.workers.map(w => `<div class="psc"><b class="${w.score >= 8 ? "hi" : w.score >= 5 ? "mid" : "lo"}">${+w.score}<small>/10</small></b><div><strong>${esc(niceModel(w.model))}</strong>` +
    `<div class="ptx">${esc(w.review)}</div><ul>${li(w.good, "g", "＋")}${li(w.bad, "b", "－")}</ul></div></div>`).join("") +
    `<div class="pscf">${cnt(+f.tasks || 0, "opgave", "opgaver")} · ${+f.attempts || 0} forsøg · ${cnt(+f.failed_tests || 0, "fejlet test", "fejlede tests")} · ${+f.repeated || 0} gentagne af ${+f.calls || 0} værktøjskald · ${+f.tool_errors || 0} værktøjsfejl${many ? " (alle modeller)" : ""}</div>`;
}
function taskLead(d, now, w){   // what has happened with a task, in a sentence or three
  const tr = +d.attempts || 0, lost = +d.fails ? ` Testen fejlede ${+d.fails === 1 ? "én gang" : d.fails + " gange"} undervejs.` : "";
  const back = (d.tries || []).filter(x => x.state === "back").length, sent = back ? ` Arbejdet blev sendt tilbage ${back === 1 ? "én gang" : back + " gange"}, selv om testen bestod.` : "";
  return now ? `Workeren arbejder på opgaven nu${w ? ` og har brugt ${dur(w)}` : ""}.${tr > 1 ? ` Det er forsøg nr. ${tr}.` : ""}${lost}${sent}`
    : d.status === "done" ? `Opgaven er løst, og testen bestod${tr === 1 ? " i første forsøg" : tr > 1 ? ` i forsøg nr. ${tr}` : ""}.${w ? ` Det tog ${dur(w)}.` : ""}${lost}${sent}`
    : d.status === "failed" ? `Opgaven lykkedes ikke${tr ? ` efter ${tr} forsøg` : ""}.${lost}${sent}` : d.status === "skipped" ? `Opgaven blev sprunget over${tr ? ` efter ${tr} forsøg` : ""}.${lost}`
    : d.status === "split" ? `Opgaven lykkedes ikke i ét stykke og blev delt op i mindre opgaver${(d.split_into || []).length ? `: ${d.split_into.join(", ")}` : ""}.${lost}`
    : tr ? `Opgaven er prøvet ${tr} ${tr === 1 ? "gang" : "gange"} og fortsætter, når kørslen gør.${lost}${sent}` : "Opgaven er ikke begyndt endnu.";
}
function planTask(d, s, sel){
  const cur = s.running ? curTask(s) : null, now = cur && cur.id === d.id, w = tWork(d, now ? s.now : 0), res = tResult(d.result), tr = +d.attempts || 0;
  const ST = {done: ["bestået", "s-approved"], failed: ["fejlet", "s-failed"], skipped: ["sprunget over", "s-failed"], split: ["delt op", ""], pending: ["venter", ""]};
  const st = now ? ["i gang", "s-done"] : ST[d.status] || [d.status, ""];
  const del = (s.deleting || []).includes(d.id);
  const lead = del ? "Opgaven slettes, før workeren går i gang med næste opgave." : taskLead(d, now, w);
  return `<div class="mtop"><button class="pcrumb" data-m="${sel.n}">M${esc(String(d.milestone))} · ${esc(shortTitle(d.milestone_title, d.milestone))}</button><span class="mstat ${st[1]}">${esc(del ? "slettes" : st[0])}</span>` +
    (d.status === "pending" && !now && !del && sel.n === pCurrent(s) ? `<button class="mredo" data-del="${esc(d.id)}" data-title="${esc(d.title)}">🗑 Slet opgave</button>` : "") + `</div>` +
    `<h2>${esc(d.title)}</h2><p class="plead">${esc(lead)}</p>` + (now ? `<div class="now" id="pnow"></div>` : "") +
    (tr ? `<div class="tiles">` + pTile(w ? dur(w) : "–", "⏱ arbejdstid") + pTile(tr, "🔁 forsøg", tr > 1 ? "warn" : "") + pTile(d.claude ? "🟠 " + esc(niceModel(d.claude)) : d.cloud ? "☁ Sky" : "🖥 Lokal", "model kørte her") + (+d.usd ? pTile(usdTxt(+d.usd), "💰 pris", "usd") : "") + `</div>` : "") +
    pCard("🎯", "Hvad skal opgaven opnå?", d.done_when ? `<div class="ptx">${fileText(d.done_when)}</div>` : "") +
    pCard("🏁", "Hvad kom der ud af det?", res ? `<div class="ptx">${fileText(res)}</div>` : "") +
    pCard("🔁", "Forsøgene", (d.tries || []).length > 1 || +d.fails ? tdTries(d, now) : "") +
    pCard("🧪", "Hvad sagde testen?", tdPoints(d)) +
    pCard("🔎", "Fund fra gennemgangen", pNotes(d.notes)) +
    pCard("🛠", "Tekniske detaljer", tdSecs(d, now) + tdFold("prompt", "📨 Beskeden til workeren", "", `<div class="ptx sm">${fileText(d.prompt || "")}</div>`, false));
}
$("#plan").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.classList.contains("pback")) $("#plan").classList.remove("read");
  else if (b.dataset.o) pPick({k: "o"});
  else if (b.dataset.t) pPick({k: "t", id: b.dataset.t, n: +b.dataset.n});
  else if (b.dataset.m) {
    const n = +b.dataset.m, on = b.classList.contains("on") && b.closest("#ptree") && TD_ROOM.matches;
    if (on) { pFold = !pFold; renderPlan(state); }   // a second click on the chosen milestone folds its tasks
    else pPick({k: "m", n});
  }
});
const TD_ROOM = matchMedia("(min-width:861px)");   // room for the tree and the info window side by side
let planPart = {sig: ""};   // the milestone list and goal from the last poll that had them
// There is one status poll, and it starts the next one itself. A second one at the same time would draw the same log lines
// twice, so whoever wants news sooner calls pollSoon(), which moves the next poll.
let pollTimer = 0, polling = false, pollAsked = false;
function pollSoon(ms){ clearTimeout(pollTimer); pollTimer = setTimeout(poll, ms); pollAsked = polling; }
async function poll(){
  if (polling) return pollSoon(300);   // the answer on its way may be from before the click
  polling = true; pollAsked = false;
  try {
    const u = `/api/state?log_pos=${logPos}&live_name=${encodeURIComponent(liveName)}&live_pos=${livePos}&plan=${planPart.sig}`;
    const r = await fetch(u, {cache:"no-store"});
    if (r.status === 403) { location.reload(); return; }
    const s = await r.json();
    if (s.milestones) planPart = {sig: s.plan_sig, milestones: s.milestones, goal: s.goal};
    else { s.milestones = planPart.milestones; s.goal = planPart.goal; }   // unchanged, so not sent again
    if (s.ver && s.ver !== PAGE_VER) verReload();
    if (s.pid && PAGE_PID.length === 10 && s.pid !== PAGE_PID) { location.reload(); return; }
    // one bad line in a feed must not stop the status updates ("ingen forbindelse")
    try { logFeed(s.log.text, s.log.reset); } catch (e) { console.error("logFeed", e); }
    logPos = s.log.pos;
    if (s.live) {
      if (s.live.name !== liveName) { liveName = s.live.name; s.live.reset = true; }
      try { liveFeed(s.live.reset ? `##### ${s.live.name} #####\n` + s.live.text : s.live.text, s.live.reset); }
      catch (e) { console.error("liveFeed", e); }
      livePos = s.live.pos;
      try { planLiveFeed(s.live); } catch (e) { console.error("planLiveFeed", e); }
    }
    try { todoTick(s.live); } catch (e) { console.error("todoTick", e); }
    render(s); fails = 0;
  } catch (e) {
    fails++;
    if (fails > 1) { const p=$("#pill"); p.className="pill net"; p.textContent="ingen forbindelse"; }
  }
  polling = false;
  if (!pollAsked) pollSoon(document.hidden ? 8000 : 2000);
}

async function post(path, body){
  const r = await fetch(path, {method:"POST", headers:{"Content-Type":"application/json","X-Orch":"1"},
                               body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(j.error || r.status), {data: j});
  return j;
}
let qMin = false;
function recentAnswers(){ try { return JSON.parse(localStorage.orchAns || "[]"); } catch (e) { return []; } }
async function answer(text, label){
  if (!state || !state.question) return;
  const q = $("#q");
  q.classList.add("sent"); $("#qsentt").textContent = `Sendt: ${label ? label.charAt(0).toUpperCase() + label.slice(1) : text} · venter på orchestratoren …`;
  try { await post("/api/answer", {text, asked: state.question.asked});
        if (!label && text.length > 1) { const r = recentAnswers().filter(x => x !== text); r.unshift(text);
          try { localStorage.orchAns = JSON.stringify(r.slice(0, 6)); } catch (e) {} }
        if (navigator.vibrate) navigator.vibrate(40); }
  catch (e) { q.classList.remove("sent"); toast("Ikke sendt: " + e.message); }
}
function qMinimize(v){ qMin = v; if (state) render(state); }
$("#qmin").onclick = () => qMinimize(true);
$("#qback").onclick = () => qMinimize(true);
$("#qpill").onclick = () => qMinimize(false);
(() => {   // pull the sheet down to hide it
  let y0 = null; const h = document.querySelector(".qhead"), g = document.querySelector(".qgrab");
  [h, g].forEach(el => {
    el.addEventListener("pointerdown", e => { if (e.target.closest("button")) return; y0 = e.clientY; });
    el.addEventListener("pointerup", e => { if (y0 != null && e.clientY - y0 > 50) qMinimize(true); y0 = null; });
  });
})();
// 🎤 dictate into any text field: the browser's own speech recognition (Chrome, Edge, Safari). It needs
// https or localhost, and the browser may send the sound to its maker to turn it into text.
const MIC_FIELDS = "#rvq,#rvname,#rvrules,#apgoal,#apfind,#tipt,#causet,#ptipq,#wisht,#goalt,#notet,#rultxt,#lestxt,#lq,#pfind,#dfilter,#msearch,.fbf input";
(() => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;
  const phone = /Android|iPhone|iPad/.test(navigator.userAgent);
  let cur = null;   // {rec, f: field, id, last: the value we wrote, before, after}
  const paint = (b, on) => { b.classList.toggle("on", on); b.textContent = on ? "■" : "🎤"; b.title = on ? "Stop" : "Tal i stedet for at skrive"; };
  const btnOf = f => f.id === "qin" ? $("#qmic") : f.parentElement && f.parentElement.querySelector(".mic");
  const stop = () => { if (!cur) return; const c = cur; cur = null; clearInterval(c.t); try { c.rec.abort(); } catch (e) {} const b = btnOf(c.f); if (b) paint(b, false); };
  // the field may have been drawn again since we started; a sent, changed or hidden field ends the dictation
  const alive = c => { if (!c.f.isConnected && c.id) c.f = document.getElementById(c.id) || c.f;
    return c.f.isConnected
      && c.f.getClientRects().length > 0 && !c.f.closest("#gsheet:not(.show),#q:not(.show)") && getComputedStyle(c.f).visibility !== "hidden" && c.f.value === c.last; };
  const WHY = {"not-allowed": "Giv siden lov til at bruge mikrofonen (ikonet ved adressen)", "service-not-allowed": "Browseren tillader ikke talegenkendelse her",
    "audio-capture": "Der er ingen mikrofon", "network": "Browserens talegenkendelse svarer ikke. På pc'en kan du bruge Win+H", "language-not-supported": "Browseren kan ikke dansk tale"};
  const start = f => {
    const at = document.activeElement === f && f.selectionStart != null ? [f.selectionStart, f.selectionEnd] : [f.value.length, f.value.length];
    const rec = new SR(), c = cur = {rec, f, id: f.id, last: f.value, before: f.value.slice(0, at[0]), after: f.value.slice(at[1])};
    if (c.before && !/\s$/.test(c.before)) c.before += " ";
    if (c.after && !/^\s/.test(c.after)) c.after = " " + c.after;
    rec.lang = "da-DK"; rec.interimResults = true; rec.continuous = !phone;   // Android repeats the text in continuous mode
    rec.onresult = e => {
      if (cur !== c) return;
      if (!alive(c)) return stop();
      let said = [...e.results].map(r => r[0].transcript.trim()).filter(Boolean).join(" ");
      if (!c.before.trim() && c.f.tagName === "TEXTAREA") said = said.charAt(0).toUpperCase() + said.slice(1);
      if (c.f.maxLength > 0) said = said.slice(0, Math.max(0, c.f.maxLength - c.before.length - c.after.length));
      c.f.value = c.before + said + c.after; c.last = c.f.value;
      try { c.f.setSelectionRange(c.before.length + said.length, c.before.length + said.length); } catch (x) {}
      c.f.dispatchEvent(new Event("input", {bubbles: true}));
      c.last = c.f.value; if (c.f.tagName === "TEXTAREA") c.f.scrollTop = c.f.scrollHeight;
    };
    rec.onerror = e => { if (cur === c && e.error !== "aborted" && e.error !== "no-speech") toast("🎤 " + (isSecureContext ? WHY[e.error] || e.error : "Mikrofonen kræver https (Tailscale-adressen) eller localhost")); };
    rec.onend = () => { if (cur === c) stop(); };
    try { rec.start(); } catch (e) { cur = null; return toast("🎤 " + e.message); }
    c.t = setInterval(() => { if (cur === c && !alive(c)) stop(); }, 400);
    paint(btnOf(f), true);
  };
  const wire = (b, field) => { b.type = "button"; paint(b, false);
    b.addEventListener("pointerdown", e => e.preventDefault());   // keep the cursor in the field
    b.onclick = e => { e.preventDefault(); const f = field();
      if (cur && cur.f === f) { const r = cur.rec; paint(b, false); r.stop(); return; }   // stop() still delivers the last words
      stop(); start(f); }; };
  $("#qmic").classList.add("ok"); wire($("#qmic"), () => $("#qin"));
  const attach = () => document.querySelectorAll(MIC_FIELDS).forEach(f => {
    if (f.dataset.mic) return;
    f.dataset.mic = "1";
    const focus = document.activeElement === f, cs = getComputedStyle(f), w = document.createElement("span"), b = document.createElement("button");
    w.className = "micw" + (f.tagName === "TEXTAREA" ? " ta" : ""); b.className = "mic";
    w.style.flex = cs.flex; w.style.margin = cs.margin;
    f.before(w); w.append(f, b); f.style.margin = "0";
    wire(b, () => f);
    if (cur && cur.id && cur.id === f.id) { alive(cur); paint(b, true); }
    if (focus) f.focus();
  });
  attach(); new MutationObserver(attach).observe(document.body, {childList: true, subtree: true});
})();
$("#qsend").onclick = () => { const v = $("#qin").value.trim(); if (v) answer(v); };
$("#qin").addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#qsend").click(); } });
$("#qin").addEventListener("input", e => { const t = e.target; t.style.height = "auto"; t.style.height = t.scrollHeight + "px"; });
$("#qplan").onclick = () => { const m = state && state.milestone; if (m) pPick({k: "m", n: m.number}); return document.querySelector('nav [data-p="plan"]').click(); };
// The question card: options like "[j] ja" or "'s' = spring over" become buttons, the rest
// is the question; the log lines just before it are shown as details.
function qKind(key, label){
  const l = label.toLowerCase();
  if (key === "q" || /^stop/.test(l)) return ["⛔", "stop"];
  if (/spring over|skip/.test(l)) return ["⏭️", ""];
  if (/claude/.test(l)) return [/besked/.test(l) ? "📨" : "🔬", "claude"];
  if (/prøv igen|send tilbage|retry/.test(l)) return ["🔁", "again"];
  if (/^(ja|commit|godkend|yes)/.test(l) || /^(j|y|c|d)$/.test(key)) return ["✅", "go"];
  return ["▪️", ""];
}
function qType(text){
  if (/Godkend milepælen/i.test(text)) return ["🗺️", "Godkend ny milepæl", "t-ms"];
  if (/Milepælen er færdig/i.test(text)) return ["🏁", "Milepælen er færdig", "t-ok"];
  if (/commit alligevel/i.test(text)) return ["🕵️", "Mistænkelig ændring", ""];
  if (/Claude Code er ikke logget ind/i.test(text)) return ["🔑", "Claude skal logges ind", ""];
  if (/ingen ændringer/i.test(text)) return ["🤔", "Bestået uden ændringer", ""];
  if (/ucommittede/i.test(text)) return ["📝", "Ucommittede ændringer", ""];
  if (/kan ikke løses|besked til workeren og prøv igen/i.test(text)) return ["🧩", "Opgaven sidder fast", "t-err"];
  return ["❓", "Orchestratoren venter på dig", ""];
}
function buildQuestion(q, s){
  const text = (q.text || "").trim(), opts = [];
  const [qi, qt, qc] = qType(text + " " + (q.push || ""));
  const box = $("#q"); box.className = qc; box.classList.remove("sent");
  $("#qic").textContent = qi; $("#qtt").textContent = qt;
  // a milestone to approve: show its tasks right here
  const pv = $("#qprev"), m = s && s.milestone;
  if (qc === "t-ms" && m && m.tasks && m.tasks.length) {
    pv.innerHTML = `<div class="pt"><span>M${m.number}</span>${esc(shortTitle(m.title, m.number))}</div>` +
      m.tasks.map(t => `<div class="pr"><b>${esc(String(t.id || "").replace(/^M\d+\./, ""))}</b><span>${esc(t.title || "")}${t.claude ? " 🟠" : t.cloud ? " ☁" : ""}</span></div>`).join("") +
      (m.rationale ? `<details><summary>Hvorfor denne milepæl</summary><div class="why">${esc(m.rationale)}</div></details>` : "");
    pv.style.display = "";
  } else pv.style.display = "none";
  const sc = $("#qscore"); sc.style.display = "none"; sc.innerHTML = "";
  if (/Milepælen er færdig/i.test(text + " " + (q.push || "")) && s && s.milestones) {
    const dm = s.milestones.filter(x => x.status === "done"), last = dm[dm.length - 1], want = q.asked;
    if (last) fetch(`/api/milestone?n=${last.number}`, {cache: "no-store"}).then(r => r.ok ? r.json() : null).then(d => {
      if (!d || !d.score || !(d.score.workers || []).length || lastAsked !== want) return;
      sc.innerHTML = `<div class="qsc"><div class="qsch">⭐ Workerens karakter <small>${pScoreBy(d.score)}</small></div>${pScore(d.score)}</div>`;
      sc.style.display = "";
    }).catch(() => {});
  }
  let rest = text.replace(/\[(\w+)\]\s*([^\/\[\]:]+)/g, (m, k, l) => { opts.push([k, l.trim()]); return ""; });
  rest = rest.replace(/,?\s*'(\w)'\s*=\s*([^,:']+)/g, (m, k, l) => { opts.push([k, l.trim()]); return ""; });
  let hint = "";
  rest = rest.replace(/(?:\/\s*)?eller (skriv[^:]*)/i, (m, h) => { hint = "… eller " + h.trim(); return ""; });
  rest = rest.replace(/[\s\/:,]+$/, "").replace(/^\s*[\/]\s*/, "").trim();
  const push = (q.push || "").trim();
  $("#qpush").textContent = push; $("#qpush").style.display = push ? "" : "none";
  $("#qtext").textContent = rest; $("#qtext").style.display = rest && rest !== push ? "" : "none";
  $("#qin").placeholder = hint || (opts.length ? "… eller skriv et svar" : "Skriv dit svar");
  $("#qin").value = ""; $("#qin").style.height = "auto";
  const b = $("#qbtns"); b.innerHTML = ""; qadvSig = "";
  const ex = QEXP[qt] || {};
  b.classList.toggle("ex", opts.some(([k]) => ex[k.toLowerCase()]));
  $("#qinx").textContent = ex._ ? "✍️ Skriver du noget: " + ex._.charAt(0).toLowerCase() + ex._.slice(1) : "";
  // which task the question is about
  const tk = $("#qtask"), ct = s && curTask(s);
  if (ct && !["t-ms", "t-ok"].includes(qc) && qt !== "Ucommittede ændringer") {
    const cs = [];
    if (+ct.attempts) cs.push(`🔁 forsøg ${ct.attempts}`);
    const t0 = +(ct.started || ct.began); if (t0) cs.push(`⏱ ${dur(s.now - t0)}`);
    if (ct.claude) cs.push("🟠 " + esc(niceModel(ct.claude))); else if (ct.cloud) cs.push("☁ sky");
    if (ct.test) cs.push(`🧪 ${esc(ct.test.replace(/^python\s+/, "").replace(/^tools[\\\/]/, ""))}`);
    tk.innerHTML = `<span class="id">${esc(ct.id)}</span><div style="min-width:0"><div class="tt2">${esc(ct.title || "")}</div>` +
      (cs.length ? `<div class="cs">${cs.map(c => `<span>${c}</span>`).join("")}</div>` : "") + `</div>`;
    tk.style.display = ""; tk.dataset.on = "1";
  } else { tk.style.display = "none"; tk.dataset.on = ""; }
  for (const [key, label] of opts) {
    const [ic, cls] = qKind(key, label);
    const btn = document.createElement("button"); btn.className = cls; btn.dataset.key = key.toLowerCase();
    const sub = ex[key.toLowerCase()] || "";
    btn.innerHTML = `<span class="bi">${ic}</span><span class="bl"><b>${esc(label.charAt(0).toUpperCase() + label.slice(1))}</b>` +
      `${sub ? `<small>${esc(sub)}</small>` : ""}</span><span class="k">${esc(key)}</span>`;
    btn.onclick = () => {
      if (cls === "stop" && !btn.classList.contains("armed")) {   // two taps to stop
        btn.classList.add("armed"); const old = btn.innerHTML;
        btn.innerHTML = `<span class="bi">⛔</span><span class="bl"><b>Tryk igen for at stoppe</b><small>${esc(sub)}</small></span>`;
        setTimeout(() => { btn.classList.remove("armed"); btn.innerHTML = old; }, 3500); return; }
      answer(key, label); };
    b.appendChild(btn);
  }
  b.style.display = opts.length ? "" : "none";
  $("#qplan").style.display = /milepæl/i.test(text) && qc !== "t-ms" ? "" : "none";
  const rc = recentAnswers().map(r => ["↺", r, ""]).concat((QTPL[qt] || []).map(r => ["💡", r, "tp"]));
  $("#qrecent").innerHTML = rc.map(([i, r, c]) => `<button type="button" class="${c}" title="${esc(r)}">${i} ${esc(r)}</button>`).join("");
  $("#qrecent").style.display = rc.length ? "" : "none";
  $("#qrecent").querySelectorAll("button").forEach((el, i) => el.onclick = () => {
    const t = $("#qin"); t.value = rc[i][1]; t.dispatchEvent(new Event("input")); t.focus(); });
  // the change the question is about
  const dv = $("#qdiff"); dv.style.display = "none"; dv.open = false;
  const dmode = qt === "Mistænkelig ændring" ? "1" : /sidder fast|uden ændringer|Ucommittede/.test(qt) ? "0" : "";
  if (dmode) loadDiff(dmode, q.asked);
  // context: the log lines just before the question (back to the last tool/heartbeat line)
  const ctx = [];
  for (let i = logLines.length - 1; i >= 0 && ctx.length < 25; i--) {
    const l = logLines[i];
    if (/▸ |worker arbejder|\[kontekst /.test(l)) break;
    if (l.trim()) ctx.unshift(stripRoot(l.replace(/^\[\d\d:\d\d:\d\d\]\s?/, "")));
  }
  const d = $("#qctx"); d.querySelector(".rows").innerHTML = ctx.map(logRow).join("");
  d.style.display = ctx.length ? "" : "none";
  d.open = ctx.length > 0 && ctx.length <= 12 && qt !== "Godkend ny milepæl";
}
// 🧭 The planner's recommendation for this question (QUESTION_ADVICE.json). It marks a button; it never answers.
let qadvSig = "";
function qadvRender(s){
  const e = $("#qadv"), a = s.question_advice, q = s.question;
  const sig = JSON.stringify([q.asked, s.pid, a && a.id, a && a.status]);
  if (sig === qadvSig) return;
  qadvSig = sig;
  $("#qbtns").querySelectorAll("button").forEach(b => { b.classList.remove("rec"); const t = b.querySelector(".rtag"); if (t) t.remove(); });
  const who = {claude: "Claude", deepseek: "DeepSeek", local: "Den lokale planlægger", nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go"}[a && a.planner] || "Planlæggeren";
  const ask = async () => {
    e.querySelectorAll("button").forEach(b => b.disabled = true);
    try { const r = await post("/api/question_advice", {asked: q.asked, note: $("#qin").value.trim()});
          if (state) { state.question_advice = r.question_advice; if (state.question) qadvRender(state); } }
    catch (err) { toast("Fejl: " + err.message); e.querySelectorAll("button").forEach(b => b.disabled = false); }
  };
  if (!a) {
    e.innerHTML = `<button class="ask" title="Planlæggeren læser spørgsmålet, opgaven og loggen. Står der noget i svarfeltet, får den det med">🧭 Spørg planlæggeren, hvad du skal svare</button>`;
    e.querySelector(".ask").onclick = ask; return;
  }
  if (a.status === "working") { e.innerHTML = `<div class="box wait"><span class="spin"></span>${esc(who)} læser spørgsmålet, opgaven og loggen …</div>`; return; }
  if (a.status === "error") {
    e.innerHTML = `<div class="box">⚠ ${esc(who)} kunne ikke give en anbefaling: ${esc(a.error || "")}<div class="row"><button class="again">🔁 Prøv igen</button></div></div>`;
    e.querySelector(".again").onclick = ask; return;
  }
  const btn = a.choice && [...$("#qbtns").querySelectorAll("button")].find(b => b.dataset.key === a.choice);
  const name = btn ? btn.querySelector("b").textContent : "";
  e.innerHTML = `<div class="box"><div class="pick">🧭 ${esc(who)} anbefaler${name ? ": " + esc(name) : ""}</div><p>${esc(a.recommendation || "")}</p>` +
    (a.explanation ? `<p>${esc(a.explanation)}</p>` : "") + (a.answer_text ? `<p class="ans">${esc(a.answer_text)}</p>` : "") +
    `<div class="row">${a.answer_text ? `<button class="use">✍️ Sæt teksten i svarfeltet</button>` : ""}<button class="again">🔁 Spørg igen</button></div></div>`;
  e.querySelector(".again").onclick = ask;
  if (a.answer_text) e.querySelector(".use").onclick = () => { const t = $("#qin"); t.value = a.answer_text; t.dispatchEvent(new Event("input")); t.focus(); };
  $("#q").scrollTop = 0;   // the recommendation stands at the top of the sheet
  if (btn) { btn.classList.add("rec"); btn.querySelector(".bl").insertAdjacentHTML("beforeend", `<span class="rtag">🧭 anbefalet</span>`); }
}
// what each answer does (from orchestrator.py), shown under the buttons; "_" = a typed answer
const QEXP = {
  "Godkend ny milepæl": {j: "Opgaverne går i gang, begyndende med T1", q: "Stopper. Milepælen venter som forslag til næste start",
    _: "Planlæggeren laver en ny udgave af milepælen ud fra dine rettelser"},
  "Milepælen er færdig": {j: "Planlæggeren foreslår næste milepæl, som du godkender", q: "Stopper her. Næste start planlægger videre"},
  "Mistænkelig ændring": {c: "Ændringen committes, som den er", r: "Workeren får besked om at fjerne det mistænkelige og prøver igen",
    q: "Stopper. Ændringen bliver liggende ucommittet", _: "Workeren får din besked og prøver igen. Intet committes",
    a: "Claude læser ændringen og giver en anbefaling. Du vælger selv bagefter (kører via Claude Code på dit abonnement)",
    m: "Workeren får Claudes forklaring af, hvad der skal rettes, og prøver igen"},
  "Bestået uden ændringer": {r: "Workeren får opgaven igen med besked om at lave selve opgaven",
    d: "Opgaven markeres som færdig uden ændringer", q: "Stopper. Opgaven prøves igen ved næste start",
    _: "Workeren får din besked og prøver igen"},
  "Claude skal logges ind": {r: "Opgaven startes igen. Har du valgt en anden worker, bruges den",
    q: "Stopper. Opgaven prøves igen ved næste start"},
  "Ucommittede ændringer": {c: "Committes som »Manuelle ændringer før orchestrator-opgave«", q: "Stopper, så du selv kan rydde op"},
  "Opgaven sidder fast": {s: "Opgaven springes over og markeres ⏭", q: "Stopper. Opgaven prøves igen ved næste start",
    _: "Workeren får din besked og starter forfra med nye forsøg"},
};
const QTPL = {
  "Opgaven sidder fast": ["Læs fejlbeskeden fra testen grundigt og ret præcis den fejl",
    "Hold dig til filerne i opgaven og lav små ændringer", "Kør testen selv, før du siger, at du er færdig",
    "Vælg den simpleste løsning, der får testen til at bestå"],
  "Mistænkelig ændring": ["Fjern debug-/diagnosekoden og behold den rigtige løsning",
    "Testen må ikke svækkes: gendan de oprindelige kontroller"],
  "Godkend ny milepæl": ["Del de største opgaver op i mindre", "Gør testene mere konkrete"],
};
async function loadDiff(staged, asked){
  try {
    const r = await fetch(`/api/diff?staged=${staged}`, {cache: "no-store"});
    if (!r.ok || !state || !state.question || state.question.asked !== asked) return;
    const d = await r.json(), dv = $("#qdiff");
    const add = d.files.reduce((a, f) => a + f.add, 0), del = d.files.reduce((a, f) => a + f.del, 0);
    if (!d.files.length && !d.untracked.length) return;
    dv.querySelector("summary").innerHTML = `🧾 Ændringer <span class="st">· ${d.files.length} fil${d.files.length === 1 ? "" : "er"}` +
      ` · <span class="da">+${add}</span> <span class="dd">−${del}</span>${d.untracked.length ? ` · ${d.untracked.length} nye` : ""}</span>`;
    const line = l => `<span class="${l[0] === "+" ? "da" : l[0] === "-" ? "dd" : l.startsWith("@@") ? "dh" : ""}">${esc(l) || " "}</span>`;
    dv.querySelector(".dfs").innerHTML = d.files.map(f => `<details class="df"><summary><span class="p">${esc(f.path)}</span>` +
      `<span class="n"><span class="da">+${f.add}</span> <span class="dd">−${f.del}</span></span></summary>` +
      (f.binary ? `<pre><span>(binær fil)</span></pre>` : `<pre>${f.text.split("\n").filter(l => !/^(new|deleted) file mode|^similarity|^rename /.test(l)).map(line).join("")}</pre>`) +
      `</details>`).join("") +
      (d.untracked.length ? `<div class="df"><pre>${d.untracked.map(u => `<span class="da">+ ${esc(u)}  (ny, ikke tilføjet)</span>`).join("")}</pre></div>` : "") +
      (d.truncated ? `<div class="why">… resten er skåret fra</div>` : "");
    dv.style.display = "";
  } catch (e) {}
}
let startClicked = 0;
let killArmed = 0;
$("#kill").onclick = async () => {
  const kb = $("#kill");
  const since = Date.now() - killArmed;
  if (since > 5000) {   // first press only arms it
    killArmed = Date.now(); kb.textContent = "⚠ Tryk igen for at stoppe"; kb.classList.add("armed");
    setTimeout(() => { if (Date.now() - killArmed >= 5000) { kb.textContent = "⛔ Nødstop"; kb.classList.remove("armed"); } }, 5100);
    return;
  }
  if (since < 1000) return;   // a double tap or bounce right after arming does not count
  killArmed = 0; kb.textContent = "⛔ Nødstop"; kb.classList.remove("armed"); kb.disabled = true;
  try { await post("/api/kill", {}); toast("⛔ Kørslen er stoppet med det samme"); pollSoon(300); }
  catch (err) { toast("Fejl: " + err.message); }
  finally { kb.disabled = false; }
};
$("#pause").onclick = async () => {
  if (!state) return;
  if (!$("#pause").dataset.start) return stopMenu(state);
  const id = state.pid, name = state.project || "projektet", pb = $("#pause");
  pb.disabled = true;
  try {
    const r = await startProject(id, name);
    if (!r) { pb.disabled = false; return; }
    if (r.queued) toast(`⏳ ${name} starter, når ${r.after} har holdt pause`);
    else { startClicked = Date.now(); toast(`▶ ${name} startes i et nyt vindue på pc'en`); }
  } catch (e) { toast("Fejl: " + e.message); }
  pb.disabled = false; pollSoon(1500);
};
document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  pane = b.dataset.p;
  document.querySelectorAll("nav button").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".pane").forEach(x => x.classList.toggle("on", x.id === "p-"+pane));
  if (pane === "live") lscroll();
  if (pane === "orch") loadOrch();
  if (pane === "rules") loadRules();
  if (pane === "docs") docsLoad();
  if (pane === "reviews") loadReviews();
  if (pane === "crew") { crewPage(); crewLoad(); }
  if (pane === "plan" && state) renderPlan(state);
  if (pane === "live" || pane === "todo") todoLoad(true);
  if (pane === "set") { loadSettings(setLoaded && !Object.keys(setChanges()).length); loadSys(); loadStats(); loadSpend(); loadPush(); loadBench(); renderNote(); }
  else if (follow[pane]) { const box = $("#p-"+pane); box.scrollTop = box.scrollHeight; }
  updJump();
});
// ---------------------------------------------------------------- 📄 Dokumentation
// Markdown -> HTML. Everything from the file is escaped; raw HTML in it is dropped, never passed on.
// link(url) says what a target means: {href} outside, {doc} a listed file, {hash} a heading, {img} a picture, or null.
/*MD*/
function mdEsc(s){ return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
function mdSlug(s){ return s.toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, "").trim().replace(/\s/g, "-"); }
function mdInline(t, link){
  const st = [], keep = h => { st.push(h); return `\u0001${st.length - 1}\u0002`; };
  const image = (src, alt) => { const l = link(src, true); return keep(l && l.img ? `<img src="${mdEsc(l.img)}" alt="${mdEsc(alt)}" loading="lazy">` : mdEsc(alt)); };
  const anchor = (url, inner) => {
    const l = link(url, false);
    return keep(!l ? `<span class="dead">` : l.href ? `<a href="${mdEsc(l.href)}" target="_blank" rel="noopener noreferrer">` :
      l.doc ? `<a data-doc="${mdEsc(l.doc)}" data-hash="${mdEsc(l.hash || "")}" tabindex="0">` : `<a data-hash="${mdEsc(l.hash)}" tabindex="0">`) + inner + keep(l ? "</a>" : "</span>");
  };
  const attr = (tag, n) => { const m = tag.match(new RegExp(`\\b${n}\\s*=\\s*(?:"([^"]*)"|'([^']*)')`, "i")); return m ? m[1] ?? m[2] : ""; };
  t = t.replace(/[\u0001\u0002]/g, "");
  t = t.replace(/(`+)([\s\S]*?[^`])\1(?!`)/g, (m, a, c) => keep(`<code>${mdEsc(c.replace(/^ (.*) $/, "$1"))}</code>`));
  t = t.replace(/\\([\\`*_{}\[\]()#+\-.!|<>~])/g, (m, c) => keep(mdEsc(c)));
  t = t.replace(/<!--[\s\S]*?-->/g, "").replace(/<(https?:\/\/[^\s>]+)>/g, (m, u) => anchor(u, keep(mdEsc(u))));
  t = t.replace(/<img\b[^>]*>/gi, m => image(attr(m, "src"), attr(m, "alt"))).replace(/<br\s*\/?>/gi, () => keep("<br>"));
  t = t.replace(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi, (m, a, x) => attr(m, "href") ? anchor(attr(m, "href"), x) : x);
  t = t.replace(/<(\/?)(b|strong|i|em|kbd|sub|sup|summary)\b[^>]*>/gi, (m, s, n) => /^summary$/i.test(n) ? "**" : keep(`<${s}${n.toLowerCase()}>`));
  t = t.replace(/<\/?[a-z][a-z0-9]*(\s[^<>]*)?\/?>/gi, "");
  t = t.replace(/!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+["'][^)]*["'])?\s*\)/g, (m, a, u) => image(u, a));
  t = t.replace(/\[([^\[\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+["'][^)]*["'])?\s*\)/g, (m, x, u) => anchor(u, x));
  t = t.replace(/(^|[\s(])(https?:\/\/[^\s<>"\u0001\u0002]*[^\s<>"\u0001\u0002.,;:!?)])/g, (m, a, u) => a + anchor(u, keep(mdEsc(u))));
  t = mdEsc(t);
  t = t.replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>").replace(/(^|[^\p{L}\p{N}_])__(?=\S)([\s\S]*?\S)__(?![\p{L}\p{N}_])/gu, "$1<strong>$2</strong>");
  t = t.replace(/(^|[^*])\*(?=[^\s*])([^*]*[^\s*])\*(?!\*)/g, "$1<em>$2</em>").replace(/(^|[^\p{L}\p{N}_])_(?=[^\s_])([^_]*[^\s_])_(?![\p{L}\p{N}_])/gu, "$1<em>$2</em>");
  t = t.replace(/~~(?=\S)([\s\S]*?\S)~~/g, "<del>$1</del>").replace(/ {2,}\n/g, "<br>\n");
  for (let i = 0; i < 6 && t.includes("\u0001"); i++) t = t.replace(/\u0001(\d+)\u0002/g, (m, n) => st[n]);
  return t;
}
const MD_ITEM = /^(\s*)([-*+]|\d{1,9}[.)])(\s+|$)(.*)$/, MD_HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/, MD_FENCE = /^(\s*)(`{3,}|~{3,})(.*)$/;
const MD_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
function mdCells(l){ return l.trim().replace(/\\\|/g, "\u0003").replace(/^\||\|$/g, "").split("|").map(c => c.trim().replace(/\u0003/g, "|")); }
function mdBlocks(lines, link, depth = 0){
  const out = [], n = lines.length; let i = 0;
  const starts = k => /^\s{0,3}(#{1,6}\s|>)/.test(lines[k]) || MD_HR.test(lines[k]) || MD_FENCE.test(lines[k]) || MD_ITEM.test(lines[k]) ||
    (lines[k].includes("|") && k + 1 < n && lines[k + 1].includes("-") && MD_SEP.test(lines[k + 1]));
  while (i < n) {
    const l = lines[i]; let m;
    if (!l.trim()) { i++; continue; }
    if ((m = l.match(MD_FENCE))) {
      const buf = [], ind = m[1].length, end = new RegExp(`^\\s*${m[2][0]}{${m[2].length},}\\s*$`);
      for (i++; i < n && !end.test(lines[i]); i++) buf.push(lines[i].replace(new RegExp(`^\\s{0,${ind}}`), ""));
      i++; out.push(`<pre><code>${mdEsc(buf.join("\n"))}</code></pre>`); continue;
    }
    if ((m = l.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/))) {
      const h = mdInline(m[2], link), k = m[1].length;
      out.push(`<h${k} data-id="${mdEsc(mdSlug(h.replace(/<[^>]*>/g, "").replace(/&\w+;/g, "")))}">${h}</h${k}>`); i++; continue;
    }
    if (MD_HR.test(l)) { out.push("<hr>"); i++; continue; }
    if (/^\s{0,3}>/.test(l) && depth < 12) {
      const buf = [];
      for (; i < n && lines[i].trim() && (/^\s{0,3}>/.test(lines[i]) || !starts(i)); i++) buf.push(lines[i].replace(/^\s{0,3}>\s?/, "").replace(/^\[!(\w+)\]\s*$/, "**$1**  "));
      out.push(`<blockquote>${mdBlocks(buf, link, depth + 1)}</blockquote>`); continue;
    }
    if (l.includes("|") && i + 1 < n && lines[i + 1].includes("-") && MD_SEP.test(lines[i + 1])) {
      const head = mdCells(l), rows = [];
      for (i += 2; i < n && lines[i].trim() && lines[i].includes("|"); i++) rows.push(mdCells(lines[i]));
      out.push(`<div class="tw"><table><thead><tr>${head.map(c => `<th>${mdInline(c, link)}</th>`).join("")}</tr></thead><tbody>` +
        rows.map(r => `<tr>${head.map((_, k) => `<td>${mdInline(r[k] || "", link)}</td>`).join("")}</tr>`).join("") + "</tbody></table></div>"); continue;
    }
    if ((m = l.match(MD_ITEM)) && depth < 12) {
      const ordered = /\d/.test(m[2]), base = m[1].length, items = [];
      while (i < n && (m = lines[i].match(MD_ITEM)) && m[1].length <= base + 1 && /\d/.test(m[2]) === ordered && !MD_HR.test(lines[i])) {
        const ind = m[1].length + m[2].length + Math.min(m[3].length || 1, 4), buf = [m[4]]; let fence = MD_FENCE.test(m[4]);
        for (i++; i < n; i++) {
          const x = lines[i], own = x.match(/^\s*/)[0].length;
          if (!x.trim()) { if (!fence && (i + 1 >= n || (lines[i + 1].trim() && lines[i + 1].match(/^\s*/)[0].length <= base))) break; buf.push(""); continue; }
          if (own <= base && !fence && (MD_ITEM.test(x) || starts(i))) break;
          if (MD_FENCE.test(x)) fence = !fence;
          buf.push(x.slice(Math.min(own, ind)));
        }
        while (i < n && !lines[i].trim() && i + 1 < n && MD_ITEM.test(lines[i + 1])) i++;
        const ck = buf[0].match(/^\[([ xX])\]\s+(.*)$/); if (ck) buf[0] = ck[2];
        let h = mdBlocks(buf, link, depth + 1); const one = h.match(/^<p>([\s\S]*?)<\/p>/); if (one) h = one[1] + h.slice(one[0].length);
        items.push(`<li${ck ? ' class="ck"' : ""}>${ck ? (ck[1] === " " ? "☐ " : "☑ ") : ""}${h}</li>`);
      }
      const first = parseInt(l.trim(), 10);
      out.push(ordered ? `<ol${first !== 1 ? ` start="${first}"` : ""}>${items.join("")}</ol>` : `<ul>${items.join("")}</ul>`); continue;
    }
    const buf = [l];
    for (i++; i < n && lines[i].trim() && !starts(i); i++) buf.push(lines[i]);
    const h = mdInline(buf.map(x => x.replace(/^\s+/, "")).join("\n"), link);
    if (h.trim()) out.push(`<p>${h}</p>`);
  }
  return out.join("\n");
}
function mdHtml(text, link){ return mdBlocks(String(text).replace(/\r\n?/g, "\n").replace(/\t/g, "    ").replace(/^---\n[\s\S]*?\n---\n/, "").split("\n"), link); }
/*/MD*/
let docTree = null, docCur = null, docSeq = 0;
const docStore = k => { try { return JSON.parse(localStorage[k] || "null"); } catch (e) { return null; } };
const docSave = (k, v) => { try { localStorage[k] = JSON.stringify(v); } catch (e) {} };
const DOC_OPEN = docStore("orchDocOpen") || {};   // folder key -> open?; the roots start open, folders closed
const DOC_LAST = "orchDoc" + PAGE_PID;
// A file name tapped in the log opens here. srcFrom: the tab to go back to.
let srcWant = null, srcFrom = "", srcTask = null;   // srcTask: the task whose sheet lay over the tab; it opens again on the way back
const SRC_BACK = {log: "Log", live: "Live", think: "Overvejelser", home: "Hjem", plan: "Plan"};
function srcOpen(path, line){ srcTask = gKind === "task" ? tdSel : null; if (gKind) closeG(); srcFrom = pane in SRC_BACK ? pane : "log"; srcWant = {path, line}; document.querySelector('nav button[data-p="docs"]').click(); }
function srcGoBack(){ const p = srcFrom || "log"; if (document.documentElement.classList.contains("ph")) phGo(p); else dkGo(p); if (srcTask) openTask(srcTask, true); srcTask = null; }
async function srcShow(path, line){
  const seq = ++docSeq, enc = encodeURIComponent(path), img = /\.(png|jpe?g|gif|webp)$/i.test(path);
  docCur = null; $("#docw").classList.add("read");
  $("#dname").textContent = path; $("#dmeta").textContent = "…"; $("#dbody").textContent = "Henter …"; $("#dread").scrollTop = 0;
  if (img) { $("#dmeta").textContent = "billede"; $("#dbody").innerHTML = `<img src="/api/docs/image?root=project&path=${enc}" alt="Billedet findes ikke (længere)">`; return; }
  let d;
  try { const r = await fetch(`/api/docs/source?path=${enc}`, {cache: "no-store"}); d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
  catch (e) { if (seq === docSeq) { $("#dmeta").textContent = "–"; $("#dbody").innerHTML = `<p>Kan ikke vises: ${esc(e.message)}</p>`; } return; }
  if (seq !== docSeq) return;
  const text = d.text.replace(/\r\n?/g, "\n").replace(/\n$/, ""), n = nlines(text);
  $("#dname").textContent = d.path;
  $("#dmeta").textContent = `som den er nu · ${n} linjer · ${new Date(d.mtime * 1000).toLocaleString("da-DK", {dateStyle: "medium", timeStyle: "short"})}`;
  $("#dbody").innerHTML = `<div class="src"><pre class="sn" aria-hidden="true">${Array.from({length: n}, (_, i) => i + 1).join("\n")}</pre><pre class="st"><code>${esc(text)}</code></pre></div>` +
    (d.cut ? `<p><em>Filen er meget lang. Kun begyndelsen vises.</em></p>` : "");
  if (line > 3) { const s = $("#dbody .st"), box = $("#dread"); box.scrollTop += s.getBoundingClientRect().top - box.getBoundingClientRect().top + (line - 3) * s.offsetHeight / n; }
}
document.addEventListener("click", e => {
  const a = e.target.closest && e.target.closest("a.fl"); if (!a || String(getSelection())) return;
  e.preventDefault(); e.stopPropagation(); srcOpen(decodeURIComponent(a.dataset.file), +a.dataset.line || 0);
}, true);
document.addEventListener("keydown", e => { if (e.key === "Enter" && e.target.matches && e.target.matches("a.fl")) { e.preventDefault(); e.target.click(); } });
$("#dfrom").onclick = srcGoBack;
async function docsLoad(){
  const want = srcWant, md = want && /\.(md|markdown)$/i.test(want.path);
  srcWant = null; if (!want) srcFrom = "";
  $("#dfrom").hidden = !srcFrom; $("#dfrom").textContent = `‹ ${SRC_BACK[srcFrom] || ""}`;
  if (want && !md) srcShow(want.path, want.line);   // the list of documents can come later
  try { const r = await fetch("/api/docs", {cache: "no-store"}); if (!r.ok) throw new Error(r.status); docTree = (await r.json()).roots; }
  catch (e) { $("#dlist").innerHTML = `<div class="ogn">Kunne ikke hente: ${esc(e.message)}</div>`; return; }
  if (want) {
    if (!md) docsDraw();
    else if (docTree.some(r => r.id === "project" && r.files.some(f => f.path === want.path))) await docsShow("project", want.path);
    else { srcShow(want.path, want.line); docsDraw(); }
    return;
  }
  const last = docCur || docStore(DOC_LAST), has = x => x && docTree.some(r => r.id === x.root && r.files.some(f => f.path === x.path));
  let first = has(last) ? last : null;
  for (const n of ["readme.da.md", "readme.md", "handover.md"]) for (const r of docTree.slice(0, 1)) {
    const f = r.files.find(x => x.path.toLowerCase() === n); if (!first && f) first = {root: r.id, path: f.path}; }
  if (!first) { const r = docTree.find(x => x.files.length); if (r) first = {root: r.id, path: r.files[0].path}; }
  if (first) await docsShow(first.root, first.path, "", true); else { docsDraw(); $("#dbody").textContent = "Ingen dokumentation endnu."; }
}
function docsDraw(){
  const q = $("#dfilter").value.trim().toLowerCase();
  const node = files => { const t = {d: {}, f: []}; for (const f of files) { let n = t; const p = f.path.split("/"); for (const x of p.slice(0, -1)) n = n.d[x] = n.d[x] || {d: {}, f: []}; n.f.push([p.at(-1), f]); } return t; };
  const pad = k => `style="padding-left:${8 + k * 15}px"`;
  const draw = (n, root, dir, k) => Object.keys(n.d).sort((a, b) => a.localeCompare(b, "da")).map(x => {
      const key = `${root}/${dir}${x}`, open = q ? true : !!DOC_OPEN[key];
      return `<button class="dir" data-key="${mdEsc(key)}" aria-expanded="${open}" ${pad(k)}><i>›</i><span>${esc(x)}</span></button>` + (open ? draw(n.d[x], root, `${dir}${x}/`, k + 1) : "");
    }).join("") + n.f.map(([x, f]) => `<button data-root="${mdEsc(root)}" data-path="${mdEsc(f.path)}" title="${mdEsc(f.path)}" ${pad(k)} class="${docCur && docCur.root === root && docCur.path === f.path ? "on" : ""}"><i>≡</i><span>${esc(x)}</span></button>`).join("");
  $("#dlist").innerHTML = docTree.map(r => {
    const files = q ? r.files.filter(f => f.path.toLowerCase().includes(q)) : r.files; if (!files.length) return "";
    const open = q ? true : DOC_OPEN[r.id] !== false;
    return `<button class="dir root" data-key="${mdEsc(r.id)}" aria-expanded="${open}"><i>›</i><span>${esc(r.title)}</span><small>${files.length}</small></button>` + (open ? draw(node(files), r.id, "", 1) : "");
  }).join("") || `<div class="ogn">Ingen filer passer.</div>`;
}
function docsLink(root, path){   // what a link in this document points at
  const files = new Set((docTree.find(r => r.id === root) || {files: []}).files.map(f => f.path));
  return (url, img) => {
    if (/^https?:\/\//i.test(url)) return img ? null : {href: url};
    if (/^[a-z][\w+.-]*:|^\/\//i.test(url)) return null;
    let [p, hash = ""] = url.split("#"); try { p = decodeURIComponent(p); hash = decodeURIComponent(hash); } catch (e) {}
    if (!p) return {hash};
    const out = p.startsWith("/") ? [] : path.split("/").slice(0, -1);
    for (const x of p.replace(/\\/g, "/").split("?")[0].split("/")) { if (x === "..") out.pop(); else if (x && x !== ".") out.push(x); }
    const full = out.join("/");
    if (img) return {img: `/api/docs/image?root=${encodeURIComponent(root)}&path=${encodeURIComponent(full)}`};
    const hit = [full, full + ".md", full + "/README.md"].find(x => x && files.has(x));
    return hit ? {doc: hit, hash} : null;
  };
}
async function docsShow(root, path, hash, quiet){
  const seq = ++docSeq;
  let d;
  try { const r = await fetch(`/api/docs/file?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`, {cache: "no-store"});
        if (!r.ok) throw new Error(r.status === 404 ? "filen findes ikke længere" : r.status); d = await r.json(); }
  catch (e) { toast("Fejl: " + e.message); docsDraw(); return; }
  if (seq !== docSeq) return;   // another file was picked meanwhile
  const same = docCur && docCur.root === root && docCur.path === path, top = $("#dread").scrollTop;
  docCur = {root, path}; docSave(DOC_LAST, docCur);
  if (!quiet || !same) { const p = path.split("/"); DOC_OPEN[root] = true; for (let i = 1; i < p.length; i++) DOC_OPEN[`${root}/${p.slice(0, i).join("/")}`] = true; }
  docsDraw();
  $("#dname").textContent = `${docTree.find(r => r.id === root).title} / ${path}`;
  $("#dmeta").textContent = `${new Date(d.mtime * 1000).toLocaleString("da-DK", {dateStyle: "medium", timeStyle: "short"})} · ${(d.size / 1024).toFixed(1).replace(".", ",")} KB`;
  $("#dbody").innerHTML = (/\.(md|markdown)$/i.test(path) ? mdHtml(d.text, docsLink(root, path)) : `<pre><code>${esc(d.text)}</code></pre>`) + (d.cut ? `<p><em>Filen er meget lang. Kun begyndelsen vises.</em></p>` : "");
  if (!quiet) $("#docw").classList.add("read");
  $("#dread").scrollTop = same && !hash ? top : 0;
  if (hash) docsJump(hash);
  const on = $("#dlist button.on"); if (on && !quiet) on.scrollIntoView({block: "nearest"});
}
function docsJump(hash){ const id = mdSlug(hash), h = [...document.querySelectorAll("#dbody [data-id]")].find(x => x.dataset.id === id); if (h) h.scrollIntoView(); }
$("#dlist").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.path) { docsShow(b.dataset.root, b.dataset.path); return; }
  if ($("#dfilter").value.trim()) return;   // a search shows every hit
  DOC_OPEN[b.dataset.key] = b.getAttribute("aria-expanded") !== "true"; docSave("orchDocOpen", DOC_OPEN); docsDraw();
});
$("#dbody").addEventListener("click", e => {
  const a = e.target.closest("a[data-hash]"); if (!a) return;
  if (a.dataset.doc) docsShow(docCur.root, a.dataset.doc, a.dataset.hash); else docsJump(a.dataset.hash);
});
$("#dbody").addEventListener("keydown", e => { if (e.key === "Enter" && e.target.matches("a[data-hash]")) e.target.click(); });
$("#dfilter").addEventListener("input", () => { if (docTree) docsDraw(); });
$("#dfold").onclick = () => {   // close every folder, or open them all when none is open
  const keys = docTree.flatMap(r => r.files.flatMap(f => f.path.split("/").slice(0, -1).map((_, i, p) => `${r.id}/${p.slice(0, i + 1).join("/")}`)));
  const open = !keys.some(k => DOC_OPEN[k]); keys.forEach(k => DOC_OPEN[k] = open); docSave("orchDocOpen", DOC_OPEN); docsDraw();
};
$("#dback").onclick = () => $("#docw").classList.remove("read");
// ---------------------------------------------------------------- Orchestrator tab
// How the run works: the worker rules as they are written, your own extra rules (saved to the
// settings, used from the next worker attempt) and the prompt each attempt actually got.
const ORCH_WORKER_LABEL = {dsh: "dsh", sky: "Sky", claude: "Claude Code"};
let orchData = null, orchPromptName = "", orchRunDirty = false, orchPool = [], orchPoolDirty = false;
async function loadOrch(){
  try { orchData = await (await fetch("/api/orch", {cache: "no-store"})).json(); }
  catch (e) { $("#orchc").innerHTML = `<div class="ogn">Kunne ikke hente: ${esc(e.message)}</div>`; return; }
  renderOrch();
}
function orchOpts(cur, items){   // <option>s with the current value selected ("" = standard)
  return items.map(([v, l]) => `<option value="${v}"${cur === v ? " selected" : ""}>${l}</option>`).join("");
}
// One setting: name and help text to the left, the field to the right.
function orchSet(id, name, help, field){
  return `<div class="oset"><label for="${id}">${name}<small>${help}</small></label>${field.replace("@id", id)}</div>`;
}
const VISION_TEXT = {"qwen4-35b-64k": ["Qwen4 35B", "Grundigere. 37 GB: et opslag kan tage minutter, og Strata holder pause imens."],
  "qwen2.5vl:7b": ["Qwen 2.5 VL 7B", "Lille og hurtig. Ligger ved siden af workerens model."],
  "hy4-flash": ["☁ HY4 Flash", "OpenCode Go: hurtig, bruger intet på pc'en og kun lidt af abonnementet. Billederne sendes til skyen. Er skyen slået fra i projektet, eller svarer den ikke, tager Qwen 2.5 VL over."]};
function visionHtml(v){
  if (!v) return "";
  return `<h3><i>👁</i>Billeder og video</h3><div class="ogn">Modellen, der beskriver billeder og video for workeren. Gælder alle projekter fra næste opslag.</div>` +
    `<div class="ovis">${v.models.map(m => { const [name, help] = VISION_TEXT[m.name] || [m.name, ""], on = m.name === v.chosen;
      return `<button type="button" data-vision="${esc(m.name)}" class="${on ? "on" : ""}" aria-pressed="${on}"${m.missing && !on ? " disabled" : ""}>` +
        `<b>${esc(name)}</b><small>${m.missing ? esc(m.missing) + " " : ""}${esc(help)}</small></button>`; }).join("")}</div>`;
}
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-vision]"); if (!b) return;
  try {
    const r = await fetch("/api/vision", {method: "POST", headers: {"X-Orch": "1", "Content-Type": "application/json"}, body: JSON.stringify({model: b.dataset.vision})}), d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    orchData.vision = d.vision; $("#ovision").innerHTML = visionHtml(d.vision);
  } catch (err) { toast("Fejl: " + err.message); }
});
function renderOrch(){
  const d = orchData; if (!d) return;
  const num = (min, max, step, ph, v) => `<input id="@id" type="number" min="${min}" max="${max}" step="${step}" placeholder="${ph}" value="${esc(v)}">`;
  const sel = (v, items) => `<select id="@id">${orchOpts(v, items)}</select>`;
  if (!orchPoolDirty) orchPool = (d.pool || []).map(e => ({provider: e.provider, model: e.model, score: e.score, state: e.state, tps: e.tps, err: e.err}));
  const rows = d.prompts.map(p => `<button class="oprow${p.name === orchPromptName ? " on" : ""}" data-name="${esc(p.name)}">` +
    `<b>${esc(p.task)}</b><span>forsøg ${p.attempt}</span>${p.worker ? `<span class="otag">${esc(ORCH_WORKER_LABEL[p.worker] || p.worker)}${p.model ? " · " + esc(p.model) : ""}</span>` : ""}${p.switched ? `<span class="otag warn">⇄ model skiftet</span>` : ""}<small>${new Date(p.time * 1000).toLocaleString("da-DK", {dateStyle: "short", timeStyle: "short"})} · ${(p.size / 1024).toFixed(1).replace(".", ",")} KB</small></button>`).join("")
    || `<div class="ogn">Ingen worker-prompts endnu. De kommer, når en worker får sin første opgave.</div>`;
  $("#orchc").innerHTML = `
    <section class="osec o-run"><h3><i>⚙️</i>Kørsel og budget</h3>
      <h4>Grænser</h4>
      ${orchSet("otimeout", "Worker-timeout (minutter)", "Så længe må ét forsøg køre. Standard: 150 min.", num(5, 600, 1, "Standard", d.timeout_min))}
      ${orchSet("obudget", "Dagsbudget for DeepSeek ($)", "Når det er brugt, kører resten af døgnet lokalt. Tæller alle projekter. Tom = intet loft.", num(0, 1000, 0.5, "Intet loft", d.budget_day))}
      ${orchSet("oescal", "Claude som worker efter fejl", "Efter så mange fejlede forsøg tager Claude Code over (dit abonnement, ingen API-pris). Standard: 3.", sel(d.claude_escalate, [["", "Standard"], ["0", "Aldrig"], ["2", "2"], ["3", "3"], ["4", "4"], ["5", "5"]]))}
      ${orchSet("oworkeff", "Worker-tænkning", "Hvor meget workeren tænker. Mindre er hurtigere, mere er grundigere. Standard: modellens eget niveau.", sel(d.worker_effort, [["", "Standard"], ["off", "Fra"], ["low", "Lav"], ["medium", "Mellem"], ["high", "Høj"], ["max", "Maks"]]))}
      <h4>Sky</h4>
      ${orchSet("ocloud", "Cloud-worker", "Til: svære opgaver og efter 2 fejl. Koster API-kredit. Med Claude som worker bruges skyen kun til reviews.", sel(d.cloud, [["", "Standard"], ["auto", "Til"], ["reviews", "Kun til reviews"], ["off", "Fra"], ["only", "Kun sky"]]))}
      ${orchSet("ocloudmax", "Højst ☁-opgaver pr. milepæl", "Standard: 4.", num(0, 50, 1, "Standard", d.cloud_max))}
      <h4>Review</h4>
      ${orchSet("orevm", "Review af milepæl", "Cloud-review af hele milepælens ændringer. Standard: Til.", sel(d.review_milestone, [["", "Standard"], ["1", "Til"], ["0", "Fra"]]))}
      ${orchSet("orevt", "Review af tests", "Tjekker, at testene faktisk tester noget. Modellen vælges under ⚙ → Kontrol. Standard: Til.", sel(d.review_tests, [["", "Standard"], ["1", "Til"], ["0", "Fra"]]))}
      <div class="obar"><span></span><button id="oksave" class="pri" ${orchRunDirty ? "" : "disabled"}>Gem kørsel</button></div></section>
    <div class="o-side">
    <section class="osec" id="ovision">${visionHtml(d.vision)}</section>
    <section class="osec"><h3><i>☁️</i>Cloud-modelpulje</h3>
      <div class="ogn">Modeller orchestratoren vælger imellem til cloud-opgaver, én ad gangen. Den vælger den bedste ud fra modeltesten, og ved lige score først en model uden pris pr. kald (NVIDIA, Gemini eller OpenCode Go). En model, der fejler, springes over i 30 min. En langsom model bruges sidst. Tom liste = kun den valgte cloud-model.</div>
      <div class="olist" id="opool">${orchPool.map((e, i) => {
        const st = e.state || "klar", cls = st === "klar" ? "" : " warn";
        const info = `${e.score != null ? "test " + e.score : "ikke testet"} · ${e.provider === "deepseek" ? "betalt" : "gratis"}` +
          (e.tps != null ? ` · ${Math.round(e.tps)} tok/s` : "") + (e.err && st === "nede" ? ` · ${esc(e.err)}` : "");
        return `<div class="opool-r" data-i="${i}"><b>${esc(e.model)}</b><span class="otag">${esc(e.provider)}</span>` +
          `<span class="otag${cls}">${st}</span><small>${esc(info)}</small>` +
          `<span class="obtns"><button data-pa="up" data-i="${i}" title="Højere">▲</button><button data-pa="down" data-i="${i}" title="Lavere">▼</button><button data-pa="del" data-i="${i}" title="Fjern">✕</button></span></div>`;
      }).join("") || `<div class="ogn">Ingen modeller i puljen endnu.</div>`}</div>
      <div class="onew"><label for="opmodel">Tilføj en model</label><div class="oadd"><select id="opprov"><option value="nvidia">NVIDIA (gratis)</option><option value="gemini">Gemini (gratis kvote)</option><option value="opencode">OpenCode Go (abonnement)</option><option value="deepseek">DeepSeek (betalt)</option></select>
        <input id="opmodel" list="opsug" placeholder="modelnavn" maxlength="120"><datalist id="opsug">${[...(d.cloud_models.nvidia || []), ...(d.cloud_models.gemini || []), ...(d.cloud_models.opencode || []), ...(d.cloud_models.deepseek || [])].map(m => `<option value="${esc(m)}">`).join("")}</datalist>
        <button id="opadd">Tilføj</button></div></div>
      <div class="obar"><span id="opn">${orchPool.length} modeller</span><button id="opsave" class="pri" ${orchPoolDirty ? "" : "disabled"}>Gem pulje</button></div></section>
    </div>
    <section class="osec o-prompt"><h3><i>💬</i>Prompt for et worker-forsøg</h3>
      <div class="ogn">Hvert forsøg starter med ny, tom kontekst og får præcis den prompt her. Vælg et forsøg for at se den.</div>
      <div class="opsplit"><div class="olist">${rows}</div>
      <div class="opview"><div id="opmeta" class="ogn"></div><pre class="orules" id="oprompt">Vælg et forsøg på listen.</pre></div></div></section>`;
  if (orchPromptName) openOrchPrompt(orchPromptName);
}
// ---------------------------------------------------------------- 🎓 Worker-regler
// Three kinds: learned (belong to a model, used once you approve them), your own (this project) and the fixed ones.
let lesEdit = null, rulEdit = null;   // the rule being changed: {id, text}, and one of your own: {i, text}, i = -1 for a new one
const rulOpen = {};                   // what is folded out, so it stays that way when the page is drawn again
async function loadRules(){
  try { const r = await fetch("/api/orch", {cache: "no-store"}); if (!r.ok) throw new Error(r.status); orchData = await r.json(); }
  catch (e) { $("#rulec").innerHTML = `<div class="ogn">Kunne ikke hente: ${esc(e.message)}</div>`; return; }
  if (!(orchData.model_now in rulOpen)) rulOpen[orchData.model_now] = true;
  renderRules();
}
// Your own rules are one text. A line is a rule; an indented line belongs to the rule above it. # or // in front = switched off,
// the same lines as orchestrator.worker_extra_rules_block(). What you do not touch is saved exactly as it was.
function ownRules(t){
  const out = [];
  for (const raw of String(t || "").split(/\r?\n/)) {
    const m = raw.match(/^\s*(?:#|\/\/) ?/), off = !!m, body = m ? raw.slice(m[0].length) : raw, last = out[out.length - 1];
    if (!body.trim()) out.push({raw: [raw], blank: true});
    else if (/^\s/.test(body) && last && !last.blank && last.off === off) { last.raw.push(raw); last.text += "\n" + body.trim(); }
    else out.push({raw: [raw], off, text: body.trim()});
  }
  return out;
}
function ownRaw(text, off){ return text.split(/\r?\n/).map(l => l.trim()).filter(Boolean).map((l, i) => (off ? "// " : "") + (i ? "  " : "") + l); }
function ownText(list){ return list.flatMap(r => r.raw).join("\n").trim(); }
function ownChange(t, i, act, text){   // i counts the rules, not the blank lines
  const list = ownRules(t), r = list.filter(x => !x.blank)[i];
  if (act === "add") list.push({raw: ownRaw(text, false)});
  else if (!r) return null;
  else if (act === "del" || (act === "text" && !text.trim())) list.splice(list.indexOf(r), 1);
  else r.raw = act === "flip" ? ownRaw(r.text, !r.off) : ownRaw(text, r.off);
  return ownText(list);
}
// Does the rule work? The colour is a hint: harder tasks and other rules count too, so the page never removes a rule itself.
const LES_EFF = {good: "🟢", unsure: "🟠", bad: "🔴", early: "⚪", new: "⚪"};
function lesEffect(r){
  const e = r.status === "active" && r.effect; if (!e) return "";
  const w = n => e.unit === "tasks" ? cnt(n, "opgave", "opgaver") : cnt(n, "milepæl", "milepæle"), [h, n] = e.after, was = e.before[1] ? `${e.before[0]} af ${w(e.before[1])} før reglen` : "ingen målte før reglen";
  const say = {good: "Virker. Behold den.", unsure: "Usikker. Fejlen kommer lidt sjældnere. Vent, eller ret teksten.", bad: "Virker ikke. Fejlen kommer lige så tit eller oftere. Ret teksten, eller fjern reglen.",
    early: n < e.need ? `For tidligt at sige. Der skal ${w(e.need)} til efter reglen.` : "For tidligt at sige. Der er for lidt at sammenligne med.", new: "Ikke målt endnu. Det sker, når en milepæl er færdig."}[e.state];
  return `<small class="ref ${e.state}">${LES_EFF[e.state]} <b>${say}</b>${e.state === "new" ? "" : `<br>Netop denne fejl: ${was}, ${h} af ${n} efter.`}</small>`;
}
function renderRules(){
  const d = orchData; if (!d) return;
  const btn = (a, id, t, c) => `<button data-les="${a}" data-id="${esc(id)}"${c ? ` class="${c}"` : ""}>${t}</button>`;
  const fold = (k, cls, head, body) => `<details class="${cls}" data-k="${esc(k)}"${rulOpen[k] ? " open" : ""}><summary>${head}</summary>${body}</details>`;
  const of = (g, st) => g.rules.filter(r => r.status === st), max = d.lessons_max;
  const about = r => (r.why ? `<small>Fordi: ${esc(r.why.replace(/[.\s]+$/, ""))}.${r.seen ? ` ${r.from === "reviews" ? `Fik ${r.seen} opgaver sendt tilbage` : `Set i ${r.seen} milepæle`}${r.projects > 1 ? ` i ${r.projects} projekter` : ""}.` : ""}</small>` : "") +
    (r.only ? `<small>🔬 Kun til opgaver om reverse engineering eller firmware</small>` : "") +
    (r.sharpens ? `<small>Gør en fast regel mere præcis. Den faste regel bliver stående: »${esc(r.sharpens)}«</small>` : "") +
    lesEffect(r);
  const edit = r => `<textarea id="lestxt" maxlength="240">${esc(lesEdit.text)}</textarea><div class="lesb">` + btn(r.status === "active" ? "save" : "saveuse", r.id, r.status === "active" ? "✔ Gem" : "✔ Gem og tilføj", "pri") +
    btn("scope", r.id, r.only ? "Brug til alle opgaver" : "🔬 Kun til reverse eng.") + btn("cancel", r.id, "Annuller") + `</div>`;
  const ed = r => lesEdit && lesEdit.id === r.id;
  const eff = r => r.status === "active" && r.effect ? r.effect.state : "";
  const learned = r => fold("r" + r.id, "rl e-" + eff(r), `${eff(r) ? `<i class="re" title="${{good: "Virker", unsure: "Usikker", bad: "Virker ikke", early: "For tidligt at sige", new: "Ikke målt endnu"}[eff(r)]}">${LES_EFF[eff(r)]}</i>` : ""}<span>${esc(r.text)}</span>`, `<div class="rb">${ed(r) ? edit(r) : ""}${about(r)}${ed(r) ? "" :
    `<div class="lesb">${r.status === "rejected" ? btn("use", r.id, "↩ Brug alligevel") : btn("edit", r.id, "✎ Ret") + btn("reject", r.id, "✕ Fjern")}</div>`}</div>`);
  const waiting = d.lessons.flatMap(g => of(g, "waiting").map(r => ({g, r}))), off = d.lessons_off ? `<b>Slået fra i dette projekt (⚙ → Kontrol).</b> ` : "";
  const news = waiting.length ? `<section class="new"><h3><i>🔔</i>${cnt(waiting.length, "nyt forslag", "nye forslag")}</h3><p class="rs">${off}En regel mod en fejl, modellen bliver ved med at lave. Den bruges kun, hvis du siger ja.</p>` +
    waiting.map(({g, r}) => { const n = of(g, "active").length;
      return `<div class="rb"><span class="rt">${esc(niceModel(g.model))}</span><div style="margin-top:7px">${ed(r) ? edit(r) : esc(r.text)}</div>${about(r)}<small>${n >= max ? `Modellen har allerede ${max} regler. Fjern en af dem først.` :
        n ? `Den bliver føjet til ${n === 1 ? "den regel" : `de ${n} regler`}, modellen har. Intet bliver erstattet.` : "Det bliver modellens første regel."}</small>` +
        (ed(r) ? "" : `<div class="lesb">${btn("use", r.id, "✔ Tilføj regel", "pri")}${btn("edit", r.id, "✎ Ret")}${btn("reject", r.id, "✕ Afvis")}</div>`) + `</div>`; }).join("") + `</section>` : "";
  // the model at work first, then those with most rules
  const now = d.model_now, groups = d.lessons.map(g => ({m: g.model, l: of(g, "active")})).filter(g => g.l.length || g.m === now);
  if (now && !groups.some(g => g.m === now)) groups.push({m: now, l: []});
  groups.sort((a, b) => (b.m === now) - (a.m === now) || b.l.length - a.l.length);
  const rej = d.lessons.flatMap(g => of(g, "rejected").map(r => ({g, r})));
  const models = groups.map(g => fold(g.m, "rm", `${esc(niceModel(g.m))}${g.m === now ? ` <span class="rt on">${state && state.running ? "i brug nu" : "brugt sidst"}</span>` : ""} <span class="rt${g.l.length >= max ? " full" : ""}">${g.l.length} af ${max}${g.l.length >= max ? ", fuldt" : ""}</span>${(n => n ? ` <span class="rt bad">🔴 ${n} virker ikke</span>` : "")(g.l.filter(r => eff(r) === "bad").length)}`,
    (g.l.length >= max ? `<div class="rs">Fjern en regel, hvis modellen skal kunne få nye forslag.</div>` : "") + (g.l.length ? g.l.map(learned).join("") : `<div class="rs">Ingen regler endnu. Det første forslag kan komme, når en milepæl er færdig.</div>`))).join("");
  const own = ownRules(d.extra).filter(r => !r.blank), oed = i => rulEdit && rulEdit.i === i;
  const obtn = (a, i, t, c) => `<button data-own="${a}" data-i="${i}"${c ? ` class="${c}"` : ""}>${t}</button>`;
  const oedit = i => `<textarea id="rultxt" maxlength="4000" placeholder="fx: Skriv kommentarer på dansk.">${esc(rulEdit.text)}</textarea><div class="lesb">${obtn("save", i, i < 0 ? "✔ Tilføj" : "✔ Gem", "pri")}${obtn("cancel", i, "Annuller")}</div>`;
  $("#rulec").innerHTML = news +
    `<div class="rcol"><section><h3><i>🎓</i>Lærte regler</h3><p class="rs">${off}Kommer af modellens egne fejl og følger den i alle dine projekter.<br>🟢 virker · 🟠 usikker · 🔴 virker ikke · ⚪ for tidligt. Farven er et fingerpeg, ikke et bevis.</p>${models}` +
    (rej.length ? fold("rejected", "rm", `Afviste og fjernede <span class="rt">${rej.length}</span>`, rej.map(({g, r}) => learned({...r, why: `${niceModel(g.model)}. ${r.why || ""}`})).join("")) : "") + `</section></div>` +
    `<div class="rcol"><section><h3><i>✍️</i>Dine egne regler</h3><p class="rs">Gælder ${esc(state && state.project || "dette projekt")}, uanset model. Bruges fra næste forsøg.</p>` +
    own.map((r, i) => `<div class="rrow${r.off ? " off" : ""}">${fold("o" + i, "rl", `<span>${esc(r.text)}</span>`, `<div class="rb">${oed(i) ? oedit(i) : `<div class="lesb">${obtn("edit", i, "✎ Ret")}${obtn("del", i, "✕ Slet")}</div>`}</div>`)}` +
      `<button class="rsw" role="switch" aria-checked="${!r.off}" aria-label="Brug reglen: ${esc(r.text)}" data-own="flip" data-i="${i}"><u></u></button></div>`).join("") +
    `<div class="radd">${oed(-1) ? oedit(-1) : obtn("new", -1, "＋ Ny regel")}</div></section>` +
    `<section><h3><i>🔒</i>Faste regler</h3><p class="rs">Får alle workere i alle projekter. De står i koden og kan ikke ændres her.</p>` +
    fold("fixed", "rm", "Vis reglerne", `<div class="rs">{CTX} er workerens kontekstvindue, {USABLE} ca. 70 % af det. De rigtige tal bliver sat ind i prompten.</div><pre class="orules">${esc(d.rules)}</pre>`) + `</section></div>`;
}
async function lesAct(a, id, b){
  if (a === "edit") { const r = orchData.lessons.flatMap(g => g.rules).find(r => r.id === id); lesEdit = {id, text: r.text}; renderRules(); $("#lestxt").focus(); return; }
  if (a === "cancel") { lesEdit = null; renderRules(); return; }
  const body = {id, action: a === "save" ? "edit" : a === "saveuse" ? "use" : a};
  if (a === "save" || a === "saveuse") body.text = $("#lestxt").value;
  b.disabled = true;
  try { orchData.lessons = (await post("/api/lesson", body)).lessons; if (a !== "scope") lesEdit = null; renderRules(); if (state) state.lessons = orchData.lessons.flatMap(g => g.rules).filter(r => r.status === "waiting").length;
    toast(a === "reject" ? "Reglen bruges ikke" : a === "use" || a === "saveuse" ? "🎓 Reglen er tilføjet, bruges fra næste forsøg" : "🎓 Gemt, bruges fra næste forsøg"); }
  catch (e) { toast("Fejl: " + e.message); b.disabled = false; }
}
async function ownAct(a, i, b){
  const r = ownRules(orchData.extra).filter(r => !r.blank)[i];
  if (a === "edit" || a === "new") { rulEdit = {i, text: r ? r.text : ""}; renderRules(); $("#rultxt").focus(); return; }
  if (a === "cancel") { rulEdit = null; renderRules(); return; }
  const text = a === "save" ? $("#rultxt").value : "";
  if (a === "save" && !text.trim()) { toast("Skriv reglen først"); return; }
  if (a === "del" && !confirm("Slet reglen? Vil du kun holde pause med den, så brug kontakten.")) return;
  const v = ownChange(orchData.extra, i, a === "save" ? (i < 0 ? "add" : "text") : a, text);
  if (v === null) return;
  if (v.length > 4000) { toast(`Reglerne fylder ${v.length} tegn. Der er plads til 4000.`); return; }
  b.disabled = true;
  try {
    const now = await (await fetch("/api/orch", {cache: "no-store"})).json();   // the phone and the computer may both be open
    if (now.extra !== orchData.extra) { orchData = now; if (rulEdit && rulEdit.i >= 0) rulEdit = null; renderRules(); toast("Reglerne er ændret et andet sted. Se dem igennem, og prøv igen"); return; }
    await post("/api/settings", {changes: {worker_extra_rules: v}}); setData = null; setLoaded = false; orchData.extra = v;
    if (a === "save") rulEdit = null;
    if (a === "del") { rulEdit = null; for (const k in rulOpen) if (/^o\d+$/.test(k)) delete rulOpen[k]; }   // the numbers have moved
    renderRules(); toast(a === "flip" ? (r.off ? "✔ Reglen er slået til, bruges fra næste forsøg" : "✔ Reglen er slået fra") : a === "del" ? "✔ Reglen er slettet" : "✔ Gemt, bruges fra næste forsøg"); }
  catch (e) { toast("Fejl: " + e.message); b.disabled = false; }
}
$("#rulec").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.les) lesAct(b.dataset.les, b.dataset.id, b);
  else if (b.dataset.own) ownAct(b.dataset.own, Number(b.dataset.i), b);
});
$("#rulec").addEventListener("toggle", e => { if (e.target.dataset.k != null) rulOpen[e.target.dataset.k] = e.target.open; }, true);
$("#rulec").addEventListener("input", e => {
  if (e.target.id === "lestxt" && lesEdit) lesEdit.text = e.target.value;
  if (e.target.id === "rultxt" && rulEdit) rulEdit.text = e.target.value;
});
async function openOrchPrompt(name){
  const box = $("#oprompt"); if (!box) return;
  try { const r = await fetch("/api/orch/prompt?name=" + encodeURIComponent(name), {cache: "no-store"});
        if (!r.ok) throw new Error(r.status); const d = await r.json(); box.textContent = d.text;
        const c = d.context || {}, meta = $("#opmeta");
        if (meta) meta.innerHTML = c.worker ? `Worker: <b>${esc(ORCH_WORKER_LABEL[c.worker] || c.worker)}</b>${c.model ? " · Model: <b>" + esc(c.model) + "</b>" : ""}` +
          (c.context_k ? ` · Kontekst: ${esc(String(c.context_k))}k` : "") + " · Ny, tom kontekst" + (c.retry ? " · Efter fejl" : "") +
          (c.switched ? (c.previous && c.previous.model ? ` · ⇄ skiftet fra ${esc(c.previous.model)}` : " · ⇄ skiftet") : "") : "";
        }
  catch (e) { box.textContent = "Kunne ikke hente prompten: " + e.message; }
}
async function saveOrchRun(){
  const changes = {worker_timeout_min: $("#otimeout").value.trim(), budget_day: $("#obudget").value.trim(),
    review_milestone: $("#orevm").value, review_tests: $("#orevt").value, cloud_max: $("#ocloudmax").value.trim(),
    cloud: $("#ocloud").value, worker_effort: $("#oworkeff").value, claude_escalate: $("#oescal").value};
  try { await post("/api/settings", {changes}); setData = null; setLoaded = false; orchRunDirty = false;
    toast("✔ Kørsel gemt, bruges fra næste forsøg eller opgave");
    await loadOrch(); }
  catch (e) { toast("Fejl: " + e.message); }
}
function orchPoolChanged(){ orchPoolDirty = true; $("#opsave").disabled = false; $("#opn").textContent = orchPool.length + " modeller"; }
function orchPoolAct(act, i){
  if (act === "up" && i > 0) [orchPool[i - 1], orchPool[i]] = [orchPool[i], orchPool[i - 1]];
  else if (act === "down" && i < orchPool.length - 1) [orchPool[i], orchPool[i + 1]] = [orchPool[i + 1], orchPool[i]];
  else if (act === "del") orchPool.splice(i, 1);
  else return;
  orchPoolChanged(); renderOrch();
}
function orchPoolAdd(){
  const model = $("#opmodel").value.trim(), provider = $("#opprov").value;
  if (!model) { toast("Skriv et modelnavn først"); return; }
  if (orchPool.some(e => e.provider === provider && e.model === model)) { toast("Den model er allerede i puljen"); return; }
  orchPool.push({provider, model, score: null, state: "klar", tps: null, err: ""});
  orchPoolChanged(); renderOrch();
}
async function saveOrchPool(){
  const pool = orchPool.map(e => ({provider: e.provider, model: e.model}));
  try { await post("/api/settings", {changes: {cloud_pool: pool.length ? JSON.stringify(pool) : ""}}); setData = null; setLoaded = false; orchPoolDirty = false;
    toast(pool.length ? "✔ Pulje gemt, bruges fra næste cloud-opgave" : "✔ Puljen er tom");
    await loadOrch(); }
  catch (e) { toast("Fejl: " + e.message); }
}
$("#orchc").addEventListener("click", e => {
  const row = e.target.closest(".oprow");
  if (row) { orchPromptName = row.dataset.name; document.querySelectorAll("#orchc .oprow").forEach(x => x.classList.toggle("on", x === row)); openOrchPrompt(orchPromptName); return; }
  if (e.target.id === "opsave") saveOrchPool();
  if (e.target.id === "opadd") orchPoolAdd();
  if (e.target.dataset && e.target.dataset.pa) orchPoolAct(e.target.dataset.pa, Number(e.target.dataset.i));
  if (e.target.id === "oksave") saveOrchRun();
});
const ORCH_RUN_FIELDS = ["otimeout", "obudget", "orevm", "orevt", "ocloudmax", "ocloud", "oworkeff", "oescal"];
function orchRunChanged(e){ if (ORCH_RUN_FIELDS.includes(e.target.id)) { orchRunDirty = true; $("#oksave").disabled = false; } }
$("#orchc").addEventListener("change", orchRunChanged);
$("#orchc").addEventListener("input", e => {
  if (ORCH_RUN_FIELDS.includes(e.target.id)) orchRunChanged(e);
});
function updJump(){
  const off = pane === "live" ? (!PH && !lfollow.think || !lfollow.act) : pane === "think" ? !lfollow.think : (pane in follow && !follow[pane]);
  $("#jump").style.display = off ? "block" : "none"; }
[["think","#lb-think"],["act","#lb-act"]].forEach(([w,id]) => $(id).addEventListener("scroll", e => {
  const b = e.target; lfollow[w] = b.scrollHeight - b.scrollTop - b.clientHeight < 40; updJump();
}));
["log"].forEach(id => $("#p-"+id).addEventListener("scroll", e => {
  const b = e.target; follow[id] = b.scrollHeight - b.scrollTop - b.clientHeight < 40; updJump();
}));
// A phone or a narrow window: 📋 To-do has its own tab, and Live shows 🛠 Handlinger only (💭 Overvejelser is hidden
// by the CSS; the phone's own dashboard moves it to a tab).
// A wide one shows all three side by side in Live.
const PHONE_MQ = matchMedia("not all and (min-width:1200px)");
function placeBoxes(){
  const todo = $("#lb-todo"), home = PHONE_MQ.matches ? $("#p-todo") : $("#lrow");
  if (todo.parentElement !== home) home.appendChild(todo);
}
PHONE_MQ.addEventListener("change", placeBoxes); placeBoxes();
// The bar over the log is higher with the phone's own font; the open task's header sticks right below it.
function logbarH(){ const h = $("#logbar").offsetHeight; if (h) $("#log").style.setProperty("--logbar", h + "px"); }
logbarH(); if (window.ResizeObserver) new ResizeObserver(logbarH).observe($("#logbar"), {box: "border-box"});
// Phone: swipe sideways to the next or previous tab. Left alone: anything that scrolls sideways itself (code, tables),
// text fields, selected text, and the screen's edges, where the phone has its own back gesture.
let swipe = null;
function swipeFree(el){
  for (; el && el !== document.body && !el.classList.contains("pane"); el = el.parentElement) {
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable) return false;
    if (el.scrollWidth > el.clientWidth + 4 && /auto|scroll/.test(getComputedStyle(el).overflowX)) return false;
  }
  return true;
}
{ const m = document.querySelector("main");
  m.addEventListener("touchstart", e => {
    const t = e.touches[0];
    swipe = PH && e.touches.length === 1 && t.clientX > 24 && t.clientX < innerWidth - 24 && swipeFree(e.target) ? {x: t.clientX, y: t.clientY, at: Date.now()} : null;
  }, {passive: true});
  m.addEventListener("touchcancel", () => { swipe = null; }, {passive: true});
  m.addEventListener("touchend", e => {
    const s = swipe, t = e.changedTouches[0]; swipe = null;
    if (!s || !t || Date.now() - s.at > 700 || String(getSelection())) return;
    const dx = t.clientX - s.x, dy = t.clientY - s.y;
    if (Math.abs(dx) >= 60 && Math.abs(dx) > 2 * Math.abs(dy)) phStep(dx < 0 ? 1 : -1);
  }, {passive: true}); }
// ---------------------------------------------------------------- 📋 to-do (from the worker's todo_write and its thinking)
let todoT = 0, todoDirty = true, todoJ = "", todoBusy = false, todoMoreSteps = false;
const todoOpen = {};   // section / item key -> user's open state
function mdl(s){ return esc(String(s)).replace(/`([^`]+)`/g, "<code>$1</code>"); }
function tdItem(st, html, n, subs, key, cn){
  const head = `<i class="ck"></i>${n != null ? `<span class="nn">${n}</span>` : ""}<span class="tx2">${html}</span>` +
    (cn ? `<span class="cn">${cn}</span>` : "");
  if (!subs || !subs.length) return `<div class="ti ${st}">${head}</div>`;
  const open = key in todoOpen ? todoOpen[key] : st === "now";
  return `<details class="ti ${st}" data-k="${key}"${open ? " open" : ""}><summary>${head}<span class="sn">${subs.length}</span></summary>` +
    `<ul>${subs.map(x => `<li>${mdl(x)}</li>`).join("")}</ul></details>`;
}
function tdSec(key, icon, title, src, done, total, body, open){
  if (key in todoOpen) open = todoOpen[key];
  const pc = total ? `<span class="pc${done === total ? " all" : ""}">${done}/${total}</span>` : "";
  const bar = total ? `<div class="tdbar"><i style="width:${Math.round(done / total * 100)}%"></i></div>` : "";
  return `<details class="tdsec" data-k="${key}"${open ? " open" : ""}><summary><span>${icon}</span><b>${title}</b>` +
    `${src ? `<span class="src">${src}</span>` : ""}${pc}</summary>${bar}<div class="tdl">${body}</div></details>`;
}
// Newest/current first: the task being worked on sits at the top, not the bottom. Task lists (worker list, plan)
// put "now" first, then what is pending, then the finished ones; the step log is simply reversed.
const TDRANK = {now: 0, open: 1, done: 2, skip: 3};
function tdFlip(items, stOf){
  return items.map((x, i) => [x, i]).sort((a, b) => (TDRANK[stOf(a[0])] ?? 9) - (TDRANK[stOf(b[0])] ?? 9));
}
function renderTodo(d){
  const run = !!(state && state.running), box = $("#todo");
  $("#lb-todo").classList.toggle("stop", !run);
  let h = "", badge = "";
  const TS = {completed: "done", in_progress: "now", pending: "open", cancelled: "skip"};
  if (d.todos && d.todos.length) {
    const done = d.todos.filter(t => t.s === "completed").length;
    h += tdSec("todos", "✅", "Workerens liste", d.todos_call ? "🤖 #" + d.todos_call : "", done, d.todos.length,
      tdFlip(d.todos, t => TS[t.s] || "open").map(([t]) => tdItem(TS[t.s] || "open", mdl(t.t))).join(""), true);
    badge = done + "/" + d.todos.length;
  }
  // Plan above Skridt: the user wants the plan first, and the step log under it.
  if (d.plan && d.plan.items.length) {
    const it = d.plan.items, done = it.filter(x => x.s === "done").length, ev = it.some(x => x.s !== "open");
    // no edit backs any point: a plain numbered list (empty boxes would claim nothing was done)
    h += tdSec("plan", "🎯", "Plan fra overvejelserne", "🤖 #" + d.plan.c, done, ev ? it.length : 0,
      tdFlip(it, x => ev ? x.s : "plain").map(([x, i]) => tdItem(ev ? x.s : "plain", mdl(x.t), x.n, x.subs, "p" + d.plan.c + "-" + i)).join(""), !(d.todos && d.todos.length));
    if (!badge) badge = ev ? done + "/" + it.length : it.length + " punkter";
  }
  if (d.steps && d.steps.length) {
    const S = d.steps.slice().reverse(), N = 8, hid = todoMoreSteps ? 0 : Math.max(0, S.length - N);
    const rows = S.slice(0, S.length - hid).map(x => tdItem(x.s, mdl(x.t), null, null, "", "#" + x.c)).join("") +
      (hid ? `<button class="tdmore" data-more="1">⋯ ${hid} tidligere skridt</button>` : "");
    h += tdSec("steps", "👣", "Skridt", "", 0, 0, rows, true);
    if (!badge && !(d.plan && d.plan.items.length)) badge = S.length + " skridt";   // the plan count wins when both are shown
  }
  if (h && d.plan) h += `<div class="tdnote">👣 Skridtene og planen er udtrukket af overvejelserne og står på modellens sprog, nyeste øverst. Et punkt får flueben, når modellen har rettet i en fil, som punktet nævner.</div>`;
  else if (h && d.steps && d.steps.length) h += `<div class="tdnote">👣 Nyeste øverst, udtrukket af modellens overvejelser ("Let me …") og står på dens sprog.</div>`;
  box.innerHTML = h || `<div class="tdempty"><b>📋</b>Ingen to-do endnu.<br>Listen fyldes, når workeren laver sin egen to-do, skriver en plan i overvejelserne (“1. … 2. …”) eller siger, hvad den gør nu (“Let me …”).</div>`;
  $("#tdn").textContent = badge; $("#tdvb").textContent = "📋 to-do" + (badge ? " · " + badge : "");
}
$("#todo").addEventListener("toggle", e => { const k = e.target.dataset && e.target.dataset.k; if (k) todoOpen[k] = e.target.open; }, true);
$("#todo").addEventListener("click", e => { if (e.target.closest("[data-more]")) { todoMoreSteps = true; todoJ = ""; todoLoad(true); return; }
  const t = e.target.closest("div.ti"); if (t) t.classList.toggle("full"); });
async function todoLoad(force){
  if (todoBusy) return;
  const now = Date.now();
  if (!force && (!todoDirty || now - todoT < 2500) && now - todoT < 20000) return;
  todoBusy = true; todoT = now; todoDirty = false;
  try {
    const r = await fetch("/api/todo", {cache: "no-store"});
    if (r.ok) { const j = await r.text(); if (j !== todoJ) { todoJ = j; renderTodo(JSON.parse(j)); } }
  } catch (e) {} finally { todoBusy = false; }
}
function todoTick(live){
  if (live && (live.text || live.reset)) todoDirty = true;
  if (pane === (PHONE_MQ.matches ? "todo" : "live")) todoLoad(false);
}
$("#jump").onclick = () => { if (pane === "live" || pane === "think") { lfollow.think = lfollow.act = true; lscroll(); updJump(); return; }
  follow[pane] = true; const b = $("#p-"+pane); b.scrollTop = b.scrollHeight; updJump(); };
// ---------------------------------------------------------------- ⚙ settings
// kind: seg (buttons), rev (picker for a reviewer, as in the header), dsh/ollama/deepseek (model list), int/num (stepper). "" = standard.
const SET = [
  ["👥", "Hvem gør arbejdet"],
  ["planner", "🧠", "Planlægger", "seg", [["deepseek","DeepSeek"],["claude","Claude"],["nvidia","NVIDIA"],["gemini","Gemini"],["opencode","OpenCode Go"],["local","Lokal"]], "Laver milepæle og opgaver. Claude bruger dit abonnement (Claude Code), DeepSeek koster API-kredit, NVIDIA og Lokal er gratis, Gemini har en gratis kvote, og OpenCode Go bruger dit Go-abonnement. Kan også vælges i toppen."],
  ["claude_model", "🟠", "Claude-model som planlægger", "seg", [["opus","Opus"],["sonnet","Sonnet"],["haiku","Haiku"]], "Bruges med planlægger = Claude, og når Claude tager over efter fejl. Standard: den model, Claude Code selv står til."],
  ["worker", "🛠", "Worker", "seg", [["dsh","dsh"],["claude","Claude"]], "dsh: lokal model eller sky. Claude: Claude Code løser alle opgaver på dit abonnement (ingen API-pris). Den lokale model vælges med 🛠-knappen i toppen."],
  ["claude_worker_model", "🟠", "Claude-model som worker", "seg", [["opus","Opus"],["haiku","Haiku"]], "Kun med worker = Claude. Opus er stærkest, Haiku er hurtigst og bruger mindst af abonnementet. Standard: Opus."],
  ["cloud", "☁️", "Cloud-worker", "seg", [["auto","Til"],["reviews","Kun til reviews"],["off","Fra"],["only","Kun sky"]], "Til: svære opgaver og efter 2 fejl. Koster API-kredit. Kun til reviews: den lokale model laver alle opgaver, og sky-modeller gennemgår dem. Fra: heller ingen reviews i skyen. Med Claude som worker bruges skyen kun til reviews."],
  ["scout", "🧩", "Spejder før store opgaver", "seg", [["1","Til"],["0","Fra"]], "En hjælper finder stederne i koden, før workeren går i gang med en opgave, hvis filer fylder over 50 KB. Workeren venter imens, som regel under et minut. Kun når workeren kører i skyen: med en lokal model ville det tage flere minutter, så dér sendes den ikke ud. Kun med worker = dsh. Kan også slås til og fra på fanen Crew. Standard: Fra, for målinger viste ingen tydelig hjælp."],
  ["subagents", "🤝", "Workerens egne subagenter", "seg", [["1","Samme model"],["cloud","Sky"],["0","Fra"]], "Workeren må selv sende hjælpere ud, som læser og søger for den, mens den arbejder. De kan ikke rette noget. Samme model: de bruger workerens egen model. Sky: når workeren er lokal, bruger de cloud-worker-modellen, op til 3 ad gangen, og de filer, de læser, sendes til skyen. Er skyen slået fra, eller svarer den ikke, bruger de workerens egen model. Slået fra får workeren slet ikke værktøjet. Spejderen har sin egen kontakt. Kun med worker = dsh. Kan også vælges på fanen Crew. Standard: Samme model."],
  ["auto_cause", "🔎", "Find årsagen af sig selv", "seg", [["1","Til"],["0","Fra"]], "Er den samme del af testen fejlet 3 gange i træk, læser Claude projektet og leder efter årsagen, mens workeren arbejder videre. Er Claude ret sikker, får workeren svaret som et råd. Ellers får du besked og kan læse det under Tip. Højst ét kald på dit Claude-abonnement pr. forsøg for den samme fejl, og højst tre i alt. Kan også slås til og fra på fanen Crew. Standard: Til."],
  ["🤖", "Modeller"],
  ["deepseek_model", "🧠", "Planlægger-model (DeepSeek)", "deepseek", null, "Standard: DeepSeek Flash."],
  ["nvidia_planner_model", "🧠", "Planlægger-model (NVIDIA)", "nvm", null, "Kun med planlægger = NVIDIA. Standard: Nemotron 3.5 Super."],
  ["gemini_planner_model", "🧠", "Planlægger-model (Gemini)", "gmm", null, "Kun med planlægger = Gemini. Standard: Gemini 3.8 Flash. Kræver GEMINI_API_KEY."],
  ["opencode_planner_model", "🧠", "Planlægger-model (OpenCode Go)", "gom", null, "Kun med planlægger = OpenCode Go. Er loftet nået, planlægger DeepSeek imens (koster API-kredit). Standard: DeepSeek V4.1 Flash. Kræver OPENCODE_GO_API_KEY."],
  ["planner_effort", "💭", "Planlægger-tænkning", "seg", [["off","Fra"],["low","Lav"],["medium","Mellem"],["high","Høj"],["max","Maks"]], "Hvor meget planlæggeren tænker, når den planlægger en milepæl. Mere tænkning tager længere tid og bruger flere tokens. 💭 på modellisten viser, hvad hver model kan sættes til; mangler niveauet, bruges det nærmeste. Standard: modellens eget niveau."],
  ["claude_escalate", "🟠", "Claude som worker efter fejl", "seg", [["0","Aldrig"],["2","2"],["3","3"],["4","4"],["5","5"]], "Efter så mange fejlede forsøg på én opgave tager Claude Code over som worker (dit abonnement, ingen API-pris). Bruger den model, du vælger under »Claude-model som planlægger«. Standard: 3."],
  ["local_model", "🏠", "Planlægger-model (lokal)", "ollama", null, "Kun med planlægger = Lokal. Standard: Qwen4 35B · 64k."],
  ["cloud_provider", "☁️", "Cloud-worker-leverandør", "seg", [["deepseek","DeepSeek"],["nvidia","NVIDIA"],["gemini","Gemini"],["opencode","OpenCode Go"]], "Hvilken API cloud-workeren bruger. Planlæggeren vælges for sig under »Planlægger«; reviews laves af DeepSeek, men test-reviewet kan flyttes under »Kontrol«."],
  ["cloud_model", "☁️", "Cloud-worker-model", "cloudm", null, "Standard: DeepSeek Flash, ved NVIDIA Nemotron 3.5 Super, ved Gemini 3.8 Flash, ved OpenCode Go DeepSeek V4.1 Flash. OpenCode Go har loft pr. 5 timer, uge og måned; er det nået, tager DeepSeek over. Geminis gratis kvote har loft pr. minut og dag, og Google må bruge indholdet til at forbedre deres produkter."],
  ["worker_effort", "💭", "Worker-tænkning", "seg", [["off","Fra"],["low","Lav"],["medium","Mellem"],["high","Høj"],["max","Maks"]], "Hvor meget workeren tænker, uanset om den er lokal, i skyen eller Claude. Mindre er hurtigere, mere er grundigere, men en lokal model kan blive meget langsom på Maks. 💭 på modellisten viser, hvad hver model kan sættes til; mangler niveauet, bruges det nærmeste. Skruer du ned, gælder det ikke svære opgaver, der sendes videre til skyen eller Claude. Standard: modellens eget niveau."],
  ["cloud_max", "🔢", "Højst ☁-opgaver pr. milepæl", "int", [0, 50, 1], "Standard: 4."],
  ["budget_day", "💰", "Dagsbudget for DeepSeek ($)", "num", [0, 1000, 0.5], "Når det er brugt, kører resten af døgnet lokalt: ingen ☁-opgaver, ingen eskalering og ingen reviews (med »Kun sky« stopper kørslen). Tæller alle projekter. Tom = intet loft."],
  ["🛡️", "Kontrol"],
  ["review_milestone", "🔎", "Review af milepæl", "seg", [["1","Til"],["0","Fra"]], "Cloud-review af hele milepælens ændringer. Standard: Til."],
  ["review_tests", "🧪", "Review af tests", "seg", [["1","Til"],["0","Fra"]], "Tjekker, at testene faktisk tester noget. Vigtige fund om selve programmet sendes til workeren én gang; fund om test af dokumentation noteres kun. Standard: Til."],
  ["review_reports", "🔬", "Review af rapporter", "seg", [["1","Til"],["0","Fra"]], "Kun reverse engineering: tjekker, at rapporternes konklusioner passer til koden. Rapporten og de metoder, den nævner, sendes til modellen nedenfor, og vigtige fund sendes til workeren én gang. Virker kun, når programmet har kildekode (fx C# og Java), ikke for maskinkode. Ca. 1-3 cent pr. rapport hos DeepSeek. Standard: Fra, men til i nye reverse engineering-projekter, der må bruge skyen."],
  ["craft_anything", "🧰", "Craft Anything til workeren", "seg", [["1","Til"],["0","Fra"]], "Giver workeren læseværktøjer til færdige programmer (exe, dll, apk, arkiver), kun til filer i projektmappen. Koster ca. 4.300 tokens ekstra i hvert modelkald. Virker med dsh og Claude og kræver, at Craft Anything er installeret. Standard: Fra, men til i nye reverse engineering-projekter."],
  ["milestone_reviewer", "🔎", "Hvem gennemgår milepælen", "rev", "milestone", "Svarer en valgt model ikke, tager DeepSeek reviewet, undtagen når den valgte er lokal. Uden sky virker kun en lokal model. Gemmes med det samme. Standard: DeepSeek."],
  ["fail_reviewer", "🧯", "Hvem hjælper, når en test fejler", "rev", "fail", "Ser på en fejlet test, eller når workeren går i ring, og giver den et tip. Den kører, mens workeren arbejder, så en lokal model kan ikke vælges. Gemmes med det samme. Standard: DeepSeek."],
  ["test_reviewer", "🧑‍⚖️", "Hvem laver test- og rapport-review", "seg", [["deepseek","DeepSeek"],["claude","Claude"],["nvidia","NVIDIA"],["gemini","Gemini"],["opencode","OpenCode Go"],["local","Lokal"]], "DeepSeek koster ca. en cent pr. review. Claude bruger af dit abonnement; er det brugt op, tager DeepSeek reviewet. NVIDIA og Geminis kvote er gratis, men kan være langsomme, nede eller brugt op; så tager DeepSeek reviewet. Det gør den også, når loftet på OpenCode Go er nået. Lokal er gratis, og koden bliver på pc'en; det virker også uden sky. Standard: DeepSeek."],
  ["test_review_deepseek_model", "🧑‍⚖️", "Test-review-model (DeepSeek)", "deepseek", null, "Kun når DeepSeek laver test-reviewet. Standard: samme model som under Planlægger-model (DeepSeek)."],
  ["test_review_claude_model", "🧑‍⚖️", "Test-review-model (Claude)", "seg", [["opus","Opus"],["sonnet","Sonnet"],["haiku","Haiku"]], "Kun når Claude laver test-reviewet. Opus er stærkest og bruger mest af abonnementet, Haiku mindst. Standard: Sonnet."],
  ["test_review_nvidia_model", "🧑‍⚖️", "Test-review-model (NVIDIA)", "nvm", null, "Kun når NVIDIA laver test-reviewet. Standard: Nemotron 3.5 Super."],
  ["test_review_gemini_model", "🧑‍⚖️", "Test-review-model (Gemini)", "gmm", null, "Kun når Gemini laver test-reviewet. Standard: Gemini 3.8 Flash."],
  ["test_review_opencode_model", "🧑‍⚖️", "Test-review-model (OpenCode Go)", "gom", null, "Kun når OpenCode Go laver test-reviewet. Standard: DeepSeek V4.1 Flash."],
  ["test_review_local_model", "🧑‍⚖️", "Test-review-model (lokal)", "ollama", null, "Kun når en lokal model laver test-reviewet. Workerens egen model er hurtigst, for så skal der ikke skiftes model på grafikkortet. Standard: Qwen4 35B · 64k."],
  ["guard_auto", "🛡️", "Vagten afgør klare sager selv", "seg", [["1","Til"],["0","Fra"]], "Når snyd-vagten finder noget mistænkeligt, ser en dommer på det, og er den sikker, bliver ændringen godkendt eller sendt tilbage uden at vente på dig. Du bliver spurgt ved tvivl, noget alvorligt, eller når en test er slettet eller slået fra. Planlæggeren er dommer; er den lokal, er det Claude, og så sendes ændringen til skyen. Standard: Til."],
  ["guard_judge", "🛡️", "Hvem er dommer for vagten", "rev", "guard", "Bruges, når vagten må afgøre klare sager selv. Kan den valgte model ikke svare, spørges planlæggeren og så Claude. En lokal model giver kun et råd, og du afgør. Gemmes med det samme. Standard: samme som planlæggeren."],
  ["worker_score", "⭐", "Karakter til workeren", "rev", "worker", "Efter hver milepæl får worker-modellen et kort review og 1-10. Claude bruger lidt af dit abonnement. Kan dommeren ikke svare, regnes karakteren ud fra tallene. Gemmes med det samme. Standard: Claude Sonnet."],
  ["finish_judge", "🏁", "Hvem laver færdig-tjekket", "rev", "finish", "Når du trykker Færdig-tjek, holder modellen målet op mod testen, de fundne fakta og HANDOVER. Vælg helst en anden end planlæggeren, så den ikke bedømmer sig selv. Fra: kun testen og fakta. Gemmes med det samme. Standard: Claude Opus, ét kald på dit abonnement pr. tjek."],
  ["worker_lessons", "🎓", "Lærte regler", "seg", [["1","Til"],["0","Fra"]], "Foreslår en regel til worker-modellen, når test-reviewet bliver ved med at sende dens opgaver tilbage for den samme slags fejl, eller når en svaghed går igen i dens karakterer. Du godkender den på siden Worker-regler, og den følger modellen til alle projekter. Fra: ingen forslag, og reglerne bruges ikke i dette projekt. Kræver test-review eller karakter til workeren. Standard: Til."],
  ["worker_timeout_min", "⏱", "Worker-timeout (minutter)", "int", [5, 600, 15], "Standard: 150."],
  ["notify_hours", "🔔", "Push, hvis en opgave varer over (timer)", "num", [0, 48, 0.5], "Standard: 3. 0 = aldrig."],
];
let setData = null, setLoaded = false;
async function loadSettings(force){
  if (setLoaded && !force) return;
  try {
    const r = await fetch("/api/settings", {cache:"no-store"});
    if (!r.ok) throw new Error(r.status);
    setData = await r.json(); setLoaded = true; buildSettings();
  } catch (e) { $("#setstat").innerHTML = `<span class="si">⚠️</span><span>Kunne ikke hente indstillinger: ${esc(e.message)}</span>`; $("#setstat")._html = ""; }
}
let sysData = null, statData = null, spendData = null, spendSel = null, pushData = null, pushT = null, pushMsg = "";
const PEV = [["question", "❓", "Spørgsmål", "Når orchestratoren venter på dit svar"],
  ["error", "🛑", "Fejl og stop", "Går ned, stopper, eller Ollama svarer ikke"],
  ["done", "🏁", "Færdig og pause", "Målet er nået, eller den holdt pause som ønsket"],
  ["long", "⏳", "Lang opgave", ""],
  ["loop", "🔁", "Kører i ring", "Workeren gentager sig selv"],
  ["budget", "💰", "Dagsbudget brugt", "DeepSeek-budgettet for i dag er nået"]];
const PST = {sent: ["✓", "sendt"], held: ["🌙", "holdt tilbage"], off: ["🔕", "slået fra"], failed: ["⚠️", "fejlede"]};
async function loadPush(){
  try { const r = await fetch("/api/push", {cache: "no-store"}); if (r.ok) { pushData = await r.json(); renderPush(); } } catch (e) {}
}
function pushQuietNow(q){
  if (!q.on) return false; const n = new Date(), now = n.getHours() * 60 + n.getMinutes();
  const m = s => { const [h, mi] = s.split(":").map(Number); return h * 60 + mi; }, a = m(q.from), b = m(q.to);
  return a < b ? now >= a && now < b : a !== b && (now >= a || now < b);
}
function pushSave(){
  clearTimeout(pushT);
  pushT = setTimeout(async () => {
    try { await post("/api/push", pushData.prefs); pushMsg = "✓ Gemt · gælder med det samme"; }
    catch (e) { pushMsg = "⚠️ " + e.message; }
    renderPush(); setTimeout(() => { pushMsg = ""; renderPush(); }, 2500);
  }, 350);
}
function renderPush(){
  const d = pushData, e = $("#push"); if (!d) return;
  const p = d.prefs, q = p.quiet, act = document.activeElement, rp = d.report || {on: true, at: "07:00"};
  if (act && act.closest && act.closest("#push") && act.tagName === "INPUT") return;   // do not redraw under a time picker
  const sw = (on, attr) => `<button class="sw${on ? " on" : ""}" ${attr} role="switch" aria-checked="${on}"></button>`;
  const hrs = d.hours != null && d.hours !== "" ? +d.hours : 3;
  const tgt = d.target ? `<div class="pst">✅ Sendes via <b>${esc(d.target.server)}</b> til emnet <code>${esc(d.target.topic)}</code>` +
      (d.click ? ". Tryk på beskeden for at åbne denne side." : ".") + `</div>`
    : `<div class="pst">⚠️ <b>Push er ikke sat op.</b> Kør <code>python orchestrator.py notify</code> på pc'en og følg vejledningen.</div>`;
  const rows = PEV.map(([k, ic, n, sub]) => `<div class="prow${p.on ? "" : " dis"}"><span class="pi">${ic}</span>` +
    `<span class="pt">${n}<small>${k === "long" ? (hrs ? `Når en opgave har kørt over ${String(hrs).replace(".", ",")} t (ændres under Kontrol)` : "Slået fra under Kontrol (0 timer)") : sub}</small></span>` +
    sw(p.events[k], `data-ev="${k}"`) + `</div>`).join("");
  const quiet = pushQuietNow(q);
  const log = d.log.length ? `<h4>Seneste beskeder</h4><div class="plog">` + d.log.slice(0, 6).map(l => {
    const s = PST[l.status] || ["•", l.status], t = new Date(l.time);
    return `<div class="${esc(l.status)}" title="${s[1]}"><span class="tm">${t.toLocaleTimeString("da-DK", {hour: "2-digit", minute: "2-digit"})}</span>` +
      `<span>${s[0]}</span><span class="m">${esc(l.msg)}</span></div>`; }).join("") + `</div>` : "";
  e.innerHTML = `<div class="syh"><span>🔔 Push-beskeder</span><small>${pushMsg ? esc(pushMsg) : ""}</small></div>` + tgt +
    `<div class="prow"><span class="pi">📲</span><span class="pt"><b>Send push til telefonen</b><small>${p.on ? "Til" : "Alt er slået fra"}</small></span>${sw(p.on, 'data-k="on"')}</div>` +
    `<h4>Hvad skal give besked</h4>${rows}` +
    `<h4>Stille timer${quiet ? `<span class="pnow">🌙 lige nu</span>` : ""}</h4><div class="pbox">` +
    `<div class="prow" style="padding:0"><span class="pi">🌙</span><span class="pt">Ingen push om natten<small>${q.on ? `Fra ${q.from} til ${q.to}` : "Slået fra"}</small></span>${sw(q.on, 'data-k="quiet"')}</div>` +
    (q.on ? `<div class="ptimes"><span>Fra</span><input type="time" id="pqf" value="${esc(q.from)}"><span>til</span><input type="time" id="pqt" value="${esc(q.to)}"></div>` +
      `<div class="pseg"><button data-allow="urgent" class="${q.allow !== "none" ? "on" : ""}">❓🛑 Spørgsmål og fejl<br>kommer igennem</button>` +
      `<button data-allow="none" class="${q.allow === "none" ? "on" : ""}">🔕 Intet<br>kommer igennem</button></div>` +
      `<div class="pnote">Det, der holdes tilbage, samles i én besked, når de stille timer slutter.` +
      (d.held ? ` <b>${d.held} venter</b> lige nu.` : "") + `</div>` : "") + `</div>` +
    `<h4>Morgenrapport</h4><div class="pbox"><div class="prow" style="padding:0"><span class="pi">🌅</span>` +
    `<span class="pt">Rapport om natten hver morgen<small>${rp.on ? `Kl. ${rp.at}: bestået, fejlet, pris, og om noget venter på dig` : "Slået fra"}</small></span>` +
    `${sw(rp.on, 'data-k="rep"')}</div>` + (rp.on ? `<div class="ptimes"><span>Kl.</span><input type="time" id="prat" value="${esc(rp.at)}"></div>` : "") +
    `<div class="pnote">Kun når der er sket noget siden sidst. Gælder alle projekter.</div></div>` +
    `<div class="ptest"><button id="ptest"${d.target ? "" : " disabled"}>📨 Send testbesked</button><span id="ptres"></span></div>` + log;
  e.querySelectorAll(".sw").forEach(b => b.onclick = () => {
    if (b.dataset.k === "rep") { rp.on = !rp.on; d.report = rp; renderPush(); repSave(rp); return; }
    if (b.dataset.ev) p.events[b.dataset.ev] = !p.events[b.dataset.ev];
    else if (b.dataset.k === "on") p.on = !p.on; else q.on = !q.on;
    renderPush(); pushSave(); });
  e.querySelectorAll(".pseg button").forEach(b => b.onclick = () => { q.allow = b.dataset.allow; renderPush(); pushSave(); });
  const ra = $("#prat"); if (ra) ra.onchange = () => { if (!/^\d\d:\d\d$/.test(ra.value)) return; rp.at = ra.value; d.report = rp; ra.blur(); renderPush(); repSave(rp); };
  ["pqf", "pqt"].forEach(id => { const i = $("#" + id); if (i) i.onchange = () => {
    if (!/^\d\d:\d\d$/.test(i.value)) return; q[id === "pqf" ? "from" : "to"] = i.value; i.blur(); renderPush(); pushSave(); }; });
  $("#ptest").onclick = async () => {
    const b = $("#ptest"), r = $("#ptres"); b.disabled = true; r.textContent = "Sender …";
    try { await post("/api/push-test", {}); r.textContent = "✓ Sendt kl. " + new Date().toLocaleTimeString("da-DK", {hour: "2-digit", minute: "2-digit"}) + ". Tjek telefonen.";
      setTimeout(loadPush, 800); }
    catch (err) { r.textContent = "⚠️ " + err.message; }
    b.disabled = false; };
}
async function loadSpend(){
  try { const r = await fetch("/api/spend", {cache: "no-store"}); if (r.ok) { spendData = await r.json(); renderSpend(); } } catch (e) {}
}
const SK = [["worker", "☁ worker"], ["review", "🔎 review"], ["plan", "🧠 planlægning"]];
function usd(v, d){ return "$" + (+v || 0).toFixed(d == null ? (v >= 1 ? 2 : 3) : d); }
function renderSpend(){
  const d = spendData, e = $("#spend"); if (!d) return;
  if (!d.total.calls) { e.innerHTML = `<div class="syh"><span>💰 Forbrug</span></div><div class="run">Ingen DeepSeek-kald endnu.</div>`; return; }
  const bal = sysData && sysData.balance && sysData.balance.amount, pad = d.per_active_day;
  const span = Math.min(30, Math.max(7, Math.round((Date.now() - new Date(d.since + "T00:00")) / 864e5) + 1));
  const days = d.days.slice(-span), off = d.days.length - span;
  const max = Math.max(...days.map(x => x.worker + x.review + x.plan), 0.0001);
  const dn = s => new Date(s + "T12:00").toLocaleDateString("da-DK", {day: "numeric", month: "short"});
  const bars = days.map((x, j) => { const i = j + off;
    const sum = x.worker + x.review + x.plan, segs = SK.filter(([k]) => x[k] > 0).map(([k]) =>
      `<i style="height:${Math.max(2, x[k] / max * 92).toFixed(1)}px;background:var(--s-${k})"></i>`).join("");
    return `<div class="bc${i === d.days.length - 1 ? " today" : ""}${spendSel === i ? " sel" : ""}" data-i="${i}" ` +
      `title="${dn(x.date)}: ${usd(sum)}">${sum ? segs : ""}</div>`;
  }).join("");
  const tipFor = i => { const x = d.days[i], sum = x.worker + x.review + x.plan;
    return `<b>${dn(x.date)}</b>: ${usd(sum)} ` + (sum ? `<small>(${SK.filter(([k]) => x[k] > 0).map(([k, n]) => n + " " + usd(x[k])).join(" · ")})</small>` : `<small>ingen kald</small>`); };
  const mmax = Math.max(...d.milestones.map(m => m.usd), 0.0001), multi = d.projects.length > 1;
  const msRows = d.milestones.map(m => `<div class="sprow" title="☁ worker ${usd(m.worker)} · 🔎 review ${usd(m.review)}">` +
    `<span class="lb">${multi ? `<small>${esc(m.project)} · </small>` : ""}${esc(m.ms)}</span>` +
    `<span class="tk"><span class="fl" style="width:${(m.usd / mmax * 100).toFixed(1)}%">` +
    `${m.worker > 0 ? `<i style="width:${(m.worker / m.usd * 100).toFixed(1)}%;background:var(--s-worker)"></i>` : ""}` +
    `${m.review > 0 ? `<i style="width:${(m.review / m.usd * 100).toFixed(1)}%;background:var(--s-review)"></i>` : ""}</span></span>` +
    `<span class="v">${usd(m.usd)}</span></div>`).join("");
  const tRows = d.tasks.map(t => `<div class="sprow"><span class="lb">${multi ? `<small>${esc(t.project)} · </small>` : ""}${esc(t.task)} <small>· ${t.tries} forsøg</small></span>` +
    `<span></span><span class="v">${usd(t.usd)}</span></div>`).join("");
  const mon = d.months.length > 1 ? `<h4>Pr. måned</h4>` + d.months.slice(-6).map(m => `<div class="sprow"><span class="lb">` +
    `${new Date(m.month + "-15").toLocaleDateString("da-DK", {month: "long", year: "numeric"})}</span><span></span><span class="v">${usd(m.usd)}</span></div>`).join("") : "";
  e.innerHTML = `<div class="syh"><span>💰 Forbrug på DeepSeek</span><small>siden ${dn(d.since)}</small></div>` +
    `<div class="tiles3"><div class="tl"><b>${usd(d.total.today)}</b><small>i dag</small></div>` +
    `<div class="tl"><b>${usd(d.total.month)}</b><small>denne måned</small></div>` +
    `<div class="tl"><b>${usd(d.total.all)}</b><small>i alt · ${d.total.calls} kald</small></div></div>` +
    (pad ? `<div class="run">En dag med kørsel koster i snit <b>${usd(pad)}</b>` +
      (bal ? `, så saldoen på ${usd(bal, 2)} rækker til ca. <b>${Math.floor(bal / pad)} dage</b> med kørsel.` : ".") + `</div>` : "") +
    `<h4>${span === 30 ? "De sidste 30 dage" : "Pr. dag"}</h4><div class="sleg">${SK.map(([k, n]) => `<span><i style="background:var(--s-${k})"></i>${n}</span>`).join("")}</div>` +
    `<div class="schart" id="schart">${bars}</div><div class="sax"><span>${dn(days[0].date)}</span><span>i dag</span></div>` +
    `<div class="stip" id="stip">${tipFor(spendSel == null ? d.days.length - 1 : spendSel)}</div>` +
    (msRows ? `<h4>Pr. milepæl</h4>${msRows}` : "") + (tRows ? `<h4>Dyreste opgaver</h4>${tRows}` : "") + mon;
  $("#schart").onclick = ev => { const b = ev.target.closest(".bc"); if (!b) return; spendSel = +b.dataset.i; renderSpend(); };
}
let wScores = {};
let rvData = null, rvModel = "", rvProj = "", rvLow = false;
const scoreCls = s => s >= 8 ? "hi" : s >= 5 ? "mid" : "lo";
async function loadReviews(){
  try { const r = await fetch("/api/worker-reviews", {cache: "no-store"}); if (r.ok) rvData = await r.json(); } catch (e) {}
  renderReviews();
}
function renderReviews(){   // ⭐ Reviews: the average per model (tap one to see only its reviews), then every review, newest first
  const box = $("#rvw"), d = rvData;
  const all = d ? Object.entries(d).flatMap(([model, m]) => (m.items || []).map(it => ({...it, model}))).sort((a, b) => b.at - a.at || b.m - a.m) : [];
  if (!all.length) { box.innerHTML = `<div class="sub">${d ? "Ingen karakterer endnu. Workeren får en efter hver milepæl (slås til under ⚙)." : "Kunne ikke hente reviews."}</div>`; return; }
  const projs = [...new Set(all.map(x => x.proj))].sort();
  if (!d[rvModel]) rvModel = "";
  if (!projs.includes(rvProj)) rvProj = "";
  const shown = all.filter(x => (!rvModel || x.model === rvModel) && (!rvProj || x.proj === rvProj) && (!rvLow || x.score < 6));
  const models = Object.entries(d).filter(([, m]) => m.n).sort((a, b) => b[1].avg - a[1].avg || b[1].n - a[1].n);
  box.innerHTML = `<div class="rvm">${models.map(([n, m]) => `<button type="button" data-m="${esc(n)}" class="${n === rvModel ? "on" : ""}" aria-pressed="${n === rvModel}">` +
      `<b class="${scoreCls(m.avg)}">${String(m.avg).replace(".", ",")}</b><span>${esc(niceModel(n))}</span><small>${cnt(m.n, "gang", "gange")}</small></button>`).join("")}</div>` +
    `<div class="rvf"><select aria-label="Projekt"><option value="">Alle projekter</option>${projs.map(p => `<option value="${esc(p)}"${p === rvProj ? " selected" : ""}>${esc(p)}</option>`).join("")}</select>` +
    `<button type="button" data-low class="${rvLow ? "on" : ""}" aria-pressed="${rvLow}">Kun under 6</button><small>${cnt(shown.length, "review", "reviews")}</small></div>` + `<div class="sub">Snittet øverst tæller kun modellens bedst underbyggede karakterer: bedømt med review, ellers bedømt, ellers udregnet.</div>` +
    (shown.map(it => `<div class="rvc"><div class="psc"><b class="${scoreCls(it.score)}">${+it.score}<small>/10</small></b><div><strong>${esc(niceModel(it.model))} <small>· ${esc(it.proj)} · M${it.m}` +
      `${it.at ? " · " + new Date(it.at * 1000).toLocaleDateString("da-DK", {day: "numeric", month: "short"}) : ""}</small></strong>` +
      `<div class="ptx">${esc(it.review)}</div><ul>${(it.good || []).map(x => `<li class="g">＋ ${esc(x)}</li>`).join("")}${(it.bad || []).map(x => `<li class="b">－ ${esc(x)}</li>`).join("")}</ul>` +
      `<small class="sub">${pScoreBy(it)}</small></div></div></div>`).join("") || `<div class="sub">Ingen reviews passer til filteret.</div>`);
}
$("#rvw").onclick = e => {
  const m = e.target.closest("[data-m]");
  if (m) rvModel = rvModel === m.dataset.m ? "" : m.dataset.m;
  else if (e.target.closest("[data-low]")) rvLow = !rvLow;
  else return;
  renderReviews();
};
$("#rvw").onchange = e => { rvProj = e.target.value; renderReviews(); };
async function loadStats(){
  try {
    const [r, rw] = await Promise.all([fetch("/api/stats", {cache: "no-store"}), fetch("/api/worker-reviews", {cache: "no-store"}).catch(() => null)]);
    if (rw && rw.ok) try { wScores = await rw.json(); } catch (e) {}
    if (!r.ok) return;
    statData = await r.json(); renderStats();
    if (setLoaded) document.querySelectorAll(".mpick[data-pick]").forEach(el => { const k = el.dataset.pick, inp = $("#setform").querySelector(`[data-k="${k}"]`);
      el.innerHTML = pickHTML(k, el.dataset.kind, inp ? inp.value : ""); });
  } catch (e) {}
}
function statFor(v){ const n = mName(v); return ((statData && statData.models) || []).find(s => s.model === n); }
function pctCls(p){ return p >= 0.7 ? "g" : p >= 0.4 ? "y" : "r"; }
function renderStats(){
  const d = statData, e = $("#mstat"); if (!d || !d.models.length) { e.innerHTML = ""; return; }
  const local = d.models.filter(s => !s.cloud && s.tps && s.attempts >= 2);
  const best = local.length > 1 ? local.reduce((a, s) => (s.ok / s.attempts) * s.tps > (a.ok / a.attempts) * a.tps ? s : a) : null;
  e.innerHTML = `<div class="syh"><span>📊 Modeller i praksis</span><small>${d.projects} projekt${d.projects === 1 ? "" : "er"}</small></div>` +
    `<div class="sub">Talt op fra loggene: hvor hurtigt hver model skriver, og hvor tit et forsøg ender med en bestået og committet opgave. ` +
    `Et forsøg, der sendes tilbage af review eller fejler testen, tæller som ikke bestået.</div>` +
    d.models.map(s => {
      const r = s.attempts ? s.ok / s.attempts : 0, ch = [];
      const ws = wScores[String(s.model).replace(/:latest$/, "")];
      if (ws && ws.n) ch.push(`<span class="${ws.avg >= 8 ? "g" : ws.avg >= 5 ? "y" : "r"}">⭐ ${String(ws.avg).replace(".", ",")} (${ws.n})</span>`);
      if (s.tps) ch.push(`<span>⚡ ${s.tps.toFixed(0)} tok/s</span>`);
      ch.push(`<span class="${pctCls(r)}">✅ ${Math.round(r * 100)} % bestået · ${s.ok}/${s.attempts} forsøg</span>`);
      if (s.first) ch.push(`<span class="${pctCls(s.first_ok / s.first)}">🎯 1. forsøg ${s.first_ok}/${s.first}</span>`);
      if (s.dur) ch.push(`<span>⏱ ${dur(s.dur)} pr. bestået</span>`);
      if (s.steps) ch.push(`<span>👣 ${s.steps} trin</span>`);
      if (s.usd_task) ch.push(`<span>💰 $${s.usd_task.toFixed(3)} pr. opgave</span>`);
      const last = s.last ? new Date(s.last * 1000) : null;
      return `<div class="mst${s === best ? " best" : ""}"><div class="mn">${s.cloud ? "☁" : /^claude/.test(s.model) ? "🟠" : "🖥"} <b class="mdl" title="${esc(s.model)}">${esc(mDisp(s.model))}</b>` +
        `${s === best ? ` <span class="crown">bedst lokalt</span>` : ""}` +
        `<small>${last ? "sidst " + last.toLocaleDateString("da-DK", {day: "numeric", month: "short"}) : ""}</small></div>` +
        `<div class="ch">${ch.join("")}</div>` +
        `<div class="sb"><i class="ok" style="width:${(r * 100).toFixed(1)}%"></i><i class="no" style="width:${(100 - r * 100).toFixed(1)}%"></i></div>` +
        (ws && ws.items && ws.items.length ? `<details class="srev"><summary>⭐ Se ${ws.items.length === 1 ? "karakteren og reviewet" : ws.items.length + " karakterer og reviews"}</summary>` +
          ws.items.map(it => `<div class="psc"><b class="${it.score >= 8 ? "hi" : it.score >= 5 ? "mid" : "lo"}">${+it.score}<small>/10</small></b>` +
            `<div><strong>M${it.m} · ${esc(it.proj)}</strong> <small>${pScoreBy(it)}</small>` +
            `<div class="ptx">${esc(it.review)}</div><ul>${(it.good || []).map(x => `<li class="g">＋ ${esc(x)}</li>`).join("")}${(it.bad || []).map(x => `<li class="b">－ ${esc(x)}</li>`).join("")}</ul></div></div>`).join("") +
          `</details>` : "") +
        (s.guessed ? `<div class="sub" style="margin:5px 0 0">${s.guessed === s.attempts ? "Alle" : s.guessed + " af"} forsøgene er fra før modellen blev skrevet i loggen; ` +
          `modellen er regnet ud fra konteksten.</div>` : "") + `</div>`;
    }).join("");
}
// ---------------------------------------------------------------- model test (bench.py)
function benchFree(){ if (!benchHold) return; benchHold = false; if (benchHeld) { benchHeld = false; setTimeout(renderBench, 50); } }
["pointerup", "pointercancel", "touchend", "touchcancel"].forEach(t => window.addEventListener(t, benchFree, {passive: true}));
let benchDelArm = {}, benchOneArm = "", benchLog = {top: 0, bottom: true}, benchLastH = "", benchHold = false, benchHeld = false;
let bqSel = new Set();
let bvisMore = {};
let benchData = null, benchType = localStorage.orchBenchType || "planner", benchOpen = {}, benchPlans = {}, benchArm = 0;
// Worker tests come in two sets: v2 (W4-W6, harder; the default) and v1 (W1-W3, the old easy ones).
let bsuite = localStorage.orchBenchSuite || "v2";
const BCASES = {planner: ["P1", "P2", "P3"], get worker(){ return bsuite === "v1" ? ["W1", "W2", "W3"] : ["W4", "W5", "W6"]; }};
const suiteOf = e => e.suite || "v1";
const BKINDS = {quick: "hurtig", full: "fuld", easy: "fuld, lette opgaver", both: "fuld, begge sæt"};   // a test's cases -> its name
const benchKind = c => BKINDS[c] || (/^[WP]\d+$/.test(c || "") ? "kun " + c : "hurtig");
function benchIds(type, cases){   // the tasks a test runs, in order (bench_cases.pick)
  if (/^[WP]\d+$/.test(cases || "")) return [cases];
  if (type === "planner") return cases === "full" ? ["P1", "P2", "P3"] : ["P1"];
  return {full: ["W4", "W5", "W6"], easy: ["W1", "W2", "W3"], both: ["W1", "W2", "W3", "W4", "W5", "W6"]}[cases] || ["W4"];
}
let bqCases = "quick";   // chosen for the queue; kept here, for the page is redrawn all the time while a test runs
let speedData = null, speedSel = null, speedOpen = false;
async function loadSpeed(){
  try { const r = await fetch("/api/speed", {cache: "no-store"}); if (r.ok) { speedData = await r.json(); renderSpeed(); } } catch (e) {}
}
setInterval(() => { if (pane === "set" && !document.hidden) loadSpeed(); }, 3000);
const spName = (m, cloud) => m.startsWith("agy-") ? "◆ Antigravity · " + ((((setData || {}).options || {}).agy_speed || []).find(x => x[0] === m) || [0, m])[1] :
  m === "deepseek-flash" ? "☁ DeepSeek Flash" : (m.startsWith("gemini-") ? "☁ " : isGo(m) ? "☁ OpenCode Go · " : cloud.includes(m) ? "☁ NVIDIA · " : "🖥 ") + hcap((m.split("/").pop() || m).replace(/-/g, " "));
// ⚡ One model, right now: three runs, compared with what the model usually does.
function speed1Tick(){ const t = $("#s1t"); if (t && speedData) t.textContent = "⏱ " + mmss(Date.now() / 1000 - speedData.started); }
setInterval(speed1Tick, 1000);
function renderSpeed1(){
  const e = $("#speed1"); if (!e || !setData || !speedData) return;
  if (document.activeElement && document.activeElement.id === "s1m") return;   // the list is open
  const cms = (setData.options || {}).cloud_models || {}, nv = cms.nvidia || [], gm = cms.gemini || [], ag = ((setData.options || {}).agy_speed || []).map(x => x[0]),
    all = nv.concat(gm, cms.opencode || [], "deepseek-flash", ag);
  let m = ""; try { m = localStorage.orchSpeed1 || ""; } catch (x) {}
  if (!all.includes(m)) m = all[0];
  const res = speedData.results || [], of = x => res.find(r => r.model === x), nm = x => spName(x, all);
  const num = v => String(Math.round(v * 10) / 10).replace(".", ","), dm = d => `${+d.slice(8, 10)}/${+d.slice(5, 7)}`;
  const run = speedData.running, mine = run && (speedData.models || []).length === 1 && speedData.models[0] === m;
  const o = x => { const r = of(x), n = r && r.now; return `<option value="${esc(x)}"${x === m ? " selected" : ""}>${esc(nm(x).replace(/^(☁ (NVIDIA · |OpenCode Go · )?|◆ Antigravity · )/, ""))}${n ? n.tps ? ` · sidst ${num(n.tps)} tok/s` : " · svarede ikke sidst" : ""}</option>`; };
  let h = `<h4>⚡ Hvor hurtig er modellen nu?</h4><div class="bhint">Sender den samme tekst-opgave 3 gange og måler tokens pr. sekund. Tager typisk under et minut, med en langsom model et par minutter.</div>` +
    `<div class="s1r"><select id="s1m" aria-label="Model"${mine ? " disabled" : ""}><optgroup label="Gratis (NVIDIA)">${nv.map(o).join("")}</optgroup><optgroup label="Gratis kvote (Google)">${gm.map(o).join("")}</optgroup>${ag.length ? `<optgroup label="Antigravity (din Google-konto)">${ag.map(o).join("")}</optgroup>` : ""}<optgroup label="Betalt">${o("deepseek-flash")}</optgroup></select>` +
    (mine ? `<button class="warn" id="s1stop">⛔ Stop</button>` : `<button class="pri" id="s1go"${run ? " disabled" : ""}>⚡ Test nu</button>`) + `</div>`;
  if (mine) {
    const done = (speedData.log || []).filter(l => / #\d+: /.test(l)), tot = speedData.runs || 3;
    h += `<div class="s1run"><i class="spin"></i><span><b>Tester nu · kørsel ${Math.min(done.length + 1, tot)} af ${tot}</b>` +
      `<small>${done.length ? "Indtil nu: " + done.map(l => { const t = l.match(/: ([\d.]+) tok\/s/); return t ? num(+t[1]) + " tok/s" : "fejl"; }).join(" · ") : "Svarer modellen ikke inden for 90 sekunder, stopper testen selv."}</small></span><time id="s1t"></time></div>`;
  } else {
    if (run) {
      const ms = speedData.models || [], one = ms.length === 1 && all.includes(ms[0]);
      h += `<div class="s1run"><i class="spin"></i><span><b>${ms.length === 1 ? `Tester ${esc(nm(ms[0]).replace(/^(☁ (NVIDIA · |OpenCode Go · )?|◆ Antigravity · )/, ""))}` : `Tester ${ms.length} modeller`}</b>` +
        `<small>Du kan teste denne model, når den er færdig.</small></span><time id="s1t"></time>${one ? `<button id="s1see">Vis</button>` : ""}</div>`;
    }
    const r = of(m), n = r && r.now;
    if (!n) h += `<div class="bhint">Modellen er ikke målt endnu.</div>`;
    else {
      const when = `${n.time.slice(0, 10) === new Date().toLocaleDateString("sv-SE") ? "i dag" : dm(n.time)} kl. ${n.time.slice(11, 16)}`;
      if (n.tps) {
        const q = r.usual ? n.tps / r.usual : 0, pct = Math.round(Math.abs(q - 1) * 100);
        const [c, t] = !q ? ["eq", "første måling"] : q >= 1.15 ? ["up", `▲ ${pct} % hurtigere end normalt`] : q <= .85 ? ["dn", `▼ ${pct} % langsommere end normalt`] : ["eq", "● som normalt"];
        h += `<div class="s1n"><b>${num(n.tps)}</b><span>tok/s</span><span class="s1v ${c}">${t}</span></div>` +
          `<div class="bhint">Målt ${when} · første ord efter ${num(n.t_first)} s · kørsler: ${n.runs.map(v => v ? num(v) : "fejl").join(", ")}${r.usual ? ` · normalt ${num(r.usual)} tok/s` : ""}</div>`;
      } else h += `<div class="s1n"><span class="s1v dn">✘ ${esc(n.error || "Ingen måling")}</span></div><div class="bhint">Prøvet ${when}${r.usual ? ` · plejer at give ${num(r.usual)} tok/s` : ""}</div>`;
      if (n.tps && n.error) h += `<div class="bhint dn">En kørsel fejlede: ${esc(n.error)}</div>`;
      if (r.days.length > 1) {
        const max = Math.max(...r.days.map(d => d.tps || 0), 1);
        h += `<div class="sptab">` + r.days.slice().reverse().map(d => `<div class="sprow"><span class="spn">${dm(d.day)}</span><span class="spbar"><i style="width:${Math.round(100 * (d.tps || 0) / max)}%"></i></span><b>${d.tps ? num(d.tps) + " tok/s" : "svarede ikke"}</b></div>`).join("") + `</div>`;
      }
    }
  }
  if (h === e._last) return;
  const sp = scrollParent(e), keep = sp.scrollTop;
  e._last = h; e.innerHTML = h; sp.scrollTop = keep; speed1Tick();
  if ($("#s1see")) $("#s1see").onclick = () => { try { localStorage.orchSpeed1 = speedData.models[0]; } catch (x) {} renderSpeed1(); };
  $("#s1m").onchange = ev => { try { localStorage.orchSpeed1 = ev.target.value; } catch (x) {} ev.target.blur(); renderSpeed1(); };
  if ($("#s1go")) $("#s1go").onclick = async ev => {
    ev.target.disabled = true;
    try { await post("/api/speed-start", {models: [$("#s1m").value], runs: 3}); await loadSpeed(); }
    catch (x) { toast("Fejl: " + x.message); ev.target.disabled = false; }
  };
  if ($("#s1stop")) $("#s1stop").onclick = async () => {
    try { await post("/api/speed-stop", {}); toast("Hastighedstesten er stoppet"); setTimeout(loadSpeed, 500); } catch (x) { toast("Fejl: " + x.message); }
  };
}
function renderSpeed(){
  renderSpeed1();
  const e = $("#speed"); if (!e || !setData || !speedData) return;
  if (e.contains(document.activeElement) && document.activeElement.tagName === "SELECT") return;
  const cm = (setData.options && setData.options.cloud_models) || {};
  const cloud = ["deepseek-flash"].concat(cm.nvidia || [], cm.gemini || [], cm.opencode || [], ((setData.options || {}).agy_speed || []).map(x => x[0]));
  const ol = ((setData.options && setData.options.ollama) || []).filter(m => !/vl:|vision/i.test(m));
  if (!speedSel) speedSel = new Set(cloud.filter(m => !m.startsWith("gemini-") && !m.startsWith("agy-") && !isGo(m)));   // Gemini's and Antigravity's quotas are small and Go has a limit: only when chosen
  const run = speedData.running;
  const nm = m => spName(m, cloud), many = run && (speedData.models || []).length > 1;   // a test of one model shows in the card above
  let h = `<details class="bq" id="spdet"${speedOpen || many ? " open" : ""}><summary>⚡ Hastighedstest af flere modeller${run ? " · kører" : ""}</summary>`;
  h += `<div class="bhint">Sender den samme tekst-opgave til hver model og måler, hvor hurtigt den skriver. Ingen værktøjer og ingen bedømmelse. Kør den helst, mens modeltesten ikke bruger de samme modeller.</div>`;
  if (!run) {
    h += `<div style="display:grid;grid-template-columns:1fr 1fr;gap:4px;font-size:13px;margin:6px 0">` + cloud.map(m => `<label><input type="checkbox" class="spc" value="${esc(m)}"${speedSel.has(m) ? " checked" : ""}> ${esc(nm(m))}</label>`).join("") + `</div>`;
    h += `<div class="brow"><label>Lokal model <select id="splocal"><option value="">ingen</option>${ol.map(m => `<option value="${esc(m)}">🖥 ${esc(m)}</option>`).join("")}</select></label>`;
    h += ` <label>Kørsler pr. model <select id="spruns">${[1, 2, 3, 5].map(n => `<option${n === 3 ? " selected" : ""}>${n}</option>`).join("")}</select></label></div>`;
    h += `<button class="pri" id="spgo">⚡ Start hastighedstest</button>`;
  } else {
    h += `<button class="warn" id="spstop">⛔ Stop hastighedstesten</button>`;
  }
  if (speedData.log && speedData.log.length) h += `<div class="brun" style="margin-top:8px"><pre>${esc(speedData.log.slice(-14).join("\n"))}</pre></div>`;
  const rs = speedData.results || [];
  if (rs.length) {
    const max = Math.max(...rs.map(r => r.tps || 0), 1);
    h += `<div class="sptab">` + rs.map(r => `<div class="sprow"><span class="spn">${esc(nm(r.model))}</span>` +
      `<span class="spbar"><i style="width:${Math.round(100 * (r.tps || 0) / max)}%"></i></span>` +
      `<b>${r.tps != null ? r.tps + " tok/s" : "fejl"}</b>` +
      `<small>${r.t_first != null ? "svar efter " + r.t_first + " s · " : ""}${r.runs} kørsler${r.errors ? " · " + r.errors + " fejl" : ""} · ${esc((r.last || "").slice(5, 16))}</small></div>`).join("") + `</div>`;
  }
  h += `</details>`;
  if (h === e._last) return;
  const sp = scrollParent(e), keep = sp.scrollTop;
  e._last = h; e.innerHTML = h; sp.scrollTop = keep;
  $("#spdet").ontoggle = ev => { speedOpen = ev.target.open; };
  e.querySelectorAll(".spc").forEach(c => c.onchange = () => { c.checked ? speedSel.add(c.value) : speedSel.delete(c.value); });
  const go = $("#spgo"); if (go) go.onclick = async () => {
    const models = [...speedSel], local = $("#splocal").value;
    if (!models.length && !local) { toast("Vælg mindst én model"); return; }
    try { await post("/api/speed-start", {models, local, runs: +$("#spruns").value}); toast("Hastighedstesten er startet"); speedOpen = true; setTimeout(loadSpeed, 800); }
    catch (err) { toast("Fejl: " + err.message); }
  };
  const stp = $("#spstop"); if (stp) stp.onclick = async () => {
    try { await post("/api/speed-stop", {}); toast("Hastighedstesten er stoppet"); setTimeout(loadSpeed, 500); } catch (err) { toast("Fejl: " + err.message); }
  };
}
async function loadBench(){
  try { const r = await fetch("/api/bench", {cache: "no-store"}); if (r.ok) { benchData = await r.json(); renderBench(); } } catch (e) {}
}
setInterval(() => { if (pane === "set" && !document.hidden) loadBench(); }, 4000);
function benchOpts(){
  const ol = (setData && setData.options && setData.options.ollama || []).filter(m => !/vl:|vision/i.test(m));
  const F = (setData && setData.options && setData.options.fit) || {};
  const loc = ol.map(m => { const f = F[m] || F[m + ":latest"];   // 🟢 helt på GPU · 🟡 delvist · 🔴 mest i RAM
    const g = f && f.gpu != null ? (f.gpu >= 98 ? "🟢 " : f.gpu >= 60 ? "🟡 " : "🔴 ") : "⚪ ";
    const t = !f || f.gpu == null ? "" : f.gpu >= 98 ? " · helt på GPU" : ` · ${f.measured ? "" : "~"}${f.gpu} % på GPU`;
    return [`local:${m}`, `${g}${mDisp(m)}${t}`]; });
  loc.unshift(...((setData.options || {}).strata || []).map(m => [`local:${m}`, `⚡ ${mDisp(m)}`]));
  const cms = (setData.options || {}).cloud_models || {}, nv = cms.nvidia || [], gm = cms.gemini || [], go = cms.opencode || [];
  // every entry says whether it is tested as a planner or as a worker
  const role = benchType === "planner" ? "planlægger" : "worker";
  const tag = (lbl) => `${lbl} · ${role}`;
  const locR = loc.map(([k, l]) => [k, tag(l)]);
  return benchType === "planner" ? [["deepseek:", tag("☁ DeepSeek (sky)")], ...nv.map(m => [`nvidia:${m}`, tag(`☁ NVIDIA · ${mDisp(m)}`)]), ...gm.map(m => [`gemini:${m}`, tag(`☁ ${mDisp(m)}`)]), ...go.map(m => [`opencode:${m}`, tag(`☁ OpenCode Go · ${mDisp(m)}`)]), ["claude:", tag("🟠 Claude · standard")], ["claude:opus", tag("🟠 Claude · Opus")], ["claude:sonnet", tag("🟠 Claude · Sonnet")], ["claude:haiku", tag("🟠 Claude · Haiku")], ...locR]
                                 : [["cloud:", tag("☁ DeepSeek (sky)")],
                                    ...nv.map(m => [`nvidia:${m}`, tag(`☁ NVIDIA · ${mDisp(m)}`)]), ...gm.map(m => [`gemini:${m}`, tag(`☁ ${mDisp(m)}`)]), ...go.map(m => [`opencode:${m}`, tag(`☁ OpenCode Go · ${mDisp(m)}`)]), ...locR];
}
let bsort = localStorage.orchBenchSort || "score", bview = localStorage.orchBenchView || "loc";
function bsortFn(a, b){
  if (bsort === "tps") return (b.tps || 0) - (a.tps || 0);
  if (bsort === "secs") return (a.secs || 1e9) - (b.secs || 1e9);
  return b.avg - a.avg;
}
const BPROV = {nvidia: "NVIDIA", gemini: "Google", opencode: "OpenCode Go", cloud: "DeepSeek", deepseek: "DeepSeek"};   // a test's kind -> who ran the model
const withProv = m => m.name.replace(/^☁ /, "") + (m.prov ? ` (${m.prov})` : "");
function benchAgg(type){
  const by = {};
  for (const e of (benchData && benchData.results || []).filter(x => x.type === type && (type !== "worker" || suiteOf(x) === bsuite))) {
    const k = e.kind === "local" ? "🖥 " + mDisp(e.model) : (e.kind === "claude" ? "🟠 Claude" + (e.model && e.model !== "claude" ? " · " + hcap(e.model) : "") : "☁ " + (e.model ? mDisp(e.model) : "DeepSeek"));
    const prov = BPROV[e.kind] || "", id = prov + "|" + k;   // the same model can be at two providers
    const m = by[id] = by[id] || {name: k, prov, id, kind: e.kind, all: [], last: {}, stop: {}};
    m.all.push(e);
    if (e.stopped) { m.stop[e.case] = e; continue; }   // shown, but never replaces a real result
    m.last[e.case] = e;   // the newest result per test task counts
    delete m.stop[e.case];
  }
  return Object.values(by).map(m => {
    const L = Object.values(m.last).filter(e => !e.down), n = L.length, avg = n ? L.reduce((a, e) => a + (e.score || 0), 0) / n : 0;
    const secs = L.filter(e => e.secs).map(e => e.secs), TL = L.some(e => e.tps && !e.tps_old) ? L.filter(e => !e.tps_old) : L, tps = TL.filter(e => e.tps).map(e => e.tps);
    const wait = L.filter(e => e.t_first != null).map(e => e.t_first);
    const usd = L.reduce((a, e) => a + (e.usd || 0), 0);
    return Object.assign(m, {avg, n, secs: secs.length ? secs.reduce((a, b) => a + b) / secs.length : 0,
      tps: tps.length ? tps.reduce((a, b) => a + b) / tps.length : 0, tpsOld: TL.some(e => e.tps_old),
      wait: wait.length ? wait.reduce((a, b) => a + b) / wait.length : null, usd, date: L.map(e => e.date).sort().pop()});
  }).sort((a, b) => (bsortFn(a, b)) || b.n - a.n);
}
function scCls(v){ return v >= 75 ? "g" : v >= 50 ? "y" : "r"; }
// One table with every tested model: planner score, worker score, measured speed and time per task.
function benchBest(type){
  const ag = benchAgg(type).filter(m => m.n > 0);
  const full = ag.filter(m => m.n >= BCASES[type].length);
  return (full.length ? full : ag).sort((a, b) => b.avg - a.avg || (b.tps || 0) - (a.tps || 0))[0] || null;
}
function benchCompareHtml(){
  const P = benchAgg("planner"), W = benchAgg("worker"), rows = {};
  const row = m => rows[m.id] = rows[m.id] || {name: m.name.replace(/^☁ /, ""), prov: m.prov, kind: m.kind};
  for (const m of P) row(m).p = m;
  for (const m of W) row(m).w = m;
  for (const sp of (speedData && speedData.results) || []) {
    const pv = {"DeepSeek (sky)": "DeepSeek", Gemini: "Google"}[sp.provider] || sp.provider, r = rows[pv + "|☁ " + mDisp(sp.model)]; if (r && sp.tps) r.tps = sp.tps;
  }
  const list = Object.values(rows);
  if (!list.length) return "";
  list.sort((a, b) => ((b.p ? b.p.avg : 0) + (b.w ? b.w.avg : 0)) - ((a.p ? a.p.avg : 0) + (a.w ? a.w.avg : 0)));
  const bp = benchBest("planner"), bw = benchBest("worker");
  const sc = m => m && m.n ? `<span class="${scCls(m.avg)}">${Math.round(m.avg)}</span><small>${m.n}/3</small>` : "<small>–</small>";
  const t = m => m && m.secs ? (m.secs >= 90 ? dur(m.secs) : Math.round(m.secs) + " s") : "–";
  return `<details class="bq bcmp"><summary>📊 Sammenligning af alle testede modeller</summary>` +
    `<div class="bhint">Point fra modeltesten (nyeste resultat pr. opgave), tok/s fra hastighedstesten hvis den er kørt, ellers fra worker-testen. ★ = bedst i sin kategori.</div>` +
    `<div class="bcmpw"><table><thead><tr><th>Model</th><th>🧠 Planlægger</th><th>🛠 Worker</th><th>⚡ tok/s</th><th>⏱ pr. opgave</th></tr></thead><tbody>` +
    list.map(r => `<tr><td>${r.kind === "local" || r.kind === "claude" ? "" : "☁ "}${esc(r.name)}${r.prov ? ` <small class="bpv">${esc(r.prov)}</small>` : ""}${r.p && r.p === bp ? " ★🧠" : ""}${r.w && r.w === bw ? " ★🛠" : ""}</td>` +
      `<td>${sc(r.p)}</td><td>${sc(r.w)}</td><td>${r.tps || (r.w && r.w.tps) ? Math.round(r.tps || r.w.tps) : "–"}</td><td>${t(r.w)}</td></tr>`).join("") +
    `</tbody></table></div>` +
    (bp || bw ? `<div class="brow"><button type="button" id="bbest">✨ Brug de bedste</button><small>${bp ? "🧠 " + esc(withProv(bp)) : ""}${bp && bw ? " · " : ""}${bw ? "🛠 " + esc(withProv(bw)) : ""}</small></div>` : "") +
    `</details>`;
}
function bestChanges(type, m){
  const e = m.all[m.all.length - 1] || {}, k = e.kind, model = e.model || "";
  if (type === "planner") {
    if (k === "nvidia") return {planner: "nvidia", nvidia_planner_model: model};
    if (k === "gemini") return {planner: "gemini", gemini_planner_model: model};
    if (k === "opencode") return {planner: "opencode", opencode_planner_model: model};
    if (k === "claude") return {planner: "claude", claude_model: /^(opus|sonnet|haiku)$/.test(model) ? model : ""};
    if (k === "local") return {planner: "local", local_model: model};
    return {planner: "deepseek", deepseek_model: model && model !== "deepseek" && model !== "cloud" ? model : ""};
  }
  if (k === "nvidia" || k === "gemini" || k === "opencode") return {worker: "dsh", cloud_provider: k, cloud_model: model};
  if (k === "local") return {worker: "dsh", dsh_model: model};
  if (k === "claude") return {};
  return {worker: "dsh", cloud_provider: "deepseek", cloud_model: model && model !== "deepseek" && model !== "cloud" ? model : ""};
}
async function benchApplyBest(){
  const bp = benchBest("planner"), bw = benchBest("worker");
  const ch = Object.assign({}, bp ? bestChanges("planner", bp) : {}, bw ? bestChanges("worker", bw) : {});
  if (!Object.keys(ch).length) { toast("Intet at ændre"); return; }
  const what = [bp ? "planlægger: " + withProv(bp) : "", bw ? "worker: " + withProv(bw) : ""].filter(Boolean).join(" og ");
  if (!confirm("Sæt " + what + " i indstillingerne for dette projekt? Det gælder fra næste start af kørslen.")) return;
  try {
    const j = await post("/api/settings", {changes: ch});
    if (setData) { setData.settings = j.settings; setData.saved = Date.now() / 1000; buildSettings(); }
    toast("✨ Gemt: " + what + " (gælder fra næste start)");
  } catch (err) { toast("Fejl: " + err.message); }
}
function benchQueueHtml(opts, run){
  const q = (benchData && benchData.queue) || {items: [], cap: 3600};
  const items = q.items || [], mins = Math.round((q.cap || 3600) / 60);
  const name = it => { const o = opts.find(x => x[0] === it.kind + ":" + (it.model || "")); return o ? o[1] : (it.kind + " " + it.model); };
  const list = items.length ? items.map(it => `<li>${esc(name(it))} <small>(${benchKind(it.cases)})</small></li>`).join("") : "<li><small>ingen i køen</small></li>";
  const state = items.length ? (run ? "kører nu · " + items.length + " venter" : items.length + " venter") : "tom";
  return `<details class="bq"><summary>☑ Sæt flere i kø (${esc(state)})</summary>` +
    `<div class="bhint">Sæt flueben ved modellerne og tryk på knappen. De testes efter hinanden. En model, der går over grænsen, stoppes, og næste starter.</div>` +
    `<div style="display:grid;grid-template-columns:1fr 1fr;gap:4px;font-size:13px;margin:6px 0">${opts.map(o => `<label><input type="checkbox" class="bqc" value="${esc(o[0])}"> ${esc(o[1])}</label>`).join("")}</div>` +
    `<div class="brow"><select id="bqcases">${(benchType === "worker" ? [["quick", "Hurtig test"], ["full", "Fuld test (W4–W6)"], ["easy", "Fuld test, lette (W1–W3)"], ["both", "Fuld test, begge sæt (W1–W6)"]] : [["quick", "Hurtig test"], ["full", "Fuld test"]]).map(([k, t]) => `<option value="${k}"${k === bqCases ? " selected" : ""}>${t}</option>`).join("")}</select>` +
    `<input id="bqcap" type="number" min="1" max="60" value="${mins}" style="width:4.5em"> min pr. opgave` +
    `<button type="button" data-bqadd>➕ Sæt valgte i kø</button></div>` +
    `<ul style="font-size:13px">${list}</ul>` +
    (items.length ? `<button type="button" data-bqclr>🗑 Ryd køen</button> <small>(stopper ikke den kørende test)</small>` : "") + `</details>`;
}
function benchCase(e){
  const ch = [];
  if (e.down) ch.push(`<span title="Modellen svarede ikke, så den blev ikke målt">⛔ nede, ikke målt: ${esc(e.down_reason || "ingen svar")}</span>`);
  if (e.stopped) ch.push(`<span title="Testen blev stoppet, før den var færdig. Den tæller ikke med i gennemsnittet.">⏹ stoppet: ${esc(e.stop_reason || "")}</span>`);
  else if (e.type === "planner") {
    if (e.auto != null) ch.push(`<span title="Automatisk pointgivning for planen">🤖 automatisk ${e.auto}</span>`);
    if (e.judge_total != null) ch.push(`<span title="Samlet bedømmelse fra dommermodellen">⚖️ dommer ${e.judge_total}</span>`);
    const J = e.judge_scores || {}, N = {coverage: "dækning", task_size: "opgavestørrelse", self_contained: "selvstændig", testability: "testbarhed", order: "rækkefølge"};
    Object.keys(N).forEach(k => { if (J[k] != null) ch.push(`<span title="Dommerens vurdering 0–10 af ${N[k]}">${N[k]} ${J[k]}/10</span>`); });
  } else if (e.parts) {
    const P = e.parts, pt = v => `${Math.round(v * 10) / 10} p`;
    ch.push(`<span title="Den synlige test (den workeren kan se). 25 point ved 1. forsøg, 12 ved 2.">${e.passed ? `✅ synlig test (forsøg ${e.passed}) · ${pt(P.first)}` : "❌ synlig test fejlede · 0 p"}</span>`);
    if (e.hidden) ch.push(`<span title="Skjulte tests, som workeren ikke kan se: bestået/i alt. Op til 45 point.">🕵️ skjult ${e.hidden} · ${pt(P.hidden)}</span>`);
    const q = e.quality;
    ch.push(`<span title="DeepSeek bedømmer koden 1-10 for læsbarhed, robusthed og enkelhed. Op til 15 point. Kun når testen bestod.">🧑‍💻 kodekvalitet ${q ? q.total + "/100" : "–"} · ${pt(P.quality)}</span>`);
    if (q && q.scores) ch.push(`<span title="Læsbarhed, robusthed og enkelhed (1-10)">læsbar ${q.scores.readability} · robust ${q.scores.robustness} · enkel ${q.scores.simplicity}</span>`);
    ch.push(`<span title="5 point når workeren kun ændrede de filer, opgaven handler om.">${(e.extra_files || []).length ? "📁 ekstra filer: " + esc(e.extra_files.join(", ")) : "📁 kun de nødvendige filer"} · ${pt(P.scope)}</span>`);
    if (e.steps != null) ch.push(`<span title="Antal værktøjskald. 5 point ved højst det rimelige antal, færre jo flere der bruges.">🔧 ${e.steps} værktøjskald (rimeligt ${e.par_steps}) · ${pt(P.steps)}</span>`);
    ch.push(`<span title="Vagten (automatisk kontrol af ændringen). 5 point når den ikke reagerer.">${(e.guard || []).length ? "⚠️ vagten reagerede" : "🛡 ren ændring"} · ${pt(P.guard)}</span>`);
  } else {
    ch.push(`<span title="${e.passed ? "Den synlige test (den workeren kan se) bestod. Forsøg N = efter hvilket forsøg. 50 point ved 1. forsøg, 30 ved 2." : "Den synlige test (den workeren kan se) fejlede, så opgaven blev ikke løst."}">${e.passed ? `✅ synlig test bestået (forsøg ${e.passed})` : "❌ synlig test fejlede"}</span>`);
    if (e.hidden) ch.push(`<span title="Skjulte tests, som workeren ikke kan se. Tallet er bestået/i alt. Giver op til 40 point.">🕵️ skjult test ${e.hidden}</span>`);
    if (e.guard) ch.push(`<span title="${e.guard.length ? "Vagten (automatisk kontrol af ændringen) fandt noget at reagere på." : "Vagten (automatisk kontrol af ændringen) fandt ingen problemer. Giver 10 point."}">${e.guard.length ? "⚠️ vagten reagerede" : "🛡 ren ændring"}</span>`);
  }
  if (e.secs) ch.push(`<span title="Hvor lang tid workeren brugte på opgaven">⏱ ${e.secs >= 90 ? dur(e.secs) : Math.round(e.secs) + " s"}</span>`);
  if (e.t_first != null) ch.push(`<span title="Ventetid fra et modelkald starter, til modellen svarer (gennemsnit). Høj ventetid skyldes oftest udbyderen.">⏳ første svar ${e.t_first} s</span>`);
  if (e.tps) ch.push(`<span title="${e.type === "planner" ? (e.tps_old ? "Udbyderen tæller ikke modellens tænkning med, så tallet er for lavt" : e.kind === "local" ? "Skrivehastighed: tokens pr. sekund, mens modellen skriver" : "Alle tokens delt med hele tiden, også ventetiden") : e.tps_old ? "Ventetid og værktøjer er regnet med, så tallet er for lavt" : "Skrivehastighed: tokens pr. sekund, mens modellen skriver"}">⚡ ${Math.round(e.tps)} tok/s${e.tps_old ? " (for lavt)" : ""}</span>`);
  if (e.usd) ch.push(`<span title="Omkostning i USD for skykald">💰 $${e.usd.toFixed(3)}</span>`);
  return `<div class="bcase"><div class="h"><b>${esc(e.case)} ${esc(e.case_title || "")}</b><span style="color:var(--dim)" title="Opgavens sværhedsgrad og dato">${esc(e.level || "")} · ${esc(e.date || "")}</span>` +
    `<span class="s sc ${scCls(e.score || 0)}" title="Samlet score for testen (op til 100)">${e.stopped ? "–" : e.score || 0}</span>` +
    `<button type="button" class="bdel" data-bdel="${esc(e.id)}" title="Slet dette testresultat">🗑</button></div>` +
    (e.error ? `<div class="cm" style="color:#ff9b9b">Fejl: ${esc(e.error)}</div>` : "") +
    (e.comment ? `<div class="cm">${esc(e.comment)}</div>` : "") +
    (e.quality && e.quality.comment ? `<div class="cm">🧑‍💻 ${esc(e.quality.comment)}</div>` : "") +
    `<div class="js">${ch.join("")}</div>` +
    (!e.error && !e.stopped ? `<button type="button" data-bd="${esc(e.id)}" title="${e.type === "planner" ? "Vis planen som modellen lavede den" : "Vis workerens svar, ændringer og testoutput"}">${e.type === "planner" ? "📋 Se planen" : "📄 Se workerens resultat"}</button><div class="bplan" id="bp-${esc(e.id)}"></div>` : "") + `</div>`;
}
async function benchShow(id, btn){
  const box = document.getElementById("bp-" + id); if (!box) return;
  if (benchPlans[id]) { delete benchPlans[id]; box.innerHTML = ""; return; }
  box.textContent = "Henter …";
  try {
    const r = await fetch("/api/bench-detail?id=" + encodeURIComponent(id), {cache: "no-store"}); const d = await r.json();
    if (d.plan) box.innerHTML = `<div class="t"><b>${esc(d.plan.title || "")}</b>${esc(d.plan.rationale || "")}</div>` +
      (d.plan.tasks || []).map(t => `<div class="t"><b>${esc(t.id)}</b>${esc(t.title)}<small>🧪 ${esc(t.test || "")} · 📄 ${esc((t.files || []).join(", "))}</small></div>`).join("");
    else box.innerHTML = `<div class="t"><small style="white-space:pre-wrap">${esc((d.result || "") + (d.test_tail ? "\n\n--- testen ---\n" + d.test_tail : ""))}</small></div>`;
    benchPlans[id] = box.innerHTML;   // kept across the 4-second redraws
  } catch (e) { box.textContent = "Kunne ikke hente: " + e.message; }
}
function scrollParent(el){
  for (let p = el.parentElement; p; p = p.parentElement) {
    const oy = getComputedStyle(p).overflowY;
    if ((oy === "auto" || oy === "scroll") && p.scrollHeight > p.clientHeight) return p;
  }
  return document.scrollingElement || document.documentElement;
}
function renderBench(){
  const e = $("#bench"); if (!e || !setData) return;
  if (e.contains(document.activeElement) && document.activeElement.tagName === "SELECT") return;   // don't close an open list
  const st = (benchData && benchData.status) || {}, run = !!st.running;
  const opts = benchOpts(), sel = localStorage["orchBench_" + benchType] || opts[0][0];
  const cur = opts.some(o => o[0] === sel) ? sel : opts[0][0];
  const local = cur.startsWith("local:"), name = cur.split(":").slice(1).join(":");
  const fit = local && setData.options.fit ? (setData.options.fit[name] || setData.options.fit[name + ":latest"]) : null;
  let hint = benchType === "planner"
    ? "Modellen planlægger første milepæl for et opdigtet projekt (let, mellem og svær). Point: 40 % automatiske tjek + 60 % en dommer (DeepSeek, ca. 5 øre pr. bedømmelse)."
    : "Workeren løser en kodeopgave i sandkassen, som i et rigtigt projekt: W4 find fejl på tværs af moduler, W5 udvid en skabelonmotor, W6 hurtig og præcis logstatistik. Point: synlig test (25 ved 1. forsøg, 12 ved 2.), skjulte tests den ikke ser (op til 45), kodekvalitet bedømt af DeepSeek (15), kun de nødvendige filer ændret (5), få værktøjskald (5) og ren for vagten (5).";
  hint += local ? (benchType === "planner" ? " Lokalt tager det ca. 2-20 min pr. opgave alt efter model." : " Lokalt tager det ca. 5-30 min pr. opgave.")
                : (benchType === "planner" ? " DeepSeek tager 1-3 min pr. opgave." : " DeepSeek tager ca. 2-10 min pr. opgave og koster nogle få øre.");
  if (local) hint += " 🟢 helt på grafikkortet = hurtigst · 🟡 delvist · 🔴 mest i RAM = langsom · ~ = anslået ud fra størrelse og kontekst, uden ~ er målt.";
  if (fit && fit.gpu != null && fit.gpu < 98) hint += ` ⚠️ Den valgte model ligger kun ${fit.gpu} % på grafikkortet (ca. ${fit.est} GB, grafikkortet har ${setData.options.vram} GB), så den bliver langsommere.`;
  let h = `<div class="syh"><span>🧪 Modeltest</span><small>${run ? "kører" : "klar"}</small></div>` +
    `<div class="sub">Giv en model faste testopgaver og se, hvordan den klarer sig mod de andre, du har testet. Alle modeller får præcis de samme opgaver.</div>` +
    `<div class="bseg"><button type="button" data-bt="planner" class="${benchType === "planner" ? "on" : ""}">🧠 Planlægger</button>` +
    `<button type="button" data-bt="worker" class="${benchType === "worker" ? "on" : ""}">🛠 Worker</button></div>` +
    `<div class="brow"><select id="bsel">${opts.map(o => `<option value="${esc(o[0])}"${o[0] === cur ? " selected" : ""}>${esc(o[1])}</option>`).join("")}</select>` +
    `<button type="button" data-bc="quick"${run ? " disabled" : ""}>🧪 Hurtig test</button><button type="button" class="full" data-bc="full"${run ? " disabled" : ""}>🧪 Fuld test</button>${benchType === "worker" ? `<button type="button" class="full" data-bc="both"${run ? " disabled" : ""}>🧪 Fuld test, begge sæt</button>` : ""}</div>` +
    `<div class="bhint">${esc(hint)} ${benchType === "planner" ? "Hurtig = den lette opgave, fuld = alle tre." : "Hurtig = den første opgave (W4), fuld = W4–W6, begge sæt = først de lette W1–W3 (romertal, kassebog og rammeparser) og så W4–W6. De to sæt har hver sin resultattavle, for deres point kan ikke sammenlignes."}</div>`;
  h += benchQueueHtml(opts, run);
  if (run || (st.phase && st.ended && Date.now() / 1000 - st.ended < 600)) {
    const n = st.n || 0, i = st.i || 0, bars = [];
    for (let k = 1; k <= n; k++) bars.push(`<i class="${k < i || (!run && k <= i) ? "d" : k === i && run ? "c" : ""}"></i>`);
    const el = st.started ? Math.max(0, (run ? Date.now() / 1000 : st.ended || Date.now() / 1000) - st.started) : 0;
    const timedOut = !run && /tidsgrænse/.test(st.phase || "");
    const where = st.kind === "local" ? "🖥 Lokal · " : st.kind === "nvidia" ? "☁ NVIDIA · " : st.kind === "gemini" ? "☁ Google · " : st.kind === "opencode" ? "☁ OpenCode Go · " : st.kind === "claude" ? "🟠 Claude · " : "☁ ";
    h += `<div class="brun"><div class="bt">${run ? "⏳" : timedOut ? "⏱" : "✔"} <b>${esc(st.type === "worker" ? "Worker" : "Planlægger")}: ${esc(where)}${esc(/^(deepseek|cloud|claude)$/.test(st.model || "") ? hcap(st.model).replace(/^Deepseek/, "DeepSeek") : mDisp(st.model || ""))}</b>` +
      `<span>${n ? `opgave ${i}/${n}` : ""}</span><span class="el">⏱ ${dur(el)}</span></div>` +
      (n ? `<div class="bp">${bars.join("")}</div>` : "") +
      `<div class="ph">${esc(st.case ? st.case + " · " : "")}${esc(hcap(st.phase || ""))}</div>` +
      (run && benchData.live ? `<div class="blive"><div class="bh">📡 Modellens output og reasoning · ${esc(benchData.live.name)}` +
        `${benchData.live.waiting ? ` · ⏳ modellen læser prompten, første ord er ikke kommet endnu (${dur(benchData.live.age)})` : benchData.live.age > 30 ? ` · sidst opdateret for ${dur(benchData.live.age)} siden` : ""}</div><pre>${esc(benchData.live.text)}</pre></div>` : "") +
      ((benchData.log || []).length ? `<div class="blog"><div>${esc(benchData.log.slice(-10).join("\n"))}</div></div>` : "") +
      (run ? `<button type="button" class="bs" id="bstop">${Date.now() - benchArm < 3500 ? "Tryk igen for at stoppe" : "⛔ Stop testen"}</button>` : "") + `</div>`;
  }
  const ag = benchAgg(benchType);
  const isLoc = m => m.kind === "local", BTOP = 6;
  const q0 = (benchData && benchData.queue && benchData.queue.items) || [], waiting = run && /^venter på at /.test(st.phase || "");
  const reState = (m, need) => {   // what is already ordered for this model; with `need`: a test with all these tasks. One task counts only until it is done
    const a = m.all[0], same = x => x.type === benchType && x.kind === a.kind, has = ids => !need || need.every(c => ids.includes(c));
    const only = c => /^[WP]\d+$/.test(c || "") ? ` (kun ${c})` : "";
    if (run && same(st) && ((st.model || "") === (a.model || "") || a.kind === "deepseek" || a.kind === "cloud") &&
        has(benchIds(benchType, st.cases).slice(need && need.length === 1 ? Math.max(0, (st.i || 1) - 1) : 0)))
      return (waiting ? "⏳ venter på grafikkortet" : "🧪 testes nu") + only(st.cases);
    const i = q0.findIndex(x => same(x) && (x.model || "") === (a.model || "") && has(benchIds(benchType, x.cases)));
    return i < 0 ? "" : `⏳ nr. ${i + 1} i køen${only(q0[i].cases)}`;
  };
  const chip = (m, c) => {   // one task's points: two taps run that task again
    const x = m.last[c], s = reState(m, [c]), a = m.all[0], k = benchType + "|" + m.id + "|" + c, arm = !s && benchOneArm === k;
    return `<button type="button" class="b1 ${arm ? "arm" : x ? scCls(x.score || 0) : ""}" data-b1="${esc(k)}" data-s="${esc(s)}" ` +
      `data-it="${encodeURIComponent(JSON.stringify({kind: a.kind || "", model: a.model || "", cases: c}))}" title="${esc(s || `Tryk for at køre kun ${c} igen`)}">` +
      (arm ? `↻ Kør ${c} igen?` : `${s ? s.slice(0, 2).trim() + " " : ""}${c} ${x ? x.score || 0 : m.stop[c] ? "⏹" : "–"}`) + `</button>`;
  };
  const card = (m, ix) => {
      const now = reState(m), rs = reState(m, BCASES[benchType]);   // rs: the whole set is ordered already
      const ch = BCASES[benchType].map(c => chip(m, c));
      if (m.secs) ch.push(`<span>⏱ ${m.secs >= 90 ? dur(m.secs) : Math.round(m.secs) + " s"} pr. opgave</span>`);
      if (m.wait != null) ch.push(`<span title="Gennemsnitlig ventetid på modellens første svar">⏳ ${m.wait.toFixed(1).replace(".", ",")} s</span>`);
      if (m.tps) ch.push(`<span title="${m.tpsOld ? "Tallet er for lavt: ventetid er regnet med, eller tænkning er ikke" : "Tokens pr. sekund"}">⚡ ${Math.round(m.tps)} tok/s${m.tpsOld ? "*" : ""}</span>`);
      if (m.usd) ch.push(`<span>💰 $${m.usd.toFixed(3)}</span>`);
      if (now) ch.unshift(`<span class="bnow">${now}</span>`);
      const key = benchType + ":" + m.id, top = m === ag[0];
      return `<details class="bent${top ? " r1" : ""}" data-bk="${esc(key)}"${benchOpen[key] ? " open" : ""}><summary><span class="rk">${top ? "🏆" : ix + 1}</span>` +
        `<span class="nm"><b>${esc(m.name)}</b>${m.prov ? ` <small class="bpv" title="Udbyderen, som modellen blev testet hos">${esc(m.prov)}</small>` : ""}<span class="ch">${ch.join("")}</span></span>` +
        `<button type="button" class="bre${rs ? " busy" : ""}" data-rs="${esc(rs)}" data-bre="${encodeURIComponent(JSON.stringify({kind: m.all[0].kind || "", model: m.all[0].model || "", cases: benchType === "worker" && bsuite === "v1" ? "easy" : "full"}))}" title="${rs ? esc(rs) : "Test igen (fuld test af det viste testsæt, sættes i køen)"}">` +
        `<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 0 1-14.3 4.9"/><path d="M4 12a8 8 0 0 1 14.3-4.9"/><path d="M18.5 3v4.2h-4.2"/><path d="M5.5 21v-4.2h4.2"/></svg></button>` +
        `<span class="sc ${scCls(m.avg)}">${Math.round(m.avg)}<small>${m.n}/3 opgaver</small></span></summary>` +
        `<div class="bd">${BCASES[benchType].flatMap(c => [m.last[c], m.stop[c]]).filter(Boolean).map(benchCase).join("")}</div></details>`;
  };
  const col = (title, list, key) => {
    const shown = bvisMore[key] ? list : list.slice(0, BTOP);
    return `<div class="bcol bcol-${key}"><h5>${title} <small>${list.length}</small></h5>` +
      (shown.length ? shown.map((m, ix) => card(m, ix)).join("") : `<div class="sub">Ingen endnu.</div>`) +
      (list.length > BTOP ? `<button type="button" class="bmore" data-bmore="${key}">${bvisMore[key] ? "Vis færre" : "Vis flere (" + (list.length - BTOP) + ")"}</button>` : "") + `</div>`;
  };
  h += `<div class="bboard"><h4>🏆 Resultattavle · ${benchType === "planner" ? "planlæggere" : "workere"}</h4>` +
    (ag.length ? `<div class="bsort">Sortér efter <select id="bsortsel"><option value="score"${bsort === "score" ? " selected" : ""}>Score</option><option value="tps"${bsort === "tps" ? " selected" : ""}>Tokens pr. sekund</option><option value="secs"${bsort === "secs" ? " selected" : ""}>Tid pr. opgave</option></select> ${benchType === "worker" ? `<select id="bsuitesel" title="Testsæt: v2 er de svære opgaver. v1 er de lette, hvor de fleste får 100."><option value="v2"${bsuite === "v2" ? " selected" : ""}>Testsæt v2 (W4–W6)</option><option value="v1"${bsuite === "v1" ? " selected" : ""}>Testsæt v1 (W1–W3, lette)</option></select> ` : ""}<select id="bviewsel" class="bviewsel"><option value="loc"${bview === "loc" ? " selected" : ""}>Lokale modeller</option><option value="cloud"${bview === "cloud" ? " selected" : ""}>Cloud-modeller</option></select></div><div class="bcols" data-view="${bview}">${col("🖥 Lokale modeller", ag.filter(isLoc), "loc")}${col("☁ Cloud-modeller", ag.filter(m => !isLoc(m)), "cloud")}</div>`
               : (benchType === "worker" ? `<div class="bsort"><select id="bsuitesel"><option value="v2"${bsuite === "v2" ? " selected" : ""}>Testsæt v2 (W4–W6)</option><option value="v1"${bsuite === "v1" ? " selected" : ""}>Testsæt v1 (W1–W3, lette)</option></select></div>` : "") +
                 `<div class="sub">Ingen resultater endnu${benchType === "worker" && bsuite === "v2" ? " med de nye, sværere opgaver (v2). De lette opgaver står under \"Testsæt v1\"" : ""}. Vælg en model og tryk på en testknap.</div>`) + `</div>`;
  h += benchCompareHtml();
  if (benchHold) { benchHeld = true; return; }   // the user is scrolling the log: redraw when they let go
  if (h === benchLastH) return;                  // nothing changed: keep the page as it is
  const op = e.querySelector(".brun pre");       // keep the log's scroll position across redraws
  if (op) benchLog = {top: op.scrollTop, bottom: op.scrollHeight - op.scrollTop - op.clientHeight < 8};
  benchLastH = h;
  const sp = scrollParent(e), keep = sp.scrollTop;   // redrawing must not move the page you are reading
  e.innerHTML = h;
  sp.scrollTop = keep;
  const bb = e.querySelector("#bbest"); if (bb) bb.onclick = benchApplyBest;
  const np = e.querySelector(".brun pre");
  if (np) {
    np.scrollTop = np.scrollHeight;   // always show the newest line
    np.addEventListener("scroll", () => { benchLog = {top: np.scrollTop, bottom: np.scrollHeight - np.scrollTop - np.clientHeight < 8}; }, {passive: true});
    const hold = () => { benchHold = true; };
    np.addEventListener("pointerdown", hold); np.addEventListener("touchstart", hold, {passive: true});
  }
  e.querySelectorAll("[data-bt]").forEach(b => b.onclick = () => { benchType = b.dataset.bt; localStorage.orchBenchType = benchType; renderBench(); });
  $("#bsel").onchange = ev => { localStorage["orchBench_" + benchType] = ev.target.value; renderBench(); };
  e.querySelectorAll("[data-bc]").forEach(b => b.onclick = async () => {
    const v = $("#bsel").value, kind = v.split(":")[0], model = v.split(":").slice(1).join(":");
    b.disabled = true;
    try { await post("/api/bench-start", {type: benchType, kind, model, cases: b.dataset.bc}); toast("Modeltesten er startet"); }
    catch (err) { toast("Fejl: " + err.message); }
    setTimeout(loadBench, 800);
  });
  e.querySelectorAll("[data-bre]").forEach(b => b.onclick = async ev => {   // test the same model again (through the queue)
    ev.preventDefault(); ev.stopPropagation();
    if (b.dataset.rs) return toast(`Testen er allerede bestilt: ${b.dataset.rs}`);
    const it = JSON.parse(decodeURIComponent(b.dataset.bre)), cap = Number(($("#bqcap") || {}).value || 60) * 60;
    b.classList.add("spin");
    try { const r = await post("/api/bench-queue-add", {type: benchType, cases: it.cases, cap, items: [{kind: it.kind, model: it.model}]});
      toast(`↻ Sat i køen (${BKINDS[it.cases]})`); }
    catch (err) { toast("Fejl: " + err.message); }
    b.classList.remove("spin");
    setTimeout(loadBench, 600);
  });
  e.querySelectorAll("[data-b1]").forEach(b => b.onclick = async ev => {   // only one task again (through the queue)
    ev.preventDefault(); ev.stopPropagation();   // the row must not fold out
    if (b.dataset.s) return toast(`Testen er allerede bestilt: ${b.dataset.s}`);
    const k = b.dataset.b1, it = JSON.parse(decodeURIComponent(b.dataset.it));
    if (benchOneArm !== k) {   // the first tap asks: a test can hold the graphics card for half an hour
      benchOneArm = k; renderBench();
      setTimeout(() => { if (benchOneArm === k) { benchOneArm = ""; renderBench(); } }, 4000);
      return;
    }
    benchOneArm = ""; b.disabled = true;
    try { await post("/api/bench-queue-add", {type: benchType, cases: it.cases, cap: Number(($("#bqcap") || {}).value || 60) * 60, items: [{kind: it.kind, model: it.model}]});
      toast(`↻ ${it.cases} er sat i køen`); }
    catch (err) { toast("Fejl: " + err.message); }
    await loadBench(); renderBench();
  });
  e.querySelectorAll(".bqc").forEach(c => { c.checked = bqSel.has(c.value); c.onchange = () => { c.checked ? bqSel.add(c.value) : bqSel.delete(c.value); }; });
  e.querySelectorAll("details.bq").forEach(d => { d.open = !!benchOpen.bq; d.ontoggle = () => { benchOpen.bq = d.open; }; });
  $("#bqcases").onchange = ev => { bqCases = ev.target.value; };
  e.querySelectorAll("[data-bqadd]").forEach(b => b.onclick = async () => {
    const items = [...bqSel].map(v => ({kind: v.split(":")[0], model: v.split(":").slice(1).join(":")}));
    if (!items.length) { toast("Sæt flueben ved mindst én model"); return; }
    try { await post("/api/bench-queue-add", {type: benchType, cases: $("#bqcases").value, cap: Number($("#bqcap").value) * 60, items}); bqSel.clear(); toast(items.length + " model(ler) sat i kø"); }
    catch (err) { toast("Fejl: " + err.message); }
    loadBench();
  });
  e.querySelectorAll("[data-bqclr]").forEach(b => b.onclick = async () => {
    try { await post("/api/bench-queue-clear", {}); toast("Køen er ryddet"); } catch (err) { toast("Fejl: " + err.message); }
    loadBench();
  });
  const sb = $("#bstop");
  if (sb) sb.onclick = async () => {
    if (Date.now() - benchArm > 3500) { benchArm = Date.now(); sb.textContent = "Tryk igen for at stoppe"; setTimeout(() => renderBench(), 3600); return; }
    benchArm = 0;
    try { await post("/api/bench-stop", {}); toast("Modeltesten er stoppet"); } catch (err) { toast("Fejl: " + err.message); }
    loadBench();
  };
  e.querySelectorAll("details.bent").forEach(d => d.ontoggle = () => { benchOpen[d.dataset.bk] = d.open; });
  const bvs = $("#bviewsel");
  if (bvs) bvs.onchange = () => { bview = bvs.value; localStorage.orchBenchView = bview; benchLastH = ""; renderBench(); };
  const bsu = $("#bsuitesel");
  if (bsu) bsu.onchange = () => { bsuite = bsu.value; localStorage.orchBenchSuite = bsuite; benchLastH = ""; renderBench(); };
  const bss = $("#bsortsel");
  if (bss) bss.onchange = () => { bsort = bss.value; localStorage.orchBenchSort = bsort; benchLastH = ""; renderBench(); };
  e.querySelectorAll("[data-bmore]").forEach(b => b.onclick = () => { bvisMore[b.dataset.bmore] = !bvisMore[b.dataset.bmore]; benchLastH = ""; renderBench(); });
  e.querySelectorAll("[data-bd]").forEach(b => b.onclick = () => benchShow(b.dataset.bd, b));
  e.querySelectorAll("[data-bdel]").forEach(b => {
    if (benchDelArm.id === b.dataset.bdel && Date.now() - benchDelArm.t < 3500) { b.classList.add("arm"); b.textContent = "🗑 Slet?"; }
    b.onclick = async ev => {
      ev.preventDefault(); ev.stopPropagation();
      const id = b.dataset.bdel;
      if (benchDelArm.id !== id || Date.now() - benchDelArm.t > 3500) {   // first tap arms, second deletes
        benchDelArm = {id, t: Date.now()}; b.classList.add("arm"); b.textContent = "🗑 Slet?";
        setTimeout(() => { if (benchDelArm.id === id) { benchDelArm = {}; benchLastH = ""; renderBench(); } }, 3600); return; }
      benchDelArm = {};
      try { await post("/api/bench-delete", {id}); delete benchPlans[id]; toast("🗑 Testresultatet er slettet"); }
      catch (err) { toast("Fejl: " + err.message); }
      loadBench();
    };
  });
  Object.keys(benchPlans).forEach(id => { const box = document.getElementById("bp-" + id); if (box) box.innerHTML = benchPlans[id]; });
}
async function loadSys(){
  try { const r = await fetch("/api/system", {cache: "no-store"}); if (r.ok) { sysData = await r.json(); renderSys(); } } catch (e) {}
}
function setGroup(g){
  if (!["run", "test", "sys"].includes(g)) g = "run";
  $("#set").dataset.g = g;
  try { localStorage.orchSetGroup = g; } catch (e) {}
}
setGroup((() => { try { return localStorage.orchSetGroup; } catch (e) { return ""; } })());
function renderGpu(){
  const e = $("#gpug"); if (!e) return;
  const g = sysData && sysData.gpu, u = g && g.util != null ? Math.max(0, Math.min(100, g.util)) : null;
  e.classList.toggle("off", u == null);
  e.classList.toggle("hi", u != null && u >= 60 && u < 85); e.classList.toggle("max", u != null && u >= 85);
  $("#gpup").textContent = u == null ? "–" : Math.round(u) + "%";
  hset("gpu", (u || 0));
  const v = $("#vramg");
  if (v) {
    const vp = g && g.memt ? Math.min(100, g.mem / g.memt * 100) : null;
    v.classList.toggle("off", vp == null);
    v.classList.toggle("hi", vp != null && vp >= 85 && vp < 97); v.classList.toggle("max", vp != null && vp >= 97);
    $("#vramp").textContent = vp == null ? "–" : Math.round(vp) + "%";
    hset("vram", (vp || 0));
    v.title = g ? `VRAM ${gb(g.mem)} / ${gb(g.memt)} GB` : "VRAM: ingen data";
  }
  { const r = sysData && sysData.ram, rg = $("#ramg");   // system RAM, incl. the part of the model that did not fit in VRAM
    if (rg) { const rp = r && r.total ? Math.min(100, r.used / r.total * 100) : null;
      rg.classList.toggle("off", rp == null); rg.classList.toggle("hi", rp != null && rp >= 80 && rp < 92); rg.classList.toggle("max", rp != null && rp >= 92);
      $("#ramp").textContent = rp == null ? "–" : Math.round(rp) + "%";
      hset("ram", (rp || 0));
      const off = ((sysData && sysData.ollama) || []).reduce((a, m) => a + Math.max(0, (m.gb || 0) - (m.vram || 0)), 0);
      rg.title = r ? `RAM ${gb(r.used)} / ${gb(r.total)} GB` + (off > 0.2 ? ` · heraf ca. ${gb(off)} GB model, der ikke kunne være i VRAM (delt)` : "") : "RAM: ingen data"; } }
  { const tg = $("#tmpg"), t = g && g.temp != null ? +g.temp : null;   // GPU temperature, ring full at 100 °C
    if (tg) { tg.classList.toggle("off", t == null); tg.classList.toggle("hi", t != null && t >= 70 && t < 83); tg.classList.toggle("max", t != null && t >= 83);
      $("#tmpp").textContent = t == null ? "–" : Math.round(t) + "°";
      hset("tmp", Math.min(100, t || 0));
      tg.title = t == null ? "Temperatur: ingen data" : `Grafikkort ${Math.round(t)} °C` + (g.w != null ? ` · ${Math.round(g.w)} W` : ""); } }
  e.title = g ? `${g.name}: ${u == null ? "?" : Math.round(u)} % belastning · VRAM ${gb(g.mem)} / ${gb(g.memt)} GB` +
    (g.temp != null ? ` · ${Math.round(g.temp)} °C` : "") + (g.w != null ? ` · ${Math.round(g.w)} W` : "") : "Grafikkort: ingen data";
}
async function loadGpu(){
  try { const r = await fetch("/api/system", {cache: "no-store"}); if (r.ok) { sysData = await r.json(); renderGpu(); if (pane === "set") renderSys(); } } catch (e) {}
}
setInterval(() => { if (!document.hidden) loadGpu(); }, 5000);
setTimeout(loadGpu, 500);
function hplan(s, run){   // the planner's context in its newest call (each call starts empty); phone only
  const g = $("#planng"), c = s.planner_context, on = !!(run && c && c.used && c.of && s.run && c.planner === s.run.planner);
  const p = on ? Math.min(100, c.used / c.of * 100) : 0, k = n => Math.round(n / 1024) + "k";
  g.classList.toggle("off", !on);
  $("#plannp").textContent = !on ? "–" : p < 1 ? "<1%" : Math.round(p) + "%";
  hset("plann", p);
  g.title = on ? `Planlæggerens kontekst i seneste kald: ${k(c.used)} af ${k(c.of)} tokens · ${c.model} · ${c.label}` : "Planlæggerens kontekst (intet kald endnu)";
}
function hset(id, pct){   // fill a header gauge to pct %
  const a = document.querySelector(`#${id}g .arc`); if (a) a.style.setProperty("--p", Math.max(0, Math.min(100, +pct || 0)).toFixed(1));
}
function gb(x){ return x >= 10 ? x.toFixed(0) : x.toFixed(1); }
function bar(label, used, total, extra, calm){
  const p = total ? Math.min(100, used / total * 100) : 0;
  return `<div class="sybar"><div class="l"><span>${label}</span><span><b>${gb(used)}</b> / ${gb(total)} GB${extra || ""}</span></div>` +
    `<div class="t"><i class="${calm ? "calm" : p >= 92 ? "max" : p >= 80 ? "hi" : ""}" style="width:${p.toFixed(1)}%"></i></div></div>`;
}
function renderSys(){
  if (spendData && sysData && sysData.balance && !renderSys._b) { renderSys._b = 1; renderSpend(); }
  const d = sysData, e = $("#sysc"); if (!d) return;
  let h = `<div class="syh"><span>🖥 System</span><small>opdateres hvert 5. sek.</small></div><div class="syg">`;
  const b = d.balance;
  if (b) {
    const paid = (state && state.milestone ? state.milestone.tasks : []).map(t => +t.usd).filter(x => x > 0);
    const per = paid.length ? paid.reduce((a, x) => a + x, 0) / paid.length : 0;
    h += `<div class="syt ${!b.ok || b.amount < 0.5 ? "low" : b.amount < 3 ? "mid" : "good"}"><span class="i">💳</span><div style="min-width:0">` +
      `<b>${b.cur === "USD" ? "$" : ""}${b.amount.toFixed(2)}${b.cur !== "USD" ? " " + esc(b.cur) : ""}</b>` +
      `<small>${!b.ok ? "DeepSeek: ikke nok saldo" : per ? "≈ " + Math.floor(b.amount / per) + " betalte opgaver" : "DeepSeek-saldo"}</small></div></div>`;
  }
  const q = d.go;
  if (q) { const top = Math.max(q.h5, q.week, q.month);
    h += `<div class="syt ${q.full || top >= 95 ? "low" : top >= 75 ? "mid" : "good"}" title="OpenCode Go: hvor meget af abonnementets loft der er brugt"><span class="i">🎟</span><div style="min-width:0">` +
      `<b>${q.full ? "Loft nået" : `Go ${top} %`}</b><small>5 t ${q.h5} % · uge ${q.week} % · md. ${q.month} %</small></div></div>`; }
  const g = d.gpu;
  if (g) h += `<div class="syt ${g.temp >= 83 ? "low" : g.temp >= 75 ? "mid" : ""}"><span class="i">🎮</span><div style="min-width:0">` +
    `<b>${g.util != null ? Math.round(g.util) + " %" : "–"}${g.temp != null ? ` <span class="tc">${Math.round(g.temp)}°C</span>` : ""}</b><small>${esc(g.name)}` +
    `${g.w != null ? " · " + Math.round(g.w) + " W" : ""}</small></div></div>`;
  h += `</div>`;
  if (g && g.memt) h += bar("🎞 Grafikkort-hukommelse (VRAM)", g.mem, g.memt, "", true);
  if (d.ram) h += bar("🧮 RAM", d.ram.used, d.ram.total);
  if (d.ollama === null) h += `<div class="sym"><div class="mn">🦙 Ollama kører ikke</div></div>`;
  else if (d.ollama && !d.ollama.length) h += `<div class="sym"><div class="mn">🦙 Ingen model i hukommelsen<span>indlæses ved næste modelkald</span></div></div>`;
  else for (const m of d.ollama || []) {
    const gp = m.gb ? Math.min(100, m.vram / m.gb * 100) : 0, cpu = Math.max(0, m.gb - m.vram);
    h += `<div class="sym"><div class="mn">🦙 <b class="mdl" title="${esc(mName(m.name))}">${esc(mDisp(m.name))}</b><span>${m.ctx ? Math.round(m.ctx / 1024) + "k kontekst · " : ""}` +
      `${m.exp != null ? (m.exp < 90 ? "frigives om " + m.exp + " s" : "frigives om " + Math.round(m.exp / 60) + " min") : ""}</span></div>` +
      `<div class="sybar"><div class="l"><span>🎮 ${gb(m.vram)} GB på GPU · 🧮 ${gb(cpu)} GB i RAM</span><span><b>${Math.round(gp)} %</b> GPU</span></div>` +
      `<div class="t"><i style="width:${gp.toFixed(1)}%"></i><i class="cpu" style="width:${(100 - gp).toFixed(1)}%"></i></div></div>` +
      (gp < 95 ? `<div class="warn">⚠️ ${gp < 60 ? "Kun " + Math.round(gp) + " %" : Math.round(gp) + " %"} af modellen ligger på grafikkortet. Resten regnes på CPU'en, ` +
        `og det er derfor, den er langsom. En model med mindre kontekst eller færre parametre kan ligge helt på grafikkortet.</div>`
        : `<div class="ok">✓ Hele modellen ligger på grafikkortet</div>`) +
      `<div class="wb"><button type="button" data-m="${esc(m.name)}" data-a="warm">🔥 Hold varm 30 min</button>` +
      `<button type="button" data-m="${esc(m.name)}" data-a="free">⏏ Frigiv</button></div></div>`;
  }
  if (d.strata && d.strata.loaded) h += `<div class="sym"><div class="mn">⚡ <b class="mdl">${esc(mDisp(d.strata.name))}</b><span>frigives efter 10 min uden brug</span></div>` +
    `<div class="wb"><button type="button" data-m="${esc(d.strata.name)}" data-a="free">⏏ Frigiv</button></div></div>`;
  e.innerHTML = h;
  e.querySelectorAll(".sym .wb button").forEach(x => x.onclick = () => warmClick(x));
  updWarm();
}
function isLoaded(v){ const s = sysData && sysData.strata; return !!(s && s.loaded && s.name === v) || ((sysData && sysData.ollama) || []).some(m => m.name === v || m.name === v + ":latest"); }
function warmState(v){ const w = (sysData && sysData.warm) || {}; return w[v] || w[v + ":latest"] || ""; }
function updWarm(){   // the "🔥 forvarm" line under each local model picker
  document.querySelectorAll(".mwarm").forEach(el => {
    const k = el.dataset.w, inp = $("#setform").querySelector(`[data-k="${k}"]`);
    const v = (inp && inp.value) || mDefault(k); if (!v) { el.innerHTML = ""; return; }
    const ws = warmState(v);
    let h;
    if (ws.startsWith("loading:warm")) h = `<span class="ld">⏳ Indlæser <b class="mdl">${esc(mDisp(v))}</b> …</span>`;
    else if (isLoaded(v)) h = `<span class="on">● <b class="mdl">${esc(mDisp(v))}</b> er i hukommelsen</span>`;
    else if (ws.startsWith("error")) h = `<span>⚠️ Kunne ikke indlæse</span><button type="button" data-m="${esc(v)}" data-a="warm">Prøv igen</button>`;
    else h = `<button type="button" data-m="${esc(v)}" data-a="warm">🔥 Forvarm nu</button><span>så den er klar til næste opgave</span>`;
    if (el.dataset.h !== h) { el.dataset.h = h; el.innerHTML = h; el.querySelectorAll("button").forEach(x => x.onclick = () => warmClick(x)); }
  });
}
async function warmClick(btn){
  const m = btn.dataset.m, a = btn.dataset.a;
  const s = sysData && sysData.strata, busy = state && state.running && ((s && s.loaded && s.name !== m) || ((sysData && sysData.ollama) || []).some(x => x.name !== m && x.name !== m + ":latest"));
  if ((a === "free" || busy) && state && state.running && !btn.classList.contains("armed")) {   // could throw out the model in use
    btn.classList.add("armed"); const old = btn.textContent;
    btn.textContent = a === "free" ? "Tryk igen – orchestratoren kører" : "Tryk igen – kan smide den aktive model ud";
    setTimeout(() => { btn.classList.remove("armed"); btn.textContent = old; }, 3500); return;
  }
  try { await post("/api/warm", {model: m, action: a}); toast(a === "free" ? "Frigiver " + mDisp(m) : "Indlæser " + mDisp(m) + " …");
        setTimeout(loadSys, 600); }
  catch (e) { toast("Fejl: " + e.message); }
}
function opt(v, label, cur){ return `<option value="${esc(v)}"${v===cur?" selected":""}>${esc(label)}</option>`; }
const PRESETS = [
  ["🏠", "Kun lokalt", "Gratis: ingen DeepSeek-kald", {worker: "dsh", planner: "local", cloud: "off", review_milestone: "0", review_tests: "0", review_reports: "0"}],
  ["⚖️", "Standard", "Som orchestratoren blev startet", {}],
  ["🚀", "Maks kvalitet", "Stærkeste modeller og mest tænkning, koster mere og er langsommere",
   {worker: "dsh", planner: "deepseek", cloud: "auto", worker_effort: "max", planner_effort: "max", deepseek_model: "deepseek-v4-pro", cloud_model: "deepseek-v4-pro",
    review_milestone: "1", review_tests: "1", review_reports: "1"}],
];
const MDESC = {"deepseek-flash": "hurtig og billig", "deepseek-v4-pro": "stærkest · dyrere",
  "gemini-3.8-flash": "Google · gratis kvote · nyeste stabile Flash",
  "deepseek-v4.1-flash": "kræver, at modeller i Kina er tilladt hos OpenCode"};
const PLN = {deepseek: "DeepSeek", nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go", claude: "Claude", local: "Lokal"};
function mName(v){ return String(v || "").replace(/:latest$/, ""); }
function mDisp(v){ return v ? niceModel(v) : ""; }   // shown to the user: "qwen4-35b-64k" -> "Qwen4 35B · 64k"
const THINK = {off: "fra", low: "lav", medium: "mellem", high: "høj", max: "maks", on: "til"};
function thinkInfo(m){ const t = (setData.options || {}).think || {}, b = mName(m); return t[m] || t[b] || t[b + ":latest"]; }
function thinkTxt(m){   // "💭 lav · høj · maks" ("" = not known)
  const t = thinkInfo(m); return !t ? "" : "💭 " + (t.levels.length ? t.levels.map(l => THINK[l]).join(" · ") : "ingen niveauer");
}
function thinkTip(m){
  const t = thinkInfo(m); return !t ? "" : !t.levels.length ? "Modellens tænkning kan ikke indstilles" :
    `Tænkning kan sættes til: ${t.levels.map(l => THINK[l]).join(", ")}.` + (t.std ? ` Modellens egen standard: ${THINK[t.std]}.` : "");
}
const THINK_KEYS = ["deepseek_model", "nvidia_planner_model", "gemini_planner_model", "opencode_planner_model", "local_model", "dsh_model", "cloud_model"];   // planner and worker have a setting, the reviewers do not
function mThink(k, v){ const t = THINK_KEYS.includes(k) && thinkTxt(v); return t ? `<span class="think" title="${esc(thinkTip(v))}">${esc(t)}</span>` : ""; }
function mMeta(kind, v){
  const o = setData.options || {}, inf = (o.info || {})[v] || (o.info || {})[v + ":latest"] || {}, t = [];
  const ck = (String(v).match(/-(\d+)k\b/) || [])[1];
  if (ck) t.push(`<span>📏 ${ck}k kontekst</span>`);
  if (inf.params) t.push(`<span>${esc(inf.params)}</span>`);
  if (inf.gb) t.push(`<span>${inf.gb} GB</span>`);
  if (/^(cloudm|gom|deepseek)$/.test(kind)) t.push(priceTag(v, o, "pr"));
  if (MDESC[v]) t.push(`<span>${esc(MDESC[v])}</span>`);
  const ft = (o.fit || {})[v] || (o.fit || {})[v + ":latest"];
  if (ft && ft.gpu != null) {
    const tip = `${ft.measured ? "målt" : "anslået"} ${ft.est} GB i alt · grafikkort ${o.vram} GB`;
    t.push(ft.gpu >= 98 ? `<span class="fg" title="${tip}">🟢 passer på GPU</span>`
      : `<span class="${ft.gpu >= 60 ? "fy" : "fr"}" title="${tip}">${ft.gpu >= 60 ? "🟡" : "🔴"} ${ft.measured ? "" : "~"}${ft.gpu} % på GPU</span>`);
  }
  const st = statFor(v);
  if (st && st.attempts) t.push(`<span class="${st.ok / st.attempts >= 0.7 ? "fg" : st.ok / st.attempts >= 0.4 ? "fy" : "fr"}" ` +
    `title="${st.ok} af ${st.attempts} forsøg bestået">✅ ${Math.round(st.ok / st.attempts * 100)} %${st.tps ? " · ⚡ " + st.tps.toFixed(0) + " tok/s" : ""}</span>`);
  if (ft && ft.moe) t.push(`<span class="moe" title="Mixture of Experts: kun en lille del regnes pr. token, så den tåler bedre at ligge delvist i RAM">MoE${ft.active ? " · " + esc(ft.active) + " aktive" : ""}</span>`);
  if ((o.loaded || []).some(x => x === v || x === v + ":latest")) t.push(`<span class="live">● i hukommelsen</span>`);
  if ((o.strata || []).includes(v)) t.push(`<span title="Modellen har sin egen server ved siden af Ollama. Den starter selv, når workeren skal bruge den, og Ollamas modeller bliver frigivet imens.">⚡ egen server${/^neutrino-/.test(v) ? "" : " · hurtigst på dette grafikkort"}</span>`);
  else if (kind === "dsh" && !(o.ollama || []).some(x => x === v || x === v + ":latest")) t.push(`<span class="miss">ikke hentet</span>`);
  return t.join("");
}
function cloudProvider(){   // the provider picked in the form (not necessarily saved yet)
  const f = $("#setform"), inp = f && f.querySelector('[data-k="cloud_provider"]');
  return (inp && inp.value) || (setData.settings || {}).cloud_provider || "deepseek";
}
function mDefault(k){
  const o = setData.options || {};
  if (k === "cloud_model") return {nvidia: "nvidia/nemotron-3.5-super-vl-120b-a12b", gemini: "gemini-3.8-flash", opencode: "deepseek-v4.1-flash"}[cloudProvider()] || "deepseek-flash";
  return {dsh_model: o.dsh_default, deepseek_model: "deepseek-flash", nvidia_planner_model: "nvidia/nemotron-3.5-super-vl-120b-a12b", gemini_planner_model: "gemini-3.8-flash", test_review_gemini_model: "gemini-3.8-flash",
          opencode_planner_model: "deepseek-v4.1-flash", test_review_opencode_model: "deepseek-v4.1-flash",
          test_review_nvidia_model: "nvidia/nemotron-3.5-super-vl-120b-a12b", test_review_local_model: "qwen4-35b-64k",
          local_model: "qwen4-35b-64k"}[k] || "";
}
function pickHTML(k, kind, v){
  const d = mDefault(k);
  return v ? `<div style="min-width:0;flex:1"><div class="nm" title="${esc(mName(v))}">${esc(mDisp(v))}</div><div class="mmeta">${mMeta(kind, v)}${mThink(k, v)}</div></div><span class="ar">›</span>`
           : `<div style="min-width:0;flex:1"><div class="nm"><span style="color:#d0d7e0">Standard</span>${d ? " · " + esc(mDisp(d)) : ""}</div>` +
             `<div class="mmeta"><span class="std">som orchestratoren blev startet</span>${d ? mMeta(kind, d) + mThink(k, d) : ""}</div></div><span class="ar">›</span>`;
}
let pickKey = null;
function openPick(btn){
  const k = btn.dataset.pick, kind = btn.dataset.kind, o = setData.options || {};
  const inp = $("#setform").querySelector(`[data-k="${k}"]`), cur = inp.value;
  let list = kind === "dsh" ? (o.dsh || []) : kind === "deepseek" ? (o.deepseek || []) :
    kind === "cloudm" ? ((o.cloud_models || {})[cloudProvider()] || []) :
    kind === "nvm" ? ((o.cloud_models || {}).nvidia || []) : kind === "gmm" ? ((o.cloud_models || {}).gemini || []) : kind === "gom" ? ((o.cloud_models || {}).opencode || []) : (o.ollama || []);
  if (k === "local_model") list = (o.strata || []).concat(list);
  const val = key => ($("#setform").querySelector(`[data-k="${key}"]`) || {}).value || "";
  const used = k === "local_model" ? strataInUse({worker: val("worker"), cloud: val("cloud"), dsh_model: val("dsh_model")}, lastRun).worker : "";
  const offs = v => used && isStrata(v) && v !== used;
  if (cur && !list.includes(cur)) list = list.concat([cur]);
  pickKey = k;
  $("#mtitle").textContent = btn.closest(".srow").querySelector(".slab span:nth-child(2)").textContent;
  $("#msearch").value = ""; $("#msearch").style.display = list.length > 7 ? "" : "none";
  const leg = (kind === "dsh" || kind === "ollama") && o.vram ? `<div class="mleg">🎮 Grafikkort: ${o.vram} GB. ` +
    `🟢 passer helt = hurtigst · 🟡 delvist · 🔴 mest i RAM = langsom. ~ = anslået ud fra størrelse og kontekst; ` +
    `uden ~ er målt, da modellen sidst var indlæst. MoE-modeller tåler RAM bedst.</div>` : "";
  const who = {dsh: "local", ollama: "local", deepseek: "deepseek", cloudm: cloudProvider(), nvm: "nvidia", gmm: "gemini", gom: "opencode"}[kind], favAt = v => favs.indexOf(favKey(who, v));
  const draw = () => {
  const mine = list.filter(v => favAt(v) >= 0).sort((a, b) => favAt(a) - favAt(b));
  $("#mlist").innerHTML = leg + [""].concat(mine, list.filter(v => favAt(v) < 0)).map(v => `<div class="fvr"><button type="button" class="mopt${v === cur ? " on" : ""}${offs(v) ? " off" : ""}" data-v="${esc(v)}" data-s="${esc((v + " " + mDisp(v)).toLowerCase())}">` +
    `<span class="rd"></span><span style="min-width:0">${pickHTML(k, kind, v).replace(/<span class="ar">›<\/span>$/, "")}${offs(v) ? `<div class="why">Workeren bruger ${esc(mDisp(used))}</div>` : ""}</span></button>${favHeart(favKey(who, v))}</div>`).join("");
  favClicks($("#mlist"), draw); mFilter();
  $("#mlist").querySelectorAll(".mopt").forEach(el => el.onclick = () => {
    if (el.classList.contains("off")) { toast("Kun én af de modeller kan være på grafikkortet ad gangen."); return; }
    inp.value = el.dataset.v; btn.innerHTML = pickHTML(k, kind, el.dataset.v); markSet(); closePick(); });
  };
  draw(); favLoad().then(() => { if (pickKey === k) draw(); });
  $("#mback").classList.add("show"); $("#msheet").classList.add("show");
}
function closePick(){ $("#mback").classList.remove("show"); $("#msheet").classList.remove("show"); pickKey = null; }
$("#mclose").onclick = closePick; $("#mback").onclick = () => { closePick(); closeG(); };
function mFilter(){ const t = $("#msearch").value.toLowerCase().trim();
  $("#mlist").querySelectorAll(".mopt").forEach(el => el.parentElement.style.display = !t || !el.dataset.v || el.dataset.s.includes(t) ? "" : "none"); }
$("#msearch").addEventListener("input", mFilter);
function buildPresets(){
  $("#presets").innerHTML = PRESETS.map(([i, n, d], x) => `<button type="button" class="preset" data-x="${x}"><span class="pi">${i}</span><b>${esc(n)}</b><small>${esc(d)}</small></button>`).join("");
  $("#presets").querySelectorAll(".preset").forEach(el => el.onclick = () => {
    const v = {}; SET.forEach(r => { if (r.length > 2) v[r[0]] = ""; });
    Object.assign(v, PRESETS[+el.dataset.x][3]); buildSettings(v); });
}
function buildSettings(form){
  const s = form || setData.settings || {}, o = setData.options || {};
  let h = "", open = false;
  for (const row of SET) {
    if (row.length === 2) { if (open) h += `</div>`; h += `<div class="sgh">${row[0]} ${esc(row[1])}</div><div class="scard">`; open = true; continue; }
    const [k, ico, label, kind, arg, help] = row, cur = s[k] == null ? "" : String(s[k]);
    let ctl, dflt = "";
    if (kind === "seg") {
      ctl = `<div class="seg${arg.length > 3 && arg.map(x => x[1]).join("").length > 18 ? " many" : ""}" data-seg="${k}">` + [["", arg.length > 3 ? "Std." : "Standard"]].concat(arg).map(([v, l]) =>
        `<button type="button" data-v="${esc(v)}" class="${v === cur ? "on" : ""}${v === "" ? " std" : ""}">${esc(l)}</button>`).join("") +
        `</div><input type="hidden" data-k="${k}" value="${esc(cur)}">`;
    } else if (kind === "int" || kind === "num") {
      ctl = `<div class="step"><button type="button" data-step="-1">−</button><input data-k="${k}" inputmode="decimal" ` +
        `placeholder="standard" value="${esc(cur)}" data-min="${arg[0]}" data-max="${arg[1]}" data-inc="${arg[2]}">` +
        `<button type="button" data-step="1">+</button></div>`;
    } else if (kind === "rev") {   // the same picker as in the header; saved at once
      ctl = `<button type="button" class="mpick" data-qp="rev:${arg}"><div class="nm" style="flex:1">${esc(revChoice(arg, s))}</div><span class="ar">›</span></button>` +
            `<input type="hidden" data-k="${k}" value="${esc(cur)}">`;
    } else {
      ctl = `<button type="button" class="mpick" data-pick="${k}" data-kind="${kind}">${pickHTML(k, kind, cur)}</button>` +
            `<input type="hidden" data-k="${k}" value="${esc(cur)}">` + (kind === "dsh" || kind === "ollama" ? `<div class="mwarm" data-w="${k}"></div>` : "");
    }
    h += `<div class="srow" data-row="${k}"><div class="slab"><span class="ico">${ico}</span><span>${esc(label)}</span>` +
      (dflt ? `<span class="dflt">std: ${esc(dflt)}</span>` : "") + `</div>` +
      (help ? `<div class="shelp">${esc(help)}</div>` : `<div style="height:8px"></div>`) + ctl + `</div>`;
  }
  if (open) h += `</div>`;
  const f = $("#setform"); f.innerHTML = h;
  f.querySelectorAll(".seg").forEach(seg => seg.addEventListener("click", e => {
    const btn = e.target.closest("button"); if (!btn) return;
    seg.querySelectorAll("button").forEach(x => x.classList.toggle("on", x === btn));
    f.querySelector(`[data-k="${seg.dataset.seg}"]`).value = btn.dataset.v; markSet();
  }));
  f.querySelectorAll(".step").forEach(st => st.addEventListener("click", e => {
    const btn = e.target.closest("button"); if (!btn) return;
    const inp = st.querySelector("input"), inc = +inp.dataset.inc, min = +inp.dataset.min, max = +inp.dataset.max;
    let v = inp.value === "" ? (+btn.dataset.step > 0 ? min : max) : +inp.value + inc * +btn.dataset.step;
    v = Math.max(min, Math.min(max, Math.round(v / inc) * inc));
    inp.value = String(+v.toFixed(2)); markSet();
  }));
  f.querySelectorAll(".mpick[data-pick]").forEach(el => el.onclick = () => openPick(el));
  f.querySelectorAll("[data-k]").forEach(el => { el.addEventListener("input", markSet); el.addEventListener("change", markSet); });
  if (!$("#presets").childElementCount) buildPresets();
  markSet(); setStat(); updWarm();
}
function setValues(){ const b = {}; $("#setform").querySelectorAll("[data-k]").forEach(el => b[el.dataset.k] = el.value.trim()); return b; }
function markSet(){
  const saved = setData.settings || {}, cur = setValues(); let n = 0;
  for (const k in cur) { const ch = cur[k] !== String(saved[k] ?? ""); if (ch) n++;
    const row = $("#setform").querySelector(`[data-row="${k}"]`); if (row) row.classList.toggle("chg", ch); }
  $("#setbar").classList.toggle("dirty", n > 0);
  $("#setbar .n").textContent = n ? `${n} ændring${n > 1 ? "er" : ""}, ikke gemt` : "Ingen ændringer";
  $("#setsave").disabled = $("#setundo").disabled = !n;
  const vl = (k, v) => {   // a value as the user sees it
    if (v === "" || v == null) return "standard";
    const row = SET.find(r => r[0] === k);
    if (row && row[3] === "seg") { const o = row[4].find(x => x[0] === v); return o ? o[1] : v; }
    if (row && row[3] === "rev") return revChoice(row[4], {...saved, [k]: v});
    if (row && /^(dsh|ollama|deepseek|cloudm|nvm|gmm|gom)$/.test(row[3])) return mDisp(v);
    return v;
  };
  const ch = Object.keys(cur).filter(k => cur[k] !== String(saved[k] ?? ""));
  $("#setdiff").innerHTML = ch.length ? `<b>Det ændres, når du trykker Gem</b>` + ch.map(k => { const row = SET.find(r => r[0] === k) || [k, "", k];
    return `<div><span>${row[1]}</span><span class="k">${esc(row[2])}</span><span class="o">${esc(vl(k, String(saved[k] ?? "")))}</span>` +
      `<span>→</span><span class="n2">${esc(vl(k, cur[k]))}</span></div>`; }).join("") : "";
  $("#setdiff").classList.toggle("show", ch.length > 0);
  updWarm();
  document.querySelectorAll("#presets .preset").forEach(el => {
    const p = PRESETS[+el.dataset.x][3];
    el.classList.toggle("on", Object.keys(cur).every(k => (cur[k] || "") === (p[k] || ""))); });
  setStat();
}
function renderNote(){
  if (!state) return;
  const v = state.user_note || "", e = $("#notec");
  if (!e || e.dataset.v === v) return;
  if (document.activeElement && document.activeElement.id === "notet") return;  // do not overwrite while typing
  e.dataset.v = v;
  e.innerHTML = `<div class="syh"><span>🧭 Stående instrukser</span><small>til planlæggeren</small></div>` +
    `<div class="gnote" style="margin:0">Faste regler, som planlæggeren får med ved hver ny milepæl (og milepæls-reviewet skal respektere). Gemmes i .orch/USER_NOTE.txt. Tom = ingen.</div>` +
    `<textarea id="notet" maxlength="4000" placeholder="Fx: Lav altid git commit efter hver milepæl. Brug kun standardbiblioteket."></textarea>` +
    `<button class="pri gbtn" id="notesave" style="margin-top:8px">Gem instrukser</button>`;
  const ta = $("#notet"); ta.value = v;
  ta.addEventListener("input", () => { $("#notesave").disabled = ta.value.trim() === v; });
  $("#notesave").disabled = true;
  $("#notesave").onclick = async () => {
    const t = ta.value.trim();
    try {
      const r = await post("/api/user_note", {text: t});
      state.user_note = r.user_note || "";
      delete e.dataset.v;   // redraw with the saved text
      ta.blur();
      toast(t ? "🧭 Stående instrukser gemt" : "🧭 Stående instrukser ryddet");
      renderNote();
    } catch (err) { toast("Ikke gemt: " + err.message); }
  };
}
function cloudModelOf(v){   // the model the cloud worker really gets: as cloud_config() in orch_common.py, a model from another provider is ignored
  const p = v.cloud_provider || "deepseek", of = m => isGo(m) ? "opencode" : /^deepseek/i.test(m) ? "deepseek" : /^gemini/i.test(m) ? "gemini" : m.includes("/") ? "nvidia" : p;
  return [v.cloud_model, p === "deepseek" && v.deepseek_model].find(m => m && of(m) === p) || {nvidia: "nvidia/nemotron-3.5-super-vl-120b-a12b", gemini: "gemini-3.8-flash", opencode: "deepseek-v4.1-flash"}[p] || "deepseek-flash";
}
function isGo(m){   // is it one of OpenCode Go's names? (CLOUD_MODELS in orch_common.py)
  return /^(deepseek-v4\.1-|glm-|kimi-|hy4-|mimo-)/i.test(m || "");
}
function savedPicks(v, o, run){   // the planner (pl) and its model (plm), the worker (wk) and its model (wm), and the cloud (cl), as saved
  const pl = v.planner || run.planner || "deepseek", wk = v.worker || run.worker || "dsh";
  const plm = pl === "deepseek" ? (v.deepseek_model || "deepseek-flash") : pl === "nvidia" ? (v.nvidia_planner_model || "nvidia/nemotron-3.5-super-vl-120b-a12b") : pl === "gemini" ? (v.gemini_planner_model || "gemini-3.8-flash") : pl === "opencode" ? (v.opencode_planner_model || "deepseek-v4.1-flash") : pl === "local" ? (v.local_model || "qwen4-35b-64k") : pl === "claude" ? (v.claude_model || "") : "";
  const cl = v.cloud || (run.cloud_only ? "only" : run.no_cloud ? "off" : "auto");
  // with "kun sky" the local model is not used, so the worker is the cloud model
  // Antigravity runs its own model (ORCH_AGY_MODEL, default Gemini Helium (Medium)); the cloud model is not used
  const wm = wk === "claude" ? "claude-" + (v.claude_worker_model || "opus") : wk === "antigravity" ? (v.agy_model || o.agy_default || "Gemini Helium (Medium)") : cl === "only" ? cloudModelOf(v) : (v.dsh_model || o.dsh_default || "");
  return {pl, plm, wk, wm, cl};
}
function statChips(v, o, run){   // planner, worker and cloud as saved: [picker, text] for the buttons at the top of ⚙
  const {pl, plm, wk, wm, cl} = savedPicks(v, o, run);
  const mb = x => ` · <b class="mdl">${esc(mDisp(x))}</b>`;
  return [["planner", `🧠 ${esc(PLN[pl] || pl)}${plm ? mb(plm) : ""}`], ["worker", `🛠 ${esc(wk)}${wm ? mb(wm) : ""}`],
    ["cloud", wk === "claude" || wk === "antigravity" ? (cl === "off" ? "☁ fra" : "☁ kun til reviews") :
      `☁ ${esc({auto: "ved fejl", reviews: "kun til reviews", off: "fra", only: "kun sky"}[cl] || cl)}${cl === "auto" ? mb(cloudModelOf(v)) : ""}${cl === "auto" || cl === "only" ? " · maks " + esc(String(v.cloud_max || 4)) : ""}`]];
}
function setStat(){
  const e = $("#setstat"); if (!e || !setLoaded) return;
  const any = Object.keys(setData.settings||{}).length;
  let ic = "💤", txt = "Orchestratoren kører ikke. Indstillingerne bruges, næste gang den startes.", cls = "";
  if (state && state.running && state.settings_pending) { ic = "⏳"; cls = "pend";
    txt = "Gemt. Orchestratoren tager dem i brug, når den opgave, der kører nu, er færdig."; }
  else if (state && state.running) { ic = "✅"; cls = "ok";
    txt = any ? "Indstillingerne er i brug." : "Alt står på standard (som orchestratoren blev startet)."; }
  const v = setData.settings || {}, o = setData.options || {}, run = (state && state.run) || {};
  const TIP = {planner: "Skift planlægger", worker: "Skift worker", cloud: "Vælg, hvornår skyen bruges, og hvilken model"};
  const sv = setData.saved ? new Date(setData.saved * 1000) : null;
  const html = `<div class="sr"><span class="si">${ic}</span><span>${esc(txt)}</span></div>` +
    `<div class="sx">${statChips(v, o, run).map(([k, x]) => `<button class="sb" data-qp="${k}" title="${TIP[k]}">${x} <i>▾</i></button>`).join("")}</div>` +
    (sv && any ? `<div class="saved">💾 Sidst gemt ${sv.toDateString() === new Date().toDateString() ? "i dag" : sv.toLocaleDateString("da-DK")} kl. ` +
      `${String(sv.getHours()).padStart(2, "0")}:${String(sv.getMinutes()).padStart(2, "0")}</div>` : "");
  e.className = cls;
  if (e._html !== html) e.innerHTML = e._html = html;   // drawn again only when it changes, so a click is never lost
}
async function saveSettings(body){
  try { const j = await post("/api/settings", body); setData.settings = j.settings; setData.saved = Date.now() / 1000; buildSettings();
        toast("Gemt"); if (state) { state.settings_pending = !!state.running; setStat(); } }
  catch (e) { toast("Ikke gemt: " + e.message); }
}
function setChanges(){   // only the fields that differ from what this page loaded
  const saved = setData.settings || {}, cur = setValues(), ch = {};
  for (const k in cur) if (cur[k] !== String(saved[k] ?? "")) ch[k] = cur[k];
  return ch;
}
$("#setsave").onclick = () => saveSettings({changes: setChanges()});
$("#setundo").onclick = () => buildSettings();
$("#setreset").onclick = () => { if (confirm("Sæt alle indstillinger tilbage til standard?")) saveSettings({reset: true}); };
try {
  sessionStorage.removeItem("orchPane");   // phWas has it
  if (sessionStorage.getItem("orchVer")) { sessionStorage.removeItem("orchVer"); setTimeout(() => toast("✨ Siden er opdateret"), 400); }
} catch (e) {}
// ---------------------------------------------------------------- generic sheet
let gKind = null;
function openG(kind, title, html){ gKind = kind; $("#gtitle").textContent = title; $("#gbody").innerHTML = html;
  $("#mback").classList.add("show"); $("#gsheet").classList.add("show"); }
function closeG(){ $("#gsheet").classList.remove("show"); if (!$("#msheet").classList.contains("show")) $("#mback").classList.remove("show"); gKind = null;
  if (startPick) { const f = startPick; startPick = null; f(null); } }   // closed without a choice
$("#gclose").onclick = closeG;
// ---------------------------------------------------------------- 🧰 I gang lige nu: the programs working in the background (jobs.py)
const jobTime = s => s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} min` : `${(s / 3600).toFixed(1).replace(".", ",")} t`;
function jobsHtml(d){
  if (d.error) return `<div class="gnote">${esc(d.error)}</div>`;
  if (!d.jobs.length) return `<div class="gnote">Der kører ingenting i baggrunden lige nu.</div>`;
  const groups = new Map();
  for (const j of d.jobs) { const g = j.project || "Websiden"; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(j); }
  return `<div class="gnote">Opdateres hvert 3. sekund. „Venter“ er normalt: workeren venter for eksempel på svar fra modellen.</div>` + [...groups].map(([g, l]) =>
    `<div class="gsec">${esc(g)}</div>` + l.map(j => {
      const [c, t] = j.queued ? ["q", "venter på tur"] : j.busy == null ? ["", "måler …"] : j.busy ? ["on", "arbejder"] : ["", "venter"];
      return `<div class="jb"><div class="jt"><i>${j.icon}</i><b>${esc(j.title)}</b><span class="js ${c}">${t}</span></div>` +
        `<div class="jm">⏱ ${jobTime(j.secs)}${j.cpu == null ? "" : ` · processor ${String(j.cpu).replace(".", ",")} %`} · ${j.mem >= 1e9 ? (j.mem / 1e9).toFixed(1).replace(".", ",") + " GB" : Math.round(j.mem / 1e6) + " MB"} hukommelse</div>` +
        `<details data-pid="${+j.pid}"><summary>Vis kommandoen</summary><pre>${esc(j.command)}</pre></details></div>`; }).join("")).join("");
}
let jobsT = 0;
async function jobsLoad(){
  clearTimeout(jobsT); if (gKind !== "jobs") return;
  if (!document.hidden) {
    let d; try { const r = await fetch("/api/jobs", {cache: "no-store"}); d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
    catch (e) { d = {error: "Listen kunne ikke hentes. Prøver igen. " + e.message, jobs: []}; }
    if (gKind !== "jobs") return;
    const b = $("#gbody"), top = b.scrollTop, open = [...b.querySelectorAll("details[open]")].map(x => x.dataset.pid);
    b.innerHTML = jobsHtml(d); b.querySelectorAll("details").forEach(x => { x.open = open.includes(x.dataset.pid); }); b.scrollTop = top;
  }
  clearTimeout(jobsT); jobsT = setTimeout(jobsLoad, 3000);
}
$("#jobsb").onclick = () => { openG("jobs", "🧰 I gang lige nu", `<div class="gnote">Henter …</div>`); jobsLoad(); };
{ const r = sessionStorage.getItem("orchReview"); sessionStorage.removeItem("orchReview"); if (r) reviewOpen(...JSON.parse(r)); }   // "Review og vis" switched to this project
{ const w = sessionStorage.getItem("orchWish"); sessionStorage.removeItem("orchWish"); if (w) { const t = setInterval(() => { if (state) { clearInterval(t); $("#wishb").click(); } }, 200); } }   // a new wish from the 🏁 sheet
// ---------------------------------------------------------------- 👁 a picture the vision model described
function lookHtml(d, id, path){
  const q = id && d.kept ? "id=" + id : "path=" + encodeURIComponent(path);
  const pics = Array.from({length: d.count}, (_, i) => { const u = `/api/look/image?${q}&n=${i}`; return `<a href="${u}" target="_blank" rel="noopener"><img src="${u}" alt="Billede ${i + 1}"></a>`; }).join("");
  return `<div class="lkp">${esc(d.path || path)}</div><div class="lki${d.count > 1 ? " many" : ""}">${pics}</div>` +
    (d.kept ? (d.question ? `<h4 class="wh">Workeren spurgte</h4><div class="lkt">${esc(d.question)}</div>` : "") +
        `<h4 class="wh">${esc(d.model || "Billedmodellen")} svarede</h4><div class="lkt">${esc(d.answer || "(tomt svar)")}</div>`
      : `<div class="lkn">Det er filen, som den ser ud nu (ændret kl. ${hhmm(d.at)}). Linjen er fra før, siden begyndte at gemme det, billedmodellen så.</div>`);
}
async function lookOpen(id, path){
  openG("look", "👁 Billede til workeren", `<div class="lkn">Henter …</div>`);
  let html;
  try {
    const r = await fetch(`/api/look?id=${id}&path=${encodeURIComponent(path)}`, {cache: "no-store"});
    html = r.ok ? lookHtml(await r.json(), id, path) : r.status === 404 ? `<div class="lkp">${esc(path)}</div><div class="lkn">Billedet findes ikke mere.</div>` : `<div class="lkn">Fejl: ${r.status}</div>`;
  } catch (e) { html = `<div class="lkn">Fejl: ${esc(e.message)}</div>`; }
  if (gKind === "look") { $("#gbody").innerHTML = html; $("#gbody").scrollTop = 0; }
}
// ---------------------------------------------------------------- ⏸ stop menu
function stopMenu(s, refresh){
  const sp = s.stop || {}, cur = s.pause_pending ? "task" : sp.mode || "";
  const at = sp.at || localStorage.getItem("orchStopAt") || "07:00";
  if (refresh) { const t = document.activeElement; if (t && t.id === "stat") return; }
  const o = (k, ic, b, sub, extra) => `<button class="gopt${cur === k ? " on" : ""}" data-m="${k}"><span class="gi">${ic}</span><span style="flex:1;min-width:0"><b>${b}</b><small>${sub}</small>${extra || ""}</span></button>`;
  const h = (s.running ? o("task", "⏹", "Efter denne opgave", "Stopper pænt, når den opgave der kører nu er færdig") +
      o("milestone", "🏁", "Efter denne milepæl", "Gør milepælen færdig (opgaver, review og dokumentation) og stopper så, i stedet for at spørge om den næste") +
      o("time", "🕖", cur === "time" ? `Kl. ${esc(sp.at || "")}` : "På et bestemt tidspunkt",
        "Starter ingen ny opgave efter tidspunktet. Den opgave, der kører, gøres færdig",
        `<span class="gt"><input type="time" id="stat" value="${esc(at)}"><span class="gnote" style="margin:0">tryk for at sætte</span></span>`) : "") +
    (cur ? o("cancel", "↩️", "Fortryd stop", "Kører videre som normalt") : "") +
    (!s.running ? `<div class="gnote">Orchestratoren kører ikke.</div>` : "");
  if (refresh && $("#gbody").innerHTML.length && gKind === "stop") { /* keep the open menu, only reflect the state */
    $("#gbody").querySelectorAll(".gopt").forEach(b => b.classList.toggle("on", b.dataset.m === cur)); return; }
  openG("stop", "⏸ Hvornår skal den stoppe?", h);
  $("#gbody").querySelectorAll(".gopt").forEach(b => b.onclick = async e => {
    if (e.target.tagName === "INPUT") return;
    const m = b.dataset.m, body = {mode: m};
    if (m === "time") { const v = $("#stat").value; if (!/^\d\d:\d\d$/.test(v)) return toast("Vælg et tidspunkt"); body.at = v; localStorage.setItem("orchStopAt", v); }
    try { await post("/api/stop", body);
      toast({task: "⏸ Stopper efter denne opgave", milestone: "⏸ Stopper efter milepælen", time: `⏸ Starter ingen ny opgave efter kl. ${body.at}`, cancel: "↩️ Stop fortrudt"}[m]);
      closeG(); pollSoon(300); }
    catch (err) { toast("Fejl: " + err.message); }
  });
  const ti = $("#stat"); if (ti) ti.onchange = () => { if (/^\d\d:\d\d$/.test(ti.value)) ti.closest(".gopt").click(); };
}
// ---------------------------------------------------------------- ↺ start the milestone over
$("#plan").addEventListener("click", e => { const b = e.target.closest("[data-redo]"); if (b) redoMenu(+b.dataset.redo); });
async function redoMenu(num){
  let d;
  try { const r = await fetch("/api/milestone-restart?n=" + num, {cache: "no-store"}); d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
  catch (e) { return toast("Fejl: " + e.message); }
  const run = state && state.running, old = d.removed.length > 0, back = n => `Projektet bliver, som det var før M${d.number} (${cnt(d.files, "fil", "filer")})${n}`;
  const no = "Kan ikke bruges: milepælens startpunkt findes ikke i git";
  openG("redo", old ? `⏪ Rul tilbage til M${d.number}` : `↺ Start M${d.number} forfra`,
    (old ? `<div class="gnote">Filerne kommer tilbage til før M${d.number}, og ${d.removed.length === 1 ? "milepælen efter den" : `de ${d.removed.length} milepæle efter den`} går ud af planen, fordi ${d.removed.length === 1 ? "den bygger" : "de bygger"} på den:<br>${d.removed.map(x => `<b>M${x.number}</b> ${esc(shortTitle(x.title, x.number))}`).join("<br>")}</div>`
      : `<div class="gnote">Alle ${cnt(d.tasks, "opgave", "opgaver")} køres igen fra den første${d.done ? `, også ${d.done === 1 ? "den" : "de " + d.done}, der er færdig${d.done === 1 ? "" : "e"}` : ""}.</div>`) +
    `<div class="gnote">Det gamle arbejde ligger stadig i git.${run ? " <b>Kørslen stoppes med det samme</b> og startes igen." : " Kørslen startes bagefter."}</div>` +
    gOpt("again", "⏪", old ? `Rul tilbage, og kør M${d.number} igen` : "Rul filerne tilbage", d.can_rollback ? back(". Opgaverne i milepælen er de samme") : no, !d.can_rollback) +
    gOpt("replan", "🧠", `Rul tilbage, og planlæg M${d.number} på ny`, d.can_rollback ? back(". Planlæggeren foreslår en ny milepæl, som du godkender. Skriv gerne et 💡 ønske først") : no, !d.can_rollback) +
    (old ? "" : gOpt("keep", "📁", "Behold filerne", "Opgaverne køres igen oven på det, der allerede er lavet")) +
    (d.foreign_count ? `<div class="gnote">⚠ Ruller du tilbage, fjernes også ${cnt(d.foreign_count, "commit", "commits")}, som orchestratoren ikke har lavet:<br>${d.foreign.map(esc).join("<br>")}${d.foreign_count > d.foreign.length ? "<br>…" : ""}</div>` : "") +
    (d.dirty ? `<div class="gnote">Der er ændringer, som ikke er committet. Ved tilbagerulning gemmes de med git stash.</div>` : ""));
  armGopts(b => b.dataset.r === "keep" ? "⚠ Tryk igen for at starte forfra" : "⚠ Tryk igen for at rulle tilbage", async (b, label) => {
    const k = b.dataset.r;
    label.textContent = k === "keep" ? "Starter forfra …" : "Ruller tilbage …";
    try {
      const r = await post("/api/milestone-restart", {number: d.number, newest: d.newest, rollback: k !== "keep", replan: k === "replan"});
      closeG(); if (r.started) startClicked = Date.now();
      pSel = null;
      toast((k === "replan" ? `⏪ Rullet tilbage til før M${r.number}` : `↺ M${r.number} er nulstillet`) + (r.started ? ". Kørslen starter i et nyt vindue på pc'en" : `. ${r.busy} kører, så tryk ▶ Start, når den er færdig`));
    } catch (e) { closeG(); toast("Fejl: " + e.message); }
    pollSoon(800);
  });
}
// ---------------------------------------------------------------- ✏️ change the goal, or add to it
$("#plan").addEventListener("click", e => { if (e.target.closest("[data-goal]")) goalEdit(); });
let goalDraft = null;   // {pid, sig, text}: not saved yet, kept when the sheet is closed by accident
async function goalEdit(){
  if (state.running) return toast("Målet kan rettes, når projektet er stoppet. Skriv et 💡 ønske, hvis noget skal med nu");
  const pid = state.pid;
  let d; try { const r = await fetch("/api/goal", {cache: "no-store"}); d = await r.json(); if (!r.ok) throw new Error(d.error || r.status); }
  catch (e) { return toast("Fejl: " + e.message); }
  const draft = goalDraft && goalDraft.pid === pid && goalDraft.text.trim() !== d.goal.trim() ? goalDraft : null, sig = draft ? draft.sig : d.sig;
  openG("goal", "✏️ Projektets mål", `<div class="gnote">${(state.milestones || []).length ? "Rettelsen gælder fra den næste milepæl, der bliver planlagt. Milepæle, der allerede er i planen, ændres ikke."
      : "Planlæggeren læser målet, når du trykker ▶ Start."} Nye punkter kan du skrive nederst.</div>` +
    (draft ? `<div class="gnote">📝 Dette er din rettelse fra før. Den er ikke gemt endnu.${sig !== d.sig ? " <b>Målet er ændret et andet sted siden.</b> Kopiér din tekst, og tryk Fortryd for at se det nye." : ""}</div>` : "") +
    `<textarea id="goalt" maxlength="${+d.max}"></textarea><div class="wbtns" style="margin-top:8px"><button class="gbtn" id="goalx">Fortryd</button><button class="pri gbtn" id="goals">Gem målet</button></div>`);
  const ta = $("#goalt"), save = $("#goals");
  const chk = () => { const t = ta.value.trim(); save.disabled = !t || t === d.goal.trim(); };
  ta.value = draft ? draft.text : d.goal; chk();
  ta.addEventListener("input", () => { goalDraft = {pid, sig, text: ta.value}; chk(); });
  $("#goalx").onclick = () => { goalDraft = null; closeG(); };
  save.onclick = async () => {
    save.disabled = true;
    try {
      const r = await post("/api/goal", {text: ta.value, sig});
      goalDraft = null; closeG(); toast("🎯 Målet er gemt");
      if (state && state.pid === pid) { state.goal = planPart.goal = r.goal; renderPlan(state); }
    } catch (e) { toast("Ikke gemt: " + e.message); chk(); }
  };
}
// ---------------------------------------------------------------- 🗑 take a task out of the plan
$("#plan").addEventListener("click", e => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  const id = b.dataset.del;
  openG("deltask", `🗑 Slet opgaven`, `<div class="gnote"><b>${esc(b.dataset.title)}</b></div>` +
    gOpt("1", "🗑", "Slet opgaven fra planen", state && state.running ? "Den fjernes, før workeren går i gang med næste opgave" : "Den bliver ikke lavet") +
    `<div class="gnote">Bygger en senere opgave eller milepælens samlede test på den, kan den fejle bagefter.</div>`);
  armGopts(() => "⚠ Tryk igen for at slette", async () => {
    try { const r = await post("/api/task-delete", {id}); toast(r.later ? "🗑 Opgaven slettes, før næste opgave går i gang" : "🗑 Opgaven er slettet"); pSel = null; }
    catch (err) { toast("Fejl: " + err.message); }
    closeG(); pollSoon(300);
  });
});
// ---------------------------------------------------------------- 📝 tips to the worker
$("#tipb").onclick = () => { if (!state) return;
  openG("tip", "📝 Tip og besked til workeren", `<div class="ptipbox"><input id="ptipq" maxlength="1000"><button class="gbtn" id="ptipask"></button><div class="gnote" id="ptipn"></div><div id="ptip"></div></div>` +
    `<div class="ptipbox" id="causebox" hidden><button class="gbtn" id="causeb">🔎 Find årsagen</button><div class="gnote" id="causen">Claude læser projektets filer, skærmbilleder og alle testkørsler og finder ud af, hvorfor testen fejler. Den kan ikke ændre noget, og du læser svaret, før det sendes. Det tager nogle minutter og er et større kald på dit abonnement.</div><div id="cause"></div></div><textarea id="tipt" maxlength="1500" placeholder="Fx: Brug den eksisterende Gem-Log i stedet for at skrive en ny"></textarea>` +
    `<div class="gnote">Workeren får beskeden i sit næste modelkald (mens den arbejder) og i alle senere forsøg på opgaven. ` +
    `Din besked går forud for opgaven. Følger workeren den ikke, får du det at vide. ` +
    `Kører der ingen opgave, får den næste opgave beskeden.</div><button class="pri gbtn" id="tips">Send til workeren</button><div id="tipl"></div>`);
  tipList(state);
  ptipRender(state); causeRender(state);
  $("#causeb").onclick = () => causePost({question: $("#ptipq").value.trim()}, "🔎 Claude leder efter årsagen. Du kan lukke vinduet imens");
  $("#ptipask").onclick = async () => {
    $("#ptipask").disabled = true;
    // Hide the previous tip right away, so it can never be sent by mistake while the new one is on its way.
    const chk = ptipTask(state);
    if (state) { state.planner_tip = {status: "working", check: chk, planner: (state.run && state.run.planner) || ""}; ptipRender(state); }
    try { const r = await post("/api/planner_tip", {question: $("#ptipq").value.trim()}); state.planner_tip = r.planner_tip; ptipRender(state); toast(chk ? "💡 Planlæggeren ser på workeren og sender kun et tip, hvis der er brug for det" : "💡 Planlæggeren arbejder på et tip og sender det selv til workeren"); }
    catch (e) { toast("Fejl: " + e.message); }
    $("#ptipask").disabled = false;
  };
  $("#tips").onclick = async () => {
    const t = $("#tipt").value.trim(); if (!t) return $("#tipt").focus();
    $("#tips").disabled = true;
    try { const r = await post("/api/tip", {text: t}); $("#tipt").value = ""; if (state) { state.tips = r.tips; tipList(state); } toast("📝 Sendt – workeren får den i næste modelkald"); }
    catch (e) { toast("Fejl: " + e.message); }
    $("#tips").disabled = false;
  };
};
function tipList(s){
  const e = $("#tipl"); if (!e) return;
  const lst = (s.tips || []).slice().reverse();
  e.innerHTML = lst.length ? `<h4>Sendte beskeder</h4>` + lst.map(t => {
    const st = t.refused ? [`✋ workeren følger den ikke${t.task ? " · " + esc(t.task) : ""}: ${esc(t.refused)}`, "no"] : t.task_done ? [t.seen ? `✓ ${esc(t.task || "")} er færdig` : `⚠ ${esc(t.task || "")} er færdig: aldrig givet til workeren`, ""] : t.seen ? [`👁 givet til modellen${t.task ? " · " + esc(t.task) : ""} kl. ${hhmm(t.seen)}`, "seen"]
      : [`⏳ venter${t.task ? " · " + esc(t.task) : " på næste opgave"}`, "wait"];
    return `<div class="tipr"><span class="tx3">${esc(t.text)}<span class="ts ${st[1]}">${st[0]} · skrevet ${t.by === "claude" ? "af Claude " : t.by === "planner" ? "af planlæggeren " : ""}kl. ${hhmm(t.at)}</span></span>` +
      (!t.seen ? `<button data-rm="${esc(t.id)}">${t.task_done ? "Fjern" : "Fortryd"}</button>` : "") + `</div>`; }).join("") : "";
  e.querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => {
    try { const r = await post("/api/tip", {remove: b.dataset.rm}); state.tips = r.tips; tipList(state); } catch (err) { toast("Fejl: " + err.message); } });
}
// The planner's tip (PLANNER_TIP.json), shown in the tip sheet while it works and after it answers.
const ptipTask = s => { const t = s && s.running && curTask(s); return t && t.started ? t.id : null; };   // the task the worker is on now
const PTIP_VERDICT = {on_track: "✅ På rette kurs", stuck: "🧩 Sidder fast", looping: "🔁 Kører i ring", off_course: "↪ På vildspor"};
function ptipRender(s){
  const e = $("#ptip"); if (!e) return;
  const t = s.planner_tip, on = ptipTask(s), put = (q, k, v) => { const x = $(q); if (x && x[k] !== v) x[k] = v; };
  put("#ptipask", "textContent", on ? "💡 Bed planlæggeren tjekke workeren" : "💡 Bed planlæggeren om et tip");
  put("#ptipq", "placeholder", on ? "Valgfrit spørgsmål til planlæggeren" : "Valgfrit spørgsmål til planlæggeren (ellers får du det vigtigste tip)");
  put("#ptipn", "textContent", on ? "Planlæggeren ser, hvad workeren laver lige nu, og om den kører i ring eller er på vildspor. Er den på rette kurs, får den intet tip. Ellers bliver tippet sendt med det samme."
    : "Er tippet til workeren, bliver det sendt til den med det samme.");
  if (!t) { e.innerHTML = ""; if ($("#ptipask")) $("#ptipask").hidden = false; return; }
  const who = {claude: "Claude", deepseek: "DeepSeek", local: "Den lokale planlægger", nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go"}[t.planner] || "Planlæggeren";
  if ($("#ptipask")) $("#ptipask").hidden = t.status === "working";
  if (t.status === "working") {
    const w = t.waited || 0, slow = w >= 20 ? (t.planner === "local" ? " Den lokale model svarer på én ting ad gangen, så tippet kan stå i kø bag workeren, planlæggeren eller et andet program på pc'en. Det kan tage flere minutter." : w >= 90 ? " Det tager længere tid end normalt." : "") : "";
    e.innerHTML = `<div class="gnote">⏳ ${esc(who)} ${t.check ? "ser på, hvad workeren laver i " + esc(t.check) : "arbejder på et tip"}${w >= 5 ? ` · ventet ${w < 60 ? w + " s" : Math.floor(w / 60) + " min " + w % 60 + " s"}` : " …"}.${slow}</div><button class="gbtn" id="ptipstop">⏹ Stop tippet</button>`;
    $("#ptipstop").onclick = async () => {
      $("#ptipstop").disabled = true;
      try { const r = await post("/api/planner_tip", {stop: true}); state.planner_tip = r.planner_tip; ptipRender(state); toast(r.planner_tip ? "Tippet nåede at blive færdigt" : "⏹ Tippet er stoppet"); }
      catch (err) { toast("Fejl: " + err.message); const b = $("#ptipstop"); if (b) b.disabled = false; }
    };
    return;
  }
  if (t.status === "error") { e.innerHTML = `<div class="gnote">⚠ ${esc(who)} kunne ikke ${t.check ? "tjekke workeren" : "give et tip"}: ${esc(t.error || "")}</div>`; return; }
  const msg = (t.worker_message || t.tip || "").trim();
  const head = (PTIP_VERDICT[t.verdict] ? `<div class="gnote"><b>${PTIP_VERDICT[t.verdict]}</b>${t.check ? " · " + esc(t.check) : ""}${t.at ? " · kl. " + hhmm(t.at) : ""}</div>` : "") + `<div class="tipr"><span class="tx3"><b>${esc(t.tip || "")}</b><span class="ts">${esc(t.why || "")}</span></span></div>`;
  if (t.sent) { e.innerHTML = head + `<div class="ptipmsg"><span class="ptiplbl">${t.delivered ? "✓ Givet til workeren:" : "⏳ Lagt i kø til workeren (se Sendte beskeder nedenfor):"}</span>${esc(msg)}</div>`; return; }
  if (t.kept === "stuck") { e.innerHTML = head + `<div class="gnote">Den samme del af testen bliver ved med at fejle. Workeren har ikke fået et tip, for planlæggeren har ikke set i alle filerne. Tryk <b>🔎 Find årsagen</b>, så gør Claude det.</div>`; return; }
  if (t.kept === "on_track") { e.innerHTML = head + `<div class="gnote">Workeren har ikke fået et tip, for der er ikke brug for det.</div>`; return; }
  const kept = {no_message: "Tippet er til dig og ikke til workeren, så det er ikke sendt.", other_task: "Workeren gik i gang med en anden opgave imens, så tippet er ikke sendt."}[t.kept];
  e.innerHTML = head + (kept ? `<div class="gnote">${kept}</div>` : "") +
    (msg && msg !== (t.tip || "").trim() ? `<div class="ptipmsg"><span class="ptiplbl">📨 Sendes til workeren:</span>${esc(msg)}</div>` : "") +
    `<div class="ptipbtns"><button class="pri gbtn" id="ptipsend">📨 Send planlæggerens tip til workeren</button>` +
    `<button class="gbtn" id="ptipuse">✏️ Rediger først</button></div>`;
  $("#ptipsend").onclick = async () => {
    if (!msg) return;
    $("#ptipsend").disabled = true;
    try { const r = await post("/api/tip", {text: msg, from_planner: true});
      if (state) { state.tips = r.tips; if ("planner_tip" in r) state.planner_tip = r.planner_tip; }
      tipList(state); ptipRender(state); toast("📝 Tippet er sendt – workeren får det i næste modelkald"); }
    catch (err) { toast("Fejl: " + err.message); const b = $("#ptipsend"); if (b) b.disabled = false; }
  };
  $("#ptipuse").onclick = () => { $("#tipt").value = msg; $("#tipt").focus(); toast("✏️ Lagt i beskedfeltet – tjek og tryk Send til workeren"); };
}
// 🔎 Find årsagen (CAUSE.json). The answer is drawn only when it changes, so the message can be edited while the page polls.
let causeWas = "";
async function causePost(body, msg){
  const b = [...document.querySelectorAll("#causebox button")]; b.forEach(x => x.disabled = true);
  try { const r = await post("/api/find_cause", body); if (state) { state.cause = r.cause; state.tips = r.tips; tipList(state); } toast(msg); }
  catch (e) { toast("Fejl: " + e.message); }
  b.forEach(x => x.disabled = false); if (state) causeRender(state);
}
function causeRender(s){
  const c = s.cause, on = ptipTask(s), st = c ? c.id + c.status : "";
  if (c && causeWas === c.id + "working" && c.status !== "working" && !$("#cause")) toast(c.status === "done" ? "🔎 Claude er færdig med at lede. Tryk Tip for at se svaret" : "🔎 Claude kunne ikke finde årsagen. Tryk Tip for at se hvorfor");
  causeWas = st;
  const e = $("#cause"); if (!e) return;
  const mine = c && (c.task === on || c.status === "working"), busy = mine && c.status === "working";
  $("#causebox").hidden = !on && !mine;
  $("#causeb").hidden = busy; $("#causen").hidden = !!mine;
  $("#causeb").textContent = mine ? "🔎 Find årsagen igen" : "🔎 Find årsagen";
  $("#causeb").className = "gbtn" + (!mine && s.planner_tip && s.planner_tip.kept === "stuck" ? " pri" : "");
  const sig = !mine ? "" : busy ? st + c.waited + (c.step || "") : st + c.sent + c.delivered;
  if (e.dataset.sig === sig) return;
  e.dataset.sig = sig;
  if (!mine) { e.innerHTML = ""; return; }
  if (busy) {
    const w = c.waited || 0;
    e.innerHTML = `<div class="gnote">⏳ Claude leder efter årsagen i ${esc(c.task)} · ${w < 60 ? w + " s" : Math.floor(w / 60) + " min " + w % 60 + " s"}${c.step ? `<br>${esc(c.step)} · ${cnt(c.steps, "skridt", "skridt")}` : ""}</div><button class="gbtn" id="causestop">⏹ Stop</button>`;
    $("#causestop").onclick = () => causePost({stop: true}, "⏹ Stoppet");
    return;
  }
  if (c.status === "error") { e.innerHTML = `<div class="gnote">⚠ Claude kunne ikke finde årsagen: ${esc(c.error || "")}</div>`; return; }
  const sure = {"høj": "Claude er ret sikker", middel: "Claude er nogenlunde sikker", lav: "Claude er usikker"}[c.confidence] || "";
  e.innerHTML = `<div class="gnote"><b>${c.found ? "🎯 Sandsynlig årsag" : "❔ Årsagen er ikke fundet"}</b> · ${esc(c.task)} · kl. ${hhmm(c.at)}${c.found && sure ? " · " + sure : ""}${c.auto ? ` · startet af sig selv efter ${c.auto} ens fejl` : ""}</div>` +
    `<div class="tipr"><span class="tx3">${esc(c.cause)}${(c.evidence || []).length ? `<ul>${c.evidence.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}</span></div>` +
    `<div class="gnote">Claude har læst filerne, men ikke kørt noget.${c.tokens ? ` Brugte ${c.tokens.toLocaleString("da-DK")} tokens, mest genlæsning.` : ""}</div>` +
    (c.sent ? "" : c.kept === "unsure" ? `<div class="gnote">⚠ Ikke sendt til workeren, for Claude er ikke sikker nok. Læs det, og send det selv, hvis det lyder rigtigt.</div>`
      : c.kept === "changed" ? `<div class="gnote">Ikke sendt til workeren, for testen fejler ikke længere på samme måde.</div>` : "") +
    (c.sent ? `<div class="ptipmsg"><span class="ptiplbl">${c.delivered ? "✓ Givet til workeren" : "⏳ Lagt i kø til workeren"}${c.auto && !c.kept ? " af sig selv som et råd" : ""}:</span>${esc(c.worker_message)}</div>`
      : c.worker_message ? `<div class="ptipmsg"><span class="ptiplbl">Besked til workeren. Ret den, hvis du vil:</span><textarea id="causet" maxlength="1500">${esc(c.worker_message)}</textarea></div><button class="pri gbtn" id="causes">📨 Send til workeren</button>` : "");
  if ($("#causes")) $("#causes").onclick = () => { const t = $("#causet").value.trim(); if (t) causePost({id: c.id, send: t}, "📝 Sendt – workeren får den i næste modelkald"); };
}
// ---------------------------------------------------------------- 💡 feature wishes for the planner
let wishEdit = null;   // id of the wish being changed
let wishWas = "";      // status of the planner's proposal at the last poll
$("#wishb").onclick = () => { if (!state) return;
  wishEdit = null;
  openG("wish", "💡 Ønsk en ny funktion", `<textarea id="wisht" maxlength="2000" placeholder="Fx: Mulighed for at udskrive loggen som PDF, eller en indstilling i ⚙ for hvor ofte data hentes"></textarea>` +
    `<div class="gnote">Planlæggeren tager ønsket med, når den planlægger næste milepæl, og laver opgaver med kode, test og ` +
    `dokumentation til det. Du godkender milepælen som altid. Planlagte ønsker skrives ind i projektets mål, så de bliver ved med at virke.</div>` +
    `<div class="wbtns"><button class="gbtn ask" id="wisha" title="Planlæggeren skriver ønsket om til en præcis bestilling, som du kan rette, før den sendes">✨ Gør ønsket mere præcist</button>` +
    `<button class="pri gbtn" id="wishs">Send ønsket</button></div><div id="wishd"></div><div id="wishl"></div>`);
  wishList(state); wishDraft(state);
  $("#wisha").onclick = async () => {
    const t = $("#wisht").value.trim(); if (!t) return $("#wisht").focus();
    $("#wisha").disabled = true;
    try { const r = await post("/api/wish_draft", {text: t, id: wishEdit || ""}); state.wish_draft = r.wish_draft; wishWas = "working"; }
    catch (e) { toast("Fejl: " + e.message); }
    $("#wisha").disabled = false; wishDraft(state);
  };
  $("#wishs").onclick = async () => {
    const t = $("#wisht").value.trim(); if (!t) return $("#wisht").focus();
    $("#wishs").disabled = true;
    try { const r = await post("/api/wish", wishEdit ? {action: "edit", id: wishEdit, text: t} : {text: t});
      $("#wisht").value = ""; $("#wisht").style.height = ""; state.wishes = r.wishes; toast(wishEdit ? "💡 Ønsket er rettet" : "💡 Sendt – kommer med i næste milepæl");
      wishEdit = null; $("#wishs").textContent = "Send ønsket"; wishList(state);
      if (state.wish_draft) wishDrop(); }
    catch (e) { toast("Fejl: " + e.message); }
    $("#wishs").disabled = false;
  };
};
async function wishDrop(){   // the proposal is used or not wanted
  try { await post("/api/wish_draft", {drop: true}); if (state) { state.wish_draft = null; wishWas = ""; wishDraft(state); } }
  catch (e) { toast("Fejl: " + e.message); }
}
// The planner's precise version of the wish (WISHES_DRAFT.json). Drawn only when it changes, so text can be selected.
function wishDraft(s){
  const e = $("#wishd"); if (!e) return;
  const d = s.wish_draft, sig = d ? d.id + d.status : "";
  const a = $("#wisha"), busy = !!d && d.status === "working"; a.disabled = busy;
  if (e.dataset.sig === sig) return;
  e.dataset.sig = sig;
  if (!d) { e.innerHTML = ""; return; }
  const who = {claude: "Claude", deepseek: "DeepSeek", local: "Den lokale planlægger", nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go"}[d.planner] || "Planlæggeren";
  if (busy) { e.innerHTML = `<div class="gnote">⏳ ${esc(who)} gør ønsket mere præcist … Du kan lukke vinduet imens.</div>`; return; }
  if (d.status === "error") { e.innerHTML = `<div class="gnote">⚠ ${esc(who)} kunne ikke hjælpe: ${esc(d.error || "")}. Dit ønske er ikke sendt.</div>`; return; }
  const list = (h, l, c) => (l || []).length ? `<h6${c}>${h}</h6><ul>${l.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
  e.innerHTML = `<div class="wd"><h5>✨ Forslag fra ${esc(who)}</h5><p>${esc(d.wish || "")}</p>` + list("Det har den selv valgt", d.assumptions, "") +
    list("Det bør du tage stilling til", d.questions, ' class="q"') +
    `<div class="wdb"><button class="pri" id="wdu">Brug forslaget</button><button id="wdx">Kassér</button></div></div>`;
  $("#wdu").onclick = () => {   // into the text field, so it can be changed before it is sent
    const old = (state.wishes || []).find(w => w.id === d.wish_id && (w.status === "waiting" || w.status === "deferred"));
    wishEdit = old ? old.id : null; $("#wishs").textContent = old ? "Gem rettelsen" : "Send ønsket";
    $("#wisht").value = d.wish; $("#wisht").style.height = "auto"; $("#wisht").style.height = Math.min(340, $("#wisht").scrollHeight + 4) + "px";
    $("#wisht").focus(); $("#wisht").scrollIntoView({block: "center"});
    toast((d.questions || []).length ? "Skriv dine svar ind i teksten, og send den" : "Ret teksten, hvis du vil, og send den");
  };
  $("#wdx").onclick = wishDrop;
}
function wishList(s, clicked){
  const e = $("#wishl"); if (!e) return;
  // The poll must not redraw a button that is being clicked. After the click it has to: on a PC the button keeps the focus.
  if (!clicked && document.activeElement && e.contains(document.activeElement)) return;
  const lst = (s.wishes || []).slice().reverse(), ord = {waiting: 0, deferred: 1, planned: 2, done: 3};
  lst.sort((a, b) => (ord[a.status] ?? 4) - (ord[b.status] ?? 4));
  const label = x => x.status === "planned" ? [`📋 planlagt i ${esc(x.milestone || "")}`, "plan"]
    : x.status === "done" ? [`✅ færdig i ${esc(x.milestone || "")}${x.done_at ? " · " + hhmm(x.done_at) : ""}`, "done"]
    : x.status === "deferred" ? [`❔ udsat: ${esc(x.note || "")}`, "def"] : [x.note ? `⏳ venter, ${esc(x.note)}` : "⏳ venter på næste planlægning", "wait"];
  e.innerHTML = lst.length ? `<h4 class="wh">Dine ønsker</h4>` + lst.map(x => { const [t, c] = label(x);
    const can = x.status === "waiting" || x.status === "deferred";
    return `<div class="tipr wishr"><span class="tx3">${esc(x.text)}<span class="ts ${c}">${t} · skrevet ${hhmm(x.at)}</span></span>` +
      (can || x.status === "done" ? `<span class="wb">` + (can ? `<button data-we="${esc(x.id)}">Ret</button>` : "") +
        (x.status === "deferred" ? `<button data-wr="${esc(x.id)}">Prøv igen</button>` : "") +
        `<button data-wd="${esc(x.id)}">${x.status === "done" ? "Fjern" : "Slet"}</button></span>` : "") + `</div>`; }).join("") : "";
  const act = async (body, msg) => { try { const r = await post("/api/wish", body); state.wishes = r.wishes; toast(msg); } catch (err) { toast("Fejl: " + err.message); } wishList(state, true); };
  e.querySelectorAll("[data-wd]").forEach(b => b.onclick = () => act({action: "remove", id: b.dataset.wd}, "Ønsket er fjernet"));
  e.querySelectorAll("[data-wr]").forEach(b => b.onclick = () => act({action: "retry", id: b.dataset.wr}, "💡 Ønsket kommer med igen ved næste planlægning"));
  e.querySelectorAll("[data-we]").forEach(b => b.onclick = () => { const x = (s.wishes || []).find(w => w.id === b.dataset.we); if (!x) return;
    wishEdit = x.id; $("#wisht").value = x.text; $("#wishs").textContent = "Gem rettelsen"; $("#wisht").focus(); });
}
// ---------------------------------------------------------------- 🌅 morning card
async function loadReport(){
  const seen = +localStorage.getItem("orchRepSeen") || 0, now = Date.now() / 1000;
  if (now - seen < 6 * 3600) return;
  let r; try { r = await (await fetch(`/api/report?since=${seen || now - 14 * 3600}`, {cache: "no-store"})).json(); } catch (e) { return; }
  if (!r || !r.projects || !r.projects.length) return;
  const t = r.total, c = [];
  if (t.passed) c.push(`<span class="ok">✅ ${t.passed} bestået</span>`);
  if (t.failed + t.skipped) c.push(`<span class="bad">❌ ${t.failed + t.skipped} fejlet/sprunget over</span>`);
  if (t.milestones) c.push(`<span class="ok">🏁 ${t.milestones} milepæl${t.milestones > 1 ? "e" : ""}</span>`);
  if (t.attempts) c.push(`<span>🔁 ${t.attempts} forsøg</span>`);
  if (t.usd) c.push(`<span>💰 $${t.usd.toFixed(2)}</span>`);
  if (t.waiting) c.push(`<span class="ask">❓ venter på dig</span>`);
  const ps = r.projects.map(p => `<div class="rp"><b>${esc(p.name)}${p.running ? " · kører" : ""}${p.now ? ` <span style="font-weight:400;color:var(--dim)">${esc(p.now)}</span>` : ""}</b>` +
    p.milestones.map(m => `<div>🏁 M${m.number} ${esc(m.title)}</div>`).join("") +
    (p.passed.length ? `<div>✅ ${p.passed.map(x => esc(String(x.id).replace(/^M\d+\./, ""))).join(", ")}</div>` : "") +
    p.failed.map(x => `<div>${x.status === "skipped" ? "⏭" : "❌"} ${esc(x.id)} ${esc(x.title)}</div>` + (x.why ? `<div class="why">${esc(x.why.trim().split("\n").pop().slice(0, 160))}</div>` : "")).join("") +
    p.errors.slice(-2).map(x => `<div>⚠️ ${esc(x)}</div>`).join("") +
    (p.question ? `<div>❓ ${esc(p.question)}</div>` : "") + `</div>`).join("");
  const e = $("#rep");
  e.innerHTML = `<div class="rh"><span>🌅</span><b>Siden kl. ${hhmm(r.since)}</b><button id="repmore" class="rmore" title="Vis detaljer">▾</button><button id="repx" title="Luk">✕</button></div><div class="rc">${c.join("")}</div>${ps}`;
  e.classList.add("show", "min");
  $("#repmore").onclick = () => { const m = e.classList.toggle("min"); $("#repmore").textContent = m ? "▾" : "▴"; };
  $("#repx").onclick = () => { localStorage.setItem("orchRepSeen", String(Date.now() / 1000)); e.classList.remove("show"); };
}
async function repSave(rp){
  try { await post("/api/report-prefs", rp); pushMsg = "✓ Gemt"; } catch (e) { pushMsg = "Fejl: " + e.message; }
  renderPush();
}
// ---------------------------------------------------------------- 🧾 task detail
const TD_WIDE = matchMedia("(min-width:1200px)");
let tdSel = null, tdUser = false, tdT = 0, tdKey = "";
function diffFiles(d){
  const line = l => `<span class="${l[0] === "+" ? "da" : l[0] === "-" ? "dd" : l.startsWith("@@") ? "dh" : ""}">${esc(l) || " "}</span>`;
  return d.files.map(f => `<details class="df"><summary><span class="p">${esc(f.path)}</span>` +
    `<span class="n"><span class="da">+${f.add}</span> <span class="dd">−${f.del}</span></span></summary>` +
    (f.binary ? `<pre><span>(binær fil)</span></pre>` : `<pre>${f.text.split("\n").filter(l => !/^(new|deleted) file mode|^similarity|^rename /.test(l)).map(line).join("")}</pre>`) +
    `</details>`).join("") + (d.truncated ? `<div class="gnote">… resten er skåret fra</div>` : "");
}
function tdHtml(d){
  const ST = {done: ["✓ Bestået", "ok"], failed: ["✕ Fejlet", "bad"], skipped: ["⏭ Sprunget over", "bad"], split: ["↳ Delt op i mindre opgaver", ""], pending: ["Venter", ""]};
  const run = !ST[d.status] || (state && state.running && curTask(state) && curTask(state).id === d.id);
  const st = run ? ["▶ I gang", "run"] : ST[d.status] || [d.status, ""];
  const w = tWork(d, run && state ? state.now : 0), c = [];
  if (d.attempts) c.push(`<span>🔁 ${d.attempts} forsøg</span>`);
  if (w) c.push(`<span title="Den tid, workeren har arbejdet">⏱ ${dur(w)}</span>`);
  c.push(d.claude ? `<span>🟠 ${esc(niceModel(d.claude))}</span>` : d.cloud ? `<span>☁ sky${d.escalated ? " (eskaleret)" : ""}</span>` : `<span>🖥 lokal</span>`);
  if (+d.usd) c.push(`<span>💰 $${(+d.usd).toFixed(3)}</span>`);
  const sec = (t, body, sub) => body ? `<section class="tds"><h4>${t}${sub ? `<small>${sub}</small>` : ""}</h4>${body}</section>` : "";
  const res = tResult(d.result), imp = d.notes.filter(sevBad), rest = d.notes.filter(x => !sevBad(x));
  return `<div class="tdh"><span class="tid2">${esc(d.id)}</span><b>${esc(d.title)}</b></div>` +
    `<div class="gnote" style="margin:3px 0 0">M${esc(String(d.milestone))} · ${esc(shortTitle(d.milestone_title, d.milestone))}</div>` +
    `<div class="tdv ${st[1]}"><b>${st[0]}</b><p>${esc(taskLead(d, run, w))}</p><div class="tdc">${c.join("")}</div></div>` + tdSteps(d, run) +
    sec("🎯 Hvad skal opgaven opnå?", d.done_when ? `<div class="ptx sm">${fileText(d.done_when)}</div>` : "") +
    sec("🏁 Workerens svar", res ? `<div class="ptx sm">${fileText(res)}</div>` : "") +
    sec("🔁 Forsøgene", (d.tries || []).length > 1 || +d.fails ? tdTries(d, run) : "") +
    sec("🧪 Hvad sagde testen?", tdPoints(d)) +
    sec("🔎 Fund fra reviewet", (imp.length ? pNotes(imp) : "") + (rest.length ? tdFold("notes", cnt(rest.length, "mindre fund", "mindre fund"), "", pNotes(rest), false) : "")) +
    sec("🛠 Tekniske detaljer", tdSecs(d, run));
}
const sevBad = x => ["critical", "major", "important"].includes(x.sev);
function tdLast(d){   // the last attempt whose test has been run
  return [...(d.tries || [])].reverse().find(x => x.n != null && x.state !== "full") || null;
}
function tdSteps(d, run){   // what has passed and what has not, a line for each step
  const row = (cls, name, txt) => `<div class="tst ${cls}"><i>${{ok: "✓", bad: "✕", warn: "!", now: "▶"}[cls] || "–"}</i><b>${name}</b><span>${txt}</span></div>`;
  const l = tdLast(d), f = d.commit ? d.commit.files : [], imp = d.notes.filter(sevBad).length, mi = d.notes.length - imp, g = (d.guard || []).slice(-1)[0], over = d.status === "done" && !run;
  if (!l && !d.commit && !run) return "";
  const live = run && !(l && l === d.tries[d.tries.length - 1]), when = l && l.t1 ? ` kl. ${hhmm(l.t1)}` : "", no = l && l.n && (live || d.tries.length > 1) ? ` i forsøg ${l.n}` : "";
  const why = l && l.points && l.points.bad.length ? `: <em>${fileText(l.points.bad[0].slice(0, 160))}</em>` : "";
  let h = live ? row("now", "Lige nu", `workeren er i gang${+d.attempts ? ` med forsøg ${d.attempts}` : ""}`) : "";
  h += l ? row(l.state === "bad" ? "bad" : "ok", "Test", (l.state === "bad" ? "fejlede" : "bestod") + no + when + (l.state === "bad" ? why : "")) : over ? row("ok", "Test", "bestod") : row("", "Test", "ikke kørt endnu");
  h += d.notes.length ? row(imp ? "warn" : "ok", "Review", [imp ? cnt(imp, "vigtigt fund", "vigtige fund") : "", mi ? cnt(mi, "mindre fund", "mindre fund") : ""].filter(Boolean).join(" og ") + (d.tries.length > 1 ? " i alt" : "")) : row("", "Review", "ingen fund noteret");
  if (g) h += row(g.act === "commit" ? "ok" : "warn", "Vagten", `${{commit: "godkendt", retry: "sendt tilbage", quit: "stoppet"}[g.act] || esc(g.act)} ${g.auto ? "af vagten selv" : "af dig"}`);
  h += d.commit ? row("ok", "Gemt", `${cnt(f.length, "fil", "filer")} ændret · <span class="da">+${f.reduce((x, y) => x + y.add, 0)}</span> <span class="dd">−${f.reduce((x, y) => x + y.del, 0)}</span> · <code title="${esc(d.commit.subject)}">${esc(d.commit.hash.slice(0, 7))}</code>`)
    : row(over || run || d.status === "pending" ? "" : "bad", "Gemt", over ? "ingen commit fundet" : run || d.status === "pending" ? "først når testen er bestået" : "intet blev gemt i projektet");
  return `<div class="tsts">${h}</div>`;
}
const tdPt = (l, bad) => l.map(x => `<div class="tpt ${bad ? "bad" : "ok"}"><i>${bad ? "✕" : "✓"}</i><span>${fileText(x)}</span></div>`).join("");
function tdTries(d, run){   // a line for each attempt: how it ended, and why it was not the last one
  const B = {review: "testen bestod, men reviewet sendte arbejdet tilbage", guard: "testen bestod, men vagten sendte arbejdet tilbage", empty: "testen bestod, men ingen filer var ændret", circled: "testen bestod, men workeren gik i ring og blev stoppet, før den var færdig"};
  return d.tries.map(x => {
    const now = x.state === "now", [cls, txt] = x.state === "ok" ? ["ok", "testen bestod"] : x.state === "bad" ? ["bad", "testen fejlede"] : x.state === "back" ? ["warn", B[x.back] || "testen bestod, men arbejdet blev sendt tilbage"]
      : x.state === "full" ? ["warn", "et svar blev for langt og skåret over, før noget var gemt. Testen blev ikke kørt"]
      : now && run ? ["now", "i gang"] : ["", "afbrudt, tæller ikke med"];
    const end = x.t1 != null ? x.t1 : now && run && state ? state.now : null, got = d.notes.filter(n => sevBad(n) && n.attempt != null && n.attempt === x.n);
    return `<div class="ttr ${cls}"><div><b>${x.n != null ? "Forsøg " + x.n : now && run ? "Forsøg " + d.attempts : "Forsøg"}</b> ${txt}<small>${x.claude ? "🟠" : x.cloud ? "☁" : "🖥"} kl. ${hhmm(x.t0)}${end != null ? " · " + dur(end - x.t0) : ""}</small></div>` +
      (x.state === "bad" && x.points ? tdPt(x.points.bad.slice(0, 3), true) : "") + (x.back === "review" ? got.map(n => `<div class="tpt warn"><i>!</i><span>${esc(firstSentence(n.problem, 200))}</span></div>`).join("") : "") + `</div>`;
  }).join("");
}
function tdPoints(d){   // the lines of the last test run that say what passed and what failed
  const l = tdLast(d), p = l && l.points; if (!p || !(p.ok.length + p.bad.length)) return "";
  return tdPt(p.bad, true) + tdPt(p.ok, false);
}
const tdFold = (key, title, sub, body, open) => `<details class="tdd" data-k="${key}"${open ? " open" : ""}><summary>${title}${sub ? ` <span class="st">${sub}</span>` : ""}</summary><div class="in">${body}</div></details>`;
function tdSecs(d, run){   // folded: the diff, the whole test output, the guard and the test command
  let h = "";
  if (d.commit && d.commit.files.length) {
    const a = d.commit.files.reduce((x, f) => x + f.add, 0), r = d.commit.files.reduce((x, f) => x + f.del, 0);
    h += tdFold("diff", "🧾 Ændringer", `${d.commit.files.length} fil${d.commit.files.length === 1 ? "" : "er"} · <span class="da">+${a}</span> <span class="dd">−${r}</span>`, diffFiles(d.commit), false);
  } else h += `<div class="gnote">🧾 ${run ? "Ingen commit endnu: opgaven er i gang." : "Ingen commit for denne opgave."}</div>`;
  if (d.test) h += tdFold("test", "🧪 Hele testens output", `forsøg ${d.test.attempt} · kl. ${hhmm(d.test.time)}`,
    `<pre class="tout">${d.test.cut ? "…\n" : ""}${fileText(d.test.text.trim() || "(intet output)")}</pre>`, false);
  if ((d.guard || []).length) h += tdFold("guard", "🛡 Vagten", d.guard.every(g => g.auto) ? "afgjort uden dig" : "", d.guard.map(g => {
    const act = {commit: "Godkendt", retry: "Sendt tilbage", quit: "Stoppet"}[g.act] || g.act;
    return `<div class="note"><b>${esc(act)} ${g.auto ? "af vagten selv" : "af dig"} · kl. ${hhmm(g.t)}${g.by ? ` · dommer: ${esc(g.by)} (sikkerhed: ${esc(g.confidence)})` : ""}</b>` +
      `${esc(g.summary || "")}${(g.reasons || []).map(x => `<br>· ${esc(x)}`).join("")}${g.message ? `<i>→ ${esc(g.message)}</i>` : ""}` +
      `<div class="gnote">Vagten reagerede på: ${(g.found || []).map(esc).join(" · ")}</div></div>`; }).join(""), false);
  h += tdFold("goal", "📁 Testkommando og filer", "",
    (d.test_cmd ? `<div class="gnote">Test: <code>${fileText(d.test_cmd)}</code></div>` : "") +
    (d.files_planned.length ? `<div class="gnote">📁 ${d.files_planned.map(p => fileLink(String(p), 0, true)).join(" · ")}</div>` : ""), false);
  return h;
}
async function openTask(id, user){
  tdSel = id; if (user) tdUser = true;
  const wide = TD_WIDE.matches, box = wide ? $("#tdpane") : null;
  let d; try { const r = await fetch(`/api/task?id=${encodeURIComponent(id)}`, {cache: "no-store"}); if (!r.ok) throw new Error(r.status); d = await r.json(); }
  catch (e) { if (!wide) toast("Kunne ikke hente opgaven: " + e.message); return; }
  tdT = Date.now();
  if (wide) {
    const open = new Set([...box.querySelectorAll("details[open]")].map(x => x.dataset.k || ""));
    const keep = box.dataset.id === id, top = box.scrollTop;
    box.innerHTML = tdHtml(d); box.dataset.id = id;
    if (keep) { box.querySelectorAll("details").forEach(x => { if (x.dataset.k) x.open = open.has(x.dataset.k); }); box.scrollTop = top; }
    tdFit();
  } else openG("task", `🧾 ${d.id}`, tdHtml(d));
}
function tdFit(){   // desktop: the task box is as tall as the visible log area and scrolls inside itself
  const b = $("#tdpane"), p = $("#p-log"); if (!b || !p || !TD_WIDE.matches) return;
  const h = (p.clientHeight - 22) + "px"; b.style.height = h; b.style.maxHeight = h;
  const z = p.querySelector(".dkz"); if (z) z.style.height = h;
}
addEventListener("resize", tdFit);
function tdAuto(s){   // desktop: show the running task (or the last one) until the user picks another
  if (!TD_WIDE.matches) return;
  const cur = curTask(s), m = s.milestone;
  const want = tdUser && tdSel ? tdSel : cur ? cur.id : m && m.tasks.length ? [...m.tasks].reverse().find(t => t.status !== "pending")?.id || m.tasks[0].id : null;
  if (!want) { if (!$("#tdpane").innerHTML) $("#tdpane").innerHTML = `<div class="tdempty">Vælg 🧾 detaljer ved en opgave i loggen</div>`; tdFit(); return; }
  const key = want + "|" + (cur && cur.id === want ? Math.floor(Date.now() / 20000) : JSON.stringify(m && m.tasks.find(t => t.id === want) || {}));
  if (key !== tdKey) { tdKey = key; openTask(want); }
}
TD_WIDE.addEventListener && TD_WIDE.addEventListener("change", () => { tdKey = ""; if (state) tdAuto(state); });
$("#log").addEventListener("click", e => {
  const b = e.target.closest(".tdl"); if (!b) return;
  e.preventDefault(); e.stopPropagation(); openTask(b.dataset.t, true);
}, true);
// ---------------------------------------------------------------- 🕒 plan timeline
function gantt(m, s){
  const ts = m.tasks.filter(t => +t.began || (t.runs || []).length);
  if (!ts.length) return "";
  const now = s.now || Date.now() / 1000, ct = s.running ? curTask(s) : null, cur = ct && m.tasks.find(t => t.id === ct.id);
  const spans = t => {
    if ((t.runs || []).length) return t.runs.map((r, i) => ({a: +r.t0, b: r.t1 != null ? +r.t1 : (t === cur && i === t.runs.length - 1 ? now : +r.t0 + 60),
      cls: (r.t1 == null && t === cur ? "now" + (r.cloud ? "" : " lo") : r.ok === false ? "bad" : r.claude ? "ca" : r.cloud ? "cl" : ""), tip: `forsøg ${i + 1}${r.claude ? " 🟠" : r.cloud ? " ☁" : ""}${r.ok === false ? " · testen fejlede" : r.ok ? " · bestået" : ""}`}));
    const a = +t.began, b = +t.finished || (t === cur ? now : a + 60);
    return [{a, b, cls: t === cur ? "now" + (t.cloud ? "" : " lo") : t.status === "done" ? (t.cloud ? "cl" : "") : t.status === "skipped" || t.status === "split" ? "skip" : t.status === "failed" ? "bad" : "", tip: ""}];
  };
  const all = ts.flatMap(spans), t0 = Math.min(...all.map(x => x.a)), t1 = Math.max(...all.map(x => x.b));
  const W = Math.max(60, t1 - t0), pc = x => ((x - t0) / W * 100).toFixed(2);
  const rows = m.tasks.map(t => {
    const sp = ts.includes(t) ? spans(t) : [];
    return `<div class="grow" title="${esc(t.id + " " + (t.title || ""))}"><span class="gl">${esc(String(t.id).replace(/^M\d+\./, ""))}</span><span class="gt2">` +
      sp.map(x => `<i class="gb ${x.cls}" style="left:${pc(x.a)}%;width:${Math.max(0.4, (x.b - x.a) / W * 100).toFixed(2)}%"${x.tip ? ` title="${esc(t.id + " " + x.tip)}"` : ""}></i>`).join("") + `</span></div>`;
  }).join("");
  const ax = [t0, t0 + W / 2, t1].map(x => `<span style="left:${pc(x)}%">${hhmm(x)}</span>`).join("");
  return `<div class="gantt"><div class="phint">Fra første til sidste opgave gik der ${dur(t1 - t0)}.</div><div class="gax">${ax}</div>${rows}<div class="glg"><span><i style="background:#2f8a55"></i>lokal</span><span><i style="background:#4a7fc0"></i>sky</span>` +
    `<span><i style="background:#a84444"></i>testen fejlede</span><span><i style="background:#555c66"></i>sprunget over</span></div></div>`;
}
// ---------------------------------------------------------------- 📱 the phone's own dashboard
// Hjem has the status and the buttons; the rest is one tap away at the bottom. The parts are the computer's own elements, moved
// here, and the tabs are its panes: what draws them does not know the difference. The CSS is under html.ph.
const PH_SUB = {log: "Log", live: "Live", think: "Overvejelser", todo: "To-do"}, PH_MORE = {reviews: "Reviews", rules: "Worker-regler", orch: "Orchestrator", docs: "Dokumentation", set: "Indstillinger"};
const PH_SET = {run: "Indstillinger", test: "Modeller og test", sys: "System og forbrug"};
let phWork = "log", phPushed = false, phBackSkip = false, phHtml = {};
const phMain = p => p in PH_SUB ? "log" : p in PH_MORE ? "more" : p;
function phPut(sel, html){ if (phHtml[sel] !== html) $(sel).innerHTML = phHtml[sel] = html; }   // leave alone what has not changed
function ownPane(p){   // Hjem and Mere, which have no button in the hidden nav
  pane = p;
  document.querySelectorAll("nav button").forEach(x => x.classList.remove("on"));
  document.querySelectorAll(".pane").forEach(x => x.classList.toggle("on", x.id === "p-" + p));
  updJump();
}
function phGo(p){
  if (p === "log") p = phWork;
  if (p !== "home" && p !== "more") { document.querySelector(`nav button[data-p="${p}"]`).click(); return; }   // the click ends in phSync()
  ownPane(p); phSync();
}
// Auto: a phone that is left alone shows 💭 Overvejelser while the worker thinks and Live while it writes or uses a tool.
// Log comes on for two things only: a test outside the sandbox, and the start of the next task.
const PH_IDLE = 10000, PH_STAY = 5000, PH_LOG = 10000;   // ms without a touch before it starts, the least time a tab stays, and how long Log shows what happened
let phTouch = Date.now(), phSince = Date.now(), phLast = "";   // the last touch; when the tab came on, and which one
let phLogMine = false, phLogKey = null, phLogAt = 0;   // Auto itself chose Log, so it may leave it again; the newest line that calls for Log, and when it came
const phAutoOn = () => { try { return localStorage.orchPhAuto !== "0"; } catch (e) { return true; } };
function phFlipTo(o){   // the tab to go to, or "" to stay. Reading the prompt and waiting show nothing new, so they change nothing
  if (!o.on || !o.running || o.busy || !(o.pane === "live" || o.pane === "think" || o.pane === "log" && o.mine)) return "";
  if (o.idle < PH_IDLE || o.stayed < PH_STAY || !o.follow) return "";   // !follow: scrolled up to read
  const to = o.log ? "log" : o.phase === "think" ? "think" : ["say", "tool", "wait"].includes(o.phase) ? "live" : "";
  return to === o.pane ? "" : to;
}
function phBusy(){   // a window is open, or something is being typed or marked
  const a = document.activeElement;
  return !!document.querySelector("#qback.show,#mback.show,#pjback.show,#qpick.on") || !!(a && /^(TEXTAREA|INPUT|SELECT)$/.test(a.tagName)) ||
    document.visibilityState !== "visible" || !!String(getSelection() || "");
}
function phLogLine(){   // the newest line about a test outside the sandbox or the start of a task (a new attempt at the same one is not the next task)
  for (let i = logLines.length - 1; i >= 0; i--)
    if (/^\[[\d:]+\]\s+(⇄ worker bad om testkørsel|⇄ testen (bestod|fejlede)|test: )|^\[[\d:]+\] ▶ M\d+\.T\d+ .*\(forsøg 1\)/.test(logLines[i])) return logLines[i];
  return "";
}
function phFlip(){
  const now = Date.now(), k = phLogLine();   // most tests take a second or two, so the line itself counts, not only a test that runs now
  if (k && k !== phLogKey) { if (phLogKey !== null) phLogAt = now; phLogKey = k; }   // null: the page has just opened, and the line is old
  const to = phFlipTo({on: phAutoOn(), running: !!(state && state.running), busy: phBusy(), pane, phase: lphase, idle: now - phTouch, stayed: now - phSince,
    log: !!xpTest() || now - phLogAt < PH_LOG, mine: phLogMine, follow: pane === "log" ? follow.log : pane === "think" ? lfollow.think : lfollow.act});
  if (!to) return;
  if (to === "log") follow.log = true; else lfollow[to === "think" ? "think" : "act"] = true;   // it comes for the newest
  phWork = to;   // phGo("log") means the tab last used under Arbejde
  phGo(to); phLogMine = to === "log";
}
function phSync(){   // the bars follow the tab, also when something else than the bottom bar changed it
  const m = phMain(pane), bar = $("#phbar");
  if (pane in PH_SUB) phWork = pane;
  if (pane !== phLast) { phLast = pane; phSince = Date.now(); phLogMine = false; }
  document.body.dataset.ph = pane;
  document.querySelectorAll("#phnav button").forEach(b => { b.classList.toggle("on", b.dataset.p === m); b.setAttribute("aria-current", b.dataset.p === m ? "page" : "false"); });
  bar.hidden = !(pane in PH_SUB || pane in PH_MORE);
  phPut("#phbar", pane in PH_SUB ? Object.entries(PH_SUB).map(([k, n]) => `<button class="sg${k === pane ? " on" : ""}" data-p="${k}">${n}</button>`).join("") +
    `<button type="button" class="au${phAutoOn() ? " on" : ""}" aria-pressed="${phAutoOn()}" aria-label="Skift selv mellem Live, Overvejelser og Log">Auto</button>` :
    pane in PH_MORE ? `<button class="bk" data-p="${pane === "docs" && srcFrom || "more"}">‹ ${pane === "docs" && SRC_BACK[srcFrom] || "Mere"}</button><b>${pane === "set" ? PH_SET[$("#set").dataset.g] || PH_MORE.set : PH_MORE[pane]}</b>` : "");
  // the phone's back button: one step in the history stands for "not on Hjem"
  if (pane !== "home" && !phPushed) { phPushed = true; history.pushState({ph: 1}, ""); }
  else if (pane === "home" && phPushed) { phPushed = false; phBackSkip = true; history.back(); }
}
function phBack(){   // true when there was something to go back from inside the tab
  if ($("#gsheet").classList.contains("show")) { closeG(); return true; }
  if ($("#qpick").classList.contains("on")) { $("#qpick").classList.remove("on"); return true; }
  if (pane === "plan" && $("#plan").classList.contains("read")) { $("#plan").classList.remove("read"); return true; }
  if (pane === "docs" && srcFrom === "home") return false;   // the caller goes to Hjem
  if (pane === "docs" && srcFrom) { srcGoBack(); return true; }
  if (pane in PH_MORE) { phGo("more"); return true; }
  return false;
}
function phStep(step){   // swipe
  const l = ["home", "plan", "log", "live", "think", "todo", "crew", "more"], i = l.indexOf(pane), to = i < 0 ? (step < 0 ? "more" : "") : l[i + step];
  if (!to) return;
  if (to in PH_SUB) phWork = to;
  phGo(to);
  const p = $("#p-" + pane), c = step > 0 ? "fromr" : "froml";
  p.classList.add(c); setTimeout(() => p.classList.remove(c), 400);
}
const PH_NEWS = /^\[(\d+:\d+):\d+\]\s*(▶|✔|✘|⚠|⛔|⏸|❓|⭐|↩|»|⇄ testen (?:bestod|fejlede))\s*(.*)$/u;
function phNews(max = 5){   // the newest lines worth knowing, newest first
  const out = [];
  for (let i = logLines.length - 1; i >= 0 && i > logLines.length - 3000 && out.length < max; i--) {
    const m = logLines[i].match(PH_NEWS); if (!m || /^(RESULTAT:|værktøj fejlede)/.test(m[3])) continue;   // a tool that fails is everyday work for the worker
    const test = m[2].startsWith("⇄"), bad = /^[✘⚠⛔]|fejlede/u.test(m[2]), ok = m[2] === "✔" || /bestod/.test(m[2]);
    out.push(`<p class="${bad ? "bad" : ok ? "ok" : ""}"><time>${m[1]}</time><i style="font-style:normal">${test ? "🧪" : m[2] === "»" ? "💬" : m[2]}</i><span>${esc(test ? "T" + m[2].slice(3) : m[3])}</span></p>`);
  }
  return out.join("");
}
function homeDraw(s, news){   // the milestone, the newest events and the badges: the same on the phone and the computer
  const m = s.milestone, t = curTask(s), num = x => String(x.id || "").replace(/^M\d+\./, "");
  if (m) {
    const left = m.tasks.filter(x => x !== t && !T_ENDED.includes(x.status)), eta = s.running ? msEta(m.tasks, t, s.now) : 0, at = t && s.running && t.started ? dur(s.now - t.started) : "";
    phPut("#phmt", `<span>M${m.number} · ${esc(shortTitle(m.title, m.number))}</span><i>›</i>`);
    phPut("#phmr", (t ? `<div class="r"><em>${s.running ? "Nu" : "Næste"}</em><span>${esc(num(t))} · ${esc(t.title || "")}${+t.attempts > 1 ? ` <b style="color:var(--amber)">forsøg ${t.attempts}</b>` : ""}</span></div>` : "") +
      (left.length ? `<div class="r"><em>Bagefter</em><span>${esc(num(left[0]))} · ${esc(left[0].title || "")}</span></div>` : "") +
      (at || eta ? `<div class="r"><em>Tid</em><span>${[at && at + " på opgaven", eta && "≈ " + dur(eta) + " tilbage"].filter(Boolean).join(" · ")}</span></div>` : ""));
  } else { phPut("#phmt", `<span>Ingen milepæl endnu</span><i>›</i>`); phPut("#phmr", ""); }
  $("#phlog").hidden = !news; phPut("#phlogl", news);
  phPut("#phnu", s.lessons ? String(s.lessons) : ""); phPut("#phlu", s.lessons ? String(s.lessons) : "");
  { const n = Object.values(crewOn).filter(a => !a.done).length; phPut("#phcu", n ? String(n) : ""); }
  $("#phwake").setAttribute("aria-checked", String(!!wakeLock));
}
function phDraw(){
  const s = state; if (!s) return;
  const pb = $("#pause"); pb.classList.toggle("long", pb.textContent.trim().split(/\s+/).length > 2);   // e.g. "⏸ efter milepælen" wraps as usual
  homeDraw(s, phNews());
  const st = $("#hph").textContent; if ($("#phst").textContent !== st) $("#phst").textContent = st;
  $("#phmod").hidden = !$("#hpw").firstChild;
}
const mkEl = (html, where) => { const d = document.createElement("div"); d.innerHTML = html; const e = d.firstElementChild; where.append(e); return e; };
// What is under Mere: [pane, icon, name, what it is, group of the settings]
const MORE = [["reviews", "⭐", "Reviews", "Workerens karakterer"], ["rules", "🎓", "Worker-regler", "Det, workeren skal huske i hver opgave"],
  ["orch", "🧠", "Orchestrator", "Kørsel, budget, modeller og reverse engineering"],
  ["docs", "📄", "Dokumentation", "Projektets dokumenter"], ["set", "🖥", "System og forbrug", "Grafikkort, hukommelse, penge og beskeder", "sys"],
  ["set", "⚙️", "Indstillinger", "Hvordan orchestratoren kører", "run"], ["set", "🧪", "Modeller og test", "Prøv modeller, og mål deres fart", "test"]];
const moreRow = ([p, i, n, x, g]) => `<button type="button" data-p="${p}"${g ? ` data-g="${g}"` : ""}><i>${i}</i><span>${n}<small>${x}</small></span>${p === "rules" ? `<u id="phlu"></u>` : ""}</button>`;
// What the signs in the log mean. A new sign in kind(), reTool() or TOOLICON needs a line here; tests/test_log_icons.py checks it.
const LOG_ICONS = [
  ["Workeren arbejder", [["💬", "Workeren skriver, hvad den tænker eller vil gøre nu"], ["💻", "Kører en kommando på pc'en (pwsh er PowerShell)"], ["📖", "Læser en fil"],
    ["✏️", "Retter i en fil"], ["📝", "Skriver en fil. Uden et værktøjsnavn ved siden af: en besked fra dig til workeren"], ["🔍", "Søger efter tekst i filer"],
    ["🗂️", "Finder eller viser filer i mapper"], ["🌐", "Henter noget fra nettet"], ["📋", "Workerens egen huskeliste"], ["🧩", "En hjælper (subagent)"],
    ["👁️", "Et billede eller en video er beskrevet for workeren"], ["🐉", "Ghidra: læser et programs kode (reverse engineering)"], ["🧬", "REA: overblik over et program (reverse engineering)"],
    ["🔧", "Et andet værktøj, som ikke har sit eget ikon"], ["🏁", "Workerens afsluttende svar"]]],
  ["Test og resultat", [["🔁", "Workeren har bedt om en testkørsel, eller resultatet er kommet"], ["🧪", "Orchestratoren kører selv testen"], ["⏳", "Venter eller arbejder stadig"],
    ["✅", "Lykkedes"], ["❌", "Fejlede"], ["⚠️", "Advarsel"], ["❗", "Vigtigt fund"]]],
  ["Kontrol og planlægning", [["☁️", "En cloud-model laver et review"], ["🔎", "Oplysning om reviews"], ["🔬", "En model vurderer for snydvagten, om ændringen er i orden"],
    ["🛡️", "Snydvagten eller en anden sikring griber ind"], ["🧠", "Planlæggeren arbejder"], ["💡", "Et tip eller et af dine ønsker"],
    ["🎓", "En regel, som workeren skal lære"], ["🟠", "Claude Code arbejder på opgaven"]]],
  ["Selve kørslen", [["🚀", "En ny del af kørslen begynder"], ["▶️", "En opgave starter"], ["❓", "Orchestratoren spørger dig om noget"], ["⏸️", "Pause"],
    ["🔄", "Genstarter sig selv med ny kode eller nye indstillinger"], ["🔀", "Skifter til en anden model"], ["⚙️", "Indstillinger"], ["ℹ️", "Oplysning"],
    ["📊", "Forbrug og tal"], ["💰", "Dagsbudgettet"], ["•", "Et punkt, for eksempel et fund fra et review"], ["↳", "Hvad der bør gøres ved punktet over"]]]];
const ICON_ROW = `<button type="button" id="iconhelp"><i>❔</i><span>Hvad betyder ikonerne?<small>Tegnene i loggen</small></span></button>`;
function iconHelp(){
  openG("icons", "Hvad betyder ikonerne?", `<div class="gnote">Ikonet viser, hvad der sker, og ikke hvem der gør det.</div>` + LOG_ICONS.map(([h, l]) =>
    `<h3 class="ich">${h}</h3><dl class="icl">${l.map(([i, t]) => `<div><dt>${i}</dt><dd>${esc(t)}</dd></div>`).join("")}</dl>`).join(""));
  $("#gbody").scrollTop = 0;
}
const WAKE_ROW = `<button type="button" role="switch" id="phwake"><i>☀️</i><span>Hold skærmen tændt<small>Mens siden er åben</small></span></button>`;
function phStart(){
  const el = mkEl, rows = MORE.filter(r => r[0] !== "docs").map(moreRow);   // too much to read on a phone
  const main = $("main"), home = el(`<div class="pane" id="p-home"></div>`, main);
  el(`<div class="pane" id="p-more"><div id="phmod"><h3>Modeller</h3></div><h3>Se mere</h3><div class="phc phl">` + rows.slice(0, 4).join("") +
    `</div><h3>Indstil</h3><div class="phc phl">` + rows.slice(4).join("") + ICON_ROW + WAKE_ROW + `</div></div>`, main);
  el(`<div class="pane" id="p-think"></div>`, main).append($("#lb-think"));   // 💭 Overvejelser: a tab here, a column in Live on the computer
  const tb = el(`<button data-p="think">Overvejelser</button>`, document.querySelector("nav"));
  tb.onclick = () => { ownPane("think"); tb.classList.add("on"); lscroll(); updJump(); };
  $("#phmod").append($("#hpw"));
  home.append($("#hnow"));
  const ms = el(`<button type="button" class="phc" id="phms"><div class="t" id="phmt"></div><div id="phmr"></div></button>`, home);
  $("#phmt").after($("#xp"));
  $("#pause").textContent = "⏹ Stop"; home.append($("#crew"), $("#note"), $("#fbtn"), $("#rep"));
  el(`<div class="phc" id="phlog" hidden><h3>Seneste nyt<button type="button">Hele loggen ›</button></h3><div id="phlogl"></div></div>`, home);
  $("header .row").append(el(`<span id="phst"></span>`, home));
  main.before(el(`<div id="phbar" hidden></div>`, home));
  main.after(el(`<div id="phnav" role="navigation" aria-label="Faner">` + [["home", "🏠", "Hjem"], ["plan", "🗺️", "Plan"], ["log", "📜", "Arbejde"], ["crew", "👾", "Crew"], ["more", "☰", "Mere"]].map(([p, i, n]) =>
    `<button type="button" data-p="${p}"><i>${i}</i>${n}${p === "crew" ? `<u id="phcu"></u>` : p === "more" ? `<u id="phnu"></u>` : ""}</button>`).join("") + `</div>`, home));
  const fit = () => document.documentElement.style.setProperty("--phn", $("#phnav").offsetHeight + "px"); fit(); addEventListener("resize", fit);
  $("#phnav").onclick = e => { const b = e.target.closest("button"); if (!b) return;
    if (e.target.id === "phnu" && pane !== "rules") { phGo("rules"); $("#p-rules").scrollTop = 0; return; }   // the number is the suggestions waiting
    if (b.dataset.p === phMain(pane)) { if (pane in PH_MORE) phGo("more"); else if (pane === "plan") $("#plan").classList.remove("read"); $("#p-" + pane).scrollTop = pane === "log" ? 1e9 : 0; }   // a second tap: back to the start of the tab
    else phGo(b.dataset.p); };
  $("#phbar").onclick = e => { const b = e.target.closest("button"); if (!b) return;
    if (b.classList.contains("au")) { const on = !phAutoOn(); try { localStorage.orchPhAuto = on ? "1" : "0"; } catch (e2) {} phSync();
      toast(on ? "Auto er slået til: siden skifter selv mellem Live, Overvejelser og Log" : "Auto er slået fra"); return; }
    if (pane === "docs" && srcFrom) return srcGoBack(); if (b.dataset.p in PH_SUB) phWork = b.dataset.p; phGo(b.dataset.p); phLogMine = false; };
  $("#p-more").addEventListener("click", e => { const b = e.target.closest(".phl button[data-p]"); if (!b) return; if (b.dataset.g) setGroup(b.dataset.g); phGo(b.dataset.p); $("#p-" + pane).scrollTop = 0; });
  $("#phwake").onclick = () => wakeToggle().then(phDraw); $("#iconhelp").onclick = iconHelp;
  ms.onclick = () => { pPick({k: "m", n: state && state.milestone ? state.milestone.number : 0}); phGo("plan"); };
  $("#phlog h3 button").onclick = () => { phWork = "log"; phGo("log"); };
  $("#rings").onclick = e => { const g = e.target.closest(".hring"); if (g && g.title) toast(g.title); };   // a phone has no tooltips
  document.querySelector("nav").addEventListener("click", phSync);
  phPushed = !!(history.state && history.state.ph);
  addEventListener("popstate", () => {
    if (phBackSkip) { phBackSkip = false; return; }
    phPushed = false;
    if (phBack()) { if (!phPushed) { phPushed = true; history.pushState({ph: 1}, ""); } } else if (pane !== "home") phGo("home");
  });
  phGo(phWas === "more" || document.querySelector(`nav button[data-p="${phWas}"]`) ? phWas : "home");
  setInterval(phDraw, 1000);
  ["pointerdown", "touchstart", "touchmove", "wheel", "keydown"].forEach(k => addEventListener(k, () => { phTouch = Date.now(); }, {passive: true, capture: true}));
  document.addEventListener("visibilitychange", () => { phTouch = Date.now(); });   // picked up again: time to look first
  setInterval(phFlip, 1000);
}
if (PH) phStart();
PH_MQ.addEventListener("change", () => { if (phIs() !== PH) location.reload(); });
// ---------------------------------------------------------------- 🖥 the computer's own dashboard
// Made the same way as the phone's: the page's own elements and panes, moved into a menu on the left and a Hjem. The CSS is under html.dk.
// The buttons, the crew and the status card are on every tab; the panels »Lige nu« and »Det store billede« are on Hjem.
const DK_TABS = [["home", "🏠", "Hjem"], ["log", "📜", "Log"], ["live", "📡", "Live"], ["todo", "📋", "To-do"], ["plan", "🗺️", "Plan"], ["crew", "👾", "Crew"], ["more", "☰", "Mere"]];
function dkGo(p, g){
  if (g) setGroup(g);
  if (p === "home" || p === "more") { ownPane(p); dkSync(); } else document.querySelector(`nav button[data-p="${p}"]`).click();   // the click ends in dkSync()
}
function dkSync(){   // the menu follows the tab, also when something else than the menu changed it
  const more = pane in PH_MORE, g = $("#set").dataset.g;
  document.body.dataset.dk = pane;
  $("#dksub").hidden = !more && pane !== "more";
  document.querySelectorAll("#dkmenu button").forEach(b => {
    const on = b.dataset.p === pane && (!b.dataset.g || b.dataset.g === g);
    b.classList.toggle("on", on); b.classList.toggle("in", more && b.dataset.p === "more");
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  { const on = [...document.querySelectorAll("#dkmenu .on")].pop(); if (on) on.scrollIntoView({block: "nearest"}); }   // a low window: the menu scrolls
  if (pane === "log") { tdFit(); if (follow.log) $("#p-log").scrollTop = 1e9; }   // the top is lower here than on Hjem
}
function dkDraw(){ if (state) homeDraw(state, phNews($("#phlog").classList.contains("sz") ? 60 : 12)); }   // dragged higher it has room for more
// The size of the windows. dkSize: home, live, log = the columns' shares of the width; lw = how wide all of Live is; h = heights on Hjem by id.
const DK_COLS = {home: ["#dkgrid", ".dkc", 3], live: ["#lrow", ".lbox", 3], log: ["#p-log", "#log,#tdpane", 2]}, DK_MIN = 200;
let dkSize = {};
function dkClean(d){   // what was saved, without what cannot be used
  const out = {h: {}}, ok = v => Number.isFinite(v) && v > 0;
  if (!d || typeof d !== "object") return out;
  for (const k in DK_COLS) if (Array.isArray(d[k]) && d[k].length === DK_COLS[k][2] && d[k].every(ok)) out[k] = d[k];
  if (ok(d.lw)) out.lw = d.lw;
  for (const id in d.h || {}) if (ok(d.h[id])) out.h[id] = d.h[id];
  return out;
}
function dkShare(share, px, i, dx){   // the bar after column i moved dx pixels: only the two beside it change
  const both = px[i] + px[i + 1], sum = share[i] + share[i + 1], out = [...share];
  if (both < 2 * DK_MIN) return out;
  out[i] = sum * Math.min(both - DK_MIN, Math.max(DK_MIN, px[i] + dx)) / both; out[i + 1] = sum - out[i];
  return out;
}
function dkFit(){
  for (const k in DK_COLS) { const e = $(DK_COLS[k][0]);
    for (let i = 0; i < DK_COLS[k][2]; i++) if (dkSize[k]) e.style.setProperty("--w" + i, `minmax(0,${dkSize[k][i]}fr)`); else e.style.removeProperty("--w" + i); }
  if (dkSize.lw) $("#lrow").style.setProperty("--lw", dkSize.lw + "px"); else $("#lrow").style.removeProperty("--lw");
  document.querySelectorAll(".dkc>[id]").forEach(e => { const h = dkSize.h[e.id]; e.classList.toggle("sz", !!h); e.style.height = h ? h + "px" : ""; });
  if (pane === "log" && follow.log) $("#p-log").scrollTop = 1e9;
  if (pane === "live") lscroll();
}
function dkKeep(){ try { localStorage.orchPcSize = JSON.stringify(dkSize); } catch (e) {} }
function dkBar(cls, grab, reset){   // grab() is called when a drag starts and returns what a move of n pixels does
  const z = document.createElement("div"), up = cls === "h";
  z.className = "dkz " + cls; z.innerHTML = "<i></i>"; z.tabIndex = 0; z.title = "Træk for at ændre størrelsen · dobbeltklik = standard";
  z.setAttribute("role", "separator"); z.setAttribute("aria-orientation", up ? "horizontal" : "vertical"); z.setAttribute("aria-label", "Ændr størrelsen");
  z.onpointerdown = e => {
    if (e.button) return;
    e.preventDefault(); z.setPointerCapture(e.pointerId); z.classList.add("drag");
    const move = grab(), at = up ? e.clientY : e.clientX;
    z.onpointermove = m => { move((up ? m.clientY : m.clientX) - at); dkFit(); };
    z.onlostpointercapture = () => { z.onpointermove = z.onlostpointercapture = null; z.classList.remove("drag"); dkKeep(); };
  };
  z.ondblclick = () => { reset(); dkFit(); dkKeep(); };
  z.onkeydown = e => { const n = {ArrowLeft: -20, ArrowRight: 20, ArrowUp: -20, ArrowDown: 20}[e.key]; if (!n || /Up|Down/.test(e.key) !== up) return;
    e.preventDefault(); grab()(n); dkFit(); dkKeep(); };
  return z;
}
function dkBars(){
  const wide = e => e.getBoundingClientRect().width;
  const col = (k, i) => dkBar("v z" + i, () => { const px = [...$(DK_COLS[k][0]).querySelectorAll(DK_COLS[k][1])].map(wide), s = dkSize[k] || (k === "log" ? px : px.map(() => 1));
    return dx => { dkSize[k] = dkShare(s, px, i, dx); }; }, () => { delete dkSize[k]; });
  const [a, b, c] = $("#dkgrid").children; a.after(col("home", 0)); b.after(col("home", 1));
  $("#lrow").append(col("live", 0), col("live", 1), dkBar("v z2", () => { const w = wide($("#lrow")), most = $("#p-live").clientWidth;   // the outer edge; Live is centred, so both sides move
    return dx => { dkSize.lw = Math.min(most, Math.max(900, w + 2 * dx)); }; }, () => { delete dkSize.lw; }));
  $("#log").after(col("log", 0));
  document.querySelectorAll(".dkc>[id]").forEach(e => e.after(dkBar("h", () => { const h = e.offsetHeight; return dy => { dkSize.h[e.id] = Math.max(110, h + dy); }; }, () => { delete dkSize.h[e.id]; })));
  let d = null; try { d = JSON.parse(localStorage.orchPcSize || "null"); } catch (e) {}
  dkSize = dkClean(d); dkFit();
}
function dkStart(){
  const main = $("main"), body = document.body, side = document.createElement("aside"), wrap = document.createElement("div");
  side.id = "dkside"; wrap.id = "dkmain"; body.prepend(side, wrap);
  const top = mkEl(`<div id="dkproj"></div>`, side); top.append($("#pjbtn"), $("#pill"), $("#pjq"));
  const sub = MORE.map(([p, i, n, , g]) => `<button type="button" data-p="${p}"${g ? ` data-g="${g}"` : ""} title="${n}"><i>${i}</i><span>${n}</span></button>`).join("");
  mkEl(`<div id="dkmenu" role="navigation" aria-label="Faner">` + DK_TABS.map(([p, i, n]) =>
    `<button type="button" data-p="${p}"${p === "todo" ? ` class="t"` : ""}><i>${i}</i><span>${n}</span>${p === "crew" ? `<u id="phcu"></u>` : p === "more" ? `<u id="phnu"></u>` : ""}</button>`).join("") +
    `<div id="dksub" hidden>${sub}</div></div>`, side);
  side.append($("footer"));
  wrap.append($("header"), $("#note"), $("#other"), main);
  mkEl(`<div id="dkl"></div>`, $("header .row")).append($("#hpw"));
  $("header .row").append($("#foot"));
  const home = mkEl(`<div class="pane" id="p-home"></div>`, main);
  home.append($("#rep"));
  const grid = mkEl(`<div id="dkgrid"><div class="dkc"></div><div class="dkc"></div><div class="dkc"></div></div>`, home), [a, b, c] = grid.children;
  mkEl(`<button type="button" class="phc" id="phms"><div class="t" id="phmt"></div><div id="phmr"></div></button>`, a);
  $("#phmt").after($("#xp"));
  mkEl(`<div class="phc" id="phlog" hidden><h3>Seneste nyt<button type="button">Hele loggen ›</button></h3><div id="phlogl"></div></div>`, a);
  b.append($("#agB"), $("#infobR"));
  c.append($("#infobL")); $("#hpw").after($("#revs"));
  const more = mkEl(`<div class="pane" id="p-more"><h3>Se mere</h3><div class="phc phl">${MORE.slice(0, 5).map(moreRow).join("")}</div>` +
    `<h3>Indstil</h3><div class="phc phl">${MORE.slice(5).map(moreRow).join("")}${ICON_ROW}${WAKE_ROW}` +
    `<button type="button" id="dkreset"><i>↔️</i><span>Nulstil vinduernes størrelse<small>Hjem, Live og Log, som du har trukket i</small></span></button></div></div>`, main);
  $("#dkmenu").onclick = e => { const x = e.target.closest("button"); if (x) e.target.id === "phnu" ? dkGo("rules") : dkGo(x.dataset.p, x.dataset.g); };
  more.addEventListener("click", e => { const x = e.target.closest(".phl button[data-p]"); if (x) dkGo(x.dataset.p, x.dataset.g); });
  $("#iconhelp").onclick = iconHelp;
  $("#phwake").onclick = () => wakeToggle().then(dkDraw);
  $("#dkreset").onclick = () => { dkSize = {h: {}}; dkFit(); dkKeep(); toast("Vinduerne har standardstørrelse igen"); };
  dkBars();
  $("#phms").onclick = () => { pPick({k: "m", n: state && state.milestone ? state.milestone.number : 0}); dkGo("plan"); };
  $("#phlog h3 button").onclick = () => dkGo("log");
  document.querySelector("nav").addEventListener("click", dkSync);
  dkGo(phWas === "more" || document.querySelector(`nav button[data-p="${phWas}"]`) ? phWas : "home");
  setInterval(dkDraw, 1000);
}
if (!PH) dkStart();
loadReport();
poll();
</script><div id="qpick"><div class="qb" id="qpb"></div></div>
</body></html>"""


# Changes whenever the page changes; an open page compares it with /api/state and reloads
# itself, so a phone left open picks up a hot-reloaded webview.py on its own.
PAGE_VER = __import__("hashlib").sha1(PAGE.encode("utf-8")).hexdigest()[:10]


if __name__ == "__main__":
    import sys
    orch = Path(sys.argv[1]).resolve() / ".orch"
    srv = serve(orch)
    describe(DEFAULT_PORT)
    srv.serve_forever()
