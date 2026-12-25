"""Add a project from the web page ("➕ Tilføj projekt"): a folder on this PC, or one of the user's own GitHub repositories.

A folder with a plan (.orch/plan.json) goes on the list as it is. Any other folder gets a plan with the user's goal.
A folder that is not a git project becomes one, because the planner only sees files git knows and every task ends in a
commit. GitHub goes through GitHub CLI (`gh`) and its login on this PC, so no token is handled here.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import project_delete
from reverse import Problem, check_root

HERE = Path(__file__).resolve().parent
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GOAL_MAX = 100_000
FILES_MAX = 5000            # in the first commit of a folder that was not a git project
BYTES_MAX = 500 * 2**20
REPO = re.compile(r"[\w.-]+/[\w.-]+")
# Written only when a folder that becomes a git project has no .gitignore: what must never be committed by accident
IGNORE = "node_modules/\n__pycache__/\n.venv/\nvenv/\n.env\n.env.*\n*.pem\n*.key\n"
_ADD_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_JOB = {}                   # the latest download: {state, repo, pct, path, message}


def run(cmd, timeout=60):
    # Never a question nobody can see: a missing login must fail instead
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GH_PROMPT_DISABLED": "1"}
    try:
        return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=env, stdin=subprocess.DEVNULL, creationflags=NOWIN)
    except subprocess.TimeoutExpired:
        raise Problem(f"{Path(str(cmd[0])).stem} svarede ikke inden for {timeout} sekunder")
    except OSError as e:
        raise Problem(f"{Path(str(cmd[0])).stem} kunne ikke startes ({e.strerror or e})")


def git(proj, *args, timeout=60):
    r = run(["git", "-C", proj, "-c", "core.quotepath=off", "-c", "core.safecrlf=false", *args], timeout)
    if r.returncode:
        raise Problem(f"git fejlede: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


# ---------------------------------------------------------------- a folder
def github_name(folder):
    """"owner/name" when the folder is a copy of a GitHub repository, else ""."""
    try:
        text = (Path(folder) / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r"^\s*url\s*=\s*\S*github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?\s*$", text, re.M)
    return m[1] if m else ""


def read_plan(proj):
    """The folder's plan, or None when it has none."""
    f = Path(proj) / ".orch" / "plan.json"
    if not f.exists():
        return None
    try:
        plan = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = None
    if not isinstance(plan, dict) or not isinstance(plan.get("milestones"), list) or not str(plan.get("goal") or "").strip():
        raise Problem("Mappen har en plan (.orch\\plan.json), men den kan ikke læses")
    return plan


def check(path, others=()):
    """What the folder is, for the page. `others` are the projects on the list. Raises Problem when it cannot be a project."""
    text = str(path or "").strip().strip('"')
    if not re.match(r"[A-Za-z]:[\\/]", text) or not Path(text).is_dir():
        raise Problem("Mappen findes ikke på pc'en")
    proj = Path(text).resolve()
    others = [Path(o).resolve() for o in others]
    listed = proj in others
    if not listed:
        no = project_delete.why_not(proj, [o for o in others if o != proj])
        system = [os.environ.get(k) for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)")]
        if not no and any(s and project_delete.inside(proj, s) for s in system):
            no = "Mappen hører til Windows eller et installeret program"
        if no:
            raise Problem(f"{no}. Vælg en anden mappe")
        for up in proj.parents:
            if (up / ".orch" / "plan.json").is_file():
                raise Problem(f"Mappen ligger inde i projektet {up.name}. Vælg en mappe uden for det")
            if not (proj / ".git").exists() and (up / ".git").exists():
                raise Problem(f"Mappen er en del af git-projektet {up.name}. Vælg hele projektet: {up}")
    plan = read_plan(proj)
    return {"path": str(proj), "name": proj.name, "listed": listed, "plan": plan is not None,
            "milestones": len(plan["milestones"]) + int(plan.get("offset") or 0) if plan else 0,
            "git": (proj / ".git").exists(), "github": github_name(proj)}


def remove_tree(path):
    """Also git's own files, which are read-only."""
    def again(func, p, _):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onexc=again) if path.exists() else None


def first_files(proj):
    """Stage everything in a new git project, unless that is clearly not what the user wants."""
    names = [n for n in git(proj, "ls-files", "--others", "--exclude-standard", "-z", timeout=120).split("\0") if n]
    nested = [n for n in names if n.endswith("/")]
    if nested:
        raise Problem(f"Der ligger et andet git-projekt i mappen ({nested[0].rstrip('/')}). Vælg det i stedet")
    size = 0
    for n in names:
        try:
            size += (proj / n).lstat().st_size
        except OSError:
            pass
    if len(names) > FILES_MAX or size > BYTES_MAX:
        raise Problem(f"Mappen er ikke et git-projekt, og den har {len(names)} filer ({size // 2**20} MB). Det er for meget at "
                      "lægge i git på én gang. Læg en .gitignore i mappen med det, der ikke er kode, og prøv igen")
    git(proj, "add", "-A", timeout=300)


