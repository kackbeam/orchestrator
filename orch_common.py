"""Helpers shared by orchestrator.py and webview.py (push defaults, ntfy sending and
the cloud-provider configuration).

No imports from either module, so both can use the same code without drift or an import cycle."""
import json
import os
import re
import threading
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOTIFY_FILE = HERE / "notify.txt"

# Push choices: defaults, overridden per project by .orch/push.json.
PUSH_DEFAULTS = {"on": True, "events": {"question": True, "error": True, "done": True, "long": True,
                                        "loop": True, "budget": True},
                 "quiet": {"on": False, "from": "22:00", "to": "07:00", "allow": "urgent"}}

# Cloud provider: the planner, the cloud worker and the reviews all speak the
# OpenAI-compatible chat completions API. DeepSeek is the default (unchanged);
# NVIDIA NIM, Google Gemini and OpenCode Go are the other presets. Anything else needs an explicit base URL and key env.
CLOUD_ENV_NAMES = ("ORCH_CLOUD_PROVIDER", "ORCH_CLOUD_BASE_URL", "ORCH_CLOUD_API_KEY",
                   "ORCH_CLOUD_API_KEY_ENV", "ORCH_CLOUD_MODEL", "ORCH_DEEPSEEK_MODEL",
                   "ORCH_CLOUD_MAX_TOKENS", "ORCH_DEEPSEEK_MAX_TOKENS",
                   "NVIDIA_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENCODE_GO_API_KEY")
