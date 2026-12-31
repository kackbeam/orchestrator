"""Modeltest: giv en planlægger- eller worker-model faste testopgaver og giv den point.

  python bench.py planner --kind local --model qwen4-35b-64k:latest [--cases quick|full]
  python bench.py planner --kind deepseek [--model deepseek-v4-flash]
  python bench.py planner --kind claude
  python bench.py worker  --kind local --model qwen4-35b-64k:latest [--cases quick|full|easy|both|W2]
  python bench.py worker  --kind cloud
  python bench.py worker  --kind nvidia --model nvidia/nemotron-3.5-super-vl-120b-a12b

Planlægger: modellen planlægger første milepæl for et opdigtet projekt (bench_cases.PLANNER_CASES)
med præcis samme system-prompt og skema som orchestratoren. Point: 40 % automatiske tjek
(gyldige felter, test, filer, størrelse, dækning) + 60 % en dommer (DeepSeek) med fast skala.

Worker: dsh-workeren løser en kodeopgave (bench_cases.WORKER_CASES = version 2, W4-W6) i et
midlertidigt git-projekt, i sandkassen og med test-broen, som i et rigtigt projekt. Point (v2):
synlig test bestået (25 ved 1. forsøg, 12 ved 2.), skjult test (op til 45), kodekvalitet bedømt af
DeepSeek (op til 15), kun de nødvendige filer ændret (5), få værktøjskald (5) og ren for vagten (5).
Version 1 (W1-W3, lette; 50/30 + 40 + 10) køres med --cases easy, og begge sæt efter hinanden med --cases both.

Resultater: bench/results.jsonl. Status mens den kører: bench/status.json. Logs: bench/runs/.
"""
import argparse, datetime, json, os, re, shutil, subprocess, sys, time, traceback, urllib.error, urllib.request, uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE / "bench"
RESULTS = BENCH / "results.jsonl"
STATUS = BENCH / "status.json"
sys.path.insert(0, str(HERE))
import bench_cases as bc   # noqa: E402
import strata_server   # noqa: E402
from orch_common import FREE_PROVIDERS   # noqa: E402
import watch   # noqa: E402

o = None   # orchestrator module, imported after the environment is set up


def now():
    return datetime.datetime.now().strftime("%H:%M:%S")


WATCH = watch.Watch()   # warns on stalls and errors while the test runs (watch.py)


def say_raw(s):
    print(f"[{now()}] {s}", flush=True)


def say(s):
    say_raw(s)
    WATCH.feed(s)


def write_status(**kw):
    if "case" in kw:
        WATCH.set_case(kw["case"])
    if kw.get("running") is False:
        WATCH.set_case(None)
    BENCH.mkdir(exist_ok=True)
    cur = {}
    try:
        cur = json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    cur.update(kw, pid=os.getpid(), t=time.time())
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATUS)


def pid_alive(pid):
    if not pid:
        return False
    r = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"], capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return str(int(pid)) in r.stdout


