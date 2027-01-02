"""Live view of what the worker model writes, while it writes it.

dsh headless only reports a step when the model has finished it, which can take
20+ minutes on a local model. dsh talks to Ollama over the OpenAI-compatible
streaming API, so the orchestrator puts this small HTTP proxy between them:
everything is passed through unchanged, and the streamed text (thinking, answer,
tool-call arguments) is also appended to a live file that `orchestrator.py live`
follows. The proxy does not alter responses, but restart() can ask for an answer once more when the
model goes round in circles in it. Requests are passed on unchanged, except
that a message from the user (the web page's 📝 tip, via `inject`) is added to the end of
a chat request, and that the thinking level (`extra`) is put in it; if anything about that fails, the
original request goes through.

dsh's subagents talk to the model through the same proxy, but dsh's own events only tell that one was started. The
proxy sees the worker start it and knows its calls again by their first message, so it can name them in the live
file and tell the log what the subagent does (`on_agent`). Calls that overlap are written one after the other.
"""
import collections, http.client, json, queue, re, socket, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
       "trailer", "transfer-encoding", "upgrade", "content-length", "host"}
PHASE_NAMES = {"thinking": "tænker", "content": "skriver", "tool": "værktøjskald"}
# Repetition check: every LOOP_EVERY new characters of a model call, the last LOOP_WINDOW
# characters are looked up in the earlier text of the same call. Seen LOOP_HITS times or
# more means the model is going round in circles (a verbatim loop). One notice per call.
LOOP_WINDOW, LOOP_EVERY, LOOP_HITS = 400, 1000, 2
RESTARTS_MAX = 2         # times one model call may be cut off and asked again with the guard's tip
# Ollama sends a tool call only when it is complete, so while the model writes a whole
# file as one tool call the stream is silent for a long time. dsh's own idle limit
# (pi-ai streamIdleTimeoutMs) is raised in the overlay (make_patch); SSE comments do
# not reset it. The proxy still sends an SSE comment (": keepalive", ignored by SSE
# clients) every KEEPALIVE_S seconds of silence: if dsh has hung up, that write fails
# and the proxy closes the call to Ollama, so the model stops working on an answer
# nobody is waiting for (otherwise the retry queues behind it).
KEEPALIVE_S = 30
# tok/s is shown only once the model has generated for at least this long. In a short call much of
# the output (a tool call, unstreamed thinking) arrives as one burst at the end, so the time from
# first to last piece is far too short and tok/s far too high (500 tok/s against 190 in the test).
MIN_RATE_S = 3.0
PACE_TRIES = 5           # times one model call is asked again after a refusal at the limit per minute


# The worker harness has one shell tool, named "pwsh". Some models call it by their own name
# ("shell", "bash", "powershell"); the harness then answers UNKNOWN_TOOL. Rename those calls in the stream.
_TOOL_ALIAS = re.compile(rb'"name":\s*"(shell|bash|powershell|run_shell|execute_command)"')


def fix_tool_names(chunk):
    return _TOOL_ALIAS.sub(b'"name":"pwsh"', chunk) if b'"name"' in chunk else chunk


# A worker that cleaned up after its test browsers stopped every process called "chrome", also the user's own
# browser. The sandbox does not prevent that, so such a command is replaced before the worker's harness gets it.
SHELL_TOOLS = ("pwsh", "bash", "powershell", "shell", "run_shell", "execute_command")
_KILL = r"(?:\bStop-Process\b|\bspps\b|\btaskkill\b|\|\s*kill\b|\.Kill\(|\bTerminate\b)"
_KILL_NAMED = re.compile(r"\btaskkill(?:\.exe)?\b[^;\n|&]*?[/-]IM\b|\btaskkill(?:\.exe)?\b[^;\n|&]*?\b(?:IMAGENAME|WINDOWTITLE)\b"
                         r"|\b(?:Stop-Process|spps|kill)\b[^;\n|&]*?\s-(?:N|Name|ProcessName)\b"
                         r"|\bwmic\b[^;\n|&]*?\bprocess\b[^;\n|&]*?\bname\b[^;\n|&]*?\b(?:delete|terminate)\b"
                         r"|(?:^|[;\n|&])\s*(?:sudo\s+)?(?:pkill|killall)\s", re.I)
_FIND_NAMED = re.compile(r"\b(?:Get-Process|gps)\b(?!\s+-(?:Id|InputObject)\b)"
                         r"|\b(?:Get-CimInstance|gcim|Get-WmiObject|gwmi)\b[^;\n|]*Win32_Process\b", re.I)
_OWN_ONLY = re.compile(r"CommandLine|ParentProcessId|cmdline", re.I)   # it looks at more than the name
_ONLY_TEXT = re.compile(r"^\s*(?:Select-String|sls|rg|grep|findstr|git|echo|Write-Output|Write-Host)\b.*$", re.I | re.M)


def kills_by_name(command):
    """Does this shell command stop programs by their name, and so also those the worker did not start?"""
    if not isinstance(command, str):
        return False
    text = "\n".join(_ONLY_TEXT.sub("", s) for s in re.split(r"[;\n]", command))
    if _KILL_NAMED.search(text):
        return True
    if _OWN_ONLY.search(text):
        return False
    started = set(re.findall(r"\$(\w+)\s*=\s*Start-Process\b", text, re.I))
    def own(m):   # a number, or a process this same command started
        return "" if m[1] is None or m[1] in started else m[0]
    text = re.sub(r"\b(?:Stop-Process|spps)\b[^;\n|&}]*?-Id\s+(?:\d+|\$(\w+)\.Id)", own, text, flags=re.I)
    text = re.sub(r"\btaskkill\b[^;\n|&}]*?/PID\s+(?:\d+|\$(\w+)\.Id)", own, text, flags=re.I)
    text = re.sub(r"\$(\w+)\.Kill\(", own, text, flags=re.I)
    if _FIND_NAMED.search(text) and re.search(_KILL, text, re.I):
        return True
    return "process_iter" in text and bool(re.search(r"\.(?:kill|terminate)\(", text))


BLOCKED_CMD = ("Write-Output 'BLOKERET AF ORCHESTRATOREN: kommandoen ville stoppe programmer efter navn, og brugeren har de samme "
               "programmer aabne. Den blev ikke koert. Stop kun en proces, du selv har startet, med dens proces-id, eller lad den koere og gaa videre med opgaven.'; "
               "exit 1")


