"""Keep README.md, README.da.md and the GitHub wiki in step with the code.

Runs after every commit, merge and pull in the main folder (git post-commit and post-merge hooks, see
--install); in a git worktree it does nothing, the work is documented when it reaches the main folder. It waits a minute so a
burst of commits is handled in one go, reads the new commits, and asks DeepSeek which parts of the
docs they change. The edits are small find/replace changes; README edits become a "Docs:" commit,
wiki edits a commit in the wiki. Both are pushed.

  python docs_sync.py --install   put the hooks in .git/hooks
  python docs_sync.py --uninstall remove them again
  python docs_sync.py             sync now (what the hooks run, in the background)
  python docs_sync.py --dry-run   show the edits without writing anything

Turn it off for one commit with ORCH_DOCS_SYNC=0, or for good with an empty file .docs-sync-off.
Log: .git/docs-sync.log.  Last synced commit: .git/docs-sync-last.
"""
import argparse, datetime, os, re, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GITDIR = ROOT / ".git"
LOG = GITDIR / "docs-sync.log"
LAST = GITDIR / "docs-sync-last"
LOCK = GITDIR / "docs-sync.lock"
WIKI = ROOT / ".wiki-cache"
WIKI_URL = "https://github.com/kackbeam/orchestrator.wiki.git"
READMES = ["README.md", "README.da.md"]
DOC_ONLY = re.compile(r"^(README(\.da)?\.md|BRUG\.md|docs/|examples/|\.gitignore$|.*\.md$)")
DIFF_MAX = 90_000
HOOK_NAMES = ("post-commit", "post-merge")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

HOOK = """#!/bin/sh
# docs_sync: keep README and wiki in step with the code (python docs_sync.py --uninstall removes it)
[ "$ORCH_DOCS_SYNC" = "0" ] && exit 0
cd "$(git rev-parse --show-toplevel)" || exit 0
[ -f .docs-sync-off ] && exit 0
python docs_sync.py --spawn >/dev/null 2>&1
exit 0
"""


def log(msg):
    line = f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def git(*args, cwd=ROOT, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NOWIN)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def push(cwd):
    for i in range(4):
        r = subprocess.run(["git", "push", "-q"], cwd=cwd, capture_output=True, text=True, creationflags=NOWIN)
        if r.returncode == 0:
            return True
        time.sleep(2 ** (i + 1))
    log(f"  push fejlede i {cwd.name}: {(r.stderr or '').strip()[:200]}")
    return False


# ---------------------------------------------------------------- what not to publish
def secrets():
    """Strings that must never appear in the public docs."""
    out = []
    for f in ("web-token.txt", "notify.txt"):
        try:
            for l in (ROOT / f).read_text(encoding="utf-8").splitlines():
                l = l.strip()
                if l and not l.startswith("#"):
                    out.append(l.split("/")[-1])
        except OSError:
            pass
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if len(user) >= 3:
        out.append(user)
    for k in ("DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY"):
        if len(os.environ.get(k, "")) > 12:
            out.append(os.environ[k])
    return [s for s in out if len(s) >= 3]


LEAK_RE = re.compile(r"[A-Za-z]:\\Users\\|/Users/|\btail[0-9a-f]{4,}\.ts\.net\b|\b100\.(?:\d{1,3}\.){2}\d{1,3}\b|\bsk-[A-Za-z0-9]{8,}|"
                     r"[\w.+-]+@(?!users\.noreply)[\w-]+\.[\w.]+")


def leaks(text, known):
    hits = [m.group(0) for m in LEAK_RE.finditer(text)]
    low = text.lower()
    hits += ["(hemmelighed)" for s in known if s.lower() in low]
    return hits


# ---------------------------------------------------------------- the model call
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "edits": {"type": "array", "items": {"type": "object", "properties": {
            "file": {"type": "string"}, "find": {"type": "string"}, "replace": {"type": "string"}},
            "required": ["file", "find", "replace"]}},
        "new_pages": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "content": {"type": "string"}}, "required": ["name", "content"]}},
    },
    "required": ["summary", "edits", "new_pages"],
}

