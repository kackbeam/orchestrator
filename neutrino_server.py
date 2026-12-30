"""Neutrino-2: en lille lokal model på Fermions egen server, ved siden af Ollama og Strata.

Neutrino-2 (huggingface.co/FermionResearch/Neutrino-2) er 4,8 GB og ligger helt på grafikkortet. Filen kan kun læses
af Fermions eget program. strata_server.py vælger mellem Strata og denne server og sørger for, at kun én har kortet.

Fermions server slipper ikke selv kortet. Derfor starter start() en vagt (denne fil som program), som starter serveren
og stopper den efter IDLE_S uden brug. Vagten skriver STATE, så andre processer kan se, at serveren er vores: en
server, som brugeren selv har startet, bliver hverken brugt eller stoppet.

Program og model skal være hentet i forvejen (se README) i mappen `neutrino` ved siden af orchestratorens mappe, eller
i ORCH_NEUTRINO_DIR: .venv\\ med fermion-research og models\\ med modellen. Her hentes intet.
"""
import json, os, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

PORT = int(os.environ.get("ORCH_NEUTRINO_PORT", "8100"))
SERVES = "neutrino-2"
MAX_TOKENS = 32768
IDLE_S = 600
START_S = 300
LOOK_S = 5        # så tit ser vagten efter, om serveren bruges
AWAKE_S = 60      # så tit siger en worker, at den stadig er i gang
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def url():
    return f"http://127.0.0.1:{PORT}"


def folder():
    return Path(os.environ.get("ORCH_NEUTRINO_DIR") or Path(__file__).resolve().parent.parent / "neutrino")


def _program():
    return folder() / ".venv" / "Scripts" / "fermion.exe"


def _state_file():
    return folder() / "orch-server.json"


def _lock():
    """Kun én vagt ad gangen: returnerer låsen, eller None når en anden vagt har den. Windows slipper den, når vagten dør."""
    import msvcrt
    f = open(folder() / "orch-server.lock", "a+b")
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return f
    except OSError:
        f.close()
        return None


def _guarded():
    f = _lock()
    if f:
        f.close()
    return not f


def _awake_file():
    return folder() / "orch-awake"


def keep_awake():
    """Hold serveren i gang, mens en worker arbejder, også når den kører en lang test og ikke spørger modellen: et kald
    til en stoppet server ville koste hele forsøget. Returnerer en funktion, der slipper igen."""
    done = threading.Event()

    def run():
        while True:
            try:
                _awake_file().touch()
            except OSError:
                pass
            if done.wait(AWAKE_S):
                return
    threading.Thread(target=run, daemon=True).start()
    return done.set


def _awake_at():
    try:
        return _awake_file().stat().st_mtime
    except OSError:
        return 0


def _log_file():
    return folder() / "orch-server.log"


def installed():
    return _program().is_file() and all((folder() / "models" / f"{SERVES}{x}-server.weights").is_file() for x in ("", "-draft"))


def _state():
    try:
        d = json.loads(_state_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(d):
    tmp = _state_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    for _ in range(20):   # Windows nægter, mens en anden læser filen
        try:
            return tmp.replace(_state_file())
        except PermissionError:
            time.sleep(0.05)


def _port_open():
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.3).close()
        return True
    except OSError:
        return False


def _health():
    try:
        with urllib.request.urlopen(url() + "/health", timeout=5) as r:
            d = json.loads(r.read())
        return d if isinstance(d, dict) and d.get("model") == SERVES else None
    except (OSError, ValueError):
        return None


def status():
    """Samme form som Stratas status, eller None når vores server ikke kører."""
    st = _state()
    if not st.get("server_pid") or not _port_open():   # filen først: en lukket port koster 0,3 s
        return None
    h = _health()
    if not h or h.get("pid") != st["server_pid"]:
        return None
    q = h.get("queue") or {}
    return {"service": "neutrino", "model": SERVES, "loaded": True, "pid": h["pid"],
            "activity": {"in_flight": (q.get("running") or 0) + (q.get("waiting") or 0), "last_request_at": st.get("last") or 0}}


def start():
    """Start serveren og vent, til den kan svare. Returnerer None, eller hvorfor det ikke gik."""
    if status():
        return None
    if not installed():
        return "Neutrino er ikke hentet på denne pc (se README)"
    if _port_open():
        return f"Neutrino kunne ikke startes: port {PORT} er optaget af et andet program"
    flags = NOWIN | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, cwd=str(folder()), creationflags=flags)
    except OSError as e:
        return f"Neutrino kunne ikke startes: {e}"
    end = time.time() + START_S
    while time.time() < end:
        if status():
            return None
        if p.poll() is not None and not _guarded():   # ellers starter en anden proces den lige nu, og den er klar om lidt
            return f"Neutrino kunne ikke startes: {_last_words()}"
        time.sleep(0.5)
    _kill(p.pid)
    return f"Neutrino blev ikke klar på {START_S // 60} min"


def _last_words():
    try:
        lines = [x.strip() for x in _log_file().read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except OSError:
        lines = []
    return " / ".join(lines[-3:])[:400] or "ingen forklaring"


def _kill(pid):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(int(pid))], capture_output=True, creationflags=NOWIN)


def stop():
    """Stop vores server, så grafikkortet er frit. Returnerer True, når den er væk."""
    st = status()
    if not st:
        return False
    _kill(st["pid"])
    end = time.time() + 20
    while time.time() < end:
        if not _guarded():   # vagten er færdig, så en ny kan starte med det samme
            return True
        time.sleep(0.2)
    return False


def guard():
    """Vagten: kør serveren, til den har været ubrugt i IDLE_S."""
    env = dict(os.environ, FERMION_MODEL_DIR=str(folder() / "models"), PYTHONIOENCODING="utf-8")
    cmd = [str(_program()), "serve", SERVES, "--port", str(PORT), "--ctx", "131k", "--parallel", "1", "--effort", "high",
           "--max-new-ceiling", str(MAX_TOKENS)]
    lock = _lock()
    if not lock:
        return
    _state_file().unlink(missing_ok=True)
    with lock, open(_log_file(), "w", encoding="utf-8") as log:
        p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=NOWIN)
        try:
            _watch(p)
        finally:
            if p.poll() is None:
                _kill(p.pid)
            _state_file().unlink(missing_ok=True)


def _watch(p):
    served, last, t0 = None, 0, time.time()
    while True:
        h = _health()
        if h:
            q = h.get("queue") or {}
            busy = (q.get("running") or 0) + (q.get("waiting") or 0)
            if served is None or busy or q.get("served") != served:   # også et svar, der blev til mellem to blikke
                last, served = time.time(), q.get("served") or 0
                _write_state({"server_pid": h.get("pid"), "last": last if served or busy else 0})
            if time.time() - max(last, _awake_at()) > IDLE_S:
                return
        elif served is None and time.time() - t0 > START_S:
            return
        try:
            p.wait(timeout=LOOK_S if served is not None else 0.5)
            return
        except subprocess.TimeoutExpired:
            pass


if __name__ == "__main__":
    guard()