def gpu_busy():
    """Name of a running project that uses the local model (not cloud-only, not Claude as worker), else ''."""
    try:
        reg = json.loads((HERE / "projects.json").read_text(encoding="utf-8")).get("projects", [])
    except (OSError, ValueError):
        return ""
    for p in reg:
        d = Path(p.get("path", ""))
        try:
            run = json.loads((d / ".orch" / "RUN.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not pid_alive(run.get("pid")):
            continue
        try:
            sett = json.loads((d / ".orch" / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sett = {}
        cloud_only = sett.get("cloud") == "only" if sett.get("cloud") else run.get("cloud_only")
        claude = (sett.get("worker") or run.get("worker")) == "claude"
        if not (cloud_only or claude) or sett.get("planner") == "local":
            return d.name
        # settings change between tasks, so the task running now may still be on the local model
        try:
            with open(d / ".orch" / "logs" / "orchestrator.log", "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 200_000))
                tail = f.read().decode("utf-8", "replace")
            starts = [l for l in tail.splitlines() if "▶ " in l]
            if starts and "🛠" in starts[-1]:
                return d.name
        except OSError:
            pass
    return ""


def wait_for_gpu():
    shown = False
    while True:
        name = gpu_busy()
        if not name:
            return
        if not shown:
            say(f"venter: {name} kører med en lokal model og bruger grafikkortet")
            write_status(phase=f"venter på at {name} holder pause (grafikkortet er optaget)")
            shown = True
        time.sleep(20)


READY_S = 180       # so long a task waits for its model to get the graphics card
READY_STEP_S = 10


class NotStarted(Exception):
    """The local model could not be started, so the task says nothing about it."""


def _make_ready(model):
    """Start a model on Strata or Neutrino, or let go of them for a model on Ollama. Returns None, or why not."""
    if strata_server.is_strata(model):
        return strata_server.start(say, model)
    if strata_server.loaded() and not strata_server.release() and strata_server.loaded():
        return "en anden model har ikke sluppet grafikkortet endnu"
    return None


def start_model(model):
    """Get the local model ready before an attempt. When the test before was stopped in the middle of an answer, its
    server needs a moment to let go of the graphics card, and the next model was refused: it got 0 points in every
    task within seconds. Returns how long the start itself took; the waiting is not the model's fault."""
    t0 = time.time()
    while True:
        t1 = time.time()
        why = _make_ready(model)
        if not why:
            return time.time() - t1
        if time.time() - t0 >= READY_S:
            raise NotStarted(f"kunne ikke starte: {why}"[:300])
        say(f"  modellen kan ikke starte endnu ({why}), prøver igen om {READY_STEP_S} s")
        write_status(phase="venter på at grafikkortet bliver frit …")
        time.sleep(READY_STEP_S)


def ollama_names():
    import urllib.request
    with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=10) as r:
        return [m["name"] for m in json.loads(r.read()).get("models", [])]


def unload_model(name):
    """Ask Ollama to drop a model from memory now (keep_alive 0), so the graphics card is free
    for the next job. Failures are only logged: the test result is already saved."""
    import urllib.request
    if strata_server.is_strata(name):
        server = strata_server.server_name(name)
        say(f"{server} har sluppet grafikkortet" if strata_server.release() else f"{server} slipper selv modellen om lidt")
        return
    body = json.dumps({"model": name, "keep_alive": 0}).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            r.read()
        say(f"Modellen {name} er frigivet fra hukommelsen")
    except Exception as e:
        say(f"Kunne ikke frigive {name} fra hukommelsen: {str(e)[:160]}")


# ---------------------------------------------------------------- planner
def planner_user(case):
    files = "\n".join(case["files"])
    return (f"# TODAY\n{datetime.date.today().isoformat()}\n\n# OVERALL GOAL\n{case['goal']}\n\n"
            f"# HANDOVER.md\n(findes ikke endnu)\n\n# analyse.md (start)\n(findes ikke endnu)\n\n"
            f"# git log\n0000000 Projekt oprettet\n\n# tracked files\n{files}\n\n# task history\n(none yet)\n"
            "\nPlan the next milestone. Its id prefix is M1.")


def call_planner(kind, model, system, user):
    """Returns (plan, info) where info has secs, tokens out, tokens/s, usd."""
    t0 = time.time()
    if kind == "local":
        out = o.ollama_chat({"model": model, "format": o.PLAN_SCHEMA, "options": {"num_ctx": 65536},
                             "messages": [{"role": "system", "content": system},
                                          {"role": "user", "content": user}]}, 7200)
        n, dur = out.get("eval_count") or 0, (out.get("eval_duration") or 0) / 1e9
        return json.loads(out["message"]["content"]), {
            "secs": round(time.time() - t0, 1), "tokens": n, "tps": round(n / dur, 1) if dur else None, "usd": 0}
    if kind == "deepseek":
        p = Quiet()
        if model:
            p.model = model
        plan = p.call(system, user, o.PLAN_SCHEMA)
        u = p.last_usage or {}
        hit = u.get("prompt_cache_hit_tokens", 0)
        usd = o.cloud_price(p.model, u.get("prompt_cache_miss_tokens", max(0, (u.get("prompt_tokens") or 0) - hit)),
                            hit, u.get("completion_tokens") or 0)
        secs = time.time() - t0
        n = u.get("completion_tokens") or 0
        return plan, {"secs": round(secs, 1), "tokens": n, "tps": round(n / secs, 1) if secs else None,
                      "usd": round(usd, 4), "model": p.model}
    if kind in o.FREE_PROVIDERS:
        p = {"nvidia": o.NvidiaPlanner, "gemini": o.GeminiPlanner, "opencode": o.OpenCodePlanner}[kind](model or None)   # the line it prints names the model under test
        plan = p.call(system, user, o.PLAN_SCHEMA)
        secs = time.time() - t0
        n = p.out_tokens   # the API's own count
        return plan, {"secs": round(secs, 1), "tokens": n or None, "tps": round(n / secs, 1) if n and secs else None,
                      "usd": 0, "model": p.model}
    if kind == "claude":
        p = o.ClaudePlanner()
        if model:   # opus, sonnet or haiku; "" = Claude Code's own default
            p.model = model
        plan = p.call(system, user, o.PLAN_SCHEMA, effort="high")
        return plan, {"secs": round(time.time() - t0, 1), "tokens": None, "tps": None, "usd": round(p.cost, 4)}
    raise SystemExit(f"ukendt planlægger: {kind}")


class Quiet:
    """DeepSeekPlanner without writing to a project's spend ledger (bench has none)."""
    def __new__(cls):
        class _Q(o.DeepSeekPlanner):
            pass
        return _Q()


# Linux shell habits that fail in Windows PowerShell 5.1 (tried there), or make a test pass whatever happens
# (`echo $?` prints True/False and "succeeds"). `&&` is not here: the orchestrator's ps_chain() rewrites it.
# `mkdir -p` and `cp -r` work in PowerShell, so they are not here either.
_UNIX_CMD = re.compile(r"(?:^|[;|(]|&&)\s*(grep|tail|head|sed|awk|wc|which|export|touch|timeout|test\s+-[a-z]|"
                       r"rm\s+-[a-z]*[rf]|ls\s+-[a-z]+|\[\s+-[a-z])\b", re.I)
_UNIX_BITS = re.compile(r"/dev/null|\becho\s+\$\?|;\s*fi\b", re.I)


def unix_only(test):
    """The Linux-only pieces of a test command, e.g. ['grep', 'echo $?']; [] if it can run in Windows PowerShell."""
    bare = re.sub(r"'[^']*'|\"[^\"]*\"", "''", test or "")   # a word inside quotes is data, not a command
    found = [re.sub(r"\s+", " ", m.group(1)).lower() for m in _UNIX_CMD.finditer(bare)]
    found += [m.group(0).strip("; ").lower() for m in _UNIX_BITS.finditer(bare)]
    return list(dict.fromkeys(found))


# Test runners that find the plan's tests themselves, so the command names no script file.
_RUNNER_RE = re.compile(r"(?:^|[;&|]\s*)(?:python3?\s+-m\s+(?:unittest|pytest)|pytest|pio\s+(?:run|test)|"
                        r"npm\s+(?:run\s+)?test|\.?[\\/]?gradlew(?:\.bat)?\s+\S*test|cargo\s+test|dotnet\s+test|"
                        r"go\s+test)\b", re.I)
_CD_RE = re.compile(r"(?:^|[;&|]\s*)(?:cd|Set-Location|Push-Location)\s+['\"]?([\w.\\/-]+)", re.I)


def runs_planned_file(test, made):
    """Does the test run something the plan makes? Script paths count from the folder a `cd` moves to; a test
    runner counts when the plan makes test files for it."""
    refs = [o.norm_path(x) for x in o.SCRIPT_RE.findall(test or "")]
    dirs = [o.norm_path(d).rstrip("/") for d in _CD_RE.findall(test or "")]
    if refs:
        return all(r in made or any(f"{d}/{r}" in made for d in dirs) for r in refs)
    return bool(_RUNNER_RE.search(test or "")) and any(o.is_test(f) or "test" in f for f in made)


# A planner call that never got an answer says nothing about the plans the model makes.
_UNREACHABLE_RE = re.compile(r"timed? ?out|connection (?:reset|refused|aborted)|remote end closed|"
                             r"\b(?:HTTP|Error) ?(?:429|5\d\d)\b|overloaded|DEGRADED|unavailable", re.I)


def auto_score(plan, case):
    """Rule checks, 0-100, with the reasons."""
    checks = []

    def add(name, pts, got, why=""):
        checks.append({"name": name, "max": pts, "got": round(got, 1), "why": why})
    tasks = plan.get("tasks") or []
    n = len(tasks)
    add("Har opgaver med rigtige id'er", 10,
        10 if n and all(re.fullmatch(r"M1\.T\d+[a-z]?", str(t.get("id", ""))) for t in tasks) else (5 if n else 0),
        f"{n} opgaver")
    add("Fornuftigt antal opgaver (3-8)", 10, 10 if 3 <= n <= 8 else (5 if 2 <= n <= 10 else 0), f"{n} opgaver")
    if not n:
        return 0, checks
    calls, maxfiles, _ = o.task_size()
    share = lambda f: sum(1 for t in tasks if f(t)) / n
    add("Hver opgave lister sine filer", 10, 10 * share(lambda t: t.get("files")))
    add(f"Højst {maxfiles} filer pr. opgave", 10, 10 * share(lambda t: 0 < len(t.get("files") or []) <= maxfiles))
    bad_test = lambda t: ((not t.get("test", "").strip()) or re.search(r"powershell(\.exe)?\s+-c", t.get("test", ""), re.I)
                          or unix_only(t.get("test", "")))
    unix = sorted({u for t in tasks for u in unix_only(t.get("test", ""))})
    add("Hver opgave har en brugbar testkommando", 10, 10 * share(lambda t: not bad_test(t)),
        "Linux-kommandoer, som Windows PowerShell ikke kan køre: " + ", ".join(unix) if unix
        else "ikke tom, ikke pakket i powershell -Command og ingen Linux-kommandoer")
    made = {o.norm_path(f) for t in tasks for f in t.get("files") or []} | {o.norm_path(f) for f in case["files"]}
    add("Testen kører en fil, som planen laver", 15, 15 * share(lambda t: runs_planned_file(t.get("test", ""), made)),
        "testkommandoens script står i en opgaves filer, eller en testkører finder planens tests")
    add("Konkret 'færdig når'", 10, 10 * share(lambda t: len(t.get("done_when", "")) >= 30))
    add("Selvstændige opgavebeskrivelser (300-6000 tegn)", 10,
        10 * share(lambda t: 300 <= len(t.get("prompt", "")) <= 6000))
    text = json.dumps(plan, ensure_ascii=False).lower()
    hit = [m for m in case["must"] if re.search(m, text, re.I)]
    add("Dækker projektets nøglekrav", 15, 15 * len(hit) / len(case["must"]),
        f"{len(hit)} af {len(case['must'])} nøgleord")
    return round(sum(c["got"] for c in checks)), checks


JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "coverage": {"type": "integer"}, "task_size": {"type": "integer"},
        "self_contained": {"type": "integer"}, "testability": {"type": "integer"},
        "order": {"type": "integer"}, "comment": {"type": "string"},
    },
    "required": ["coverage", "task_size", "self_contained", "testability", "order", "comment"],
    "additionalProperties": False,
}
JUDGE_SYSTEM = """Du bedømmer en plan for første milepæl i et softwareprojekt. Planen er lavet af
en AI-planlægger til en lille lokal AI-worker, der starter hver opgave med tom hukommelse, kun ser
opgavens tekst og har få værktøjskald. Vær streng og konsekvent; brug hele skalaen 1-10
(5 = middel, 8 = rigtig god, 10 = kan ikke gøres bedre).
- coverage: tager milepælen et fornuftigt første skridt mod målet og tager den målets vigtigste krav alvorligt?
- task_size: er hver opgave lille nok til en svag worker (få filer, ét afgrænset stykke arbejde)?
- self_contained: står alle fakta, formater, stier og konstanter, workeren har brug for, i opgaveteksten?
- testability: tester hver opgaves test rigtig adfærd (ikke bare at noget findes/kompilerer) og kan
  den køre uden hardware/netværk der ikke er tilgængeligt? Testene køres i Windows PowerShell 5.1:
  Linux-kommandoer (grep, test -f, tail, head, /dev/null, if [ ... ]; then ... fi) virker ikke der,
  og en test der slutter med `echo $?` består altid; træk hårdt for begge dele.
- order: bygger opgaverne på hinanden i en rækkefølge der virker?
comment: 2-4 sætninger på dansk til en ikke-programmør: det bedste og det svageste ved planen."""


def judge(plan, case):
    p = Quiet()
    user = (f"PROJEKTMÅL:\n{case['goal']}\n\nPLANEN (JSON):\n{json.dumps(plan, ensure_ascii=False, indent=1)}")
    r = p.call(JUDGE_SYSTEM, user, JUDGE_SCHEMA)
    u = p.last_usage or {}
    hit = u.get("prompt_cache_hit_tokens", 0)
    usd = o.cloud_price(p.model, u.get("prompt_cache_miss_tokens", max(0, (u.get("prompt_tokens") or 0) - hit)),
                        hit, u.get("completion_tokens") or 0)
    keys = ["coverage", "task_size", "self_contained", "testability", "order"]
    sc = {k: max(1, min(10, int(r.get(k) or 1))) for k in keys}
    return {"scores": sc, "total": round(sum(sc.values()) / len(keys) * 10), "comment": r.get("comment", ""),
            "model": p.model, "usd": round(usd, 4)}


def worker_speed(rate_tokens, rate_secs, tokens, secs):
    """tok/s while the model writes. When every call was too short to time: all tokens over all the time, marked
    tps_old because waiting and tools count too. A model that hardly wrote anything gets no speed."""
    if rate_secs:
        return {"tps": round(rate_tokens / rate_secs, 1)}
    if tokens >= 200 and secs:
        return {"tps": round(tokens / secs, 1), "tps_old": True}
    return {"tps": None}


def run_planner(args, cases, run_id):
    system = o.with_ctx(o.PLANNER_SYSTEM)
    for i, case in enumerate(cases, 1):
        label = f"{case['id']} {case['title']} ({case['level']})"
        write_status(case=label, i=i, n=len(cases), phase="modellen planlægger …")
        if args.kind == "local":
            wait_for_gpu()
            write_status(phase="modellen planlægger …")
        say(f"▶ {label}: modellen planlægger …")
        entry = {"id": uuid.uuid4().hex[:10], "run": run_id, "date": time.strftime("%Y-%m-%d %H:%M"),
                 "type": "planner", "kind": args.kind, "model": args.model or args.kind, "case": case["id"],
                 "case_title": case["title"], "level": case["level"]}
        write_status(pending=dict(entry, t0=time.time()))   # the web page saves this if the test is stopped
        try:
            # stream into the place where the web page looks for live text; the judge is not shown
            o.PLANNER_LIVE_DIR = BENCH / "runs" / run_id / case["id"] / ".orch" / "logs"
            try:
                plan, info = call_planner(args.kind, args.model, system, planner_user(case))
            finally:
                o.PLANNER_LIVE_DIR = None
            entry.update(info)
            if info.get("model"):
                entry["model"] = info["model"]
            say(f"  plan: {len(plan.get('tasks') or [])} opgaver på {info['secs']:.0f} s")
            say(f"  plan-titel: {plan.get('title', '')}")
            for i, t in enumerate(plan.get("tasks") or [], 1):
                tt = t.get("title", "") if isinstance(t, dict) else str(t)
                say(f"    {i}. {str(tt)[:160]}")
            a, checks = auto_score(plan, case)
            say(f"  automatiske tjek: {a}/100")
            write_status(phase="dommeren bedømmer planen …")
            j = judge(plan, case)
            say(f"  dommer ({j['model']}): {j['total']}/100 · {j['comment']}")
            entry.update(plan=plan, auto=a, checks=checks, judge=j, score=round(0.4 * a + 0.6 * j["total"]))
        except Exception as e:
            if _UNREACHABLE_RE.search(str(e)):   # no answer: not measured, so it does not count in the average
                entry.update(down=True, down_reason=str(e)[:300], score=0)
                say(f"  ⛔ modellen svarede ikke, testen gælder ikke: {e}")
            else:
                say(f"  ✘ fejlede: {e}")
                entry.update(error=str(e)[:500], score=0, auto=0)
        save(entry)
        if not entry.get("down"):
            say(f"  ★ score {entry['score']}/100")


# ---------------------------------------------------------------- worker
def make_project(case, run_dir):
    proj = run_dir / case["id"]
    if proj.exists():
        shutil.rmtree(proj, ignore_errors=True)
    proj.mkdir(parents=True)
    for p, txt in case["seed"].items():
        f = proj / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(txt, encoding="utf-8")
    (proj / ".gitignore").write_text(".orch/\n.tmp/\n__pycache__/\n", encoding="utf-8")
    g = lambda *a: subprocess.run(["git", "-C", str(proj), *a], capture_output=True, text=True)
    g("init", "-q")
    g("add", "-A")
    g("-c", "user.name=bench", "-c", "user.email=bench@localhost", "commit", "-q", "-m", "start")
    task = dict(case["task"], id=f"{case['id']}.T1", status="pending", attempts=0,
                worker="cloud" if CLOUD_RUN else "local")
    (proj / ".orch").mkdir()
    data = {"goal": f"Modeltest {case['id']}: {case['title']}", "milestones": [
        {"title": "Modeltest", "status": "approved", "tasks": [task]}]}
    (proj / ".orch" / "plan.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return proj


CLOUD_RUN = False
WORKER_ON = False   # True while run_worker runs; the stall warning is only meaningful then
TOOL_CALLS = 0   # the worker's tool calls, counted from the "▸ " lines it prints


QUALITY_SCHEMA = {
    "type": "object",
    "properties": {"readability": {"type": "integer"}, "robustness": {"type": "integer"},
                   "simplicity": {"type": "integer"}, "comment": {"type": "string"}},
    "required": ["readability", "robustness", "simplicity", "comment"],
    "additionalProperties": False,
}
QUALITY_SYSTEM = """Du er en erfaren Python-udvikler og bedømmer en AI-workers løsning på en kodeopgave.
Du får opgaven og ændringen (git diff). Om testene bestod er allerede målt; bedøm kun koden.
Vær streng og konsekvent og brug hele skalaen 1-10 (5 = middel, 8 = rigtig god, 10 = kan ikke
gøres bedre).
- readability: klare navne, fornuftig opdeling, let at læse og vedligeholde.
- robustness: håndterer den kanttilfælde, ugyldigt input og fejl som opgaven beskriver, uden at
  skjule fejl (fx bare except) eller tilpasse sig testene i stedet for opgaven?
- simplicity: løser den opgaven direkte uden unødige omveje, kopieret kode eller ændringer, som
  opgaven ikke bad om?
comment: 2-3 sætninger på dansk til en ikke-programmør: det bedste og det svageste ved koden."""


def quality_judge(task, diff):
    """DeepSeek's 1-10 marks for the code (readability, robustness, simplicity)."""
    p = Quiet()
    user = f"OPGAVEN:\n{task['prompt']}\n\nÆNDRINGEN (git diff):\n{diff[:24000]}"
    r = p.call(QUALITY_SYSTEM, user, QUALITY_SCHEMA)
    u = p.last_usage or {}
    hit = u.get("prompt_cache_hit_tokens", 0)
    usd = o.cloud_price(p.model, u.get("prompt_cache_miss_tokens", max(0, (u.get("prompt_tokens") or 0) - hit)),
                        hit, u.get("completion_tokens") or 0)
    keys = ["readability", "robustness", "simplicity"]
    sc = {k: max(1, min(10, int(r.get(k) or 1))) for k in keys}
    return {"scores": sc, "total": round(sum(sc.values()) / len(keys) * 10), "comment": r.get("comment", ""),
            "model": p.model, "usd": round(usd, 4)}


def score_v2(passed_at, hx, hn, quality, extra_files, steps, par, guard):
    """Version 2 points (0-100) and the parts they came from."""
    parts = {
        "first": {1: 25, 2: 12}.get(passed_at, 0),
        "hidden": round(45 * hx / hn, 1) if hn else 0,
        "quality": round(15 * quality / 100, 1) if quality is not None else 0,
        "scope": 5 if passed_at and not extra_files else 0,
        "steps": (5 if steps <= par else round(max(0.0, 5 * (1 - (steps - par) / (2 * par))), 1)) if passed_at else 0,
        "guard": 5 if passed_at and not guard else 0,
    }
    return round(sum(parts.values())), parts


def probe_down(provider, model):
    """The provider's refusal text if the model cannot be used now, else None."""
    return o.probe_cloud(provider, model)


def run_worker_bench(args, cases, run_id):
    global CLOUD_RUN, WORKER_ON
    CLOUD_RUN = args.kind in ("cloud", *o.FREE_PROVIDERS)
    run_dir = BENCH / "runs" / run_id
    for i, case in enumerate(cases, 1):
        label = f"{case['id']} {case['title']} ({case['level']})"
        write_status(case=label, i=i, n=len(cases), phase="gør testprojektet klar …")
        proj = make_project(case, run_dir)
        st = o.State(proj)
        task = st.data["milestones"][0]["tasks"][0]
        o.CURRENT_TASK = task
        if i == 1:   # proxies/patches are made once per run, in the first project's logs
            if CLOUD_RUN:
                o.start_cloud(st, True)
                if not o.CLOUD:
                    name = {"nvidia": "NVIDIA", "gemini": "Gemini", "opencode": "OpenCode Go"}.get(args.kind, "DeepSeek")
                    raise SystemExit(f"{name}-workeren kunne ikke startes (se linjen ovenfor)")
                o.CLOUD_ONLY = True
            else:
                o.start_live(st)
        entry = {"id": uuid.uuid4().hex[:10], "run": run_id, "date": time.strftime("%Y-%m-%d %H:%M"),
                 "type": "worker", "kind": args.kind, "model": o.CLOUD_MODEL if CLOUD_RUN else args.model,
                 "case": case["id"], "case_title": case["title"], "level": case["level"], "attempts": 0}
        usd0 = o.CLOUD_SPENT.get("usd", 0) if hasattr(o, "CLOUD_SPENT") else 0
        calls0 = TOOL_CALLS
        v2 = case.get("suite") == bc.WORKER_SUITE
        if v2:
            entry["suite"] = case["suite"]
        write_status(pending=dict(entry, t0=time.time()))   # the web page saves this if the test is stopped
        base = o.git(proj, "rev-parse", "HEAD")
        note, passed_at, test_out = "", 0, ""
        # work_secs: time in run_worker (model and its tools), without the judge or waiting for the GPU.
        # The proxy times each model call: the wait for the first output, and the writing after it.
        tok_total, work_secs = 0, 0.0
        waits, rate_tokens, rate_secs = [], 0, 0.0
        try:
            for attempt in (1, 2):
                if not CLOUD_RUN:
                    wait_for_gpu()
                    work_secs += start_model(args.model)
                task["attempts"] = attempt
                write_status(phase=f"workeren arbejder (forsøg {attempt}) …")
                say(f"▶ {label}: forsøg {attempt}")
                out0, tw0 = o.CLOUD_SPENT.get("out", 0), time.time()
                WORKER_ON = True
                try:
                    result = o.run_worker(st, task, note)
                finally:
                    WORKER_ON = False
                    work_secs += time.time() - tw0
                    px = o.LIVE_CLOUD if CLOUD_RUN else o.LIVE
                    # cloud: output tokens as the API reported them, a running total; local: the proxy's
                    # count, which run_worker resets at the start of every attempt
                    tok_total += (o.CLOUD_SPENT.get("out", 0) - out0) if CLOUD_RUN else (px.total_tokens if px else 0)
                    if px:
                        waits += px.waits
                        rate_tokens += px.rate_tokens
                        rate_secs += px.rate_secs
                ok, test_out = o.run_test(st, task)
                say(f"  synlig test: {'bestået' if ok else 'fejlede'}")
                entry["attempts"] = attempt
                if ok:
                    passed_at = attempt
                    break
                note = ("Testen fejlede. Output fra testen:\n" + o.tail(test_out, 40, 4000) +
                        "\nRet fejlen, så testen består. Ret ikke testen.")
            o.git(proj, "add", "-A")
            found = o.guard_check(st, task, base)
            hidden = run_dir / f"{case['id']}-hidden.py"
            hidden.write_text(case["hidden"], encoding="utf-8")
            write_status(phase="kører den skjulte test …")
            h = subprocess.run([sys.executable, "-I", str(hidden)], cwd=proj, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=300)
            m = re.search(r"HIDDEN (\d+)/(\d+)", h.stdout)
            hx, hn = (int(m.group(1)), int(m.group(2))) if m else (0, 1)
            if v2:
                steps = TOOL_CALLS - calls0
                changed = [f for f in o.git(proj, "diff", "--cached", "--name-only", base).splitlines() if f.strip()]
                extra = [f for f in changed if f not in case["task"]["files"]
                         and not f.startswith((".orch/", ".tmp/")) and "__pycache__" not in f]
                q = None
                if passed_at:   # only a solution that works is worth judging
                    write_status(phase="DeepSeek bedømmer koden …")
                    try:
                        q = quality_judge(case["task"], o.git(proj, "diff", "--cached", base))
                        entry["quality"] = q
                        say(f"  kodekvalitet: {q['total']}/100 ({q['comment'][:160]})")
                    except Exception as qe:
                        say(f"  kodekvalitet: kunne ikke bedømmes ({qe})")
                score, parts = score_v2(passed_at, hx, hn, q["total"] if q else None, extra, steps,
                                        case.get("par_steps", 25), found)
                entry.update(steps=steps, par_steps=case.get("par_steps", 25), extra_files=extra, parts=parts)
                say(f"  værktøjskald: {steps} (rimeligt: {case.get('par_steps', 25)}) · "
                    f"ekstra filer: {', '.join(extra) if extra else 'ingen'}")
            else:
                vis = {1: 50, 2: 30}.get(passed_at, 0)
                score = round(vis + 40 * hx / hn + (10 if passed_at and not found else 0))
            entry.update(passed=passed_at, hidden=f"{hx}/{hn}", guard=found, score=score,
                         result=o.tail(result, 15, 2000), test_tail=o.tail(test_out, 15, 1500))
            say(f"  skjult test: {hx}/{hn} · vagt: {'ren' if not found else '; '.join(found)[:200]}")
        except NotStarted as e:
            entry.update(down=True, down_reason=str(e), score=0)
            say(f"  ⛔ testen gælder ikke: modellen {e}")
        except Exception as e:
            say(f"  ✘ fejlede: {e}")
            entry.update(error=str(e)[:500], score=0)
            traceback.print_exc()
        if CLOUD_RUN and not tok_total:   # no output at all: is the model down, or did it just fail?
            prov = args.kind if args.kind in o.FREE_PROVIDERS else "deepseek"
            mdl = args.model if args.kind in o.FREE_PROVIDERS else o.cloud_config("deepseek").get("cloud_model", "")
            why = probe_down(prov, mdl)
            if why:
                entry.update(down=True, down_reason=why)
                say(f"  ⛔ modellen svarer ikke, testen gælder ikke: {why}")
        entry["secs"] = round(work_secs)
        entry["tokens"] = tok_total
        entry["speed_v"] = 2   # tps is pure writing speed; before this it included waiting and tools
        entry.update(worker_speed(rate_tokens, rate_secs, tok_total, work_secs))
        entry["t_first"] = round(sum(waits) / len(waits), 1) if waits else None
        if CLOUD_RUN:
            entry["usd"] = round(o.CLOUD_SPENT.get("usd", 0) - usd0, 4)
        save(entry)
        if entry.get("down"):   # not measured, so no points to show
            continue
        t = entry['secs']
        say(f"  ★ score {entry['score']}/100 på " + (f"{t} s" if t < 120 else f"{round(t / 60)} min")
            + (f" · første svar efter {entry['t_first']} s i snit" if waits else "")
            + (f" · skriver {entry['tps']} tok/s" if entry["tps"] else ""))


# ---------------------------------------------------------------- common
def save(entry):
    BENCH.mkdir(exist_ok=True)
    with open(RESULTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    write_status(pending=None)


def main():
    global o
    ap = argparse.ArgumentParser()
    ap.add_argument("type", choices=["planner", "worker"])
    ap.add_argument("--kind", required=True, choices=["local", "deepseek", "claude", "cloud", *FREE_PROVIDERS])
    ap.add_argument("--model", default="")
    ap.add_argument("--cases", default="quick", help="quick, full, easy, both, or one task's id, e.g. W2")
    args = ap.parse_args()
    if args.type == "worker" and args.kind not in ("local", "cloud", *FREE_PROVIDERS):
        raise SystemExit("worker-test: --kind local, cloud, nvidia, gemini eller opencode")
    free = args.kind in FREE_PROVIDERS
    if free and not args.model:
        raise SystemExit(f"--kind {args.kind} kræver --model")
    if args.type == "planner" and free:
        os.environ["ORCH_CLOUD_PROVIDER"] = args.kind
    if args.type == "planner" and args.kind == "cloud":
        args.kind = "deepseek"
    try:
        old = json.loads(STATUS.read_text(encoding="utf-8"))
        if old.get("running") and old.get("pid") != os.getpid() and pid_alive(old.get("pid")):
            raise SystemExit("Der kører allerede en modeltest.")
    except (OSError, ValueError):
        pass
    run_id = time.strftime("%Y%m%d-%H%M%S")
    run_dir = BENCH / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if args.type == "worker" and args.kind == "local":
        os.environ["ORCH_DSH_MODEL"] = args.model
    if args.type == "worker" and args.kind == "cloud":   # DeepSeek, whatever the page's cloud setting says
        os.environ["ORCH_CLOUD_PROVIDER"] = "deepseek"
        if not os.environ.get("ORCH_CLOUD_MODEL", "").lower().startswith("deepseek"):
            os.environ.pop("ORCH_CLOUD_MODEL", None)
    if args.type == "worker" and free:
        os.environ["ORCH_CLOUD_PROVIDER"] = args.kind
        os.environ["ORCH_CLOUD_MODEL"] = args.model
    os.environ.setdefault("ORCH_WEB", "0")
    # A web page started by a project run passes that project's settings on. The pool would swap the
    # model under test, and the user's extra rules would change the task.
    for name in ("ORCH_CLOUD_POOL", "ORCH_WORKER_EXTRA_RULES", "ORCH_WORKER_EFFORT", "ORCH_CLOUD_EFFORT", "ORCH_PLANNER_EFFORT"):
        os.environ.pop(name, None)
    os.environ["ORCH_CLAUDE_ESCALATE_AFTER"] = "0"   # the second attempt must not go to Claude
    os.environ["ORCH_WORKER_LESSONS"] = "0"      # the model itself is tested, and old results stay comparable
    import orchestrator
    o = orchestrator
    log = open(run_dir / "bench.log", "a", encoding="utf-8", buffering=1)

    class Tee:
        def __init__(self, s):
            self.s = s

        def write(self, x):
            global TOOL_CALLS
            TOOL_CALLS += x.count("▸ ")
            try:
                self.s.write(x)
            except Exception:
                pass
            log.write(x)
            return len(x)

        def flush(self):
            try:
                self.s.flush()
            except Exception:
                pass
    sys.stdout = Tee(sys.stdout or open(os.devnull, "w"))
    sys.stderr = Tee(sys.stderr or open(os.devnull, "w"))
    o.WORKER = "dsh"
    o.ask = lambda prompt, push=None: "q"        # a bench run never waits for a person
    o.notify = lambda *a, **k: None               # and never pushes to the phone
    if args.type == "worker" and args.kind == "local":
        k = o.dsh_model_context_k(args.model)
        if k:
            os.environ["ORCH_WORKER_CONTEXT_K"] = str(k)
    if args.type == "planner":
        o.worker_ctx_k = lambda: 64              # same task-size wording for every planner model
    if args.kind == "local" and strata_server.is_strata(args.model):
        if args.model not in strata_server.installed():
            raise SystemExit("Strata eller dens model er ikke hentet på denne pc")
    elif args.kind == "local":
        try:
            names = ollama_names()
        except Exception as e:
            raise SystemExit(f"Ollama svarer ikke: {e}")
        if args.model not in names and args.model + ":latest" in names:
            args.model += ":latest"
        if args.model not in names:
            raise SystemExit(f"Ollama kender ikke modellen {args.model}")
    cases = bc.pick(args.type, args.cases)
    if args.cases not in ("quick", "full", "easy", "both") and [c["id"] for c in cases] != [args.cases]:
        raise SystemExit(f"Ukendt testopgave: {args.cases}")
    label = {"local": args.model, "deepseek": args.model or "DeepSeek", "claude": "Claude" + (f" {args.model}" if args.model else ""),
             "cloud": "DeepSeek (sky)", **dict.fromkeys(FREE_PROVIDERS, args.model)}[args.kind]
    write_status(running=True, pending=None, type=args.type, kind=args.kind, model=label, cases=args.cases, run=run_id,
                 started=time.time(), i=0, n=len(cases), case="", phase="starter …")
    def _activity():   # time of the model's last output (cloud or local proxy), if any
        if not WORKER_ON:   # waiting for the graphics card, testing or judging: the model is not asked
            return time.time()
        px = (o.LIVE_CLOUD if CLOUD_RUN else o.LIVE)
        return px.last_activity if px else None
    # A planner answers in one call and may wait long for its first word, so "no output for 3 min" says little there;
    # only the error rule is used for planner tests.
    WATCH.start(say_raw, o.notify, (lambda: time.time()) if args.type == "planner" else _activity)
    say(f"Modeltest: {'planlægger' if args.type == 'planner' else 'worker'} · {label} · "
        f"{len(cases)} opgave(r)")
    try:
        (run_planner if args.type == "planner" else run_worker_bench)(args, cases, run_id)
        end = "færdig"
        say("Modeltest færdig.")
    except BaseException as e:
        end = f"stoppet: {e}"[:200]
        say(f"Modeltest stoppet: {e}")
        raise
    finally:
        # The queue starts the next test when this one no longer runs. So let go of the model first: Strata says
        # it is loaded until it is all gone, and refuses the next test's first question meanwhile.
        try:
            if args.kind == "local":   # free the local model's memory after every run, also a stopped one
                write_status(phase="slipper grafikkortet …")
                unload_model(args.model)
        finally:
            write_status(running=False, phase=end, ended=time.time())


if __name__ == "__main__":
    main()
