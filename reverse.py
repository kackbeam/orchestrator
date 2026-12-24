"""Reverse engineering projects: turn a chosen file into a project the orchestrator can analyse.

  python reverse.py create FILE_OR_FOLDER [...] "QUESTION" [--name NAME] [--root FOLDER] [--planner KIND[:MODEL]]
                    [--worker KIND[:MODEL]] [--rules TEXT] [--local]
  python reverse.py install TOOL
  python reverse.py tools

The file type decides what happens. Installers and archives are unpacked first, C# (also Unity) is
decompiled with ILSpy, Java/Android with jadx, and native code is analysed with Ghidra. Amiga disks (.adf)
and programs are read by amiga.py and analysed with Ghidra too. The program
is only read, never started or installed. Several files become one project with one question, and in a folder the programs are
found by choose_programs(). All of this runs outside the worker's sandbox, so the
worker gets finished material plus tools that do work inside it.

The web page starts these commands in the background and reads JOB_FILE for progress.
"""
import argparse, hashlib, json, os, re, secrets, shutil, struct, subprocess, sys, tempfile, threading, time, urllib.request, zipfile
from pathlib import Path
import amiga
from orch_common import CLOUD_MODELS, FREE_PROVIDERS

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "reverse_template"
TOOLS_DIR = HERE / "re-tools"
JOB_FILE = HERE / "reverse-job.json"
UPLOADS = HERE / "re-uploads"      # programs sent from the phone, each in its own folder
CHUNK_MAX = 8 * 2**20       # the page sends 4 MB at a time
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SKIP_OVER = 20 * 2**20      # larger files without code (sound, graphics) stay in the package
CODE_EXT = (".exe", ".dll", ".so", ".jar", ".dex", ".apk")
HELPERS = re.compile(r"unins|setup|install|crash|redist|update|report|helper", re.I)


class Problem(Exception):
    """An error with a message meant for the user."""


# ---------------------------------------------------------------- tools
# Only these can be installed, and only from these official sources. GitHub downloads are checked
# against the SHA-256 that GitHub publishes for the file.
TOOLS = {
    "7zip": {"label": "7-Zip", "use": "pakker msi, zip og installationsfiler ud", "winget": "7zip.7zip"},
    "ilspy": {"label": "ILSpy", "use": "oversætter C# og Unity til kildekode",
              "github": "icsharpcode/ILSpy", "asset": r"ILSpy_windows_selfcontained_[\d.]+-x64\.zip"},
    "jadx": {"label": "jadx", "use": "oversætter apk og jar til kildekode",
             "github": "skylot/jadx", "asset": r"jadx-[\d.]+\.zip"},
    "ghidra": {"label": "Ghidra", "use": "analyserer almindelige programmer (maskinkode)",
               "github": "NationalSecurityAgency/ghidra", "asset": r"ghidra_[\d.]+_PUBLIC_\d+\.zip"},
    "jdk": {"label": "Java 21", "use": "bruges af Ghidra og jadx", "winget": "Microsoft.OpenJDK.21"},
    "rea": {"label": "REA", "use": "giver et ekstra overblik", "npm": "rea-agents@6.8.0", "optional": True},
}


def first_file(*candidates):
    return next((Path(c) for c in candidates if c and Path(c).is_file()), None)


def newest(folder, pattern):
    return sorted(Path(folder).glob(pattern), reverse=True) if Path(folder).is_dir() else []


def find_tool(name):
    """Path of the tool's program file, or None."""
    home, env = Path.home(), os.environ.get
    if name == "7zip":
        return first_file(shutil.which("7z"), r"C:\Program Files\7-Zip\7z.exe")
    if name == "ilspy":
        return first_file(*newest(TOOLS_DIR, "ilspy*/ICSharpCode.Decompiler.dll"))
    if name == "jadx":
        return first_file(shutil.which("jadx.bat"), *newest(TOOLS_DIR, "jadx*/bin/jadx.bat"))
    if name == "ghidra":
        given = env("GHIDRA_INSTALL_DIR")
        return first_file(given and Path(given) / "support/analyzeHeadless.bat",
                          *newest(home / "ghidra", "ghidra_*/support/analyzeHeadless.bat"))
    if name == "jdk":
        return first_file(*newest(r"C:\Program Files\Microsoft", "jdk-21*/bin/java.exe"))
    if name == "rea":
        return first_file(shutil.which("rea.cmd"))
    raise KeyError(name)


def tools_info():
    return [{"id": k, "label": t["label"], "use": t["use"], "ok": bool(find_tool(k)), "optional": bool(t.get("optional")),
             "source": f"github.com/{t['github']}" if "github" in t else f"winget: {t['winget']}" if "winget" in t
             else f"npm: {t['npm']}"} for k, t in TOOLS.items()]


def need(name):
    path = find_tool(name)
    if not path:
        raise Problem(f"{TOOLS[name]['label']} mangler ({TOOLS[name]['use']}). Hent det under Værktøjer, og prøv igen.")
    return path


def run(cmd, timeout=None, cancel=None, **kw):
    """Run a command and return its exit code and output. A timeout, or cancel (an Event), stops its child processes too and
    raises TimeoutExpired: subprocess.run only stops the command itself and then waits for them, so a tool started through a
    .cmd file ran on. The output goes to files, because a child process that lives on would keep a pipe open."""
    cmd, end = [str(c) for c in cmd], time.monotonic() + timeout if timeout else None
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, creationflags=NOWIN, **kw)
        try:
            while True:
                left = end - time.monotonic() if end else None
                if cancel and cancel.is_set() or left is not None and left <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    p.wait(min(left or 0.5, 0.5) if cancel else left)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=NOWIN)
            p.wait()
            raise
        texts = []
        for f in (out, err):
            f.seek(0)
            texts.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
    return subprocess.CompletedProcess(cmd, p.returncode, *texts)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(2**20):
            h.update(chunk)
    return h.hexdigest()


