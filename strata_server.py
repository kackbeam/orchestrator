"""Strata: en lokal modelserver ved siden af Ollama, som workeren kan bruge.

Strata (github.com/Niko1221/Strata) kører Qwen4 35B dobbelt så hurtigt som Ollama på et 16 GB-kort, men de
to kan ikke have en stor model på grafikkortet samtidig. Dette modul starter Strata, når workeren skal bruge
den, og sørger for, at den ene slipper kortet, før den anden tager det:

  start()    før en opgave på Strata: Ollamas modeller frigives, og Strata startes eller henter modellen igen.
             Serveren har én model ad gangen, så en anden model kræver, at den starter forfra.
  release()  før Ollama skal bruge kortet: Strata slipper modellen (ca. 4 s), men serveren bliver stående.
  ask()      et spørgsmål med JSON-svar, når Ollama ikke kan få kortet, fordi workeren bruger Strata.

Neutrino-2 kører på sin egen server (neutrino_server.py), men deler kortet efter de samme regler. Funktionerne her
gælder derfor den af de to servere, der har en model på kortet. url() og server_name() siger, hvilken en model hører til.

Serveren slipper selv modellen efter IDLE_S uden brug, så intet skal ryddes op, når en kørsel stopper.
Strata og modellen skal være hentet i forvejen (se README); her hentes intet.
"""
import json, os, shutil, socket, subprocess, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path

import neutrino_server

PORT = int(os.environ.get("ORCH_STRATA_PORT", "8090"))
URL = f"http://127.0.0.1:{PORT}"
OLLAMA = "http://127.0.0.1:11434"
IDLE_S = 600
START_S = 900     # første start tjekker hele modelfilen, og det kan tage flere minutter
FREE_S = 60       # så længe må Ollama være om at slippe kortet (den skriver et igangværende svar færdigt)
GLIMMER_ABL = "Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf"
# STRATA_Q4S_PCIE_TIER=0: uden den låser Strata 13 GB RAM mere, og en pc med 48 GB har næsten intet tilbage.
# "serves" er modellens navn i serverens status. "done" (og "config") skal findes, før modellen kan vælges.
MODELS = {
    "strata-qwen4-35b-128k": {
        "launch": ["--family", "qwen4-35b-a3b", "--model", "balanced", "--context", "128k", "--vision", "off",
                   "--tune", "skip", "--set", "STRATA_Q4S_PCIE_TIER=0"],
        "done": "models/qwen4-35b-a3b/Qwen4-35B-A3B-Balanced.strata.done",   # Strata lægger den, når filen er tjekket
        "serves": "qwen4-35b-a3b-balanced", "context": 131072, "max_tokens": 32768, "params": "35B-A3B", "gb": 36.8},
    "strata-glimmer-1.5-abliterated-128k": {
        # Uden et valgt niveau tænker den på højeste niveau, og det gør svarene lange.
        "launch": ["--family", "glimmer", "--model", "GSQ-RCO-IQ3_XXS", "--context", "128k", "--vision", "off", "--tune", "skip",
                   "--set", "reasoning_effort=medium"],
        "done": f"models/glimmer-abliterated/{GLIMMER_ABL}",
        # Strata kalder den det samme som den almindelige Glimmer. Opsætningen viser, hvilken fil den bruger.
        "config": ("strata-glimmer-gsq-rco-iq3_xxs.json", GLIMMER_ABL),
        "serves": "glimmer-gsq-rco-iq3_xxs", "context": 131072, "max_tokens": 32768, "params": "30B", "gb": 14.3},
    "strata-inkling-2-mini-128k": {
        # Uden et valgt niveau tænker den "low" i Strata, men "high" i Ollama og hos NVIDIA.
        # dflash2: Strata prøver selv af, om gættemodellen hjælper, men den prøve fejlede på et 16 GB-kort og slog den fra.
        "launch": ["--family", "inkling-2-mini", "--model", "SQ-15", "--context", "128k", "--vision", "off", "--tune", "skip",
                   "--drafting", "dflash2", "--set", "reasoning_effort=high"],
        "done": "models/inkling-2-mini/Inkling-2-Mini-SQ-15.strata.done",
        "serves": "inkling-2-mini-sq-15", "context": 131072, "max_tokens": 32768, "params": "26B-A5B", "gb": 14.9},
    "strata-agents-a1-35b-128k": {   # samme opbygning som Qwen3.6 35B, så Strata kører den som en egen udgave af den
        # int8: ukomprimeret fylder samtalens hukommelse så meget, at under en fjerdedel af modellen er på et 16 GB-kort
        "launch": ["--model-path", "{data}/models/agents-a1/Agents-A1-Q4_K_M.gguf", "--custom-label", "Agents A1",
                   "--context", "128k", "--kv", "int8", "--vision", "off", "--tune", "skip"],
        "done": "models/agents-a1/Agents-A1-Q4_K_M.gguf",
        "config": ("strata-qwen36-custom-agents-a1.json", "Agents-A1-Q4_K_M.gguf"),
        "serves": "qwen3.6-35b-a3b-custom-agents-a1", "context": 131072, "max_tokens": 32768, "params": "35B-A3B", "gb": 21.2},
    "strata-qwen4-35b-compact-128k": {   # samme model som den øverste i en mindre udgave: mere af den er på kortet, men den er mindre præcis
        "launch": ["--family", "qwen4-35b-a3b", "--model", "compact", "--context", "128k", "--vision", "off",
                   "--tune", "skip", "--set", "STRATA_Q4S_PCIE_TIER=0"],
        "done": "models/qwen4-35b-a3b/Qwen4-35B-A3B-Compact.strata.done",
        # Som planlægger tænkte den i 24.576 af de 32.768 tokens, og en plan blev skåret af (Strata svarer da 502).
        # Kun planer får mere plads: som worker ville dsh rydde op i samtalen tidligere, hvis max_tokens var højere.
        "plan_tokens": 49152,
        "serves": "qwen4-35b-a3b-compact", "context": 131072, "max_tokens": 32768, "params": "35B-A3B", "gb": 27.2},
    # Sidst: uden et valg tager en langsom sky-models afløser den første på listen.
    "neutrino-2-128k": {
        "serves": neutrino_server.SERVES, "context": 131072, "max_tokens": neutrino_server.MAX_TOKENS, "params": "26B", "gb": 4.8},
}
NEUTRINO = "neutrino-2-128k"
_START = threading.Lock()


