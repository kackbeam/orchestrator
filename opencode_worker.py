"""OpenCode as a worker: its free models through its own command line program (`opencode run`).

The free models may only be used through OpenCode itself, not by calling the API from another program,
so each attempt is one `opencode run` in the project folder. This module holds what does not depend on
the run loop: finding the program, the command, the permissions, and turning OpenCode's events into the
events dsh writes, so the log, the loop guard and the grades work the same for both.
"""
import json
import os
import shutil
import time
from pathlib import Path

import craft_proxy
from orch_common import OPENCODE_DEFAULT, OPENCODE_MODELS

DOWN_MIN = 60           # a model that refused is left alone this long
RETRY_WAIT_MAX_S = 180  # OpenCode wants to wait longer than this for the model: a limit is reached
SILENT_MIN = 10         # no sign of life while waiting for the model
SILENT_STEP_MIN = 25    # the same inside a step, where a command may run for 10 minutes

# No sandbox: OpenCode refuses these itself. A program the worker starts can still do them.
_GIT = ("commit", "push", "reset", "rebase", "checkout", "restore", "stash", "clean")
_SHELL = {"*": "allow", **{f"git {c}*": "deny" for c in _GIT}, **{f"git * {c} *": "deny" for c in ("commit", "push", "reset")}}
PERMISSION = {"webfetch": "deny", "websearch": "deny", "external_directory": "deny", "question": "deny",
              "bash": _SHELL, "shell": _SHELL}

# A plain question (a tip): the answer is all that is wanted, so every tool is off.
ASK_PERMISSION = {"*": "deny", **{t: "deny" for t in ("bash", "shell", "edit", "write", "read", "glob", "grep", "list", "task", "skill",
                                                      "webfetch", "websearch", "external_directory", "question")}}

RULES = """
SÆRLIGT FOR DIG (OpenCode som worker):
- Du kører uden sandkasse, så reglerne ovenfor er det eneste, der holder dig i projektmappen: skriv
  aldrig uden for den, og ret ikke i registry eller andre programmer.
- Git-kommandoer, der ændrer historikken eller arbejdsmappen (commit, push, reset, checkout, stash ...),
  og web-opslag er spærret. Prøv ikke at komme uden om det.
- Giv dit shell-værktøj timeout 600000, når du kører testen eller andet, der kan tage over 2 minutter.
  Ellers flyttes kommandoen til baggrunden, og du ser ikke resultatet.
- Svæk aldrig testen for at få den grøn. Find og ret den rigtige årsag.
"""


def find_cli():
    """Path of OpenCode's command line program (it comes with the desktop app), or None."""
    own = os.environ.get("ORCH_OPENCODE_CMD", "").strip()
    if own:
        return own if Path(own).is_file() else None
    app = Path(os.environ.get("LOCALAPPDATA") or ".") / "Programs" / "ai.opencode.desktop" / "opencode-cli.exe"
    return shutil.which("opencode") or (str(app) if app.is_file() else None)


def model():
    """The chosen free model. Anything not on the list is ignored: OpenCode may be signed in to an
    account with credits, and a paid model must never be used by accident."""
    m = os.environ.get("ORCH_OPENCODE_MODEL", "").strip()
    return m if m in OPENCODE_MODELS else OPENCODE_DEFAULT


def command(cli, mdl, title):
    """One attempt; the prompt goes to stdin. A server of its own (--standalone), so our permissions
    apply and the user's open OpenCode window is left alone; --title saves a model call for a name."""
    return [cli, "run", "--standalone", "--archived", "--auto", "--format", "json", "--title", title,
            "-m", f"opencode/{mdl}"]


def config(project, craft=False):
    """OPENCODE_CONFIG_CONTENT: goes on top of the user's own OpenCode settings."""
    c = {"permission": PERMISSION, "share": "disabled"}
    if craft:
        exe, args = craft_proxy.server_command(project)
        c["mcp"] = {craft_proxy.NAME: {"type": "local", "command": [exe, *args], "enabled": True}}
    return json.dumps(c)


def ask_config():
    """OPENCODE_CONFIG_CONTENT for a plain question."""
    return json.dumps({"permission": ASK_PERMISSION, "share": "disabled"})


def answer(output):
    """(text, reader) of a finished `opencode run --format json`; reader.down tells why there is no answer."""
    f = Follower()
    text = "".join(e["text"] for e in map(json.loads, f.translate(output.splitlines())) if e["type"] == "text")
    if not text.strip() and not f.down:
        f.down = "intet svar"
    return text, f