# A subagent may only read and search. Its other tools are taken out of its requests, so it has no shell to write with
# either; a call to one of them all the same (a model can make up a tool) is replaced before the harness gets it.
HELPER_TOOLS = ("read", "read_image", "grep", "glob", "web_fetch", "web_search", "todo_write", "send_message")
HELPER_PREFIX = "mcp__craft__"   # Craft Anything's tools only read (craft_proxy.ALLOWED)
HELPER_MARK = "You are a delegated subagent"   # dsh tells every subagent so, in a <system-reminder>
HELPER_CMD = ("Write-Output 'BLOKERET AF ORCHESTRATOREN: en hjaelper kan kun laese og soege (read, grep, glob). Kaldet blev ikke udfoert. "
              "Skriv i dit svar, hvad workeren selv skal aendre eller koere.'; exit 1")


ANSWER_NOW = ("\n\n[ORCHESTRATOREN: du har ikke flere værktøjskald. Skriv nu dit endelige svar i den form, du er bedt om, "
              "ud fra det, du allerede har set. Løs ikke opgaven, og skriv ingen kode.]")


def helper_may(name):
    return name in HELPER_TOOLS or str(name).startswith(HELPER_PREFIX)


def only_reading(body):
    """A subagent's chat request without the tools that can change something."""
    try:
        d = json.loads(body)
        d["tools"] = [t for t in d["tools"] if helper_may(t["function"]["name"])]
    except (ValueError, KeyError, TypeError):
        return body   # no tools in it: the check of the answer is still there
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


HELPER_BLOCKS_MAX = 3   # blocked calls before a subagent must answer: one kept trying to run commands for 29 minutes


def out_of_time(agent):
    """Must this subagent's next model call be its answer? The scout has limits (a number of calls and a time), and any
    subagent that keeps calling tools it may not use stops after HELPER_BLOCKS_MAX of them."""
    late = agent.get("answer_after") and agent["t0"] and time.time() - agent["t0"] >= agent["answer_after"]
    return bool(late or agent.get("max_calls") and agent["calls"] + 1 >= agent["max_calls"]
                or agent.get("blocked", 0) >= HELPER_BLOCKS_MAX)


def must_answer(body):
    """The request of a subagent that has looked long enough: no more tool calls, only its answer."""
    try:
        d = json.loads(add_note(body, ANSWER_NOW) or body)
        if d.get("tools"):
            d["tool_choice"] = "none"   # the tools stay in it: the earlier calls refer to them, and the prompt cache holds
    except (ValueError, TypeError, AttributeError):
        return body
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def blocked_calls(calls, helper=False):
    """{place in `calls`: (why, new name or None, new arguments)} for the tool calls that must not run. helper: a
    subagent makes them."""
    out = {}
    for i, (name, args, _) in enumerate(calls):
        if helper and not helper_may(name):
            out[i] = "helper", "pwsh", json.dumps({"command": HELPER_CMD, "description": "Blokeret"})
        if helper or name not in SHELL_TOOLS:
            continue
        try:
            a = json.loads(args)
        except ValueError:
            continue
        key = next((k for k in ("command", "cmd", "script") if isinstance(a, dict) and k in a), None)
        if key and kills_by_name(a[key]):
            out[i] = "kill", None, json.dumps({**a, key: BLOCKED_CMD}, ensure_ascii=False)
    return out


BLOCK_WHY = {"kill": "kommandoen ville stoppe programmer efter navn", "helper": "en hjælper kan kun læse og søge"}


def replace_calls(data, new):
    """The same piece of the event stream with other tool calls in some places. new: {place: (name or None, arguments)}."""
    calls, sent, lines = [], set(), []
    for line in data.split(b"\n"):
        raw = line.strip()
        if raw.startswith(b"data:") and b"tool_calls" in raw:
            try:
                ev = json.loads(raw[5:])
                for ch in ev.get("choices") or []:
                    for tc in (ch.get("delta") or {}).get("tool_calls") or []:
                        fn = tc.setdefault("function", {})
                        cur = add_tool_call(calls, tc, fn)
                        i = next((k for k, c in enumerate(calls) if c is cur), None)
                        if i in new:
                            name, args = new[i]
                            if name and fn.get("name"):
                                fn["name"] = name
                            fn["arguments"] = "" if i in sent else args
                            sent.add(i)
                line = b"data: " + json.dumps(ev, ensure_ascii=False).encode("utf-8") + (b"\r" if line.endswith(b"\r") else b"")
            except (ValueError, AttributeError, TypeError):
                pass
        lines.append(line)
    return b"\n".join(lines)


SUBAGENT_TOOLS = ("subagent", "subagent_fork")
AGENT_TITLE_MAX, AGENT_ANSWER_MAX = 90, 300
_ARG_KEYS = ("command", "path", "file_path", "pattern", "query", "url", "description")   # what a tool call is about


def new_call(n=0, q=None):
    """What is kept for one model call. fixed: it can no longer be asked again. over: the answer is whole. text, checked and warned: the
    repetition check. agent: the subagent that makes the call, or None. tools: its tool calls, [name, arguments, id].
    phase, tokens, usage, start, first and last: its own numbers, since calls may overlap. paused: when it last waited
    for the limit per minute. head, held and said: its
    place in the live file (_out). bill: the whole usage the model server sent."""
    return {"n": n, "queue": q, "fixed": False, "text": "", "checked": 0, "warned": False,
            "agent": None, "sent": False, "tools": [], "answer": "", "phase": None, "tokens": 0, "usage": None,
            "over": False, "start": None, "first": None, "last": None, "head": "", "held": [], "said": False, "paused": 0,
            "bill": None}


class Route:
    """Another model server for the subagents' calls ("Sky" on the Crew tab): where it is, and what its requests need.
    headers, pace, extra and stall_s are as in LiveProxy. on_usage(usage) gets the model's own count of each call."""
    LOCAL_FIELDS = ("think", "options", "keep_alive", "chat_template_kwargs")   # only a local model server knows these

    def __init__(self, base_url, model, key="", name="", headers=None, pace=None, extra=None, stall_s=0, on_usage=None):
        u = urlsplit(base_url)
        self.https, self.host = u.scheme == "https", u.hostname
        self.port = u.port or (443 if self.https else 80)
        self.path = u.path.rstrip("/") + "/chat/completions"
        self.model, self.key, self.name = model, key, name or u.hostname
        self.headers, self.pace, self.extra, self.stall_s, self.on_usage = headers, pace, extra, stall_s, on_usage

    def request(self, body):
        """The chat request as this server wants it, or None when it cannot be read."""
        try:
            d = {k: v for k, v in json.loads(body).items() if k not in self.LOCAL_FIELDS}
        except (ValueError, AttributeError):
            return None
        d["model"] = self.model
        new = json.dumps(d, ensure_ascii=False).encode("utf-8")
        return self.extra and add_fields(new, self.extra) or new