def pick_asset(release, pattern):
    """The release file to download. Refuses one without a published checksum."""
    asset = next((a for a in release.get("assets") or [] if re.fullmatch(pattern, a["name"])), None)
    if not asset:
        raise Problem("Fandt ikke den rigtige fil i den nyeste udgivelse.")
    if not str(asset.get("digest") or "").startswith("sha256:"):
        raise Problem("Filen har ingen offentliggjort SHA-256, så den hentes ikke.")
    return asset


def install(name, step):
    t = TOOLS[name]
    if find_tool(name):
        return
    if "github" in t:
        step(f"Finder den nyeste {t['label']}")
        req = urllib.request.Request(f"https://api.github.com/repos/{t['github']}/releases/latest",
                                     headers={"User-Agent": "orchestrator"})
        with urllib.request.urlopen(req, timeout=30) as r:
            asset = pick_asset(json.load(r), t["asset"])
        step(f"Henter {asset['name']} ({asset['size'] // 2**20} MB)")
        TOOLS_DIR.mkdir(exist_ok=True)
        part = TOOLS_DIR / (asset["name"] + ".part")
        try:
            with urllib.request.urlopen(asset["browser_download_url"], timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, 2**20)
            if sha256(part) != asset["digest"].split(":", 1)[1]:
                raise Problem(f"{asset['name']} har en forkert SHA-256 og er slettet.")
            step(f"Pakker {t['label']} ud")
            with zipfile.ZipFile(part) as z:
                if name == "ghidra":   # the zip holds one ghidra_* folder, which is where Ghidra is looked for
                    z.extractall(Path.home() / "ghidra")
                else:
                    z.extractall(TOOLS_DIR / re.sub(r"\.zip$", "", asset["name"]).lower())
        finally:
            part.unlink(missing_ok=True)
    elif "winget" in t:
        step(f"Installerer {t['label']} med winget. Windows kan bede om tilladelse på pc'en")
        r = run(["winget", "install", "--id", t["winget"], "--exact", "--source", "winget",
                 "--accept-source-agreements", "--accept-package-agreements"])
        if r.returncode:
            raise Problem(f"winget fejlede: {' '.join(r.stdout.split())[-300:]}")
    else:
        npm = shutil.which("npm.cmd")
        if not npm:
            raise Problem("Node.js mangler, så REA kan ikke installeres.")
        step(f"Installerer {t['label']} med npm")
        r = run([npm, "install", "-g", t["npm"]])
        if r.returncode:
            raise Problem(f"npm fejlede: {r.stderr.strip()[-300:]}")
    if not find_tool(name):
        raise Problem(f"{t['label']} blev hentet, men kan ikke findes. Genstart pc'en, og prøv igen.")


# ---------------------------------------------------------------- file types
def contains(path, needle):
    with open(path, "rb") as f:
        tail = b""
        while chunk := f.read(2**22):
            if needle in tail + chunk:
                return True
            tail = chunk[-len(needle):]
    return False


def is_dotnet(head):
    """Does this PE file have a CLR header?"""
    if head[:2] != b"MZ" or len(head) < 0x40:
        return False
    pe = struct.unpack_from("<I", head, 0x3C)[0]
    if head[pe:pe + 4] != b"PE\0\0" or pe + 26 > len(head):
        return False
    wide = struct.unpack_from("<H", head, pe + 24)[0] == 0x20B
    clr = pe + 24 + (112 if wide else 96) + 14 * 8
    return clr + 4 <= len(head) and struct.unpack_from("<I", head, clr)[0] != 0