def _message(err):
    if not isinstance(err, dict):
        return str(err or "ukendt fejl")
    data = err.get("data") if isinstance(err.get("data"), dict) else {}
    return str(err.get("message") or data.get("message") or err.get("type") or err.get("name") or "ukendt fejl")


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


class Follower:
    """Reads the events of one attempt. `down` is set to why the model cannot be used (then the normal
    worker takes over), `until` to when OpenCode says it opens again (epoch) or None."""

    def __init__(self, live_file=None, say=lambda text: None):
        self.down, self.until, self.steps, self.session = None, None, 0, ""
        self.last, self.in_step, self.live_file, self.say = time.time(), False, live_file, say
        # For the model test: all output tokens, and the steps whose time is known (tokens, seconds with the
        # wait but without tools). The first step is not timed: OpenCode itself starts up in it.
        self.tokens, self.timed_tokens, self.timed_secs = 0, 0, 0.0
        self._step_end, self._tool_secs = None, 0.0

    def translate(self, stream):
        """OpenCode's event lines -> dsh's event lines (see follow_events in orchestrator.py)."""
        for line in stream:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            self.last = time.time()
            for out in self.convert(ev):
                yield json.dumps(out, ensure_ascii=False) + "\n"

    def convert(self, ev):
        kind, part = ev.get("type"), ev.get("part") if isinstance(ev.get("part"), dict) else {}
        if ev.get("sessionID") and not self.session:
            self.session = str(ev["sessionID"])
        if kind == "step_start":
            self.in_step = True
        elif kind == "tool_use":
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            bad = state.get("status") == "error"
            span = part.get("time") if isinstance(part.get("time"), dict) else {}
            self._tool_secs += max(0, _number(span.get("end")) - _number(span.get("start"))) / 1000
            return [{"type": "tool_call", "tool": part.get("tool") or "værktøj", "input": state.get("input") or {}},
                    {"type": "tool_result", "status": state.get("status") or "completed",
                     "error": str(state.get("error") or "fejl")[:500] if bad else None}]
        elif kind == "text":
            text = str(part.get("text") or "")
            self.write_live(text)
            return [{"type": "text", "text": text}]
        elif kind == "step_finish":
            self.in_step = False
            self.steps += 1
            t = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
            cache = t.get("cache") if isinstance(t.get("cache"), dict) else {}
            self.measure(_number(ev.get("timestamp")), _number(t.get("output")) + _number(t.get("reasoning")))
            return [{"type": "status", "phase": "step_end", "step": self.steps, "usage": {
                "inputTokens": t.get("input") or 0, "cacheReadTokens": cache.get("read") or 0,
                "outputTokens": (t.get("output") or 0) + (t.get("reasoning") or 0)}}]
        elif kind == "retry":
            self.retry(ev)
        elif kind == "error":
            err = ev.get("error") if isinstance(ev.get("error"), dict) else {}
            self.down = self.down or _message(ev.get("error"))
            if _number(err.get("retryAfterMs")) > 0:   # the free limit is reached: it tells when it opens again
                self.until = self.until or time.time() + err["retryAfterMs"] / 1000
            return [{"type": "error", "message": self.down}]
        return []

    def measure(self, at, tokens):
        """A step ended (epoch in ms, 0 = unknown). Tools that ran at the same time count twice, so a step
        where that leaves no time for the model is not timed."""
        self.tokens += tokens
        if at and self._step_end:
            secs = (at - self._step_end) / 1000 - self._tool_secs
            if secs > 0:
                self.timed_tokens += tokens
                self.timed_secs += secs
        self._step_end, self._tool_secs = at or None, 0.0

    def retry(self, ev):
        self.in_step = False
        self._step_end = None   # the wait for a busy model is not its speed
        why = _message(ev.get("error"))
        self.say(f"    ⚠ OpenCode prøver igen (forsøg {ev.get('attempt', '?')}): {' '.join(why.split())[:160]}")
        try:
            at = float(ev.get("nextRetryAt") or 0) / 1000
        except (TypeError, ValueError):
            return
        if at - time.time() > RETRY_WAIT_MAX_S:
            self.down, self.until = self.down or why, at

    def write_live(self, text):
        if self.live_file and text:
            try:
                with open(self.live_file, "a", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError:
                pass

    def stalled(self, now=None):
        """Why the attempt should be stopped now, or None."""
        if self.down:
            return self.down
        quiet = ((now or time.time()) - self.last) / 60
        if quiet > (SILENT_STEP_MIN if self.in_step else SILENT_MIN):
            self.down = f"intet svar i {quiet:.0f} minutter"
        return self.down
