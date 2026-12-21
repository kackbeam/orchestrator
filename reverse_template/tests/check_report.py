"""Check that reports only claim things that are really in the program.

  python tests/check_report.py findings/NAME.json [...]    (or --all)

It proves that the evidence exists, not that the explanation is right. tests/target.json says whether
the program was analysed as native code (Ghidra) or as decompiled source.
"""
import hashlib
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
KINDS = {"constant": "constants", "string": "strings", "import": "imports", "calls": "calls"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_digest(folder):
    """One hash for all source files: their names and content."""
    h = hashlib.sha256()
    for p in sorted(x for x in folder.rglob("*") if x.is_file()):
        h.update(p.relative_to(folder).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def squeeze(text):
    return " ".join(text.split())


def check_common(claim, label, errors):
    if len(claim.get("summary", "")) < 20:
        errors.append(f"{label}: summary is too short")
    if claim.get("confidence") not in ("high", "medium", "low"):
        errors.append(f"{label}: confidence must be high, medium or low")
    if not claim.get("evidence"):
        errors.append(f"{label}: evidence is empty")


def check_source_claim(claim, text, errors):
    root = (ROOT / "work/source").resolve()
    name = claim["file"].replace("\\", "/").removeprefix("work/source/")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        errors.append(f"{name} is not a file in work/source")
        return
    check_common(claim, name, errors)
    if pathlib.PurePosixPath(name).name.lower() not in text:
        errors.append(f"{name} is not mentioned in the .md file")
    code = path.read_text(encoding="utf-8", errors="replace")
    member = claim["symbol"].split("(")[0].split(".")[-1]
    if not member or member not in code:
        errors.append(f"{name}: symbol {claim['symbol']!r} is not in the file")
    code = squeeze(code)
    for item in claim.get("evidence") or []:
        value = squeeze(str(item["value"]))
        if item["kind"] != "code":
            errors.append(f"{name}: evidence kind must be 'code'")
        elif len(value) < 8:
            errors.append(f"{name}: evidence {value!r} is too short to prove anything")
        elif value not in code:
            errors.append(f"{name}: this code is not in the file: {value[:100]!r}")


def check_native_claim(claim, text, errors, functions):
    key = f"{int(claim['function'], 16):x}"
    if key not in functions:
        errors.append(f"0x{key} is not the start of a function")
        return
    check_common(claim, f"0x{key}", errors)
    if key not in text:
        errors.append(f"0x{key} is not mentioned in the .md file")
    for item in claim.get("evidence") or []:
        kind, value = item["kind"], str(item["value"])
        if kind not in KINDS:
            errors.append(f"0x{key}: unknown evidence kind {kind!r}, use {', '.join(KINDS)}")
            continue
        found = functions[key][KINDS[kind]]
        if kind in ("constant", "calls"):
            value = f"{int(value, 16):x}"
            found = [x.removeprefix("0x") for x in found]
        if value not in found:
            errors.append(f"0x{key}: {kind} {item['value']!r} is not in this function")


def check(path, functions):
    """Errors in one report. functions is None when the program was analysed as source."""
    errors = []
    report = json.loads(path.read_text(encoding="utf-8"))
    markdown = path.with_suffix(".md")
    text = markdown.read_text(encoding="utf-8").lower() if markdown.exists() else ""
    if not text:
        errors.append(f"{markdown.name} is missing")
    if not isinstance(report.get("open_questions"), list):
        errors.append("open_questions must be a list")
    if not report.get("claims"):
        errors.append("claims is empty")
    for claim in report.get("claims") or []:
        if functions is None:
            check_source_claim(claim, text, errors)
        else:
            check_native_claim(claim, text, errors, functions)
    return errors


def main(args):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    expected = json.loads((ROOT / "tests/target.json").read_text(encoding="utf-8"))
    if digest(ROOT / "target" / expected["file"]) != expected["sha256"]:
        sys.exit("FAIL: the program in target/ was changed")
    functions = None
    if expected["mode"] == "source":
        if tree_digest(ROOT / "work/source") != expected["source_sha256"]:
            sys.exit("FAIL: work/source was changed")
    else:
        if digest(ROOT / "work/facts.json") != expected["facts_sha256"]:
            sys.exit("FAIL: work/facts.json was changed")
        functions = json.loads((ROOT / "work/facts.json").read_text(encoding="utf-8"))["functions"]
    paths = sorted((ROOT / "findings").glob("*.json")) if args == ["--all"] else [ROOT / a for a in args]
    if not paths:
        sys.exit("FAIL: no reports to check")
    failed = False
    for path in paths:
        try:
            errors = check(path, functions)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            errors = [f"{type(e).__name__}: {e}"]
        for e in errors:
            print(f"FAIL {path.name}: {e}")
        failed |= bool(errors)
    if failed:
        sys.exit(1)
    print(f"REPORT OK ({len(paths)} checked)")


if __name__ == "__main__":
    main(sys.argv[1:])