SYSTEM = """You keep the documentation of "Orchestrator" (a Python tool that plans software work and
hands small tasks to AI coding agents, with a web view) in step with its code.

You get the new commits (messages and diff) and the current docs:
- README.md: English overview. README.da.md: the same overview in Danish. Keep them mirrored: a change
  in one is made in the other, in its language.
- wiki/*.md: the English wiki. The program's interface is Danish; the wiki gives Danish labels with an
  English explanation, e.g. **⏸ Pause**, *Venter på et baggrundsjob* (waiting on a background job).
- wiki/*-da.md: the same wiki pages in Danish (Page.md and Page-da.md). Keep them mirrored: a change
  in one page is made in its other-language page too, in its language. A new page needs both versions.

Decide which user-visible behaviour the commits add or change, and update the docs to match:
- Only document what the diff really shows. Never guess or invent features, options or numbers.
- Internal refactoring, bug fixes with no visible change, tests and log wording need no doc change:
  then return no edits. Most commits need few or no edits.
- Keep the README short (a row in the features table and/or a sentence or two in the right section);
  put details in the wiki page that covers the area. Make a new wiki page only for a big new feature,
  and then also link it in wiki/_Sidebar.md and wiki/Home.md.
- If a commit changes or removes something the docs describe, correct or remove that text.
- Match the existing style: short plain sentences, the same headings, tables and bullet format.
- Never write secrets, keys, personal names, e-mail addresses, local paths (C:\\Users\\...), IP
  addresses or host names. Write <project> or similar instead.

Each edit is an exact find/replace in one file:
- "file": "README.md", "README.da.md" or "wiki/<Page>.md" (an existing page).
- "find": text copied EXACTLY from the current file (one or more whole lines), unique in that file.
- "replace": the new text. To insert, repeat the found text and add yours before or after it.
"new_pages": {"name": "Page-Name", "content": "# Title ..."} for a new wiki page (name without .md).
"summary": one short English line describing the doc change (or "no doc change").
Answer with JSON: {"summary": ..., "edits": [...], "new_pages": [...]}"""


def ask_model(user):
    os.environ.setdefault("ORCH_WEB", "0")
    os.environ["ORCH_NO_LIVE"] = "1"
    sys.path.insert(0, str(ROOT))
    import orchestrator as o

    class Quiet(o.DeepSeekPlanner):   # no project spend ledger
        pass
    p = Quiet()
    r = p.call(SYSTEM, user, SCHEMA)
    u = p.last_usage or {}
    hit = u.get("prompt_cache_hit_tokens", 0)
    usd = o.cloud_price(p.model, u.get("prompt_cache_miss_tokens", max(0, (u.get("prompt_tokens") or 0) - hit)),
                        hit, u.get("completion_tokens") or 0)
    log(f"  DeepSeek ({p.model}): {u.get('prompt_tokens', 0)} ind / {u.get('completion_tokens', 0)} ud, ca. ${usd:.4f}")
    return r


# ---------------------------------------------------------------- one sync round
def wiki_ready():
    if (WIKI / ".git").exists():
        git("pull", "-q", "--rebase", cwd=WIKI, check=False)
    else:
        r = subprocess.run(["git", "clone", "-q", WIKI_URL, str(WIKI)], capture_output=True, text=True, creationflags=NOWIN)
        if r.returncode:
            raise RuntimeError(f"kunne ikke hente wikien: {r.stderr.strip()[:200]}")
    return {f"wiki/{p.name}": p for p in sorted(WIKI.glob("*.md"))}


def code_commits(base, head):
    # up to `head`, the commit this round was started on: a commit made during the round is left for the next one
    rng = f"{base}..{head}" if base else f"{head}~1..{head}"
    out = []
    for sha in git("rev-list", "--reverse", rng).split():
        msg = git("log", "-1", "--format=%s", sha)
        files = [f for f in git("show", "--name-only", "--format=", sha).splitlines() if f]
        if msg.startswith("Docs:") or not files or all(DOC_ONLY.match(f) for f in files):
            continue
        out.append(sha)
    return out


