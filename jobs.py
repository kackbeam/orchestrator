"""🧰 I gang lige nu: the programs the orchestrator has started, for the web page's window.

Everything is started by the web page or by a run, so the list is the process trees under those. Only looks:
nothing here can start or stop a program. Windows only (Win32_Process); elsewhere the list is empty."""
import json, os, re, subprocess, threading, time

QUERY = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
         "@(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,Name,CommandLine,CreationDate,KernelModeTime,UserModeTime,WorkingSetSize |"
         " Where-Object { $_.CreationDate } | ForEach-Object { [pscustomobject]@{pid=[int]$_.ProcessId;parent=[int]$_.ParentProcessId;name=$_.Name;cmd=\"$($_.CommandLine)\";"
         "started=([DateTimeOffset]$_.CreationDate).ToUnixTimeMilliseconds()/1000;cpu=($_.KernelModeTime+$_.UserModeTime)/1e7;mem=[long]$_.WorkingSetSize} }) | ConvertTo-Json -Compress")
NOISE = {"conhost.exe", "nvidia-smi.exe", "tasklist.exe", "taskkill.exe", "git.exe"}   # helpers that live for a moment
SHELLS = {"powershell.exe", "pwsh.exe", "bash.exe", "sh.exe", "cmd.exe"}
SECRET = re.compile(r"(?i)((?:[?&]k|[\w-]*(?:key|token|secret|password|authorization))[\"']?\s*[=: ]\s*[\"']?(?:Bearer\s+)?)[^\s\"'&;]+|\b(?:sk|nvapi|ghp|gho)[-_][\w-]{8,}")
BUSY = 0.02   # cores: below this a program is only waiting
_LOCK, _LAST = threading.Lock(), {"t": 0, "rows": [], "cpu": {}, "rate": {}}


def read_processes():
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", QUERY], capture_output=True, timeout=15,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    rows = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    return rows if isinstance(rows, list) else [rows]


def clean(cmd):
    """The command without dsh's fixed beginning and without keys."""
    m = re.search(r'\s-(?:Command|c)\s+"?(.*?)"?\s*$', cmd, re.S | re.I) if re.search(r"(?i)(powershell|pwsh|bash|\bsh)(\.exe)?\"?\s", cmd[:200]) else None
    text = m[1] if m else cmd
    text = re.sub(r"^\s*(?:(?:\[Console\]::OutputEncoding|\$OutputEncoding)\s*=[^;]*;\s*)+", "", text)
    return SECRET.sub(lambda s: (s[1] or "") + "***", text).strip()


def describe(p):
    """What a process is: (kind, icon, title), or None for one that is only a step on the way.
    kind "job": what is under it belongs to it. "open": what is under it is listed for itself."""
    name, cmd = p["name"].lower(), p["cmd"]
    if m := re.search(r"orchestrator\.py\"?\s+(run|tip|gate)\b", cmd):
        return {"run": None, "tip": ("job", "💡", "Planlæggeren eller Claude ser på opgaven"), "gate": ("open", "🧪", "Milepælens afsluttende test")}[m[1]]
    if re.search(r"\bbench\.py\b", cmd) and name.startswith("python"):
        return "open", "🧪", "Modeltest"
    if re.search(r"\bdocs_sync\.py\b", cmd):
        return "job", "📄", "Opdaterer README og wiki"
    if re.search(r"\bspeed_test\.py\b", cmd):
        return "job", "⚡", "Måler en models fart"
    if "craft_proxy.py" in cmd or name.startswith("craft-anything"):
        return "job", "🧰", "Craft Anything (værktøjer, som workeren kan bruge)"
    if m := re.search(r"\bghidra\.py\"?\s+([^|;\n\"]+)", cmd):
        return "job", "🐉", "Ghidra: " + " ".join(m[1].split())
    if "analyzeheadless" in cmd.lower():
        return "job", "🐉", "Ghidra analyserer et program"
    if name.startswith("deepseek harness") or "dsh.cmd" in cmd:
        return "open", "🤖", "Workeren (dsh)"
    if name.startswith("claude") or re.search(r"\bclaude(\.exe|\.cmd)?\"?\s+-p\b", cmd):
        return "open", "🟠", "Claude Code"
    if name.startswith("ollama") or re.search(r"strata|neutrino|llama-server", name):
        return "job", "🧠", "Lokal model"
    if name in SHELLS and not re.search(r"(?i)\s[/-]c", cmd):
        return None
    text = " ".join(clean(cmd).split())
    if name in SHELLS or name.startswith(("python", "node")):
        return "job", "💻", text[:140] + ("…" if len(text) > 140 else "") if text else p["name"]
    return "job", "🔧", p["name"].removesuffix(".exe")