def plan_tokens(model):
    """Så langt må et svar fra en planlægger være, inklusive det, den tænker."""
    m = MODELS[model]
    return m.get("plan_tokens") or m["max_tokens"]


def is_strata(model):
    return str(model or "").removesuffix(":latest") in MODELS


def is_neutrino(model):
    return str(model or "").removesuffix(":latest") == NEUTRINO


def server_name(model):
    return "Neutrino" if is_neutrino(model) else "Strata"


def url(model):
    return neutrino_server.url() if is_neutrino(model) else URL


def _home():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Strata"


def program():
    """Stratas program, eller "" når det ikke er installeret."""
    own = _home() / "terminal" / "current" / "bin" / "strata.cmd"
    return str(own) if own.is_file() else shutil.which("strata") or ""


def installed():
    """De modeller, der er hentet og klar til brug."""
    own = [m for m, c in MODELS.items() if "done" in c and (_home() / "Strata-data" / c["done"]).is_file() and _configured(c)] if program() else []
    return own + ([NEUTRINO] if neutrino_server.installed() else [])


def _configured(c):
    if "config" not in c:
        return True
    name, part = c["config"]
    try:
        return part in (_home() / "install" / name).read_text(encoding="utf-8")
    except OSError:
        return False


def _post(url, body=None, timeout=30):
    req = urllib.request.Request(url, json.dumps(body or {}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def status():
    """Status for den server, der har en model på kortet, ellers Stratas, eller None når ingen af dem kører."""
    st = _strata_status()
    return st if st and st.get("loaded") else neutrino_server.status() or st


def _strata_status():
    """Serverens egen status, eller None når den ikke kører (eller porten er et andet programs)."""
    try:
        # Windows bruger 2 s på at afvise en lukket port; det må websiden ikke vente på.
        socket.create_connection(("127.0.0.1", PORT), timeout=0.3).close()
        with urllib.request.urlopen(URL + "/v1/status", timeout=5) as r:
            d = json.loads(r.read())
        return d if isinstance(d, dict) and d.get("service") == "strata" else None
    except (OSError, ValueError):
        return None


def loaded():
    return bool((status() or {}).get("loaded"))


def name_of(st):
    """Vores navn for den model, serveren er startet med, ellers serverens eget."""
    own = (st or {}).get("model")
    return next((m for m, c in MODELS.items() if c["serves"] == own), own)


def keep_awake(model):
    """Mens en worker bruger modellen. Strata henter den selv igen, hvis den nåede at slippe den. Neutrinos server ville
    være stoppet. Returnerer en funktion, der slipper igen."""
    return neutrino_server.keep_awake() if is_neutrino(model) else lambda: None


def in_use(within=0):
    """Svarer den på noget lige nu, eller gjorde den det for højst `within` sekunder siden?"""
    d = status() or {}
    a = d.get("activity") or {}
    return bool(d.get("loaded") and (a.get("in_flight") or
                                     (within and time.time() - (a.get("last_request_at") or 0) < within)))


def progress():
    """Hvor langt svaret er: {"phase", "tokens", "speed"}, eller None når det ikke vides. Et svar efter et skema holder
    Strata tilbage, til det er tjekket, så tallene er alt, der kan vises imens."""
    if is_neutrino(name_of(status())):   # dens server siger det ikke
        return None
    try:
        with urllib.request.urlopen(URL + "/metrics", timeout=3) as r:
            d = json.loads(r.read()).get("live") or {}
        if (d.get("running") or 0) > 1 or d.get("queued") or d.get("waiting"):
            return None   # flere spørgsmål på én gang: tallene kan være et andet svars
        phase = {"thinking": "tænker", "answering": "skriver"}.get(d.get("phase"))
        return {"phase": phase, "tokens": int(d.get("generated") or 0), "speed": d.get("tok_s_mean") or 0} if phase else None
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def release(force=False):
    """Slip grafikkortet, så Ollama kan bruge det. Intet sker, når en worker er ved at få svar (medmindre `force`)."""
    st = status()
    if not (st or {}).get("loaded") or (in_use() and not force):
        return False
    if is_neutrino(name_of(st)):
        return neutrino_server.stop()
    try:
        _post(URL + "/v1/unload", timeout=60)
        return True
    except (OSError, ValueError):
        return False


def _ollama_on_gpu():
    try:
        with urllib.request.urlopen(OLLAMA + "/api/ps", timeout=5) as r:
            return [m["name"] for m in json.loads(r.read()).get("models") or [] if m.get("size_vram")]
    except (OSError, ValueError, KeyError):
        return []


def free_ollama(say):
    """Bed Ollama slippe de modeller, der ligger på grafikkortet."""
    names = _ollama_on_gpu()
    for n in names:
        try:
            _post(OLLAMA + "/api/generate", {"model": n, "keep_alive": 0})
        except (OSError, ValueError):
            pass
    end = time.time() + FREE_S
    while names and time.time() < end:
        names = _ollama_on_gpu()
        if names:
            time.sleep(1)
    if names:
        say(f"  ⚠ Ollama slipper ikke {', '.join(names)}, så modellen får mindre plads på grafikkortet og bliver langsommere")


def start(say, model="strata-qwen4-35b-128k"):
    """Gør modellen klar til at svare. Returnerer None, eller hvorfor det ikke gik."""
    model = str(model).removesuffix(":latest")
    if model not in MODELS:
        return f"{model} er ikke en Strata-model"
    with _START:
        free_ollama(say)
        st = status()
        same = name_of(st) == model
        if st and not same and in_use():
            return f"{server_name(name_of(st))} er i brug med {name_of(st)}"
        if st and same and st.get("loaded"):
            return None
        t0 = time.time()
        if st and st.get("loaded") and (is_neutrino(model) or is_neutrino(name_of(st))):   # to servere, ét kort
            if not release():
                return f"{server_name(name_of(st))} slipper ikke grafikkortet"
            st = status()
            same = name_of(st) == model
        if is_neutrino(model):
            say("  ⚡ starter Neutrino ...")
            err = neutrino_server.start()
            if not err:
                say(f"  ⚡ Neutrino er klar ({time.time() - t0:.0f} s)")
            return err
        if st and same:
            try:
                _post(URL + "/v1/load", timeout=300)
            except (OSError, ValueError) as e:
                return f"Strata kunne ikke hente modellen: {e}"
        else:
            if model not in installed():
                return "Strata eller dens model er ikke hentet på denne pc (se README)"
            say(f"  ⚡ Strata skifter fra {name_of(st)} til {model} ..." if st else "  ⚡ starter Strata (tager omkring et minut) ...")
            err = _launch(model, restart=bool(st))
            if err:
                return err
        if not loaded():
            return "Strata startede, men har ikke modellen klar"
        say(f"  ⚡ Strata er klar ({time.time() - t0:.0f} s)")
        return None


def _launch(model, restart=False):
    data = str(_home() / "Strata-data")
    cmd = [program(), "launch", *(x.replace("{data}", data) for x in MODELS[model]["launch"]), "--set", f"idle-unload={IDLE_S}", "--access", "local",
           "--port", str(PORT), "--yes", "--no-tui", *(["--restart"] if restart else [])]
    # Til en fil og ikke et rør: serveren lever videre og ville holde røret åbent.
    with tempfile.TemporaryFile() as out:
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            code = p.wait(timeout=START_S)
        except OSError as e:
            return f"Strata kunne ikke startes: {e}"
        except subprocess.TimeoutExpired:
            p.kill()
            return f"Strata blev ikke klar på {START_S // 60} min"
        if code == 0:
            return None
        out.seek(0)
        lines = [x.strip() for x in out.read().decode("utf-8", "replace").splitlines() if x.strip()]
        return f"Strata kunne ikke startes (kode {code}): {' / '.join(lines[-3:])[:400]}"


def ask(messages, schema=None, max_tokens=None, timeout=900):
    """Et spørgsmål til den model, der er indlæst. Svaret har samme form som Ollamas /api/chat."""
    body = {"model": "strata", "messages": messages, "stream": False}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "svar", "schema": schema}}
    if max_tokens:
        body["max_tokens"] = max_tokens
    d = _post(url(name_of(status())) + "/v1/chat/completions", body, timeout)
    u, t = d.get("usage") or {}, d.get("timings") or {}   # Strata måler i millisekunder, Ollama i nanosekunder
    speed = (d.get("fermion_stats") or {}).get("decode_tok_s")   # Neutrino siger kun farten
    if speed and u.get("completion_tokens"):
        t = {"predicted_ms": u["completion_tokens"] / speed * 1000}
    return {"message": {"role": "assistant", "content": d["choices"][0]["message"].get("content") or ""},
            "prompt_eval_count": u.get("prompt_tokens"), "eval_count": u.get("completion_tokens"),
            "eval_duration": int((t.get("predicted_ms") or 0) * 1e6), "done": True}