def init(proj, goal):
    """Give the folder a plan with this goal. When something fails, the folder is left as it was."""
    ignore, orch = proj / ".gitignore", proj / ".orch"
    before = ignore.read_bytes() if ignore.exists() else None
    had_orch, new_git = orch.exists(), not (proj / ".git").exists()
    try:
        if new_git:
            git(proj, "init", "-q", "-b", "main")
            if before is None:
                ignore.write_text(IGNORE, encoding="utf-8")
        if b".orch/logs/" not in (ignore.read_bytes() if ignore.exists() else b""):
            with open(ignore, "a", encoding="utf-8") as f:
                f.write("\n.orch/logs/\n")
        orch.mkdir(exist_ok=True)
        tmp = orch / "plan.json.tmp"
        tmp.write_text(json.dumps({"goal": goal, "offset": 0, "milestones": []}, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, orch / "plan.json")
        if new_git:
            first_files(proj)
            git(proj, "commit", "-q", "-m", "Orchestrator initialiseret", timeout=300)
        else:       # only these two: what the user has staged or changed is not ours to commit
            ours = [f for f in (".gitignore", ".orch/plan.json") if run(["git", "-C", proj, "check-ignore", "-q", f]).returncode]
            git(proj, "add", "--", *ours)
            if git(proj, "status", "--porcelain", "--", *ours).strip():
                git(proj, "commit", "-q", "-m", "Orchestrator initialiseret", "--", *ours, timeout=300)
    except (Problem, OSError) as e:
        if new_git:
            remove_tree(proj / ".git")
        if had_orch:
            (orch / "plan.json").unlink(missing_ok=True)
        else:
            remove_tree(orch)
        if before is None:
            ignore.unlink(missing_ok=True)
        else:
            ignore.write_bytes(before)
        if not new_git:
            run(["git", "-C", proj, "reset", "-q", "--", ".gitignore", ".orch/plan.json"])
        raise e if isinstance(e, Problem) else Problem(f"Mappen kan ikke skrives til ({e.strerror or e})")


def add(path, goal, others, register):
    """Put a folder on the list. A folder without a plan needs a goal. Returns what check() says."""
    with _ADD_LOCK:
        info = check(path, others)
        if not info["plan"]:
            goal = str(goal or "").replace("\r\n", "\n").strip()
            if not goal:
                raise Problem("Skriv, hvad der skal laves i projektet")
            if len(goal) > GOAL_MAX:
                raise Problem(f"Målet er for langt (højst {GOAL_MAX} tegn)")
            init(Path(info["path"]), goal)
        register(info["path"])
    return info


# ---------------------------------------------------------------- GitHub
def gh(*args, timeout=60):
    exe = shutil.which("gh") or os.path.join(os.environ.get("ProgramFiles", ""), "GitHub CLI", "gh.exe")
    if not os.path.isfile(exe):
        raise Problem("GitHub CLI er ikke installeret på pc'en. Hent den på cli.github.com, og kør så: gh auth login")
    return [exe, *args] if timeout is None else run([exe, *args], timeout)


def repos():
    """The user's own repositories, the newest first."""
    r = gh("repo", "list", "--limit", "500", "--json", "nameWithOwner,description,isPrivate,isArchived,pushedAt")
    if r.returncode:
        if r.returncode == 4 or "auth login" in r.stderr:
            raise Problem("Pc'en er ikke logget ind på GitHub. Kør på pc'en: gh auth login")
        raise Problem(f"GitHub svarede med en fejl: {r.stderr.strip()[:200]}")
    try:
        rows = json.loads(r.stdout)
    except ValueError:
        raise Problem("GitHub svarede med noget, der ikke kan læses")
    rows.sort(key=lambda x: x.get("pushedAt") or "", reverse=True)
    return [{"repo": x["nameWithOwner"], "text": x.get("description") or "", "private": bool(x.get("isPrivate")),
             "archived": bool(x.get("isArchived"))} for x in rows]


def on_pc(projects, folders):
    """{"owner/name" in lower case: folder} for the projects on the list and the folders right inside `folders`."""
    out = {}
    for p in projects:
        out.setdefault(github_name(p).lower(), str(p))
    for d in folders:
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_dir():
                        out.setdefault(github_name(e.path).lower(), e.path)
        except OSError:
            continue
    out.pop("", None)
    return out


def job():
    return dict(_JOB)


def clone(repo, root):
    """Start to download one of the user's repositories into its own folder in `root`. job() tells how it goes."""
    repo = str(repo or "")
    if not REPO.fullmatch(repo) or repo.lower() not in {r["repo"].lower() for r in repos()}:
        raise Problem("Det er ikke et af dine egne repositories på GitHub")
    root = check_root(root)
    dest = root / repo.split("/")[1]
    with _JOB_LOCK:
        if _JOB.get("state") == "working":
            raise Problem(f"{_JOB['repo']} er ved at blive hentet. Vent, til det er færdigt")
        if dest.exists():
            if github_name(dest).lower() != repo.lower():
                raise Problem(f"Der ligger allerede noget andet i {dest}. Vælg en anden mappe at hente til")
            _JOB.clear()
            _JOB.update(state="done", repo=repo, path=str(dest))
            return job()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise Problem(f"Kan ikke oprette mappen {root}: {e.strerror or e}")
        cmd = gh("repo", "clone", repo, str(dest), "--", "--progress", timeout=None)
        _JOB.clear()
        _JOB.update(state="working", repo=repo, pct=0, path=str(dest), at=time.time())
    threading.Thread(target=_clone, args=(cmd,), daemon=True).start()
    return job()


def _clone(cmd):
    # A dead connection ends after a minute instead of never
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GH_PROMPT_DISABLED": "1",
           "GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60"}
    said = ""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env,
                             creationflags=NOWIN)
        with p.stderr:
            while piece := p.stderr.read1(4096):
                said = (said + piece.decode("utf-8", "replace"))[-2000:]
                m = re.findall(r"Receiving objects:\s+(\d+)%", said)
                if m:
                    _JOB["pct"] = int(m[-1])
        code = p.wait()
    except OSError as e:
        code, said = 1, str(e)
    if code:
        lines = [l.strip() for l in re.split(r"[\r\n]+", said) if re.search(r"fatal|error|denied|not found", l, re.I)]
        _JOB.update(state="error", message=f"{_JOB['repo']} kunne ikke hentes: {(lines[-1] if lines else said.strip()[-200:])[:300]}")
    else:
        _JOB.update(state="done")