def kind_of(path):
    """msi, nsis, inno, archive, java, unity, dotnet, native, adf (Amiga disk), amiga (its programs) or unknown."""
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(8192)
    if head[:8] == bytes.fromhex("D0CF11E0A1B11AE1"):
        return "msi" if path.suffix.lower() == ".msi" else "unknown"
    if head[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except zipfile.BadZipFile:
            return "unknown"
        java = "AndroidManifest.xml" in names or any(n.endswith(".class") for n in names)
        return "java" if java else "archive"
    if head[:6] == b"7z\xbc\xaf\x27\x1c" or head[:4] in (b"Rar!", b"MSCF"):
        return "archive"
    if head[:2] == b"MZ":
        if (path.parent / f"{path.stem}_Data" / "Managed" / "Assembly-CSharp.dll").is_file():
            return "unity"
        if is_dotnet(head):
            return "dotnet"
        if contains(path, b"Inno Setup Setup Data"):
            return "inno"
        return "nsis" if contains(path, b"NullsoftInst") else "native"
    if head[:4] in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        return "native"
    if head[:4] == amiga.HUNK_MAGIC:
        return "amiga"
    if path.suffix.lower() == ".adf" or head[:3] == b"DOS" and path.stat().st_size in amiga.DISK_SIZES:
        return "adf"
    return "unknown"


def main_program(folder):
    """The file in an unpacked package that most likely holds the program's own code."""
    files = [p for p in Path(folder).rglob("*") if p.is_file()]
    games = [p for p in files if p.name == "Assembly-CSharp.dll" and p.parent.name == "Managed"]
    if games:
        return games[0]
    for wanted in ((".exe",), (".apk", ".jar"), (".dll", ".so")):
        found = [p for p in files if p.suffix.lower() in wanted]
        own = [p for p in found if not HELPERS.search(p.name)] or found
        if own:
            return max(own, key=lambda p: p.stat().st_size)
    raise Problem("Pakken er åbnet, men der er ikke noget program i den, som kan analyseres.")


# ---------------------------------------------------------------- unpacking
def msi_files(msi):
    """({key in the cab: path}, {key: size}, [cab names]) from the installer's own tables."""
    import msilib   # part of Python up to 3.12
    db = msilib.OpenDatabase(str(msi), msilib.MSIDBOPEN_READONLY)

    def rows(sql, n):
        view = db.OpenView(sql)
        view.Execute(None)
        while True:
            try:
                r = view.Fetch()
            except msilib.MSIError:
                return
            if r is None:
                return
            yield [r.GetString(i + 1) for i in range(n)]

    dirs = {d: (p, n) for d, p, n in rows("SELECT `Directory`,`Directory_Parent`,`DefaultDir` FROM `Directory`", 3)}

    def parts(d, depth=0):
        parent, name = dirs[d]
        name = name.split(":")[0].split("|")[-1]
        up = parts(parent, depth + 1) if parent and parent != d and parent in dirs and depth < 40 else []
        return up + ([] if name in (".", "SourceDir") else [name])

    folder = dict(rows("SELECT `Component`,`Directory_` FROM `Component`", 2))
    paths, sizes = {}, {}
    for key, comp, name, size in rows("SELECT `File`,`Component_`,`FileName`,`FileSize` FROM `File`", 4):
        paths[key] = "/".join(parts(folder[comp]) + [name.split("|")[-1]])
        sizes[key] = int(size)
    return paths, sizes, [c for (c,) in rows("SELECT `Cabinet` FROM `Media`", 1) if c]


def unpack_msi(msi, dest):
    seven = need("7zip")
    try:
        paths, sizes, cabs = msi_files(msi)
    except ImportError:
        raise Problem("Denne Python-version kan ikke læse msi-filer. Brug Python 3.12.")
    raw = dest.with_name("raw")
    raw.mkdir(parents=True)
    want = [k for k in paths if sizes[k] <= SKIP_OVER or paths[k].lower().endswith(CODE_EXT)]
    (raw / "want.lst").write_text("\n".join(want), encoding="utf-8")
    for cab in cabs:
        if cab.startswith("#"):
            run([seven, "e", "-y", f"-o{raw}", msi, cab[1:]])
            source = raw / cab[1:]
        else:
            source = msi.parent / cab
        if not source.is_file():
            raise Problem(f"Installationspakken mangler filen {cab}.")
        run([seven, "e", "-y", f"-o{raw / 'files'}", source, f"@{raw / 'want.lst'}"])
    root, count = dest.resolve(), 0
    for key in want:
        source, target = raw / "files" / key, (root / paths[key]).resolve()
        if source.is_file() and target.is_relative_to(root):
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
            count += 1
    shutil.rmtree(raw)
    if not count:
        raise Problem("Installationspakken kunne ikke pakkes ud.")


def unpack_archive(path, dest):
    r = run([need("7zip"), "x", "-y", "-p", f"-o{dest}", path])   # -p: fail on a password instead of waiting
    if r.returncode or not dest.is_dir():
        raise Problem("Filen kunne ikke pakkes ud. Er den beskyttet med adgangskode?")


# ---------------------------------------------------------------- decompiling
def ilspy_exporter():
    """Our small command line front for ILSpy's engine, built once with the compiler in Windows."""
    home = need("ilspy").parent
    if not (home / "Export.dll").is_file():
        csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        build = TOOLS_DIR / "build"      # not in ILSpy's folder: the compiler would pick up ILSpy's own libraries
        build.mkdir(exist_ok=True)
        r = run([csc, "-nologo", "-target:exe", "-out:Export.exe", TEMPLATE / "export/Export.cs"], cwd=build)
        if r.returncode:
            raise Problem(f"Hjælpeprogrammet til ILSpy kunne ikke bygges: {r.stdout.strip()[:300]}")
        config = (home / "ILSpy.runtimeconfig.json").read_text(encoding="utf-8")
        (home / "Export.runtimeconfig.json").write_text(
            config.replace('"System.GC.Server": true', '"System.GC.Server": false'), encoding="utf-8")
        shutil.copyfile(home / "ILSpy.deps.json", home / "Export.deps.json")
        shutil.copyfile(TEMPLATE / "export/export.py", home / "export.py")
        shutil.copyfile(build / "Export.exe", home / "Export.dll")
    return home / "export.py"


def python_console():
    exe = Path(sys.executable)
    return exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe


def decompile(program, kind, source):
    if kind == "java":
        env = dict(os.environ)
        if find_tool("jdk"):
            env["JAVA_HOME"] = str(find_tool("jdk").parent.parent)
        r = run([need("jadx"), "--no-res", "-d", source, program], env=env)   # exit 1 only means some methods failed
    else:
        r = run([python_console(), ilspy_exporter(), program, source])
    if not any(p.is_file() for p in source.rglob("*")):
        raise Problem(f"Programmet kunne ikke oversættes til kildekode: {(r.stderr or r.stdout).strip()[-300:]}")


def source_overview(source):
    rows = []
    for p in source.rglob("*"):
        if p.suffix in (".cs", ".java", ".kt"):
            with open(p, encoding="utf-8", errors="replace") as f:
                rows.append((sum(1 for _ in f), p.relative_to(source).as_posix()))
    return sorted(rows, reverse=True)


def rea_overview(program, kind, out, cancel=None):
    """Extra overview from REA. Not needed for the project, so a failure is ignored."""
    rea = find_tool("rea")
    if rea:
        try:
            r = run([rea, "inspect-managed-members" if kind == "dotnet" else "analyze", program], timeout=300, cancel=cancel)
            if r.returncode == 0:
                out.write_text(r.stdout, encoding="utf-8")
        except (OSError, subprocess.SubprocessError):
            pass


# ---------------------------------------------------------------- the project
def slug(text):
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-")[:60] or "program"


def git(dest, *args):
    r = run(["git", "-C", dest, "-c", "core.safecrlf=false", *args])
    if r.returncode:
        raise Problem(f"git fejlede: {r.stderr.strip()[:200]}")


def load_check(dest):
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_report", dest / "tests/check_report.py")
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


def check_root(root):
    """The folder a new project is put in (it gets its own subfolder there). Empty = next to the orchestrator."""
    text = str(root or "").strip().strip('"')
    if not text:
        return HERE.parent
    if not re.match(r"[A-Za-z]:[\\/]", text):
        raise Problem("Skriv arbejdsmappen som en hel sti, fx C:\\Analyser")
    path = Path(text).resolve()
    if path.exists() and not path.is_dir():
        raise Problem(f"Arbejdsmappen er en fil, ikke en mappe: {path}")
    if not Path(path.anchor).exists():
        raise Problem(f"Drevet findes ikke: {path.anchor}")
    for up in (path, *path.parents):     # a project inside another one would end up in its git and its analysis
        if up == HERE or (up / ".orch/plan.json").is_file():
            raise Problem(f"Arbejdsmappen ligger inde i projektet {up.name}. Vælg en mappe uden for det.")
    return path


LOCAL_NAME = re.compile(r"([\w.:/@-]{1,120})?")     # an Ollama model, or empty for the default


def planner_settings(choice):
    """The project settings for a planner written as KIND or KIND:MODEL, e.g. claude:opus."""
    kind, _, model = str(choice or "").strip().partition(":")
    if not kind and not model:
        return {}
    if kind == "deepseek" and not model:
        return {"planner": kind}
    if kind == "local" and LOCAL_NAME.fullmatch(model):
        return {"planner": kind, **({"local_model": model} if model else {})}
    if kind == "claude" and model in ("", "opus", "sonnet", "haiku"):
        return {"planner": kind, **({"claude_model": model} if model else {})}
    if kind in FREE_PROVIDERS and (not model or model in CLOUD_MODELS[kind]):
        return {"planner": kind, **({f"{kind}_planner_model": model} if model else {})}
    raise Problem(f"Ukendt planlægger: {str(choice)[:80]}")


def worker_settings(choice):
    """The project settings for a worker written as KIND or KIND:MODEL, e.g. claude:haiku or local:qwen4-35b-64k."""
    kind, _, model = str(choice or "").strip().partition(":")
    if not kind and not model:
        return {}
    if kind == "deepseek" and not model:
        return {"worker": "dsh", "cloud": "only", "cloud_provider": "deepseek"}
    if kind == "claude" and model in ("", "opus", "haiku"):
        return {"worker": "claude", "claude_worker_model": model or "opus"}
    if kind in FREE_PROVIDERS and model in CLOUD_MODELS[kind]:
        return {"worker": "dsh", "cloud": "only", "cloud_provider": kind, "cloud_model": model}
    if kind == "local" and LOCAL_NAME.fullmatch(model):
        return {"worker": "dsh", "cloud": "off", **({"dsh_model": model} if model else {})}
    raise Problem(f"Ukendt worker: {str(choice)[:80]}")


FILES_MAX = 20      # in one project
FOLDER_MAX = 8      # taken from a folder; the user can add more by hand
FOLDER_FILES, FOLDER_PROGRAMS = 20000, 1000       # more than this is not one program's folder
HEAD = 4096         # enough of a file to see what it is
# Common libraries that say nothing about the program they come with.
LIBRARY = re.compile(r"(system|microsoft|windows|api-ms-|mscor|clr|coreclr|hostfxr|hostpolicy|netstandard|presentation|ucrtbase|vcruntime|msvc|concrt|"
                     r"d3d|dxcompiler|dxil|opengl32|libegl|libglesv2|libcrypto|libssl|icu|qt[56]|av(codec|format|util)|sw(scale|resample)|ffmpeg|"
                     r"newtonsoft|steam_api|unityplayer|mono|sdl\d?)[\w.-]*\.(dll|so)$|.*\.resources\.dll$", re.I)


def choose_programs(entries):
    """What to analyse in a folder. entries: [(path with /, size, the first HEAD bytes)]. Returns (the chosen paths with the
    main program first, how many there were). Only one kind: machine code and source cannot be in the same project."""
    name, ext = lambda e: e[0].rsplit("/", 1)[-1], lambda e: os.path.splitext(e[0])[1].lower()
    entries = sorted(entries, key=lambda e: -e[1])
    unity = [e for e in entries if e[0].endswith("Managed/Assembly-CSharp.dll")]
    kinds = {e[0]: "source" if is_dotnet(e[2]) else "native" for e in entries
             if ext(e) in (".exe", ".dll", ".so") and (e[2][:2] == b"MZ" or e[2][:4] == b"\x7fELF")}
    code = [e for e in entries if e[0] in kinds]
    exes = [e for e in code if ext(e) == ".exe"]
    exes = [e for e in exes if not HELPERS.search(name(e))] or exes
    libs = [e for e in code if ext(e) != ".exe"]
    libs = [e for e in libs if not LIBRARY.match(name(e))] or ([] if exes else libs)
    # A newer .NET program is a small App.exe that starts App.dll, where the code is.
    apps = {e[0].lower(): e for e in libs if kinds[e[0]] == "source"}
    exes = [apps.get(e[0][:-4].lower() + ".dll", e) if kinds[e[0]] == "native" else e for e in exes]
    found = [*exes, *(e for e in libs if e not in exes)]
    if found:
        found = [e for e in found if kinds[e[0]] == kinds[found[0][0]]]
    java = [e for e in entries if ext(e) in (".apk", ".jar")]
    disks = [e for e in entries if ext(e) == ".adf"]
    packages = [e for e in entries if ext(e) in (".msi", ".zip", ".7z", ".rar", ".cab")]
    old = [e for e in entries if amiga.starts_with_code(e[2])]
    best = unity or (found if exes else []) or java or found or sorted(disks) or packages or old
    return [e[0] for e in best[:FOLDER_MAX]], len(best)


def folder_programs(folder):
    """The programs to analyse in a folder on this PC: (paths, how many there were)."""
    folder, files = Path(folder), []
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith((".", "$"))]
        files += [os.path.join(here, n) for n in names]
        if len(files) > FOLDER_FILES:
            raise Problem(f"Der er over {FOLDER_FILES} filer i {folder}. Vælg en mindre mappe.")
    programs = [p for p in files if p.lower().endswith(PROGRAMS)]
    if len(programs) > FOLDER_PROGRAMS:
        raise Problem(f"Der er over {FOLDER_PROGRAMS} programfiler i {folder}. Vælg en mindre mappe.")

    def read(paths):
        for p in paths:
            try:
                with open(p, "rb") as f:
                    yield os.path.relpath(p, folder).replace(os.sep, "/"), os.path.getsize(p), f.read(HEAD)
            except OSError:         # locked, or gone meanwhile
                continue

    # Amiga programs have no file extension, so the other files only count when there are no programs of the usual kinds.
    chosen, found = choose_programs(read(programs))
    if not chosen:
        chosen, found = choose_programs(read(files))
    if not chosen:
        raise Problem(f"Der er ikke noget program i {folder}, som kan analyseres.")
    return [str(folder / c) for c in chosen], found