def sync_round(base, dry):
    head = git("rev-parse", "HEAD")
    shas = code_commits(base, head)
    if not shas:
        return head, "intet at gøre"
    log(f"Docs-sync for {len(shas)} commit(s): {', '.join(s[:7] for s in shas)}")
    parts, size = [], 0
    for sha in shas:
        msg = git("log", "-1", "--format=%h %s%n%n%b", sha)
        diff = git("show", "--format=", "--stat", "--patch", sha, "--", ".", ":(exclude)*.md", ":(exclude)docs/")
        block = f"### commit {msg.strip()}\n{diff}\n"
        if size + len(block) > DIFF_MAX:
            block = block[:max(2000, DIFF_MAX - size)] + "\n[... diff forkortet ...]\n"
        parts.append(block)
        size += len(block)
        if size >= DIFF_MAX:
            break
    pages = wiki_ready()
    files = {f: (ROOT / f) for f in READMES} | pages
    docs = "".join(f"\n===== FILE: {n} =====\n{p.read_text(encoding='utf-8')}" for n, p in files.items())
    user = f"# NEW COMMITS\n{''.join(parts)}\n\n# CURRENT DOCS\n{docs}"
    r = ask_model(user)
    log(f"  model: {r.get('summary', '')[:200]}")
    known, changed, skipped = secrets(), {}, []
    text = {n: p.read_text(encoding="utf-8") for n, p in files.items()}
    for e in r.get("edits") or []:
        f, find, rep = str(e.get("file", "")), str(e.get("find", "")), str(e.get("replace", ""))
        if f not in text:
            skipped.append(f"{f}: ukendt fil"); continue
        if not find or text[f].count(find) != 1:
            skipped.append(f"{f}: teksten findes {text[f].count(find) if find else 0} gange"); continue
        bad = leaks(rep, known)
        if bad:
            skipped.append(f"{f}: kunne afsløre private oplysninger"); continue
        text[f] = text[f].replace(find, rep)
        changed[f] = True
    new = {}
    for pg in r.get("new_pages") or []:
        name, body = str(pg.get("name", "")), str(pg.get("content", ""))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{1,60}", name) or f"wiki/{name}.md" in text:
            skipped.append(f"ny side {name!r}: ugyldigt navn eller findes"); continue
        if leaks(body, known) or len(body) < 200:
            skipped.append(f"ny side {name}: afvist"); continue
        new[f"wiki/{name}.md"] = body
    for s in skipped:
        log(f"  sprunget over: {s}")
    if dry:
        for f in changed:
            log(f"  (dry-run) ville ændre {f}")
        for f in new:
            log(f"  (dry-run) ville oprette {f}")
        return head, "dry-run"
    summary = re.sub(r"\s+", " ", r.get("summary") or "docs")[:120]
    # README: only when the user has no uncommitted README edits of their own
    rd = [f for f in READMES if f in changed]
    if rd:
        dirty = git("status", "--porcelain", "--", *READMES)
        if dirty:
            log("  README har egne ucommittede ændringer; README springes over denne gang")
        else:
            for f in rd:
                (ROOT / f).write_text(text[f], encoding="utf-8", newline="\n")
            git("add", "--", *rd)
            git("commit", "-q", "-m", f"Docs: {summary}\n\nAutomatisk opdateret af docs_sync.py ud fra "
                f"{', '.join(s[:7] for s in shas)}.")
            push(ROOT)
            log(f"  README committet og pushet: {', '.join(rd)}")
    wk = [f for f in changed if f.startswith("wiki/")]
    if wk or new:
        for f in wk:
            files[f].write_text(text[f], encoding="utf-8", newline="\n")
        for f, body in new.items():
            (WIKI / f[5:]).write_text(body, encoding="utf-8", newline="\n")
        git("add", "-A", cwd=WIKI)
        git("commit", "-q", "-m", f"{summary} (from {', '.join(s[:7] for s in shas)})", cwd=WIKI)
        push(WIKI)
        log(f"  wiki committet og pushet: {', '.join([f[5:] for f in wk] + [f[5:] for f in new])}")
    if not rd and not wk and not new:
        log("  ingen ændringer i dokumentationen")
    return git("rev-parse", "HEAD"), "ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--spawn", action="store_true", help="start a background sync and return at once")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--wait", type=int, default=60, help="seconds to wait for more commits first")
    a = ap.parse_args()
    if not GITDIR.is_dir():     # a worktree: .git is a file, and the branch is not what the docs describe
        if a.install or a.uninstall:
            print("Kør kommandoen i hovedmappen, ikke i et worktree.")
        return
    hooks = [GITDIR / "hooks" / name for name in HOOK_NAMES]
    if a.install:
        for hook in hooks:
            if hook.exists() and "docs_sync" not in hook.read_text(encoding="utf-8", errors="replace"):
                print(f"Der ligger allerede en anden hook: {hook}")
                continue
            hook.write_text(HOOK, encoding="utf-8", newline="\n")
            hook.chmod(0o755)
            print(f"Hook installeret: {hook}")
        if not LAST.exists():
            LAST.write_text(git("rev-parse", "HEAD"), encoding="utf-8")
        return
    if a.uninstall:
        for hook in hooks:
            if hook.exists() and "docs_sync" in hook.read_text(encoding="utf-8", errors="replace"):
                hook.unlink()
        print("Hooks fjernet.")
        return
    if a.spawn:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | NOWIN
        subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=ROOT, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)
        return
    if os.environ.get("ORCH_DOCS_SYNC") == "0" or (ROOT / ".docs-sync-off").exists():
        return
    # one sync at a time; a stale lock (crash) is ignored after 30 min
    try:
        if LOCK.exists() and time.time() - LOCK.stat().st_mtime > 1800:
            LOCK.unlink()
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        return   # the running sync picks up the new commit in its next round
    try:
        if not a.dry_run and a.wait:
            time.sleep(a.wait)
        for _ in range(5):
            base = LAST.read_text(encoding="utf-8").strip() if LAST.exists() else ""
            if base and git("rev-parse", "HEAD") == base:
                break
            head, what = sync_round(base, a.dry_run)
            if a.dry_run:
                break
            LAST.write_text(head, encoding="utf-8")
    except Exception as e:
        log(f"Docs-sync fejlede: {e}")
    finally:
        try:
            LOCK.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
