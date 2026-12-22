"""Check that reports only claim things that are really in the program.

  python tests/check_report.py findings/NAME.json [...]    (or --all)

It proves that the evidence exists in the method the claim names, not that the explanation is right. tests/target.json says whether
the program was analysed as native code (Ghidra) or as decompiled source.
"""
import hashlib
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
KINDS = {"constant": "constants", "string": "strings", "import": "imports", "calls": "calls"}


# Strings and comments are skipped, so a brace inside one does not count.
TOKEN = re.compile(r'''//[^\n]*|/\*.*?\*/|""".*?"""|(?:@\$?|\$@)"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])+'|[{};]''', re.S)
TYPE = re.compile(r"\b(?:class|struct|interface|enum|record)\s+(\w+)")
GENERIC = r"(?:<(?:[^<>()]|<(?:[^<>()]|<[^<>()]*>)*>)*>)?"
METHOD = re.compile(r"(?:[\w>\]?]\s+|\.|^|~)([\w|]+)\s*" + GENERIC + r"\s*\(")
ANNOTATION = re.compile(r'''(?:\[[^\]]*\]|@(?!interface\b)[\w.]+(?:(?![\w.]|\s*\()|\s*\((?:"(?:\\.|[^"\\])*"|[^()"]|\([^()]*\))*\)))\s*''')
NOT_METHOD = {"if", "for", "foreach", "while", "switch", "catch", "using", "lock", "fixed", "synchronized", "return", "new", "else",
              "do", "try", "when", "case", "throw", "await", "yield", "delegate", "checked", "unchecked", "unsafe"}


def plain(header):
    """A declaration without its comments, attributes and annotations."""
    header = re.sub(r"//[^\n]*|/\*.*?\*/", " ", header, flags=re.S).strip()
    while m := ANNOTATION.match(header):
        header = header[m.end():]
    return header


def member_name(header):
    """The name a member is declared with, or "" when the text declares none."""
    head = re.split(r"=(?!=)|\bwhere\b", header, maxsplit=1)[0]
    m = METHOD.search(head)
    if m:
        return "" if m.group(1) in NOT_METHOD or set(re.findall(r"\w+", head[:m.start(1)])) & NOT_METHOD - {"new", "unsafe"} else m.group(1)
    if re.search(r"\bthis\s*\[", head):
        return "this"
    words = re.findall(r"\w+", head.split(",")[0])
    return words[-1] if words else ""


def members(code):
    """What a C# or Java file declares: [(start, end, name, has_code)], or None when it cannot be read. A field has no
    code. Methods inside a method (local functions, anonymous classes) are listed too."""
    found, stack, start = [], [], 0     # stack: [kind, name, start of the declaration]
    in_type = lambda: bool(stack) and stack[-1][0] == "type"
    for t in TOKEN.finditer(code):
        c = t.group()
        if c == "{":
            header = plain(code[start:t.start()])
            if re.match(r"@(?!interface\b)[\w.]+\s*\(", header):     # a list inside an annotation
                stack.append(["list", "", start])
                continue
            kind = TYPE.search(re.split(r"[(=]", header, maxsplit=1)[0])
            if kind:
                stack.append(["type", kind.group(1), start])
            elif in_type():     # "x = new[] {" is a field, whatever its first value is
                field = re.match(r"[^(]*?(?<![=<>!])=(?![=>])", header)
                stack.append(["field" if field else "member", member_name(header), start])
            elif stack and stack[-1][0] != "space" and re.search(r"\)\s*(?:throws [\w., ]+)?$", header) and re.match(r"(?:[\w<>\[\],.?]+\s+)+[\w|]+\s*" + GENERIC + r"\(", header):
                stack.append(["member" if member_name(header) else "block", member_name(header), start])
            else:
                stack.append(["block" if stack and stack[-1][0] != "space" else "space", "", start])
            start = t.end()
        elif c == "}":
            if not stack:
                return None
            kind, name, begin = stack.pop()
            if kind == "list":
                continue
            if kind in ("member", "field") and name:
                found.append((begin, t.end(), name, kind == "member"))
            start = t.end()
        elif c == ";":
            header = plain(code[start:t.start()])
            if in_type() and header and not header.startswith("="):
                found.append((start, t.end(), member_name(header), "=>" in header))
            start = t.end()
    return None if stack else sorted(found)