def create(files, question, name=None, local=False, dest_root=None, step=print, planner=None, worker=None, rules=None):
    """Make one project from one file or folder, or a list of them."""
    given = [Path(f) for f in (files if isinstance(files, (list, tuple)) else [files])]
    files = list(dict.fromkeys(Path(p) for f in given for p in (folder_programs(f)[0] if f.is_dir() else [f])))
    if not 0 < len(files) <= FILES_MAX:
        raise Problem(f"Vælg mellem 1 og {FILES_MAX} filer.")
    for file in files:
        if not file.is_file():
            raise Problem(f"Filen findes ikke: {file}")
    if not question.strip():
        raise Problem("Skriv, hvad du gerne vil vide om programmet.")
    chosen = {**planner_settings(planner), **worker_settings(worker)}
    if (rules or "").strip():
        chosen["worker_extra_rules"] = rules.strip()[:4000]     # as "Ekstra regler til workeren" on the page
    root = check_root(dest_root)
    dest = root / slug(name or "re-" + (given[0].name if given[0].is_dir() else given[0].stem))
    if dest.exists():
        raise Problem(f"Der findes allerede et projekt i {dest}. Vælg et andet navn.")
    made = [p for p in (root, *root.parents) if not p.exists()]     # innermost first
    try:
        dest.mkdir(parents=True)
    except OSError as e:
        raise Problem(f"Kan ikke oprette mappen {dest}: {e.strerror or e}")
    try:
        _build(files, question.strip(), dest, local, step, chosen)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)   # made by this call; a leftover would block the next try
        for p in made:
            try:
                p.rmdir()       # only removes an empty folder
            except OSError:
                break
        raise
    return dest