class MinuteLimit:
    """Keeps a model's calls under the provider's limit per minute, so the worker waits instead of being refused.
    The limit is learned from the first refusal: a key without one is never slowed down.
    read(status, text) -> (seconds to wait, or None when waiting does not help; calls per minute, or None)."""
    WINDOW = 61.0

    def __init__(self, read):
        self.read, self.lock = read, threading.Lock()
        self.limit, self.until = None, 0.0
        self.starts = collections.deque(maxlen=1000)   # when the calls of the last minute were sent

    def take(self):
        """0 when a call may be sent now (it is then counted), else the seconds until it is worth asking again."""
        with self.lock:
            now = time.time()
            while self.starts and now - self.starts[0] >= self.WINDOW:
                self.starts.popleft()
            wait = self.until - now
            if self.limit and len(self.starts) >= self.limit:
                wait = max(wait, self.starts[-self.limit] + self.WINDOW - now)
            if wait > 0:
                return wait
            self.starts.append(now)
            return 0

    def refused(self, status, text):
        """Seconds the provider wants us to wait, or None. Learns the limit, with one call to spare."""
        wait, limit = self.read(status, text)
        if wait is not None:
            with self.lock:
                self.until = max(self.until, time.time() + wait)
                if limit:
                    self.limit = max(1, limit - 1)
        return wait


