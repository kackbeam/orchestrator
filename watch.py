"""Watches a model test while it runs and warns when something looks wrong.

Only warns (log line, page and phone push). It never stops the test. Two kinds of warning:
- "stille": no output from the model for STALL_S seconds during a case.
- "fejl": an error line in the test log (HTTP error, unknown tool, invalid reply, timeout).
When a warning fires, DeepSeek (deepseek-flash) writes a short plain-language explanation,
if DeepSeek answers; the warning is sent either way.
"""
import collections, json, re, threading, time, urllib.request

STALL_S = 180      # 3 minutes without output
CHECK_S = 30       # how often the stall rule is checked
ERR = re.compile(r"HTTP \d{3}|API \d{3}|UNKNOWN_TOOL|ugyldigt svar|DEGRADED|timed out|Timeout|✘|forbindelsen|\b0 output-tokens", re.I)
REPEAT_S = 120     # the same kind of error warns at most once every 2 minutes per case


class Watch:
    def __init__(self):
        self.lock = threading.Lock()
        self.case, self.case_t0, self.stall_sent = None, None, False
        self.recent = collections.deque(maxlen=20)
        self.last_sent = {}
        self.activity = lambda: None   # returns the time of the last model output, or None
        self.say = print
        self.notify = lambda *a, **k: False
        self.running = False

    def start(self, say, notify, activity):
        self.say, self.notify, self.activity = say, notify, activity
        if not self.running:
            self.running = True
            threading.Thread(target=self._loop, daemon=True).start()

    def set_case(self, label):
        with self.lock:
            self.case = label or None
            self.case_t0 = time.time() if label else None
            self.stall_sent = False

    def feed(self, line):
        """Called with every line the test writes to its log."""
        line = str(line)
        self.recent.append(line.strip()[:300])
        if self.case and ERR.search(line):
            self._alert("fejl", line.strip()[:200])

    def _loop(self):
        while True:
            time.sleep(CHECK_S)
            with self.lock:
                case, t0 = self.case, self.case_t0
            if not case:
                continue
            last = max(self.activity() or 0, t0)   # output from before this case does not count
            idle = time.time() - last
            if idle < 60:
                self.stall_sent = False
            elif idle > STALL_S and not self.stall_sent:
                self.stall_sent = True
                self._alert("stille", f"ingen output fra modellen i {int(idle // 60)} min ({case})")

    def _alert(self, kind, detail):
        key = (self.case, kind)
        now = time.time()
        if now - self.last_sent.get(key, 0) < REPEAT_S:
            return
        self.last_sent[key] = now
        head = f"OVERVÅGNING ({'ingen svar' if kind == 'stille' else 'fejl'}): {detail}"
        self.say(f"⚠ {head}")
        self.notify(head, priority=4, cat="error")
        threading.Thread(target=self._explain, args=(head,), daemon=True).start()

    def _explain(self, head):
        try:
            from orch_common import cloud_config
            cfg = cloud_config("deepseek")
            if not cfg.get("key"):
                return
            ctx = "\n".join(list(self.recent)[-12:])
            body = json.dumps({"model": "deepseek-flash", "max_tokens": 200, "messages": [
                {"role": "system", "content": "Du forklarer kort på dansk (højst 2 sætninger) hvad der sandsynligvis sker "
                                              "i en modeltest, og hvad brugeren kan gøre. Ingen overskrifter."},
                {"role": "user", "content": f"Advarsel: {head}\n\nSeneste loglinjer:\n{ctx}"}]}).encode()
            req = urllib.request.Request(cfg["base_url"] + "/chat/completions", body,
                                         {"Content-Type": "application/json", "Authorization": f"Bearer {cfg['key']}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                txt = json.loads(r.read())["choices"][0]["message"]["content"].strip()
            if txt:
                self.say(f"  DeepSeek: {txt}")
        except Exception as e:   # the explanation is extra; never break the test over it
            self.say(f"  (DeepSeek kunne ikke forklare advarslen: {str(e)[:120]})")