DISK_PROGRAMS = 8       # from one Amiga disk; a system disk has a hundred small commands


def amiga_programs(files, folder, step):
    """The programs in Amiga disks and program files, largest first, as ELF files that Ghidra can read."""
    largest = lambda paths: sorted(paths, key=lambda p: -p.stat().st_size)
    found, taken, programs = [p for p in files if kind_of(p) != "adf"], set(), []
    disks = [p for p in files if p not in found]
    try:
        for i, file in enumerate(disks, 1):
            step(f"Læser Amiga-disketten {file.name}")
            out = folder / (f"disk{i}" if len(disks) > 1 else "disk")
            amiga.unpack_disk(file, out)
            on_disk = largest(p for p in out.rglob("*") if p.is_file() and amiga.is_program(p.read_bytes()))
            if len(on_disk) > DISK_PROGRAMS:
                step(f"{file.name} har {len(on_disk)} programmer. De {DISK_PROGRAMS} største tages med")
            found += on_disk[:DISK_PROGRAMS]
        (folder / "elf").mkdir(parents=True, exist_ok=True)
        for file in largest(found):
            elf = folder / "elf" / unique_name(file.name + ".elf", taken)
            elf.write_bytes(amiga.to_elf(file.read_bytes()))
            programs.append((elf, "native"))
    except amiga.BadFile as e:
        raise Problem(f"{file.name}: {e}")
    return programs


def find_programs(file, unpacked, step):
    """The programs in a chosen file with their kind: dotnet, java or native. Packages are unpacked first, and hold one
    program. Only Amiga disks can hold several, or none (a game's second disk is often just sound and graphics)."""
    program, kind = file, kind_of(file)
    for depth in range(3):      # an archive may hold an installer that holds the program
        if kind not in ("msi", "nsis", "archive"):
            break
        step(f"Pakker {program.name} ud (intet installeres)")
        out = unpacked.with_name(f"{unpacked.name}{f'-{depth}' if depth else ''}")
        (unpack_msi if kind == "msi" else unpack_archive)(program, out)
        try:
            program = main_program(out)
        except Problem:         # no program for a PC or phone: disks or programs for an Amiga?
            kinds = [(p, kind_of(p)) for p in sorted(out.rglob("*")) if p.is_file()]
            old = [p for p, k in kinds if k == "adf"] or [p for p, k in kinds if k == "amiga" and amiga.is_program(p.read_bytes())]
            if not old:
                raise
            return amiga_programs(old, unpacked.with_name(unpacked.name + "-amiga"), step)
        kind = kind_of(program)
    if kind == "unity":
        program, kind = program.parent / f"{program.stem}_Data" / "Managed" / "Assembly-CSharp.dll", "dotnet"
    if kind in ("adf", "amiga"):
        return amiga_programs([program], unpacked.with_name(unpacked.name + "-amiga"), step)
    if kind == "inno":
        raise Problem(f"{program.name} er en Inno Setup-installationsfil, som ikke kan pakkes ud her. Vælg selve programfilen i stedet.")
    if kind not in ("dotnet", "java", "native"):
        raise Problem(f"Filtypen understøttes ikke: {program.name}")
    return [(program, kind)]


