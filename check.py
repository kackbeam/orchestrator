"""Checks before a commit: Python syntax, the page's JavaScript and all tests.

A running project picks up new code by itself between tasks, so broken code must not get that far.

  python check.py             run all checks now
  python check.py --install   run them before every commit (git pre-commit hook)
  python check.py --uninstall remove the hook again

A commit with only documentation is not checked. Skip the checks once with `git commit --no-verify`."""
import ast, os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOOK_FILE = ROOT / ".git" / "hooks" / "pre-commit"
HOOK = """#!/bin/sh
# orchestrator check.py: syntax, JavaScript and tests before a commit (python check.py --uninstall removes it)
cd "$(git rev-parse --show-toplevel)" || exit 0
exec python check.py --hook
"""
NO_CHECK = re.compile(r"\.(?:md|png|svg|jpg)$|^\.gitignore$", re.I)
TEST_TIMEOUT = 180


def clean_env():
    """Without git's own variables: a hook sets GIT_DIR and GIT_INDEX_FILE, and the tests' git commands in
    their temporary folders would then work on this repository. And with a port nobody answers on, so a test
    cannot make a real Strata let go of its model. Neutrino is not installed in a test for the same reason."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", ORCH_STRATA_PORT="1", ORCH_NEUTRINO_PORT="1",
               ORCH_NEUTRINO_DIR=str(ROOT / "no-neutrino"))
    return env


def python_errors():
    out = []
    for f in sorted([*ROOT.glob("*.py"), *(ROOT / "tests").glob("*.py")]):
        try:
            ast.parse(f.read_text(encoding="utf-8-sig"), str(f))
        except SyntaxError as e:
            out.append(f"{f.name}:{e.lineno}: {e.msg}")
    return out


def page_script(source):
    """The JavaScript of the web page (PAGE in webview.py), with the values the server fills in."""
    page = next(ast.literal_eval(n.value) for n in ast.parse(source).body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE")
    return re.sub(r"@@ROOT@@", '""', "\n;\n".join(re.findall(r"<script>(.*?)</script>", page, re.S)))


def script_error():
    """What node says about the page's JavaScript, "" when it is fine, None without node."""
    node = shutil.which("node")
    if not node:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "page.js"
        f.write_text(page_script((ROOT / "webview.py").read_text(encoding="utf-8")), encoding="utf-8")
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return "" if r.returncode == 0 else r.stderr.strip()[:1500]


def run_test_file(f):
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", f.name], cwd=ROOT,
                           env=clean_env(), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=TEST_TIMEOUT)
        ok, out = r.returncode == 0, r.stderr
    except subprocess.TimeoutExpired:
        ok, out = False, f"timeout efter {TEST_TIMEOUT} s"
    n = re.search(r"Ran (\d+) test", out)
    return f.name, ok, int(n.group(1)) if n else 0, time.time() - t0, out


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg in ("--install", "--uninstall"):
        mine = not HOOK_FILE.exists() or "check.py" in HOOK_FILE.read_text(encoding="utf-8", errors="replace")
        if not mine:
            sys.exit(f"Der ligger allerede en anden hook: {HOOK_FILE}")
        if arg == "--install":
            HOOK_FILE.write_text(HOOK, encoding="utf-8", newline="\n")
            HOOK_FILE.chmod(0o755)
            print(f"Hook installeret: {HOOK_FILE}")
        else:
            HOOK_FILE.unlink(missing_ok=True)
            print("Hook fjernet.")
        return
    if arg == "--hook":
        r = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode == 0 and all(NO_CHECK.search(f) for f in r.stdout.splitlines()):
            return
    t0, bad = time.time(), python_errors()
    for e in bad:
        print(f"✘ syntaks: {e}")
    if bad:
        sys.exit(1)
    js = script_error()
    print("– JavaScript: node findes ikke, sprunget over" if js is None else f"✘ JavaScript:\n{js}" if js else "✔ JavaScript")
    with ThreadPoolExecutor(min(6, os.cpu_count() or 2)) as pool:
        rows = list(pool.map(run_test_file, sorted((ROOT / "tests").glob("test_*.py"))))
    for name, ok, _, secs, out in rows:
        if not ok:
            print(f"✘ {name} ({secs:.0f} s)\n{out.strip()[-3000:]}")
    failed = sum(not ok for _, ok, *_ in rows)
    print(f"{'✘' if failed else '✔'} {sum(n for _, _, n, *_ in rows)} tests i {len(rows)} filer, "
          f"{failed} filer fejlede ({time.time() - t0:.0f} s)")
    if js or failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