def places(code, value):
    """Where a quote stands in the file; line breaks and indentation do not matter."""
    return [m.start() for m in re.finditer(r"\s+".join(map(re.escape, value.split())), code)]


def wrong_place(code, declared, symbol, value):
    """The method a quote really comes from, or "" when it may stand under this symbol: it is in the member the claim
    names, outside all methods (a field, a class line), or it uses the field the claim is about."""
    name = symbol.split("(")[0].split(".")[-1].strip()
    if not declared or not (any(d[2] == name for d in declared) or re.search(TYPE.pattern[:-5] + re.escape(name) + r"\b", code)):
        return ""
    if re.search(rf"\b{re.escape(name)}\b", value) and {d[3] for d in declared if d[2] == name} == {False}:
        return ""
    other = ""
    for at in places(code, value):
        around = [d for d in declared if d[3] and d[0] <= at < d[1]]
        if not around or any(d[2] == name for d in around):
            return ""
        other = other or around[-1][2]
    return other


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
    raw, code = code, squeeze(code)
    declared = members(raw) if path.suffix.lower() in (".cs", ".java") else None
    for item in claim.get("evidence") or []:
        value = squeeze(str(item["value"]))
        if item["kind"] != "code":
            errors.append(f"{name}: evidence kind must be 'code'")
        elif len(value) < 8:
            errors.append(f"{name}: evidence {value!r} is too short to prove anything")
        elif value not in code:
            errors.append(f"{name}: this code is not in the file: {value[:100]!r}")
        else:
            other = wrong_place(raw, declared, claim["symbol"], value)
            if other:
                errors.append(f"{name}: this code is in the method {other}, not in {claim['symbol']!r}: {value[:100]!r}. Describe {other} in its own claim")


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


def check(path, programs):
    """Errors in one report. programs is {program: its functions}, or None when they were analysed as source."""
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
        if programs is None:
            check_source_claim(claim, text, errors)
            continue
        name = claim.get("program") or (next(iter(programs)) if len(programs) == 1 else "")
        functions = next((f for p, f in programs.items() if p.lower() == str(name).lower()), None)
        if functions is None:
            errors.append(f"{claim['function']}: \"program\" must be one of: {', '.join(programs)}")
        else:
            check_native_claim(claim, text, errors, functions)
    return errors


def main(args):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    expected = json.loads((ROOT / "tests/target.json").read_text(encoding="utf-8"))
    entries = [expected, *expected.get("more", [])]      # the first program, and the others when there are several
    for e in entries:
        if digest(ROOT / "target" / e["file"]) != e["sha256"]:
            sys.exit(f"FAIL: {e['file']} in target/ was changed")
    programs = None
    if expected["mode"] == "source":
        if tree_digest(ROOT / "work/source") != expected["source_sha256"]:
            sys.exit("FAIL: work/source was changed")
    else:
        programs = {}
        for i, e in enumerate(entries):
            facts = ROOT / "work" / (f"facts-{e['file']}.json" if i else "facts.json")
            if digest(facts) != e["facts_sha256"]:
                sys.exit(f"FAIL: work/{facts.name} was changed")
            programs[e["file"]] = json.loads(facts.read_text(encoding="utf-8"))["functions"]
    paths = sorted((ROOT / "findings").glob("*.json")) if args == ["--all"] else [ROOT / a for a in args]
    if not paths:
        sys.exit("FAIL: no reports to check")
    failed = False
    for path in paths:
        try:
            errors = check(path, programs)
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