def same_mode(programs):
    """native or source. One project has one kind of evidence, so the two cannot be mixed."""
    native = [p.name for p, kind in programs if kind == "native"]
    source = [p.name for p, kind in programs if kind != "native"]
    if native and source:
        raise Problem(f"Filerne kan ikke analyseres i samme projekt. Maskinkode (Ghidra): {', '.join(native)}. "
                      f"Kan oversættes til kildekode: {', '.join(source)}. Lav et projekt til hver slags.")
    return "native" if native else "source"


def unique_name(name, taken):
    """A name that is safe in a .bat command line and not used yet (Windows ignores case)."""
    p = Path(re.sub(r"[^A-Za-z0-9._-]+", "_", name))
    safe, n = p.name, 1
    while safe.lower() in taken:
        n += 1
        safe = f"{p.stem}-{n}{p.suffix}"
    taken.add(safe.lower())
    return safe


def _analyse(targets, mode, dest, step):
    """Run Ghidra or a decompiler on the programs, and add the hashes to their entries. Returns the overview for the goal."""
    work, several = dest / "work", len(targets) > 1
    if mode == "native":
        need("ghidra"), need("jdk")
        lines = []
        for i, (program, _, copy, entry) in enumerate(targets):
            step(f"Ghidra analyserer {program.name}. Det tager fra et minut til længere tid for store programmer")
            r = run([python_console(), dest / "tools/ghidra.py", "import", "--program", copy.name])
            if r.returncode:
                raise Problem(f"Ghidra kunne ikke analysere {program.name}: {(r.stdout + r.stderr).strip()[-400:]}")
            entry["facts_sha256"] = sha256(work / (f"facts-{copy.name}.json" if i else "facts.json"))
            lines.append((f"{copy.name}: " if several else "") + r.stdout.strip())
        return "Overblik: " + "\n".join(lines)
    source = work / "source"
    for program, kind, copy, _ in targets:
        step(f"Oversætter {program.name} til kildekode")
        decompile(program, kind, source / copy.name if several else source)
    targets[0][3]["source_sha256"] = load_check(dest).tree_digest(source)
    rows = source_overview(source)
    (work / "overview.txt").write_text("\n".join(f"{n:>7} {p}" for n, p in rows), encoding="utf-8")
    return (f"Overblik: {len(rows)} kildefiler, {sum(n for n, _ in rows)} linjer. De største (linjer, fil):\n"
            + "\n".join(f"{n} {p}" for n, p in rows[:40]))


def _build(files, question, dest, local, step, chosen):
    step("Undersøger filen" if len(files) == 1 else f"Undersøger {len(files)} filer")
    work = dest / "work"
    programs = [p for i, f in enumerate(files, 1) for p in find_programs(f, work / ("unpacked" if len(files) == 1 else f"unpacked-{i}"), step)]
    if not programs:
        raise Problem("Der er ingen Amiga-programmer på disketten, kun data.")
    if len(programs) > FILES_MAX:
        raise Problem(f"Filerne indeholder {len(programs)} programmer. Der kan højst være {FILES_MAX} i ét projekt.")
    mode = same_mode(programs)

    shutil.copytree(TEMPLATE, dest, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "goal_*.md", "export", *(["ghidra*"] if mode != "native" else [])))
    (dest / "gitignore.txt").rename(dest / ".gitignore")
    for d in ("target", "findings"):
        (dest / d).mkdir(exist_ok=True)
    (dest / "findings/.gitkeep").touch()
    targets, taken, seen = [], set(), set()     # targets: (program, kind, copy, its entry in target.json)
    for program, kind in programs:
        digest = sha256(program)
        if digest in seen:      # the same program chosen twice, e.g. as a file and in a zip
            continue
        seen.add(digest)
        copy = dest / "target" / unique_name(program.name, taken)
        shutil.copyfile(program, copy)
        targets.append((program, kind, copy, {"file": copy.name, "sha256": digest}))
    several = len(targets) > 1
    work.mkdir(exist_ok=True)
    # The first program is the default; "more" is only there when the project has several.
    info = targets[0][3]
    info["mode"] = mode
    if several:
        info["more"] = [t[3] for t in targets[1:]]
    target_json = dest / "tests/target.json"
    target_json.write_text(json.dumps(info, indent=1), encoding="utf-8")

    stop = threading.Event()

    def rea_all():
        for i, (_, kind, copy, _) in enumerate(targets):
            if kind != "java" and not stop.is_set():
                rea_overview(copy, kind, work / (f"rea-overview-{copy.name}.txt" if i else "rea-overview.txt"), stop)

    extra = threading.Thread(target=rea_all, daemon=True)
    extra.start()
    try:
        overview = _analyse(targets, mode, dest, step)
        if extra.is_alive():
            step("REA laver et ekstra overblik")
            extra.join()
    finally:        # after an error the folder is deleted, so nothing may still work in it
        stop.set()
        extra.join()
    target_json.write_text(json.dumps(info, indent=1), encoding="utf-8")

    step("Opretter projektet")
    goal = (TEMPLATE / "goal.md").read_text(encoding="utf-8")
    tools = (TEMPLATE / f"goal_{info['mode']}.md").read_text(encoding="utf-8").strip()
    if several:
        names = ", ".join(t[2].name for t in targets)
        tools += "\n\n" + (TEMPLATE / f"goal_{mode}_several.md").read_text(encoding="utf-8").strip().replace("@@PROGRAMS@@", names)
        label = names
        goal = goal.replace("programmet @@NAME@@ virker", "programmerne @@NAME@@ virker")
    else:
        label = programs[0][0].name if programs[0][0] == files[0] else f"{programs[0][0].name} (fra {files[0].name})"
    old = any(p.parent.name == "elf" and p.is_relative_to(work) for p, _ in programs)      # made by amiga_programs
    if old:
        tools += "\n\n" + (TEMPLATE / "goal_amiga.md").read_text(encoding="utf-8").strip()
    # The question goes in last, so text in it is never taken for a placeholder.
    goal = goal.replace("@@NAME@@", label).replace("@@TOOLS@@", tools).replace("@@OVERVIEW@@", overview).replace("@@QUESTION@@", question)
    (dest / "goal.md").write_text(goal, encoding="utf-8")
    settings = json.loads((dest / "settings.json").read_text(encoding="utf-8"))
    settings.update(chosen)
    if local:       # wins over a chosen planner and worker: nothing may leave the PC
        model = {k: chosen[k] for k in ("local_model", "dsh_model", "worker_extra_rules") if chosen.get(k)}
        settings = {"planner": "local", "worker": "dsh", "cloud": "off", "claude_escalate": "0",
                    "review_milestone": "0", "review_tests": "0", "review_reports": "0",
                    "guard_auto": "0",      # else Claude judges what the cheat guard finds; now the user is asked
                    "craft_anything": "1", **model}
    if old:         # Craft Anything cannot read 68000 code, but its tools would go with every model call
        settings["craft_anything"] = "0"
    git(dest, "init", "-q", "-b", "main")
    r = run([python_console(), HERE / "orchestrator.py", "init", dest, "--goal-file", dest / "goal.md"],
            env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if r.returncode:
        raise Problem(f"Projektet kunne ikke oprettes: {(r.stdout + r.stderr).strip()[-300:]}")
    (dest / "settings.json").unlink()
    (dest / ".orch/settings.json").write_text(json.dumps(settings, indent=1), encoding="utf-8")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "Set up program analysis project")