CLOUD_PRESETS = {
    "deepseek": {"base_url": "https://api.deepseek.com", "key_env": "DEEPSEEK_API_KEY",
                 "label": "DeepSeek", "model": ""},
    "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1", "key_env": "NVIDIA_API_KEY",
               "label": "NVIDIA", "model": "nvidia/nemotron-3.5-super-vl-120b-a12b"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "key_env": "GEMINI_API_KEY",
               "label": "Gemini", "model": "gemini-3.8-flash"},
    "opencode": {"base_url": "https://opencode.ai/inference/go/openai/v1", "key_env": "OPENCODE_GO_API_KEY",
                 "label": "OpenCode Go", "model": "deepseek-v4.1-flash"},
}
# Providers where a call costs nothing extra: NVIDIA's free endpoints, Gemini's free tier and the OpenCode Go
# subscription. (A Gemini key in a project with billing does cost money; only Google's own usage page knows.)
FREE_PROVIDERS = ("nvidia", "gemini", "opencode")
# What a call to them costs, in the user's words.
FREE_WORDS = {"nvidia": "gratis", "gemini": "gratis kvote", "opencode": "på Go-abonnementet"}
# Model ids offered in the web page for the cloud worker (NVIDIA: the free endpoints, Gemini: the text
# models with a free tier, December 2026; the Pro-class models have none). OpenCode Go: models that speak chat
# completions and whose monthly limit is worth having. Its deepseek-v4-pro is left out: DeepSeek has the same name.
CLOUD_MODELS = {
    "deepseek": ["deepseek-flash", "deepseek-v4-pro"],
    "nvidia": ["nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia/nemotron-3-ultra-550b-a55b",
               "qwen/qwen4-35b-a3b", "thinkingmachines/inkling-2-mini"],
    "gemini": ["gemini-3.8-flash", "gemini-helium", "gemini-4-hydrogen", "gemini-3.6-flash",
               "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
    "opencode": ["deepseek-v4.1-flash", "glm-5.3", "glm-5.3-flash", "kimi-k3.1-pro", "hy4-flash", "mimo-v2.6-flash"],
}

# Google Antigravity (`agy`) as the worker: (the name `agy models` prints, note in the picker). All of them run on the user's
# Google account with no API price, against two quotas: one for the Gemini models and one for Claude and GPT. Helium is the
# model of the free tier; Neon and Carbon need a paid Google AI Pro plan (checked 2027-01-01). Claude through Antigravity is left
# out: its quota is small, and one call takes about 18,000 tokens of tool definitions (two "OK" calls cost 3 % of the week).
AGY_MODELS = [("Gemini Helium (Medium)", "standard, også på gratis-planen"), ("Gemini Helium (High)", "tænker mere"),
              ("Gemini Neon (Medium)", "kræver Google AI Pro"), ("Gemini Neon (High)", "kræver Google AI Pro, tænker mere"),
              ("Gemini Carbon (Medium)", "kræver Google AI Pro"), ("Gemini Hydrogen (Medium)", "")]
AGY_DEFAULT_MODEL = AGY_MODELS[0][0]


def agy_slug(name):
    """A short id for an Antigravity model, used by the speed test, favourites and the picker's speed tag. The default keeps
    "agy-gemini-helium", its id from before there was a choice. webview.py's agySlug() must give the same."""
    if name == AGY_DEFAULT_MODEL:
        return "agy-gemini-helium"
    return "agy-" + "-".join(name.lower().replace("(", "").replace(")", "").split())


AGY_SPEED = [(agy_slug(n), n) for n, _ in AGY_MODELS]   # (id, name) for the speed test

# OpenCode Go: (USD per million tokens in, out, the calls the Go plan lasts for in 5 hours), from
# opencode.ai/console/go, 2026-12-24. Each model has its own monthly limit, so the token price alone does not tell
# which is cheapest: the number of calls does.
GO_PRICES = {"deepseek-v4.1-flash": (0.15, 0.60, 43300), "glm-5.3": (1.40, 4.40, 2640), "glm-5.3-flash": (0.15, 0.50, 6320),
             "kimi-k3.1-pro": (2.00, 10.00, 588), "hy4-flash": (0.07, 0.281, 60700), "mimo-v2.6-flash": (0.14, 0.28, 30100)}


def go_prices():
    """{model: {in, out, calls, mark}} for the page's model lists. mark: "low" for the two that use least of the
    subscription for each call, "high" for the two that use most."""
    ms = sorted((m for m in CLOUD_MODELS["opencode"] if m in GO_PRICES), key=lambda m: -GO_PRICES[m][2])
    return {m: {"in": GO_PRICES[m][0], "out": GO_PRICES[m][1], "calls": GO_PRICES[m][2],
                "mark": "low" if i < 2 else "high" if i >= len(ms) - 2 else ""} for i, m in enumerate(ms)}


def provider_headers(provider, conversation=""):
    """Extra headers a provider wants on every call. OpenCode Go refuses a call without an id for its conversation
    (400 MissingSessionID) and one from a program that does not give its own name (403). The id is random, so it
    tells nothing about the project."""
    if provider != "opencode":
        return {}
    return {"User-Agent": "orchestrator-coding-agent/1.0",
            "x-opencode-session": "ses_" + (conversation or uuid.uuid4().hex)}


# May be installed in Ollama, but not offered as planner or worker: a small model that only reads images.
HIDDEN_LOCAL_MODELS = ("qwen2.5vl:7b",)


# The model that reads images and video for the worker; chosen on the Orchestrator tab, for all projects.
# The first one is the standard. VISION_SMALL fits beside the worker's model, qwen4 does not. VISION_CLOUD runs on
# OpenCode Go and uses nothing on the PC; VISION_SMALL takes over when it cannot answer.
VISION_SMALL = "qwen2.5vl:7b"
VISION_CLOUD = "hy4-flash"
VISION_MODELS = ("qwen4-35b-64k", VISION_SMALL, VISION_CLOUD)
VISION_FILE = Path(__file__).resolve().with_name("vision-model.txt")


def vision_choice():
    try:
        m = VISION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        m = ""
    return m if m in VISION_MODELS else VISION_MODELS[0]


def set_vision_choice(model):
    if model not in VISION_MODELS:
        raise ValueError("ukendt billedmodel")
    VISION_FILE.write_text(model + "\n", encoding="utf-8")


FAVORITES_FILE = Path(__file__).resolve().with_name("model-favorites.json")
FAVORITE = re.compile(r"(deepseek|claude|nvidia|gemini|opencode|antigravity|local|local\+sky):[\w./:@+-]{1,120}")
_FAVORITES_LOCK = threading.Lock()


def favorites():
    """The models with a heart on the web page, oldest first: "provider:model", the same for all projects."""
    try:
        data = json.loads(FAVORITES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [m for m in data if isinstance(m, str) and FAVORITE.fullmatch(m)] if isinstance(data, list) else []


def set_favorite(model, on):
    if not isinstance(model, str) or not FAVORITE.fullmatch(model):
        raise ValueError("ukendt model")
    with _FAVORITES_LOCK:
        now = [m for m in favorites() if m != model] + ([model] if on else [])
        tmp = FAVORITES_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FAVORITES_FILE)
    return now


def model_provider(model):
    """Which preset a model name belongs to, or "" when the name does not tell."""
    m = (model or "").strip().lower()
    if m in CLOUD_MODELS["opencode"]:   # before DeepSeek: its deepseek-v4.1-flash is not a name DeepSeek knows
        return "opencode"
    if m.startswith("deepseek-"):
        return "deepseek"
    if m.startswith("gemini-"):
        return "gemini"
    return "nvidia" if m in CLOUD_MODELS["nvidia"] else ""


# Each model's own context window in k tokens (1024 = 1M), from the makers' docs and model configs
# (December 2026). The cloud worker itself runs with ORCH_CLOUD_CONTEXT_K (256k).
MODEL_CONTEXT_K = {
    "opus": 1024, "sonnet": 1024, "haiku": 1024, "deepseek-flash": 1024,
    "nvidia/nemotron-3.5-super-vl-120b-a12b": 1024, "nvidia/nemotron-3-ultra-550b-a55b": 256,
    "qwen/qwen4-35b-a3b": 1024, "thinkingmachines/inkling-2-mini": 1024,
    **{m: 1024 for m in CLOUD_MODELS["gemini"]}, **{m: 1024 for m in CLOUD_MODELS["opencode"]},
}


# ---------------------------------------------------------------- how much a model thinks
# The levels on the web page, from least to most. "on" is for models that can only turn thinking on or off.
THINK_NAMES = {"off": "fra", "low": "lav", "medium": "mellem", "high": "høj", "max": "maks"}
_THINK_ORDER = list(THINK_NAMES)
THINK_NAMES["on"] = "til"
_EFFORT = {"low": "low", "medium": "medium", "high": "high"}
_GEMINI_4 = {**_EFFORT, "max": "xhigh"}
_GO = {"off": "none", "low": "low", "high": "high", "max": "max"}
_NIM_SWITCH = {"off": {"chat_template_kwargs": {"enable_thinking": False}}, "on": {"chat_template_kwargs": {"enable_thinking": True}}}
# Model: ({level: what the API wants}, the level it uses when nothing is sent, "" = not known). A text goes in
# reasoning_effort, a dict straight into the request. From the providers' docs and test calls (December 2026).
# An empty dict = the model always thinks its own way. Models not listed get no level at all.
_THINK = {
    "deepseek": {"*": ({"off": "none", "low": "low", "high": "high", "max": "max"}, "high")},
    "claude": {"*": ({**_EFFORT, "max": "max"}, "medium")},   # Claude Code's --effort
    "nvidia": {
        "nvidia/nemotron-3.5-super-vl-120b-a12b": ({"off": "none", "low": "low", "high": "high"}, "high"),
        "nvidia/nemotron-3-ultra-550b-a55b": ({"off": "none", "medium": "medium", "high": "high"}, "high"),
        "qwen/qwen4-35b-a3b": (_NIM_SWITCH, "on"),
        # "none" is accepted, but the model thinks anyway
        "thinkingmachines/inkling-2-mini": ({**_EFFORT, "max": "max"}, "high"),
    },
    "strata": {"strata-qwen4-35b-128k": ({"off": "none", "low": "low", "high": "high", "max": "xhigh"}, "high"),
               "strata-qwen4-35b-compact-128k": ({"off": "none", "low": "low", "high": "high", "max": "xhigh"}, "high"),
               # the launch settings of these two (strata_server.py) set the level used when nothing is sent
               "strata-glimmer-1.5-abliterated-128k": ({"low": "low", "medium": "medium", "high": "high", "max": "xhigh"}, "medium"),
               "strata-inkling-2-mini-128k": ({"off": "none", **_EFFORT, "max": "max"}, "high"),
               "strata-agents-a1-35b-128k": ({"off": "none", "on": "high"}, "on"),
               "neutrino-2-128k": ({"off": "none", **_EFFORT, "max": "xhigh"}, "high")},   # neutrino_server.py starts it on high
    "gemini": {   # "max" is refused by them all
        "gemini-3.8-flash": (_EFFORT, "medium"),
        "gemini-4-hydrogen": (_GEMINI_4, ""),
        "gemini-helium": ({"off": "minimal", **_GEMINI_4}, ""),
        "gemini-3.6-flash": ({"off": "minimal", **_EFFORT}, "medium"),
        "gemini-3.5-flash-lite": ({"off": "minimal", **_EFFORT}, ""),
        "gemini-3.1-flash-lite": ({"off": "minimal", **_EFFORT}, ""),
    },
    "opencode": {
        "deepseek-v4.1-flash": (_GO, ""), "glm-5.3": (_GO, ""), "glm-5.3-flash": (_GO, ""), "kimi-k3.1-pro": (_GO, "max"),
        "hy4-flash": ({"off": "none", "high": "high"}, ""),
        "mimo-v2.6-flash": ({}, ""),   # it takes any level, but "low" and "high" turned the thinking off
    },
}


def think_info(provider, model):
    """({level: API value}, default level) for a cloud model, or None when its levels are not known."""
    t = _THINK.get(provider) or {}
    return t.get((model or "").strip().lower()) or t.get("*")


def think_levels(provider, model):
    return (think_info(provider, model) or ({}, ""))[0]


def ollama_think_levels(show):
    """The same for a local model, from Ollama's answer to /api/show."""
    t = show.get("thinking")
    if not isinstance(t, dict):   # an older template: Ollama only knows whether it can think
        return ({"off": False, "on": True}, "on") if "thinking" in (show.get("capabilities") or []) else ({}, "")
    values, out = t.get("values") or [], {}
    if False in values:
        out["off"] = False
    out.update({k: k for k in ("low", "medium", "high") if k in values})
    if any(k in values for k in ("max", "xhigh")):
        out["max"] = "max" if "max" in values else "xhigh"
    if True in values and set(out) <= {"off"}:
        out["on"] = True
    if set(out) == {"off"}:   # the model cannot think
        return {}, ""
    d = t.get("default")
    return out, next((k for k, v in out.items() if v is d or (isinstance(d, str) and v == d)), "")


def openai_think(value):
    """An Ollama thinking value as its OpenAI-style API wants it (reasoning_effort)."""
    return {False: "none", True: "high"}.get(value, value)


def migrate_settings(s):
    """Saved settings from before Worker-tænkning, when only a DeepSeek worker had a level ("cloud_effort"), and
    from when Hermes could be the worker: dsh takes over."""
    s = dict(s or {})
    s.pop("hermes_model", None)
    if s.get("worker") == "hermes":
        s["worker"] = "dsh"
    old = s.pop("cloud_effort", None)
    if old and not s.get("worker_effort"):
        s["worker_effort"] = old
    return s


def pick_think(levels, want):
    """The level of the model that is nearest the one the user wants (upwards when two are as near), or None."""
    if not levels or want not in _THINK_ORDER:
        return None
    if "on" in levels:
        return "off" if want == "off" and "off" in levels else "on"
    i = _THINK_ORDER.index(want)
    return min(levels, key=lambda k: (abs(_THINK_ORDER.index(k) - i), -_THINK_ORDER.index(k)))


def lower_think(levels, level, steps=1):
    """The model's level `steps` below `level`, never "off" (a model that does not think at all is a different worker),
    or the lowest one above "off" when there are fewer steps; None when the model has no lower level to go to."""
    if level not in _THINK_ORDER:
        return None
    below = sorted((k for k in levels if k in _THINK_ORDER and 0 < _THINK_ORDER.index(k) < _THINK_ORDER.index(level)),
                   key=_THINK_ORDER.index, reverse=True)
    return below[min(steps, len(below)) - 1] if below and steps > 0 else None


# ---------------------------------------------------------------- product work or repairs
REPAIR_STREAK = 2   # so many repair milestones in a row give a warning
_REPAIR_TITLE = re.compile(r"^\s*(?:M\d+\s*[–:-]\s*)?(?:ret|rettelser?|hærd)\b", re.I)


def repair_share(m):
    """How much of a milestone (0-1) repairs earlier work: review findings, tests and documentation, rather
    than moving the goal forward. The planner marks each task ("kind"); for milestones planned before it did,
    the title decides: "Ret ..." = all of it, a review mentioned later in the title = half."""
    kinds = [t.get("kind") for t in m.get("tasks") or [] if t.get("kind") in ("product", "repair")]
    if kinds:
        return round(kinds.count("repair") / len(kinds), 2)
    title = str(m.get("title") or "")
    return 1.0 if _REPAIR_TITLE.search(title) else 0.5 if re.search(r"review", title, re.I) else 0.0


def repair_streak(milestones):
    """How many of the newest finished milestones in a row were at least half repairs."""
    n = 0
    for m in reversed([m for m in milestones if m.get("status") == "done"]):
        if repair_share(m) < 0.5:
            break
        n += 1
    return n


def ntfy_target():
    """The ntfy topic URL from ORCH_NTFY or notify.txt next to this file, or None."""
    v = os.environ.get("ORCH_NTFY", "").strip()
    if not v:
        try:
            lines = NOTIFY_FILE.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        v = next((l.strip() for l in lines if l.strip() and not l.strip().startswith("#")), "")
    if not v:
        return None
    return v.rstrip("/") if v.startswith("http") else "https://ntfy.sh/" + v


def load_user_env(*names):
    """Copy values that only live in the Windows user environment into os.environ.

    dsh children inherit os.environ, so this is also how the cloud key reaches the
    worker. Values already set in the environment win; keys are never logged."""
    if os.name != "nt":
        return
    try:
        import winreg
    except ImportError:
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for n in names:
                if os.environ.get(n):
                    continue
                try:
                    v = winreg.QueryValueEx(k, n)[0]
                except OSError:
                    continue
                if v not in (None, ""):
                    os.environ[n] = str(v)
    except OSError:
        pass


def _int_env(name, default):
    try:
        v = int(str(os.environ.get(name) or "").strip())
    except (TypeError, ValueError):
        return default
    return v if v > 0 else default


def cloud_config(provider=None):
    """Resolve the cloud-worker configuration for `provider` (default: ORCH_CLOUD_PROVIDER).

    Returns a dict: provider, label, base_url, key, key_env, is_deepseek,
    planner_model, cloud_model, max_tokens, worker_max_tokens. Missing registry values are copied into
    os.environ first. The key is only returned here, never printed or written."""
    load_user_env(*CLOUD_ENV_NAMES)
    provider = (provider or os.environ.get("ORCH_CLOUD_PROVIDER") or "deepseek").strip().lower() or "deepseek"
    preset = CLOUD_PRESETS.get(provider)
    if preset is None:
        # Unknown provider: the user must point at a base URL and name the key env.
        preset = {"base_url": "", "key_env": "", "label": provider.upper(), "model": ""}

    base_url = (os.environ.get("ORCH_CLOUD_BASE_URL") or preset["base_url"]).strip().rstrip("/")
    key_env = (os.environ.get("ORCH_CLOUD_API_KEY_ENV") or preset["key_env"]).strip()
    direct = (os.environ.get("ORCH_CLOUD_API_KEY") or "").strip()
    if direct:
        key, key_env = direct, "ORCH_CLOUD_API_KEY"
    else:
        key = (os.environ.get(key_env) or "").strip() if key_env else ""

    is_deepseek = provider == "deepseek"
    if is_deepseek and not key.startswith("sk-"):
        key = ""
    elif not is_deepseek and not key:
        key = ""

    default_model = preset["model"]

    def _model(name):
        # A project's saved settings.json may still hold another provider's model name (e.g.
        # deepseek-v4-pro after switching to nvidia, or a Gemini model after switching back);
        # ignore those instead of sending them to the wrong provider.
        v = (os.environ.get(name) or "").strip()
        if not is_deepseek and v.lower().startswith("deepseek") and model_provider(v) != provider:
            return ""
        if provider in CLOUD_PRESETS and model_provider(v) not in ("", provider):
            return ""
        return v

    cloud_model = _model("ORCH_CLOUD_MODEL") or _model("ORCH_DEEPSEEK_MODEL") or default_model
    planner_model = _model("ORCH_DEEPSEEK_MODEL") or _model("ORCH_CLOUD_MODEL") or default_model
    if is_deepseek:
        max_tokens = _int_env("ORCH_CLOUD_MAX_TOKENS",
                              _int_env("ORCH_DEEPSEEK_MAX_TOKENS", 131072))
    else:
        max_tokens = _int_env("ORCH_CLOUD_MAX_TOKENS", 65536)
    # dsh keeps this much of the window free for the answer, so a large number makes it prune the context early:
    # 131072 of 256k left the worker about 90k. Its answers are small (22k at most); a whole plan is not.
    worker_max_tokens = _int_env("ORCH_CLOUD_MAX_TOKENS", min(max_tokens, 65536))

    return {"provider": provider, "label": preset["label"], "base_url": base_url,
            "key": key, "key_env": key_env, "is_deepseek": is_deepseek,
            "planner_model": planner_model, "cloud_model": cloud_model,
            "max_tokens": max_tokens, "worker_max_tokens": worker_max_tokens}

# Rules every worker gets in its prompt (orchestrator.py fills in {CTX} etc.). Shown on the Worker-regler tab.
WORKER_RULES = """REGLER:
- Din context er {CTX} tokens og skal holdes ren. Print aldrig binære data, hex-dumps eller lange filer.
  Læs kun de dele af filer du har brug for (fx Get-Content -TotalCount / Select-String).
- Scripts skriver detaljer til findings\\*.txt og printer kun et kort resumé.
- Lav ikke websøgninger, medmindre opgaven udtrykkeligt beder om det.
- Kør selv testen, før du stopper, og ret fejl indtil den består.
- Du kører i en sandkasse: skrivning til registry og uden for projektmappen bliver
  nægtet, og browsere (Edge/Chrome), emulatorer og programmer med vindue kan ikke
  starte. Prøv ikke at komme uden om det, og brug ikke tid på at undersøge hvorfor.
  Brug i stedet "KØR TESTEN UDEN SANDKASSE" ovenfor: orchestratoren kører opgavens
  test med brugerens rettigheder og giver dig resultatet. Lav aldrig mocks, fallbacks
  eller genveje, der kun får testen til at bestå i sandkassen.
- Midlertidige filer og mapper: brug IKKE tempfile.mkdtemp, TemporaryDirectory,
  mkstemp eller %TEMP%. mkdtemp låser mappen til ejeren, og så nægter sandkassen
  dig adgang inde i den ("Access is denied"). Lav dem med os.makedirs under
  .tmp\\ i projektmappen (fx .tmp\\<navn>), og ryd op efter dig.
- Filer skal være UTF-8. Skriv aldrig filer med PowerShells ">", ">>", Out-File eller
  Set-Content uden -Encoding utf8: Windows PowerShell gemmer så i UTF-16, og filen
  bliver ulæselig for værktøjerne ("binary file") og for browsere/Python. Brug dine
  fil-værktøjer, Python, eller cmd /c "git show HEAD:sti > fil" (cmd bevarer bytes).
- Du kan ikke se billeder: læs ikke PNG/BMP/JPG-filer med dine fil-værktøjer. Brug
  i stedet billedværktøjet (se "SE ET BILLEDE" ovenfor), testens tal, eller et lille
  script, der måler pixels og printer resultatet som tekst.
- Lav IKKE git commit og slet ikke data; orchestratoren committer.
- Stop kun programmer, du selv har startet i dette forsøg, og kun med deres proces-id. Luk
  ALDRIG noget efter navn (Stop-Process -Name, taskkill /IM, Get-Process chrome | Stop-Process):
  brugeren har de samme programmer åbne. Kan en midlertidig fil ikke slettes, så lad den ligge.
- Rør kun de filer, opgaven nævner (plus findings\\*.txt).
- Når opgaven laver eller ændrer en test:
  - Gå opgavens "færdig når" igennem punkt for punkt. Hvert krav skal have mindst ét
    tjek, der fejler, hvis kravet ikke er opfyldt. Skriv krav, du ikke kan teste, i "problems".
  - Test det, koden gør: kør den rigtige kode, og sammenlign med konkrete, forventede
    værdier. At et ord findes i en kildefil, er ikke nok; det kan stå i en kommentar.
  - Stol ikke på "OK" eller andre markører, som koden selv udskriver. Kontrollér
    resultatet: filens indhold, tallet eller svaret.
  - Tjek dokumentation i det rigtige afsnit, ikke bare om ordet står et sted i filen.
  - Er der en grænseværdi, så test på begge sider af den. Hent grænser og timeouts fra
    den rigtige kode; skriv ikke en kopi af tallet i testen.
  - Lav mindst ét negativt tilfælde for det vigtigste krav, og se testen fejle på det.
    Nogle få gode tilfælde er nok; lav ikke lange lister af næsten ens tilfælde.
  - Lemp aldrig et krav, og ret ikke gamle resultatfiler, for at få testen til at bestå.
  - Kør testkommandoen til sidst, og nævn alle ændrede og nye filer i "files".
- Afslut med en linje "RESULTAT:" og derefter ét JSON-objekt i et ```json-hegn med:
  {"summary": "hvad du lavede, i få sætninger", "files": ["filer du ændrede"],
   "test": "hvad testen viste", "problems": "eventuelle problemer, eller tom streng"}.
  Hvis du ikke kan lave JSON, så skriv i stedet op til 15 linjer fritekst efter RESULTAT:."""


# ---------------------------------------------------------------- cloud model pool
POOL_PROVIDERS = ("deepseek", "nvidia", "gemini", "opencode")


def parse_cloud_pool(text):
    """The cloud pool the Orchestrator tab saves: a JSON list of {"provider", "model"}.
    Returns [] for empty text, raises ValueError if the text is not a valid pool."""
    text = (text or "").strip()
    if not text:
        return []
    data = json.loads(text)   # a ValueError subclass when it is not JSON
    if not isinstance(data, list):
        raise ValueError("puljen skal være en liste")
    out = []
    for e in data:
        if not isinstance(e, dict) or e.get("provider") not in POOL_PROVIDERS or not str(e.get("model", "")).strip():
            raise ValueError("hver model skal have provider (deepseek, nvidia, gemini eller opencode) og et model-navn")
        out.append({"provider": e["provider"], "model": str(e["model"]).strip()})
    if len(out) > 20:
        raise ValueError("højst 20 modeller i puljen")
    return out


def bench_score(model, results_path):
    """Average score of the worker tests for this cloud model, from bench/results.jsonl: the newest
    result per test task, as on the web page. The old easy test set (v1) counts only when the model
    has no v2 results. Tests that were stopped, or where the model was down, are left out.
    None if the model has not been tested."""
    newest = {}   # suite -> {case: score}
    try:
        lines = Path(results_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if (r.get("type") == "worker" and r.get("kind") in ("cloud", *FREE_PROVIDERS) and r.get("model") == model
                and not r.get("down") and not r.get("stopped") and isinstance(r.get("score"), (int, float))):
            newest.setdefault(r.get("suite") or "v1", {})[r.get("case")] = r["score"]
    scores = list((newest.get("v2") or newest.get("v1") or {}).values())
    return round(sum(scores) / len(scores)) if scores else None


def patch_files(args):
    """The files an apply_patch call (dsh 0.3) changes. It has no path of its own: they stand in the patch text's headers,
    and a moved file has two."""
    text = args.get("input") if isinstance(args, dict) else None
    if not isinstance(text, str):
        return []
    return list(dict.fromkeys(f.strip() for f in re.findall(r"(?m)^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+)$", text)))