def build(rows, roots, now, rate=None):
    """rows: read_processes(). roots: {pid: project name, or "" for the web page itself}. rate: {pid: cores in use}, None = not measured yet."""
    by, kids = {p["pid"]: p for p in rows}, {}
    for p in rows:
        up = by.get(p["parent"])
        if up and up is not p and up["started"] <= p["started"] + 1:   # Windows reuses pids: a parent is older than its child
            kids.setdefault(up["pid"], []).append(p)
    out, seen = [], set()

    def under(p):
        res = [p]
        for x in res:
            res += [c for c in kids.get(x["pid"], []) if c not in res]
        return res

    def add(p, d, project, members):
        cores = None if rate is None else sum(rate.get(m["pid"], 0) for m in members)
        out.append({"pid": p["pid"], "project": project, "icon": d[1], "title": d[2], "command": clean(p["cmd"])[:2000], "main": d[0] == "open",
                    "secs": max(0, int(now - p["started"])), "mem": sum(m["mem"] for m in members), "cores": cores,
                    "java": any(m["name"].lower().startswith("java") for m in members)})

    def walk(p, project, parent_open):
        if p["pid"] in seen:
            return
        seen.add(p["pid"])
        m = re.search(r"orchestrator\.py\"?\s+run\s+(?:\"([^\"]+)\"|(\S+))", p["cmd"])
        if m:
            project = re.split(r"[\\/]", (m[1] or m[2]).rstrip("\\/"))[-1]
        if p["name"].lower() in NOISE or QUERY[:40] in p["cmd"]:
            return
        d = None if p["pid"] in roots else describe(p)
        if d and d[0] == "job":
            members = under(p)
            seen.update(x["pid"] for x in members)
            return add(p, d, project, members)
        if d and d[2] != parent_open:          # dsh is several processes inside each other: one line
            own = [p]
            for x in own:
                own += [c for c in kids.get(x["pid"], []) if c not in own and (describe(c) or ("", "", ""))[2] == d[2]]
            add(p, d, project, own)
            parent_open = d[2]
        for c in sorted(kids.get(p["pid"], []), key=lambda x: x["started"]):
            walk(c, project, parent_open)

    for pid, name in roots.items():
        if pid in by:
            walk(by[pid], name, None)
    busy = any(j["icon"] == "🐉" and j["java"] for j in out)
    for j in out:
        j["queued"] = busy and j["icon"] == "🐉" and not j.pop("java") and j["secs"] >= 3   # one Ghidra at a time per project
        j.pop("java", None)
    return out


def info(roots):
    if os.name != "nt":
        return {"jobs": [], "error": "Listen kan kun vises på Windows."}
    with _LOCK:
        now = time.time()
        if now - _LAST["t"] > 2:
            rows = read_processes()
            now = time.time()
            cpu, gone = {(p["pid"], p["started"]): p["cpu"] for p in rows}, now - _LAST["t"]
            old = _LAST["cpu"]
            rate = None if not old or gone > 30 else {k[0]: max(0, v - old.get(k, 0)) / gone for k, v in cpu.items() if k in old or now - k[1] < gone + 1}
            _LAST.update(t=now, rows=rows, cpu=cpu, rate=rate)
        jobs = build(_LAST["rows"], roots, now, _LAST["rate"])
    for j in jobs:
        c = j.pop("cores")
        j["cpu"] = None if c is None else round(100 * c / (os.cpu_count() or 1), 1)
        j["busy"] = None if c is None else c >= BUSY
    return {"jobs": jobs, "error": ""}