# ---------------------------------------------------------------- background job for the web page
def read_job():
    try:
        return json.loads(JOB_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_job(job):
    tmp = JOB_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    for _ in range(20):
        try:
            return os.replace(tmp, JOB_FILE)
        except PermissionError:     # the page is reading it right now
            time.sleep(0.05)


def spawn(args):
    """Start `reverse.py <args>` without a window. The job file is written first, so the page sees it at once."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCH_")}
    write_job({"state": "working", "what": args[0], "steps": ["Starter"], "at": time.time()})
    p = subprocess.Popen([str(python_console()), str(HERE / "reverse.py"), "--job", *args], cwd=str(HERE), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NOWIN)
    return p.pid


def pick_files():
    """Windows' own file dialog on this PC (Ctrl+click for several). Returns the paths, or [] if it was cancelled."""
    code = ("import tkinter, tkinter.filedialog as d, sys; r = tkinter.Tk(); r.withdraw(); r.attributes('-topmost', True); "
            "sys.stdout.reconfigure(encoding='utf-8'); print(*d.askopenfilenames(parent=r, title='Vælg det, der skal analyseres (Ctrl+klik for flere)', "
            "filetypes=[('Programmer og pakker', '*.exe *.dll *.msi *.apk *.jar *.zip *.7z *.rar *.cab *.so *.adf'), ('Alle filer', '*.*')]), sep='\\n')")
    r = run([python_console(), "-c", code], timeout=600)
    return [str(Path(p)) for p in r.stdout.splitlines() if p.strip()]


PROGRAMS = (".exe", ".dll", ".msi", ".apk", ".jar", ".zip", ".7z", ".rar", ".cab", ".so", ".adf")


def browse(path="", files=False):
    """One folder for the page's own file browser: names only, never contents. A path that does not
    exist (or is a file) shows the nearest folder above it. Hidden and system folders are left out."""
    home = Path.home()
    text = str(path or "").strip().strip('"')
    here = Path(text) if re.match(r"[A-Za-z]:[\\/]", text) else home / ("Downloads" if files else "Desktop")
    here = Path(os.path.abspath(here))
    while not here.is_dir() and here != here.parent:
        here = here.parent
    if not here.is_dir():       # a drive that is gone, e.g. a USB stick
        here = home / "Desktop" if (home / "Desktop").is_dir() else home
    dirs, found = [], []
    try:
        with os.scandir(here) as it:
            for e in it:
                try:
                    if e.name.startswith(("$", ".")) or e.stat(follow_symlinks=False).st_file_attributes & 0x6:   # hidden, system
                        continue
                    if e.is_dir():
                        dirs.append(e.name)
                    elif files and e.name.lower().endswith(PROGRAMS):
                        found.append({"name": e.name, "size": e.stat().st_size})
                except OSError:
                    continue
    except OSError as e:
        raise Problem(f"Mappen kan ikke åbnes: {here} ({e.strerror or e})")
    places = [("Skrivebord", home / "Desktop"), ("Overførsler", home / "Downloads"), ("Dokumenter", home / "Documents")]
    drives = [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(f"{c}:\\")]
    return {"path": str(here), "up": str(here.parent) if here != here.parent else "",
            "dirs": sorted(dirs, key=str.lower)[:1000], "files": sorted(found, key=lambda f: f["name"].lower())[:1000],
            "places": [{"name": n, "path": str(p)} for n, p in places if p.is_dir()] + [{"name": d, "path": d} for d in drives]}


def make_folder(parent, name):
    """Create one new folder from the page's file browser. Returns its path."""
    name = str(name or "").strip()
    if not name or len(name) > 100 or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith(".") \
            or re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name, re.I):
        raise Problem('Skriv et gyldigt mappenavn uden < > : " / \\ | ? * og uden punktum til sidst')
    parent = str(parent or "")
    if not re.match(r"[A-Za-z]:[\\/]", parent) or not Path(parent).is_dir():
        raise Problem("Mappen, den skal ligge i, findes ikke længere")
    path = Path(parent) / name
    try:
        path.mkdir()
    except FileExistsError:
        raise Problem(f"Der findes allerede noget med navnet {name}")
    except OSError as e:
        raise Problem(f"Mappen kan ikke oprettes her ({e.strerror or e})")
    return str(path)