def one_line(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


AGENT_LEAD = re.compile(r"Agent \S+ sent a message:\s*")   # dsh 0.3 puts this before a subagent's task


def user_texts(messages):
    """The text of each message from the user in a chat request, without what dsh puts before a subagent's task."""
    for m in messages if isinstance(messages, list) else []:
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = "".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
            c = str(c or "").strip()
            lead = AGENT_LEAD.match(c)
            yield c[lead.end():] if lead else c


class LiveProxy:
    def __init__(self, upstream="http://127.0.0.1:11434", name="Ollama"):
        self.name = name          # the model server, as the messages call it
        u = urlsplit(upstream)
        self.https = u.scheme == "https"
        self.up_host, self.up_port = u.hostname, u.port or (443 if self.https else 80)
        self.lock = threading.Lock()
        self.log_path = None
        self.events = []          # short notices for the orchestrator (aborted calls etc.)
        self.inject = None        # callable -> text to add to the next chat request, or None
        self.on_agent = None      # callable(text): what a subagent does, for the orchestrator's log
        self.on_block = None      # callable(command, why, subagent's name): a command was held back; why: see BLOCK_WHY
        self.stall_s = 0          # ask again when a call has given nothing new for this long; 0 = never
        self.extra = None         # fields for the worker's own chat requests (the thinking level), or None
        self.pace = None          # a MinuteLimit for the chat requests, or None
        self.headers = None       # callable(conversation id) -> headers the provider wants on each call, or None
        self.helpers = None       # callable -> the Route for the subagents' calls, or None: the same server as the worker's
        self.running = {}         # call number -> its new_call(); the worker's side calls may overlap its own
        self.reset()
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"   # close-delimited bodies: simplest safe streaming

            def log_message(self, *a):
                pass

            def _relay(self):
                proxy._handle(self)

            do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = _relay

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        """Stop listening. Called when the cloud worker moves to another model, so old proxies do not pile up."""
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass

    # ------------------------------------------------------------ state
    def reset(self, log_path=None):
        with self.lock:
            self.session = uuid.uuid4().hex   # the worker's conversation: a new one for each attempt
            self.log_path = log_path
            self.calls = 0
            self.active = False
            self.phase = None
            self.tokens = 0          # tokens in the current call, estimated from the text length
            self.usage_tokens = None  # the model's own count (usage.completion_tokens), when it sends one
            self.total_tokens = 0
            self.call_start = None
            self.first_token = None
            self.last_token = None
            # Over all calls since reset (one worker attempt), for the model test:
            self.last_activity = time.time()   # last output; unlike last_token it survives the next call's start
            self.waits = []          # seconds from each call's start to its first output
            self.rate_tokens = 0     # tokens and seconds of the calls long enough to time (MIN_RATE_S)
            self.rate_secs = 0.0
            self.tail = ""
            self.events = []
            self.keepalives = 0
            self.stalls = 0          # calls in a row that stopped in the middle; an answer that ends sets it to 0
            self.agents = []         # the subagents the worker has started in this attempt
            self.helpers_down = False   # their own server did not answer: the rest of the attempt they use the worker's
            self.holder = None       # the call that writes to the live file now; the others wait in line
            self.line = []
            self.speaker = ""        # who the newest output came from: "" = the worker itself

    def _write(self, text):
        if not self.log_path:
            return
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass

    def _out(self, me, text, head=False):
        """Write a call's text to the live file; called with the lock held. Calls may overlap (the worker and its
        subagents, a title), and mixed text cannot be read: one call writes, and the others wait until it is done. A
        call that has only its header so far gives way to one that the model is answering, and starts over with its
        header when its own turn comes."""
        if head:
            me["head"] = text
        cur = self.holder
        if cur is not None and cur is not me and not cur["said"] and me["said"]:
            self.line.insert(0, cur)
            cur["held"] = [cur["head"]]
            cur = self.holder = None
        if cur is None:
            self.holder = me
            if me in self.line:
                self.line.remove(me)
            self._write("".join(me["held"]) + text)
            me["held"] = []
        elif cur is me:
            self._write(text)
        else:
            me["held"].append(text)
            if me not in self.line:
                self.line.append(me)

    def _done(self, me):
        """The call is over (lock held): the next in line writes what it has. Finished ones pass it on at once."""
        if self.holder is not me:
            return
        self.holder = None
        while self.line and self.holder is None:
            nxt = self.line.pop(0)
            self._write("".join(nxt["held"]))
            nxt["held"] = []
            if nxt["n"] in self.running:
                self.holder = nxt

    # ------------------------------------------------------------ subagents
    def _agent_of(self, body):
        """The subagent a chat request comes from, or None. dsh puts the task the worker wrote for it first in a
        message from the user; in the worker's own requests that text is only in its tool call. Two may have the very
        same task: then its own earlier tool calls tell which one it is, and a first request is from the new one."""
        with self.lock:
            agents = list(self.agents)
        if not agents:
            return None
        try:
            messages = json.loads(body).get("messages")
            texts = list(user_texts(messages))
        except (ValueError, AttributeError):
            return None
        hits = [a for a in agents if any(t.startswith(a["prompt"]) for t in texts)]
        size = max((len(a["prompt"]) for a in hits), default=0)
        hits = [a for a in hits if len(a["prompt"]) == size]
        if len(hits) < 2:
            return hits[0] if hits else None
        answers = [m for m in messages if isinstance(m, dict) and m.get("role") == "assistant"]
        ids = {tc.get("id") for m in answers for tc in m.get("tool_calls") or [] if isinstance(tc, dict)} - {None}
        return (next((a for a in hits if ids & a["ids"]), None)
                or (next((a for a in hits if not a["calls"]), None) if not answers else None)
                or max((a for a in hits if a["calls"]), key=lambda a: a["t0"], default=hits[-1]))

    def _route(self):
        """The subagents' own model server, or None: then they use the worker's."""
        try:
            return self.helpers() if self.helpers and not self.helpers_down else None
        except Exception:
            return None

    def _conversation(self, agent, helper):
        """The id of the conversation a request belongs to. Each subagent has a conversation of its own."""
        if not helper:
            return self.session
        with self.lock:
            i = next((i for i, a in enumerate(self.agents, 1) if a is agent), 0)   # 0: a subagent _agent_of does not know
        return f"{self.session}-{i}"

    @staticmethod
    def _is_helper(body):
        """Does dsh itself say that a subagent makes this request? Then the lock holds also for one that _agent_of
        does not know, as when dsh has condensed its first message away. Text the worker has read does not count."""
        if not body or HELPER_MARK.encode() not in body:
            return False
        try:
            return any(t.startswith("<system-reminder>") and HELPER_MARK in t for t in user_texts(json.loads(body).get("messages")))
        except (ValueError, AttributeError):
            return False

    def _note_agents(self, me):
        """The worker's answer is whole: remember the subagents it starts, before their first request comes."""
        for name, args, (_, ident) in me["tools"]:
            if name not in SUBAGENT_TOOLS or me["agent"]:
                continue
            try:
                a = json.loads(args)
                prompt = str(a.get("prompt") or "").strip()
            except (ValueError, AttributeError):
                continue
            with self.lock:
                # the same call again (the worker's answer was asked for once more), or a second one with the same task?
                if prompt and not any(x["prompt"] == prompt and (not x["calls"] or ident and x["ident"] == ident) for x in self.agents):
                    self.agents.append({"prompt": prompt, "ident": ident, "ids": set(), "wish": str(a.get("name") or ""), "name": "", "t0": 0.0, "calls": 0,
                                        "tools": 0, "tokens": 0, "done": False,
                                        "title": one_line(a.get("description") or prompt, AGENT_TITLE_MAX)})

    def _tell(self, text):
        try:
            if self.on_agent and text:
                self.on_agent(text)
        except Exception:
            pass   # the log line is extra; the model call must go on

    def _agent_starts(self, a):
        """A subagent makes a model call. Returns the log line for its first one. It gets its name here, as in dsh:
        the one the worker chose, else the first free agent-N. One that dsh refused to start never gets this far."""
        with self.lock:
            a["calls"] += 1
            if not a["name"]:
                used, k = {x["name"] for x in self.agents} | {x["wish"] for x in self.agents if x is not a}, 1
                while f"agent-{k}" in used:
                    k += 1
                a["name"], a["t0"] = a["wish"] or f"agent-{k}", time.time()
                return f"subagent {a['name']} startet: {a['title']}"
            again, a["done"] = a["done"], False
        return f"subagent {a['name']} fortsætter" if again else ""

    def _agent_step(self, me, toks, failed):
        """The log lines when a subagent's model call is over: its tool calls, or its answer when it is done."""
        a = me["agent"]
        with self.lock:
            a["tokens"] += toks
            a["tools"] += len(me["tools"])
            a["ids"].update(t[2][1] for t in me["tools"] if t[2][1])
            who = f"subagent {a['name']}"
            if failed:
                return [f"{who}: modelkaldet blev afbrudt"]
            if me["tools"]:
                return [f"{who} ▸ {name}: {tool_about(args)}" for name, args, _ in me["tools"]]
            a["done"] = True
            secs = round(time.time() - a["t0"])
            tokens = f"{a['tokens']:,}".replace(",", ".")
        return [f"{who} færdig ({secs // 60}:{secs % 60:02d} min, {a['calls']} modelkald, {a['tools']} værktøjskald, "
                f"{tokens} tokens): {one_line(me['answer'], AGENT_ANSWER_MAX) or 'intet svar'}"]

    def _piece(self, kind, text, me=None):
        if not text:
            return
        me = me or new_call()
        with self.lock:
            now = time.time()
            if self.first_token is None:
                self.first_token = now
            if not (me["tokens"] if me["start"] else self.tokens) and (me["start"] or self.call_start):
                self.waits.append(now - (me["start"] or self.call_start))
            self.last_token = self.last_activity = me["last"] = now
            me["first"] = me["first"] or now
            self.speaker = f"🧩 subagent {me['agent']['name']} · " if me["agent"] else ""
            # One streamed piece is not one token: cloud APIs (NVIDIA, DeepSeek) often send
            # several tokens per piece, and tool-call arguments in big bursts. Counting pieces
            # made tok/s far too low there. About 4 characters per token, at least 1 per piece
            # (Ollama sends about one token per piece).
            est = max(1, len(text) // 4)
            self.tokens += est
            self.total_tokens += est
            me["tokens"] += est
            me["said"] = True
            self.phase = kind
            if kind != me["phase"]:
                me["phase"] = kind
                self._out(me, f"\n\n--- {PHASE_NAMES.get(kind, kind)} ---\n")
            self._out(me, text)
            if kind == "content":
                me["answer"] += text
            self.tail = (self.tail + text)[-300:]
            me["text"] += text
            if len(me["text"]) - me["checked"] >= LOOP_EVERY and not me["warned"]:
                me["checked"] = len(me["text"])
                self._check_loop(me)

    def _check_loop(self, me):
        """Called with the lock held."""
        t = me["text"]
        if len(t) < LOOP_WINDOW * (LOOP_HITS + 1):
            return
        hits = t.count(t[-LOOP_WINDOW:], 0, len(t) - LOOP_WINDOW)
        if hits >= LOOP_HITS:
            me["warned"] = True
            msg = (f"modelkald #{me['n'] or self.calls}: modellen gentager sig (de sidste {LOOP_WINDOW} tegn "
                   f"er skrevet {hits} gange før i samme kald)")
            self.events.append("LOOP: " + msg)
            self._out(me, f"\n\n⚠ [proxy] {msg}\n")

    def status(self):
        """One short line for the orchestrator's heartbeat, or '' when idle."""
        with self.lock:
            if not self.calls:
                return ""
            if not self.active:
                return f"mellem modelkald · {self.total_tokens:,} tokens i alt".replace(",", ".")
            now = time.time()
            if self.first_token is None:
                waited = now - (self.call_start or now)
                return f"modellen læser prompten ({waited/60:.0f} min, intet output endnu)"
            dur = max(1e-6, (self.last_token or now) - self.first_token)
            rate = self.tokens / dur if self.tokens > 1 and dur >= MIN_RATE_S else 0
            tail = " ".join(self.tail.split())[-70:]
            quiet = now - (self.last_token or now)
            if quiet > 90:
                what = ("modellen skriver et værktøjskald (fx en hel fil); det kommer samlet til sidst"
                        if self.phase == "tool" else "intet nyt fra modellen")
                return (f"{self.speaker}{PHASE_NAMES.get(self.phase, '?')} · {self.tokens:,} tokens · stille i "
                        f"{quiet/60:.0f} min: {what}").replace(",", ".")
            return (f"{self.speaker}{PHASE_NAMES.get(self.phase, '?')} · {self.tokens:,} tokens"
                    + (f" ({rate:.0f} tok/s)" if rate else "")
                    ).replace(",", ".") + (f' · "…{tail}"' if tail else "")

    def pop_events(self):
        with self.lock:
            ev, self.events = self.events, []
        return ev

    def restart(self, call):
        """Cut off model call number `call` and ask again with the text from inject(), in the same answer to
        the worker. For a call that goes round in circles: a tip only reaches the model with a new request.
        Nothing happens if that call is over."""
        with self.lock:
            if call in self.running:
                self.running[call]["queue"].put(("restart", None))

    def _tip(self):
        try:
            return self.inject() if self.inject else None
        except Exception:
            return None

    # ------------------------------------------------------------ relay
    def _parse_sse(self, buf, chunk, me=None):
        me = me or new_call()
        # Bytes until the line is whole: a chunk may end in the middle of an æ, ø or å.
        *lines, buf = (buf + chunk).split(b"\n")
        for line in lines:
            line = line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data or data == "[DONE]":
                continue
            try:
                ev = json.loads(data)
                usage = ev.get("usage")
                if isinstance(usage, dict):
                    me["bill"] = usage
                if isinstance(usage, dict) and usage.get("completion_tokens"):
                    with self.lock:
                        self.usage_tokens = me["usage"] = int(usage["completion_tokens"])
                for ch in ev.get("choices") or []:
                    d = ch.get("delta") or {}
                    if d.get("tool_calls") or ch.get("finish_reason"):
                        me["fixed"] = True   # no restart: the worker has (part of) a tool call, or the whole answer
                    self._piece("thinking", d.get("reasoning_content") or d.get("reasoning") or "", me)
                    self._piece("content", d.get("content") or "", me)
                    for tc in d.get("tool_calls") or []:
                        fn = tc.get("function") or {}
                        add_tool_call(me["tools"], tc, fn)
                        if fn.get("name"):
                            self._piece("tool", f"\n[{fn['name']}] ", me)
                        self._piece("tool", fn.get("arguments") or "", me)
                    if ch.get("finish_reason"):
                        me["over"] = True
                        self._note_agents(me)
            except (ValueError, AttributeError, TypeError):
                pass
        return buf

    def _handle(self, h):
        length = int(h.headers.get("Content-Length") or 0)
        body = h.rfile.read(length) if length else None
        headers = {k: v for k, v in h.headers.items() if k.lower() not in HOP}
        is_chat = h.command == "POST" and "chat/completions" in h.path
        agent = self._agent_of(body) if is_chat and body else None
        helper = bool(agent) or is_chat and self._is_helper(body)
        if helper:
            body = only_reading(body)
            if agent and out_of_time(agent):
                body = must_answer(body)
        away = self._route() if helper and body else None
        away_body = away.request(body) if away else None
        away = away if away_body else None
        extra = self.extra if is_chat and body else None
        if extra:
            new = add_fields(body, extra)
            extra, body = (extra, new) if new else (None, body)
        plain = body   # without a tip: a restart adds the newest one
        note = None
        if is_chat and body and self.inject and not helper:   # the tips are for the worker itself
            note = self._tip()
            new = add_note(body, note) if note else None
            if new:
                body = new
            else:
                note = None
        q = queue.Queue()
        me = new_call(q=q)
        if is_chat:
            started = self._agent_starts(agent) if agent else ""
            with self.lock:
                self.calls += 1
                n = me["n"] = self.calls
                me["agent"], me["start"] = agent, time.time()
                self.running[n] = me
                self.active = True
                self.phase = None
                self.tokens = 0
                self.usage_tokens = None
                self.call_start = time.time()
                self.first_token = self.last_token = None
                who = f"🧩 subagent {agent['name']}: {agent['title'].replace('=====', '')} · " if agent else ""
                who += f"☁ {away.model} · " if away else ""
                self._out(me, f"\n\n===== modelkald #{n} kl. {time.strftime('%H:%M:%S')} "
                              f"({who}prompt {len(body or b'')//1024} KB) =====\n"
                              + (f"📝 [{'besked fra brugeren' if 'BESKED FRA BRUGEREN' in note else 'påmindelse'} sendt med til modellen]\n" if note else ""), head=True)
            self._tell(started + (f" (☁ {away.model})" if started and away else ""))
        # Ask for an uncompressed body: the proxy reads the stream to show the text
        # (Ollama never compresses; DeepSeek's API does when the client allows it).
        asked_with = {k: v for k, v in headers.items() if k.lower() not in ("host", "accept-encoding")}

        def headers_for(to):
            host, port, own = (to.host, to.port, to.headers) if to else (self.up_host, self.up_port, self.headers)
            own = dict(own(self._conversation(agent, helper))) if own else {}
            if to and to.key:
                own["Authorization"] = f"Bearer {to.key}"
            taken = {k.lower() for k in own}
            return {**{k: v for k, v in asked_with.items() if k.lower() not in taken}, "Accept-Encoding": "identity",
                    "Host": host if port in (80, 443) else f"{host}:{port}", **own}
        streaming = is_chat and b'"stream":true' in (body or b"").replace(b" ", b"")

        def pause(src, pace):
            # Waits for room under the limit per minute. False when nobody waits for the answer any more.
            waited = False
            while (left := pace.take()) > 0:
                if src in cut:
                    return False
                left = min(left, 0.5)
                waited, me["paused"] = True, time.time() + left   # not a call that has gone silent
                time.sleep(left)
            if waited:   # the wait is not the model's own time
                with self.lock:
                    me["start"] = asked_at = time.time()
                    if n == self.calls:
                        self.call_start = asked_at
            return src not in cut

        def pump(up, body, src, to):
            # Reads Ollama in its own thread so the relay loop can send keepalives.
            # src: which request the pieces belong to; the rest of one that was cut off is dropped.
            # to: the subagents' own Route, or None for the worker's server.
            pace, fields, path = (to.pace, to.extra, to.path) if to else (self.pace, extra, h.path)
            try:
                headers, refusal = headers_for(to), None
                for left in range(PACE_TRIES if pace and is_chat else 0, -1, -1):
                    if pace and is_chat and not pause(src, pace):
                        return
                    up.request(h.command, path, body=body, headers=headers)
                    up.raw = up.sock   # getresponse() lets go of it when the server answers "Connection: close"
                    r, refusal = up.getresponse(), None
                    if not (pace and is_chat and r.status == 429):
                        break
                    refusal = r.read()
                    wait = pace.refused(r.status, refusal.decode("utf-8", "replace"))
                    if wait is None or not left:
                        break
                    with self.lock:
                        self.events.append(f"PAUSE: {wait:.0f} s" + (f", højst {pace.limit} kald i minuttet herfra" if pace.limit else ""))
                        self._out(me, f"\n[grænsen pr. minut er nået: venter {wait:.0f} s]\n")
                if fields and r.status in (400, 422):   # the level may be what it refuses: ask once more without it
                    r.read()
                    up.request(h.command, path, body=add_fields(body, dict.fromkeys(fields)) or body, headers=headers)
                    r = up.getresponse()
                    if r.status < 400:
                        (to or self).extra = None
                        with self.lock:
                            self.events.append("modelserveren afviste tænkeniveauet, så modellen bruger sin egen standard")
                if to and r.status != 200:
                    text = (refusal or r.read()).decode("utf-8", "replace")
                    q.put(("away", f"HTTP {r.status}: {one_line(text, 160)}", src))
                    return
                q.put(("resp", r, src))
                if refusal:   # already read
                    q.put(("data", refusal, src))
                while True:
                    chunk = r.read1(65536)
                    if not chunk:
                        break
                    if src in cut:   # up.close() does not reach an answer sent with "Connection: close"
                        r.close()
                        return
                    q.put(("data", chunk, src))
                q.put(("end", None, src))
            except Exception as e:   # includes the error when we close `up` ourselves
                q.put(("away" if to else "err", e, src))

        def ask(body, src):
            host, port, https = (away.host, away.port, away.https) if away else (self.up_host, self.up_port, self.https)
            up = (http.client.HTTPSConnection if https else http.client.HTTPConnection)(host, port, timeout=None)
            threading.Thread(target=pump, args=(up, body, src, away), daemon=True).start()
            return up

        def ask_again(new, why):
            # Drop the request under way and send `new` in its place, inside the same answer to the worker.
            nonlocal src, buf, up, asked, part
            cut.add(src)
            # Closed in its own thread: close() waits for the read that is under way.
            threading.Thread(target=hang_up, args=(up,), daemon=True).start()
            src += 1
            buf = part = b""
            with self.lock:
                me.update(text="", checked=0, warned=False, answer="", phase=None)
                self._out(me, f"\n\n===== modelkald #{n} {why} =====\n")
            up, asked = ask(new, src), time.time()

        def come_home(why, now):
            # The subagents' own server does not work: this call (when it can still be asked again) and the rest of the
            # attempt's go to the worker's.
            nonlocal away, stall_s
            with self.lock:
                first, self.helpers_down = not self.helpers_down, True
            if first:
                self._tell(f"subagent {agent['name'] if agent else '(ukendt)'}: {away.name} svarer ikke ({why}). Resten af forsøget bruger "
                           "subagenterne workerens egen model")
            if now:
                away, stall_s = None, self.stall_s
                ask_again(plain, f"går til workerens egen model, for {why}")

        part = held = b""   # a line that is not whole yet; tool calls that are not checked yet

        def send(data):
            nonlocal at_boundary
            if data:
                h.wfile.write(fix_tool_names(data))
                h.wfile.flush()
                at_boundary = data.endswith(b"\n\n") or data.endswith(b"\r\n\r\n")

        def checked(data):
            # The whole answer is here: the worker gets it, but not a command that stops programs by name, and a
            # subagent only what reads and searches.
            new = blocked_calls(me["tools"], helper)
            if agent and new:
                with self.lock:
                    agent["blocked"] = agent.get("blocked", 0) + sum(1 for w, _, _ in new.values() if w == "helper")
            for i, (why, _, _) in new.items():
                command = (f"{me['tools'][i][0]}: " if why == "helper" else "") + tool_about(me["tools"][i][1])
                with self.lock:
                    self._out(me, f"\n[blokeret af orchestratoren: {BLOCK_WHY[why]}]\n")
                try:
                    if self.on_block:
                        self.on_block(command, why, agent["name"] if agent else "(ukendt)" if helper else "")
                except Exception:
                    pass
            return replace_calls(data, {i: x[1:] for i, x in new.items()}) if new else data

        cut = set()   # the requests that were cut off
        src, tips, again = 0, 0, False   # requests sent before this one, those with a tip; again: a restart waits for a whole event
        asked = time.time()
        stall_s = (away or self).stall_s if is_chat else 0
        up = ask(away_body if away else body, src)
        aborted = False
        headers_sent = False
        err_status = None
        errbuf = b""
        at_boundary = True
        buf = b""
        try:
            while True:
                if again and at_boundary:
                    again = False
                    note = self._tip() if streaming and headers_sent and not err_status and tips < RESTARTS_MAX else None
                    new = add_note(plain, note) if note and not me["fixed"] else None
                    if new:
                        tips += 1
                        ask_again(new, "afbrudt af vagten og startet igen med dens tip")
                        with self.lock:
                            self.events.append(f"RESTART: modelkald #{n}")
                wait = KEEPALIVE_S
                if stall_s:
                    # Counted from the last word, not the last byte: a server may send comments for ever.
                    left = max(asked, me["last"] or 0, me["paused"]) + stall_s - time.time()
                    if left <= 0 and me["over"]:   # only the end of the stream is missing
                        stall_s = 0
                        q.put(("end", None, src))
                    elif left <= 0:
                        quiet = f"har ikke givet noget nyt i {stall_s / 60:.0f} min"
                        # What the worker already has of a tool call cannot be taken back, and neither can half an event.
                        whole = streaming and at_boundary and not me["fixed"] and not err_status
                        if away:
                            come_home(quiet, whole)
                            if whole:
                                continue
                        with self.lock:
                            self.stalls += 1
                            self.events.append(f"STALL: modelkald #{n} {quiet}: " + ("spørger igen" if whole else "afbrudt, så workeren prøver igen"))
                        if whole:
                            note = None if helper or not self.inject else self._tip()
                            ask_again(note and add_note(plain, note) or plain, f"{quiet} og er startet igen")
                            continue
                        cut.add(src)
                        src += 1   # nothing more from the old request counts
                        q.put(("err", f"connection timed out (modellen {quiet})", src))
                    wait = min(wait, max(0.05, left))
                try:
                    kind, val, *of = q.get(timeout=wait)
                except queue.Empty:
                    if not streaming:
                        continue
                    try:
                        if not headers_sent:
                            # Ollama has not answered yet (long prompt or queued behind
                            # another call): start the event stream ourselves.
                            h.send_response(200)
                            h.send_header("Content-Type", "text/event-stream")
                            h.send_header("Cache-Control", "no-cache")
                            h.end_headers()
                            headers_sent = True
                        if at_boundary:
                            h.wfile.write(b": keepalive\n\n")
                            h.wfile.flush()
                            with self.lock:
                                self.keepalives += 1
                    except OSError:
                        aborted = True
                        break
                    continue
                if kind == "restart":
                    again = True
                    continue
                if of != [src]:
                    continue
                if kind == "away":
                    whole = at_boundary and not me["fixed"] and (streaming or not headers_sent)
                    come_home(one_line(val, 200), whole)
                    if whole:
                        continue
                    kind = "err"
                if kind == "resp":
                    if headers_sent:
                        if val.status != 200:
                            err_status = val.status
                    else:
                        h.send_response(val.status, val.reason)
                        for k, v in val.getheaders():
                            if k.lower() not in HOP:
                                h.send_header(k, v)
                        h.end_headers()
                        headers_sent = True
                elif kind == "data":
                    if err_status:
                        errbuf += val
                        continue
                    if is_chat:
                        buf = self._parse_sse(buf, val, me)
                    try:
                        if streaming:   # whole lines only, and tool calls only when all of them are here
                            whole, nl, part = (part + val).rpartition(b"\n")
                            held += whole + nl
                            if me["over"] or not me["tools"]:
                                data, held = held, b""
                                send(checked(data) if me["over"] and not me["sent"] else data)
                                me["sent"] = me["over"]
                        else:
                            h.wfile.write(fix_tool_names(val) if is_chat else val)
                            h.wfile.flush()
                    except OSError:
                        aborted = True    # dsh hung up
                        break
                elif kind == "end":
                    if held or part:
                        try:
                            send(checked(held + part))
                        except OSError:
                            aborted = True
                            break
                    if is_chat and not err_status:
                        with self.lock:
                            self.stalls = 0
                    if err_status:
                        # Headers already went out as 200: pass the error on as an SSE
                        # error event, which the OpenAI client turns into an exception.
                        msg = errbuf.decode("utf-8", "replace")[:2000]
                        ev = json.dumps({"error": {"message": f"{self.name} HTTP {err_status}: {msg}"}})
                        try:
                            h.wfile.write(f"data: {ev}\n\n".encode())
                            h.wfile.flush()
                        except OSError:
                            pass
                    break
                else:   # "err"
                    if is_chat:
                        err_status = err_status or 502
                        with self.lock:
                            self._out(me, f"\n[proxy: forbindelsen til {self.name} fejlede: {val}]\n")
                    try:
                        if headers_sent:
                            ev = json.dumps({"error": {"message": f"proxy: {self.name}-forbindelsen fejlede: {val}"}})
                            h.wfile.write((b"" if at_boundary else b"\n\n") + f"data: {ev}\n\n".encode())
                            h.wfile.flush()
                        else:
                            h.send_error(502, f"{self.name} ikke tilgængelig")
                    except OSError:
                        pass
                    break
        finally:
            cut.add(src)  # a request that still waits for its turn is not sent
            hang_up(up)   # closing also makes Ollama stop generating for an aborted call
            if is_chat:
                with self.lock:
                    self.running.pop(n, None)
                    self.active = bool(self.running)
                    dur = time.time() - me["start"]
                    toks = me["tokens"]
                    if me["usage"]:   # the model's own count beats the estimate
                        self.total_tokens += me["usage"] - toks
                        toks = me["usage"]
                    if n == self.calls:
                        self.tokens = toks
                    gen = (me["last"] or 0) - (me["first"] or 0)   # generation time, from first to last token
                    rate = toks / gen if toks > 1 and gen >= MIN_RATE_S else 0
                    if rate and not away:
                        self.rate_tokens += toks
                        self.rate_secs += gen
                    if aborted:
                        self.events.append(f"modelkald #{n} blev afbrudt af dsh efter "
                                           f"{dur/60:.1f} min ({toks} tokens)")
                    self._out(me, f"\n===== {'AFBRUDT af dsh' if aborted else 'slut'}: {toks} tokens "
                                  f"på {dur/60:.1f} min" + (f" ({rate:.0f} tok/s)" if rate else "") + " =====\n")
                    self._done(me)
                if away and away.on_usage and me["bill"]:
                    try:
                        away.on_usage(me["bill"])
                    except Exception:
                        pass   # only the numbers
                if agent:
                    for text in self._agent_step(me, toks, aborted or err_status):
                        self._tell(text)


def add_tool_call(calls, tc, fn):
    """Collect a streamed tool call in `calls`: a name with a new id starts one, and pieces of arguments belong to
    the call with the same index. Ollama sends each call whole, sometimes all with index 0."""
    slot, name, ident = tc.get("index"), fn.get("name"), tc.get("id")
    cur = next((c for c in reversed(calls) if c[2][0] == slot), None)
    if name and (cur is None or ident and ident != cur[2][1] or not ident and cur[1].rstrip().endswith("}")):
        cur = [name, "", (slot, ident)]
        calls.append(cur)
    if cur is not None:
        cur[1] += fn.get("arguments") or ""
    return cur


def tool_about(args):
    """What a tool call is about, on one line: the command, file or pattern in its arguments."""
    try:
        a = json.loads(args)
        args = next((a[k] for k in _ARG_KEYS if a.get(k)), args)
    except (ValueError, AttributeError, TypeError):
        pass
    return one_line(args, 200)


def hang_up(up):
    """Close a request that is still being answered, so the model stops writing."""
    try:
        sock = getattr(up, "raw", None) or up.sock
        if sock:
            sock.shutdown(socket.SHUT_RDWR)   # first, since close() waits for a read that is under way
    except OSError:
        pass
    try:
        up.close()
    except Exception:
        pass


def add_fields(body, fields):
    """The chat request with `fields` set (None = taken out), or None when it is not one of the worker's own
    calls. dsh also asks for small things like a title: without tools, with little room, and without thinking."""
    try:
        d = json.loads(body)
        if not d.get("tools"):
            return None
        d.update(fields)
        return json.dumps({k: v for k, v in d.items() if v is not None or k not in fields}, ensure_ascii=False).encode("utf-8")
    except (ValueError, TypeError, AttributeError):
        return None


def add_note(body, note):
    """The chat request with `note` added to its last message (a tool result or the user's
    message), else as a new user message at the end. Appending at the end keeps the model
    server's prompt cache for everything before it. Returns the new body, or None."""
    try:
        d = json.loads(body)
        msgs = d.get("messages")
        if not isinstance(msgs, list) or not msgs:
            return None
        last = msgs[-1]
        if isinstance(last, dict) and last.get("role") in ("tool", "user"):
            c = last.get("content")
            if isinstance(c, str):
                last["content"] = c + note
            elif isinstance(c, list):
                c.append({"type": "text", "text": note})
            else:
                msgs.append({"role": "user", "content": note.strip()})
        else:
            msgs.append({"role": "user", "content": note.strip()})
        return json.dumps(d, ensure_ascii=False).encode("utf-8")
    except (ValueError, TypeError, AttributeError):
        return None


def make_patch(user_patch_text, proxy_url, timeout_min=None, extra=None):
    """Build a dsh --patch overlay: the user's own `llm-pi-ai` entry with the Ollama
    baseURL pointed at the proxy and, if timeout_min is given, the Ollama provider's
    request timeout (timeoutMs) raised. A patch config replaces the whole entry config,
    so the entry is copied verbatim and only those values change. Returns None if the
    entry or the URL is not there.
    `extra` ({"id", "context", "max_tokens"}) is a model the user's profile does not have (Strata's): it is
    added to the Ollama provider's list, with a compaction policy of its own."""
    lines = user_patch_text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.strip() == "- id: llm-pi-ai"), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].startswith("- ")), len(lines))
    entry = "\n".join(lines[start:end])
    old = "http://127.0.0.1:11434/v1"
    if old not in entry:
        return None
    if timeout_min:
        # Only the ollama provider block: from its "ollama:" key to the next key at
        # the same indent.
        el = entry.split("\n")
        o = next((i for i, l in enumerate(el) if l.strip() == "ollama:"), None)
        if o is not None:
            ind = len(el[o]) - len(el[o].lstrip())
            for i in range(o + 1, len(el)):
                l = el[i]
                if l.strip() and len(l) - len(l.lstrip()) <= ind:
                    break
                if l.strip().startswith("timeoutMs:"):
                    pad = l[:len(l) - len(l.lstrip())]
                    ms = int(timeout_min * 60000)
                    # streamIdleTimeoutMs (default 300000) is pi-ai's watchdog for "no
                    # model output for N ms". Ollama sends a tool call only when it is
                    # complete, so a model writing a whole file goes quiet for longer
                    # than 5 min and was aborted and retried from scratch.
                    el[i] = f"{pad}timeoutMs: {ms}\n{pad}streamIdleTimeoutMs: {ms}"
                    break
            entry = "\n".join(el)
    policy = ""
    if extra and f"- id: {extra['id']}" not in [l.strip() for l in entry.split("\n")]:
        el = entry.split("\n")
        o = next((i for i, l in enumerate(el) if l.strip() == "ollama:"), len(el))
        first = next((i for i in range(o, len(el)) if el[i].strip().startswith("- id:")), None)
        if first is None:
            return None
        pad = el[first][:len(el[first]) - len(el[first].lstrip())]
        el[first:first] = [f"{pad}- id: {extra['id']}", f"{pad}  contextWindow: {extra['context']}",
                           f"{pad}  maxTokens: {extra['max_tokens']}"]
        entry = "\n".join(el)
        c = _entry(lines, "compaction-basic")
        if c is not None and any(l.strip() == "modelPolicies:" for l in lines[c[0]:c[1]]):
            head = lines[c[0]:c[1]]
        else:
            head = ["- id: compaction-basic", '  name: "@deepseek-ai/dsh-compaction-basic"', "  config:",
                    "    modelPolicies:"]
        policy = "\n".join(head + ["      - provider: ollama", f"        model: {extra['id']}",
                                   "        headroomTokens: 20480", "        maxTokens: 16384",
                                   "        retainTokens: 16384"]) + "\n"
    return ("# Lavet af orchestratoren: dsh -> live-proxy -> modelserver. Slet ikke mens den kører.\n"
            + entry.replace(old, proxy_url + "/v1") + "\n" + policy)


