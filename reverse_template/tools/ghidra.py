"""Run Ghidra headless on the program in target/. Works inside the dsh sandbox.

  python tools/ghidra.py import                       analyse once (done by new_analysis.py)
  python tools/ghidra.py functions [TEXT]             list functions (address, size, name, imports)
  python tools/ghidra.py strings [TEXT]               list strings and the functions using them
  python tools/ghidra.py search TEXT                  find text as raw bytes, also what `strings` misses
  python tools/ghidra.py info ADDRESS                 calls, callers, strings and constants
  python tools/ghidra.py decompile ADDRESS [ADDRESS]  C-like code

`import` also saves the code of every function in work/code/PROGRAM/0xADDRESS.c, with the facts about it at the top, and the
lists _functions.txt and _strings.txt. They can be searched and read without this script.

A project with several programs: add --program NAME after the command (default: the first one).
Only `import` starts Ghidra, and `decompile` for a function without saved code. The program is never run.
"""
import argparse
import json
import msvcrt
import os
import pathlib
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
MAX_LINES = 300
CODE_SECONDS = 1200     # for the code of all functions in one program; what is left is decompiled when asked for
MAX_FACTS = 60          # of each kind at the top of a function's file; `info` shows them all
PROGRAM = ""    # from --program; empty = the first program


def programs():
    info = json.loads((ROOT / "tests/target.json").read_text(encoding="utf-8"))
    return [p["file"] for p in [info, *info.get("more", [])]]


def target():
    names = programs()
    name = next((n for n in names if n.lower() == PROGRAM.lower()), None) if PROGRAM else names[0]
    if not name:
        sys.exit(f"no program named {PROGRAM}; use one of: {', '.join(names)}")
    return ROOT / "target" / name


def facts_file():
    name = target().name
    return WORK / ("facts.json" if name == programs()[0] else f"facts-{name}.json")


def code_dir():
    return WORK / "code" / target().name


def find_ghidra():
    candidates = [os.environ.get("GHIDRA_INSTALL_DIR", "")]
    candidates += sorted(map(str, (pathlib.Path.home() / "ghidra").glob("ghidra_*")), reverse=True)
    for c in candidates:
        if c and (pathlib.Path(c) / "support/analyzeHeadless.bat").exists():
            return pathlib.Path(c)
    sys.exit("Ghidra not found: set GHIDRA_INSTALL_DIR")


def find_java():
    candidates = sorted(pathlib.Path("C:/Program Files/Microsoft").glob("jdk-21*"), reverse=True)
    if os.environ.get("JAVA_HOME"):
        candidates.append(pathlib.Path(os.environ["JAVA_HOME"]))
    for c in candidates:
        if (c / "bin/java.exe").exists():
            return c
    sys.exit("JDK 21 not found: set JAVA_HOME")


def ghidra_env():
    """Keep every file Ghidra writes inside work/: the sandbox denies the normal user folders."""
    home = WORK / "home"
    dirs = {"USERPROFILE": home, "APPDATA": home / "Roaming", "LOCALAPPDATA": home / "Local",
            "TEMP": WORK / "tmp", "TMP": WORK / "tmp"}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, JAVA_HOME=str(find_java()), **{k: str(v) for k, v in dirs.items()})
    # A fixed user name: Ghidra refuses a project that was made by another user (sandbox/normal).
    env["JAVA_TOOL_OPTIONS"] = "-Duser.name=analyst"
    return env


def run_ghidra(mode, request):
    """Run one headless job. The lock makes parallel calls wait, as a project has one user at a time."""
    env = ghidra_env()
    project = WORK / "ghidra"
    project.mkdir(parents=True, exist_ok=True)
    with open(WORK / "ghidra.lock", "a+") as lock:
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(1)
        out = pathlib.Path(request["out"])
        out.unlink(missing_ok=True)
        req = WORK / "request.json"
        req.write_text(json.dumps(request), encoding="utf-8")
        cmd = [str(find_ghidra() / "support/analyzeHeadless.bat"), str(project), "analysis", *mode,
               "-scriptPath", str(ROOT / "tools/ghidra_scripts"), "-postScript", "Query.java", str(req)]
        log = WORK / "ghidra.log"
        with open(log, "w", encoding="utf-8") as f:
            code = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env).returncode
        if code or not out.exists():   # Ghidra exits 0 even when a script fails, so check the output too
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            print("\n".join([x for x in lines if "ERROR" in x or "denied" in x or "Exception" in x][:15] or lines[-15:]))
            sys.exit(f"Ghidra failed (exit {code}); full log: {log}")
    return out.read_text(encoding="utf-8")


def facts():
    path = facts_file()
    if not path.exists():
        sys.exit(f"work/{path.name} is missing: run `python tools/ghidra.py import` first")
    return json.loads(path.read_text(encoding="utf-8"))


def normalize(address):
    return f"{int(address, 16):x}"


def show(lines):
    print("\n".join(lines[:MAX_LINES]))
    if len(lines) > MAX_LINES:
        print(f"... {len(lines) - MAX_LINES} more lines; narrow the search")