def upload_name(name):
    """A safe file name on Windows for a file from another device. The ending is kept."""
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", re.split(r"[\\/]", str(name or ""))[-1]).strip(" .")
    p = Path(name or "program")
    stem = "_" + p.stem if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", p.stem, re.I) else p.stem
    return stem[:100].rstrip(" .") + p.suffix[:12]


def upload_folder(uid):
    folder = UPLOADS / uid if re.fullmatch(r"[0-9a-f]{16}", str(uid or "")) else None
    if folder is None or not folder.is_dir():
        raise Problem("Overførslen findes ikke længere. Vælg filen igen.")
    return folder


def upload(name, total, offset, data, uid=""):
    """Save one piece of a file from the phone. The first piece has no uid and gets one back. A piece may
    come twice (the answer got lost), so it is written at its offset. "path" is set once the file is complete."""
    if total < 1:
        raise Problem("Filen er tom")
    if not data or offset < 0 or offset + len(data) > total:
        raise Problem("Overførslen passer ikke med filens størrelse. Vælg filen igen.")
    if uid:
        folder = upload_folder(uid)
    else:
        if offset:
            raise Problem("Overførslen mangler sin begyndelse. Vælg filen igen.")
        UPLOADS.mkdir(exist_ok=True)
        for old in UPLOADS.iterdir():       # left over: never analysed, or broken off
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        if shutil.disk_usage(UPLOADS).free < total + 2**30:
            raise Problem("Der er ikke plads til filen på pc'en")
        folder = UPLOADS / secrets.token_hex(8)
        folder.mkdir()
    file = folder / upload_name(name)
    size = file.stat().st_size if file.is_file() else 0
    if offset > size:
        raise Problem("Der mangler et stykke af filen. Vælg den igen.")
    with open(file, "r+b" if size else "wb") as f:
        f.seek(offset)
        f.write(data)
    size = max(size, offset + len(data))
    return {"ok": True, "id": folder.name, "size": size, "path": str(file) if size == total else ""}


def drop_upload(file):
    """Delete a file sent from the phone. Any other file on the PC is left alone."""
    folder = Path(file).parent
    if folder.parent == UPLOADS and re.fullmatch(r"[0-9a-f]{16}", folder.name):
        shutil.rmtree(folder, ignore_errors=True)


def pick_folder(start="", title="Vælg arbejdsmappe til analysen"):
    """Windows' own folder dialog on this PC. Returns the path, or '' if it was cancelled."""
    code = ("import tkinter, tkinter.filedialog as d, sys; r = tkinter.Tk(); r.withdraw(); r.attributes('-topmost', True); "
            "sys.stdout.reconfigure(encoding='utf-8'); print(d.askdirectory(parent=r, title=sys.argv[2], "
            "initialdir=sys.argv[1] or None))")
    r = run([python_console(), "-c", code, start if start and Path(start).is_dir() else str(HERE.parent), title], timeout=600)
    path = r.stdout.strip()
    return str(Path(path)) if path else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", action="store_true", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("files", nargs="+", metavar="file")
    c.add_argument("question")
    c.add_argument("--name")
    c.add_argument("--root", help="arbejdsmappe; projektet får sin egen undermappe i den")
    c.add_argument("--planner", help="deepseek, claude[:opus|sonnet|haiku], nvidia[:model], gemini[:model], opencode[:model] eller local[:model]")
    c.add_argument("--worker", help="deepseek, claude[:opus|haiku], nvidia:model, gemini:model, opencode:model eller local[:model]")
    c.add_argument("--rules", help="dine egne regler til workeren")
    c.add_argument("--local", action="store_true", help="brug kun den lokale model")
    i = sub.add_parser("install")
    i.add_argument("tool", choices=list(TOOLS))
    sub.add_parser("tools")
    a = ap.parse_args()
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if a.cmd == "tools":
        for t in tools_info():
            print(f"{'ok     ' if t['ok'] else 'mangler'} {t['label']:8} {t['use']} ({t['source']})")
        return
    job = {"state": "working", "what": a.cmd, "steps": [], "pid": os.getpid(), "at": time.time()}

    def step(text):
        job["steps"].append(text)
        if a.job:
            write_job(job)
        else:
            print(text + " ...", flush=True)

    try:
        if a.cmd == "install":
            install(a.tool, step)
            job.update(state="done", message=f"{TOOLS[a.tool]['label']} er klar")
        else:
            dest = create(a.files, a.question, a.name, a.local, a.root, step=step, planner=a.planner, worker=a.worker, rules=a.rules)
            for f in a.files:
                drop_upload(f)      # the project has its own copy
            job.update(state="done", project=str(dest), name=dest.name, message=f"{dest.name} er klar")
    except Problem as e:
        job.update(state="error", message=str(e))
    except Exception as e:
        job.update(state="error", message=f"{type(e).__name__}: {str(e)[:300]}")
    if a.job:
        write_job(job)
    else:
        print(job["message"])
    sys.exit(0 if job["state"] == "done" else 1)


if __name__ == "__main__":
    main()