def _entry(lines, entry_id):
    """(start, end) line range of a top-level patch entry, or None."""
    start = next((i for i, l in enumerate(lines) if l.strip() == f"- id: {entry_id}"), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("- ")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end


def make_cloud_patch(user_patch_text, base_url, model, timeout_min=60, context=262144, effort="high",
                     key_env="DEEPSEEK_API_KEY", display_name="DeepSeek API", max_tokens=65536):
    """dsh --patch overlay that makes the cloud API (key in `key_env`) the agent's
    model: the user's llm-pi-ai entry with a `deepseek` provider added, agent-default-model
    pointed at it, and a compaction policy for it. The user's own files are not changed.
    `context` caps the window dsh plans for (the model has 1M), which keeps cost bounded.
    `max_tokens` is used for the worker model's maxTokens and the compaction policy's
    maxTokens. The provider
    id stays `deepseek` so old overlays/policies keep working; the base URL, key env and
    display name are what route it to another OpenAI-compatible API."""
    lines = user_patch_text.splitlines()
    r = _entry(lines, "llm-pi-ai")
    if r is None:
        return None
    el = lines[r[0]:r[1]]
    pi = next((i for i, l in enumerate(el) if l.strip() == "providers:"), None)
    if pi is None:
        return None
    ind = " " * (len(el[pi]) - len(el[pi].lstrip()) + 2)
    ms = int(timeout_min * 60000)
    block = [f"{ind}deepseek:",
             f"{ind}  displayName: {display_name}",
             f"{ind}  apiKeyEnv: {key_env}",
             f"{ind}  api: openai-completions",
             f"{ind}  baseURL: {base_url}",
             f"{ind}  timeoutMs: {ms}",
             f"{ind}  streamIdleTimeoutMs: {ms}",
             f"{ind}  models:",
             f"{ind}    - id: {model}",
             f"{ind}      contextWindow: {context}",
             f"{ind}      maxTokens: {max_tokens}"]
    el[pi + 1:pi + 1] = block
    out = [f"# Lavet af orchestratoren: cloud-worker ({display_name}). Slet ikke mens den kører."]
    out += el
    out += ["- id: agent-default-model",
            '  name: "@deepseek-ai/dsh-agent-default-model"',
            "  config:",
            "    provider: deepseek",
            f"    model: {model}"]
    if effort and effort != "off":
        # dsh sends thinking: disabled unless an effort is set; this turns DeepSeek's
        # thinking mode on (thinking: enabled, reasoning_effort: <effort>).
        out.append(f"    reasoningEffort: {effort}")
    policy = ["      - provider: deepseek",
              f"        model: {model}",
              "        headroomTokens: 40960",
              f"        maxTokens: {max_tokens}",
              "        retainTokens: 32768"]
    c = _entry(lines, "compaction-basic")
    if c is not None and any(l.strip() == "modelPolicies:" for l in lines[c[0]:c[1]]):
        out += lines[c[0]:c[1]] + policy
    else:
        out += ["- id: compaction-basic", '  name: "@deepseek-ai/dsh-compaction-basic"',
                "  config:", "    modelPolicies:"] + policy
    return "\n".join(out) + "\n"