def cmd_import():
    # A program from an Amiga (amiga.py): Ghidra would guess ColdFire, a later processor with other instructions.
    processor = ["-processor", "68000:BE:32:default"] if b".amiga_hw" in target().read_bytes() else []
    code = WORK / f"code-{target().name}.jsonl"
    run_ghidra(["-import", str(target()), "-overwrite", *processor, "-analysisTimeoutPerFile", "2400"],
               {"action": "facts", "out": str(facts_file()), "code": str(code), "code_seconds": CODE_SECONDS})
    data = facts()
    save_code(code, data)
    print(f"{len(data['functions'])} functions, {len(data['strings'])} strings, {data['language']}")


def save_code(raw, data):
    """One file for each function: the values a report may use as evidence, and the code. A helper that can only read and
    search needs no more than this folder."""
    folder, functions, callers = code_dir(), data["functions"], {}
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for a, f in functions.items():
        for c in f["calls"]:
            callers.setdefault(c, []).append(a)
    with open(raw, encoding="utf-8") as lines:
        for line in lines:
            a, code = json.loads(line)
            f = functions.get(a)
            if not f:
                continue
            head = [f"// function 0x{a} {f['name']}"]
            for label, values in (("callers", ["0x" + c for c in callers.get(a, [])]), ("calls", ["0x" + c for c in f["calls"]]),
                                  ("import", f["imports"]), ("string", f["strings"]), ("constant", f["constants"])):
                if values:
                    more = f" ... {len(values) - MAX_FACTS} more, see info" if len(values) > MAX_FACTS else ""
                    head.append(f"// {label}: {json.dumps(values[:MAX_FACTS], ensure_ascii=False)}{more}")
            (folder / f"0x{a}.c").write_text("\n".join(head) + "\n" + code.replace("\r\n", "\n").strip("\n") + "\n", encoding="utf-8")
    raw.unlink()
    (folder / "_functions.txt").write_text("\n".join(function_rows(data)) + "\n", encoding="utf-8")
    (folder / "_strings.txt").write_text("\n".join(r for _, r in string_rows(data)) + "\n", encoding="utf-8")


def function_rows(data):
    return [f"0x{a} {f['size']:>6} {f['name']}  {', '.join(f['imports'][:6])}" for a, f in data["functions"].items()]


def string_rows(data):
    return [(s["text"], f"0x{s['address']} {s['text']!r}  used by: {', '.join('0x' + u for u in s['used_by']) or '-'}")
            for s in data["strings"]]


def cmd_functions(text):
    show([r for r in function_rows(facts()) if text.lower() in r.lower()])


def cmd_strings(text):
    show([r for s, r in string_rows(facts()) if text.lower() in s.lower()])


def cmd_search(text):
    """Find text as raw bytes: Ghidra misses strings that the code only reaches through a table."""
    data, blocks, rows = target().read_bytes(), facts()["blocks"], []
    for label, needle, step in (("ascii", text.encode(), 1), ("utf-16", text.encode("utf-16-le"), 2)):
        at = data.find(needle)
        while at >= 0 and len(rows) < 50:
            address = next((f"0x{int(a, 16) + at - o:x}" for o, n, a in blocks if o <= at < o + n), "not loaded")
            around = data[max(0, at - 40 * step):at + len(needle) + 60 * step][::step]
            rows.append(f"{address} {label}: {''.join(chr(b) if 32 <= b < 127 else '.' for b in around)}")
            at = data.find(needle, at + 1)
    show(rows or ["no match (case matters)"])


def cmd_info(address):
    functions = facts()["functions"]
    key = normalize(address)
    if key not in functions:
        sys.exit(f"0x{key} is not the start of a function")
    f = dict(functions[key], callers=[a for a, g in functions.items() if key in g["calls"]])
    print(json.dumps(f, indent=1, ensure_ascii=False))


def cmd_decompile(addresses):
    keys = [normalize(a) for a in addresses]
    saved = [code_dir() / f"0x{k}.c" for k in keys]
    if all(p.is_file() for p in saved):
        show("\n".join(p.read_text(encoding="utf-8") for p in saved).splitlines())
        print(f"// from: {', '.join(p.relative_to(ROOT).as_posix() for p in saved)}")
        return
    prefix = "" if target().name == programs()[0] else target().name + "-"
    out = WORK / "out" / (prefix + "-".join(keys[:4]) + ".c")
    out.parent.mkdir(exist_ok=True)
    mode = ["-process", target().name, "-noanalysis", "-readOnly"]
    show(run_ghidra(mode, {"action": "decompile", "addresses": keys, "out": str(out)}).splitlines())
    print(f"// saved: {out.relative_to(ROOT)}")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("import")
    for name in ("functions", "strings"):
        sub.add_parser(name).add_argument("text", nargs="?", default="")
    sub.add_parser("search").add_argument("text")
    sub.add_parser("info").add_argument("address")
    sub.add_parser("decompile").add_argument("addresses", nargs="+")
    for p in sub.choices.values():
        p.add_argument("--program", default="", help="name of the program, when the project has several")
    args = vars(ap.parse_args())
    globals()["PROGRAM"] = args.pop("program")
    globals()["cmd_" + args.pop("cmd")](**args)


if __name__ == "__main__":
    main()
