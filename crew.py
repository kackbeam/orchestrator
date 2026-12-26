"""The crew: BitCruncher, J-Rod and Boo. Each has a job of its own in the run: BitCruncher is the worker, J-Rod the tests and the
reviews, Boo the planner. They also play the worker's subagents, when it sends some out.

Only for fun: nothing here changes what the run does or what a model is told. The run decides which character a subagent
gets and puts it after the subagent's name in the log ("agent-1/J-Rod"), so the log, the bottom bar and the numbers
always agree. The numbers are shared by all projects and kept in crew.json next to this file. A problem with that file
must never disturb a run.
"""
import json, os, random, re, threading, time
from pathlib import Path

FILE = Path(__file__).resolve().parent / "crew.json"
NAMES = ("BitCruncher", "J-Rod", "Boo")   # the same order as CREW in webview.py
LINE = re.compile(r"subagent (\S+) (startet|fortsætter|færdig|▸|modelkaldet)(.*)", re.S)
DONE = re.compile(r" \((\d+):(\d\d) min, \d+ modelkald, \d+ værktøjskald, ([\d.]+) tokens\): (.*)", re.S)
NO_ANSWER = "intet svar"
READS, SEARCHES = ("read", "read_image"), ("grep", "glob", "ls", "list")
REVIEW = re.compile(r"review\b|færdig-tjek|find årsagen")     # the planner calls that are J-Rod's; the rest are Boo's

TITLE_FROM = (1, 2, 3, 5, 7, 10, 15, 20)   # the level each title starts at
PROFILES = {
    "BitCruncher": {
        "motto": "BitCruncher loves to cronch numbers.",
        "bio": "Født i en spillekonsol i 1985 og aldrig rigtig kommet ud. Tror stadig, at enhver fejl kan løses ved at puste i "
               "kassetten. Tæller alt, han møder, også ting, der ikke bad om det.",
        "facts": [["Arbejde", "Workeren: læser og skriver koden"], ["Livret", "Rå bytes, let saltede"], ["Frygter", "Kommatal"], ["Skjult talent", "Kan høre forskel på 0 og 1"]],
        "titles": ["Løs ledning", "Cronch-lærling", "Pixelskubber", "Talknaser", "Highscore-jæger", "Bit-baron", "Slutboss", "Sit helt eget talsystem"]},
    "J-Rod": {
        "motto": "Jeg siger ikke, at det er en race condition. Men det er en race condition.",
        "bio": "Arbejdede angiveligt på niveau S-4, men papirerne er streget over. Bærer sølvpapirshat, så jordboerne ikke kan læse "
               "hans tanker. Mener, at .gitignore er en mørklægning, og at nogen ved mere om linje 51, end de siger.",
        "facts": [["Arbejde", "Kører tests og gennemgår de andres arbejde"], ["Livret", "Kornkredse med mælk"], ["Frygter", "Mænd i sort og mørk tilstand"], ["Skjult talent", "Finder mønstre, også hvor der ingen er"]],
        "titles": ["Vejrballon", "Sumpgas", "Lys på himlen", "Uidentificeret", "Nærkontakt af 3. grad", "Kornkredsarkitekt",
                   "Bagdøren til Area 51", "Fuldt afklassificeret"]},
    "Boo": {
        "motto": "Bøh. Undskyld. Var det for højt?",
        "bio": "Genert spøgelse, der går gennem vægge, men ikke gennem firewalls. Bor i en gammel funktion, som ingen har kaldt siden "
               "2019, og er overbevist om, at død kode bare er misforstået.",
        "facts": [["Arbejde", "Planlægger milepælene og skriver dem ned bagefter"], ["Livret", "Cookies, helst udløbne"], ["Frygter", "Støvsugere og garbage collection"], ["Skjult talent", "Kan læse en fil uden at åbne den (siger Boo)"]],
        "titles": ["Et koldt gys", "Lagen med huller", "Knirkende trappe", "Poltergejst", "Husspøgelse", "Kædeansvarlig", "Midnatschef", "Legenden i kælderen"]},
}
# (icon, name, how to get it, earned?). All of them follow from the numbers, so nothing else has to be saved.
BADGES = (
    ("🥇", "Første tur", "Løs den første opgave", lambda s: s["done"] >= 1),
    ("🦉", "Natugle", "Tag en opgave mellem midnat og kl. 5", lambda s: s["night"] >= 1),
    ("⚡", "Lynet", "Løs en opgave på højst 15 sekunder", lambda s: s["fast"] is not None and s["fast"] <= 15),
    ("🤝", "Fuldt hold", "Vær på arbejde, mens de to andre også er det", lambda s: s["trio"] >= 1),
    ("🚨", "Fersk gerning", "Bliv taget i at ville mere end at læse og søge", lambda s: s["caught"] >= 1),
    ("📚", "Bogorm", "Åbn 250 filer", lambda s: s["reads"] >= 250),
    ("💯", "Hundrede", "Løs 100 opgaver", lambda s: s["done"] >= 100),
)
OWN_BADGE = {
    "BitCruncher": (("💾", "64K-overløb", "Skriv 65.536 tokens", lambda s: s["tokens"] >= 65536),
                    ("🧱", "Klodsmester", "Skriv 10.000 linjer", lambda s: s["lines"] >= 10000)),
    "J-Rod": (("🛸", "Area 51", "Løs 51 opgaver", lambda s: s["done"] >= 51),
              ("🔦", "Sandheden er derude", "Find 51 fejl i de andres arbejde", lambda s: s["finds"] >= 51)),
    "Boo": (("🕯️", "Uheldstallet", "Løs 13 opgaver", lambda s: s["done"] >= 13),
            ("🧹", "Død kode", "Få 1.000 linjer til at forsvinde", lambda s: s["gone"] >= 1000)),
}
EMPTY = {"started": 0, "done": 0, "failed": 0, "reads": 0, "searches": 0, "tokens": 0, "caught": 0, "night": 0, "trio": 0,
         "lines": 0, "tests": 0, "finds": 0, "back": 0, "plans": 0, "gone": 0, "fast": None, "last": None}


def load(file):
    """{name: numbers} for all three. A missing or broken file counts as empty; one that cannot be read now raises OSError."""
    try:
        data = json.loads(Path(file).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {}
    saved = data.get("crew") if isinstance(data, dict) else None
    saved = saved if isinstance(saved, dict) else {}
    return {n: {**EMPTY, **(saved[n] if isinstance(saved.get(n), dict) else {})} for n in NAMES}


def save(file, stats):
    tmp = Path(file).with_suffix(".tmp")
    tmp.write_text(json.dumps({"crew": stats}, ensure_ascii=False, indent=1), encoding="utf-8")
    for i in range(10):
        try:
            return os.replace(tmp, file)
        except PermissionError:     # the web page is reading it right now
            if i == 9:
                raise
            time.sleep(0.02)


def need(level):
    """How many solved tasks a level takes: 3, 17, 47, 96 ... Each step is longer than the one before."""
    return round(3 * (level - 1) ** 2.5)


def level_of(done):
    level = 1
    while done >= need(level + 1):
        level += 1
    return level


def info(file=None):
    """The three profiles with their numbers, for the web page."""
    stats, out = load(file or FILE), []
    for n in NAMES:
        s, p = stats[n], PROFILES[n]
        level = level_of(s["done"])
        title = [t for t, at in zip(p["titles"], TITLE_FROM) if level >= at][-1]
        out.append({"name": n, "motto": p["motto"], "bio": p["bio"], "facts": p["facts"], "stats": s, "level": level, "title": title,
                    "from": need(level), "next": need(level + 1),
                    "badges": [{"icon": i, "name": b, "how": how, "got": bool(got(s))} for i, b, how, got in (*BADGES, *OWN_BADGE[n])]})
    return out


class Crew:
    """The jobs of the three, and who plays which subagent in this attempt. Without a file (tests, model tests) nothing is saved."""

    def __init__(self, file=None, project=""):
        self.file, self.project = file, project
        self.lock = threading.RLock()       # up to three subagents report at the same time
        self.stats = {n: dict(EMPTY) for n in NAMES}
        self.busy, self.gone = {}, {}       # subagent -> its mission: at work now, and those that got done in this attempt
        self.steps = {}                     # the worker's tool calls since the last save: not the file for each of them

    def _update(self, change):
        """Change the numbers. They are read again first, for another run may have added to them."""
        try:
            stats = load(self.file) if self.file else self.stats
        except OSError:
            return
        change(stats)
        self.stats = stats
        if self.file:
            try:
                save(self.file, stats)
            except OSError:
                pass

    def step(self, tool):
        """The worker used a tool."""
        tool = str(tool).lower()
        for k, tools in (("reads", READS), ("searches", SEARCHES)):
            if tool in tools:
                with self.lock:
                    self.steps[k] = self.steps.get(k, 0) + 1

    def count(self, who, title=None, ok=True, **more):
        """Add to a character's numbers. With a title it was a whole job, and that counts for the level when it went well."""
        try:
            with self.lock:
                steps, self.steps = self.steps, {}

                def change(stats):
                    for k, n in steps.items():
                        stats["BitCruncher"][k] += n
                    s = stats[who]
                    for k, n in more.items():
                        s[k] += int(n or 0)
                    if title is not None:
                        s["started"] += 1
                        s["done" if ok else "failed"] += 1
                        s["night"] += time.localtime().tm_hour < 5
                        s["last"] = {"title": title, "project": self.project, "at": int(time.time()), "secs": None, "ok": bool(ok)}
                self._update(change)
        except Exception:
            pass        # only for fun

    def asked(self, label, answer):
        """A model has answered the planner's or a reviewer's question (None: it failed)."""
        found = answer.get("findings") if isinstance(answer, dict) else None
        title, ok = re.sub(r"^review \((.*?)\)?$", r"Review: \1", str(label)), answer is not None
        if REVIEW.match(str(label)):
            self.count("J-Rod", title, ok, finds=len(found) if isinstance(found, list) else 0)
        else:
            self.count("Boo", title, ok, plans=ok and str(label).startswith("planlægning"))

    def passed(self, title, numstat=""):
        """A task is done. numstat: what git says about its commit; the lines written are BitCruncher's, those deleted Boo's."""
        rows = [x.split("\t") for x in str(numstat or "").splitlines()]
        rows = [(int(r[0]), int(r[1])) for r in rows if len(r) == 3 and r[0].isdigit() and r[1].isdigit()]     # "-" is a binary file
        self.count("BitCruncher", title, lines=sum(a for a, _ in rows))
        self.count("Boo", gone=sum(d for _, d in rows), night=time.localtime().tm_hour < 5)

    def _pick(self):
        """A free one, by chance. Always the one with the fewest missions kept the three numbers the same, as if they shared one."""
        free = [n for n in NAMES if n not in {m["who"] for m in self.busy.values()}]
        return random.choice(free) if free else None

    def _start(self, name, title):
        try:
            self.stats = load(self.file) if self.file else self.stats
        except OSError:
            pass
        who = self._pick()
        if not who:
            self.busy.pop(name, None)
            return
        self.busy[name] = {"who": who, "title": title, "tokens": 0, "reads": 0, "searches": 0, "counted": False}
        team = [m["who"] for m in self.busy.values()]

        def change(stats):
            stats[who]["started"] += 1
            stats[who]["night"] += time.localtime().tm_hour < 5
            if len(team) == len(NAMES):
                for n in team:
                    stats[n]["trio"] += 1
        self._update(change)

    def _go_on(self, name):
        """A subagent that was done goes on: the same mission, and the same character if it is free."""
        m = self.gone.pop(name, None)
        if not m:
            return
        if m["who"] in {x["who"] for x in self.busy.values()}:
            m["who"] = self._pick()
        if m["who"]:
            self.busy[name] = m

    def _done(self, name, rest):
        m, got = self.busy.pop(name), DONE.match(rest)
        self.gone[name] = m
        secs = int(got[1]) * 60 + int(got[2]) if got else None
        total = int(got[3].replace(".", "")) if got else m["tokens"]
        solved, first = bool(got) and got[4].strip() != NO_ANSWER, not m["counted"]
        new, m["tokens"], m["counted"] = max(0, total - m["tokens"]), total, True

        def change(stats):
            s = stats[m["who"]]
            s["tokens"] += new
            self._reading(s, m)
            if first:
                s["done" if solved else "failed"] += 1
                s["last"] = {"title": m["title"], "project": self.project, "at": int(time.time()), "secs": secs, "ok": solved}
                if solved and (s["fast"] is None or secs < s["fast"]):
                    s["fast"] = secs
        self._update(change)

    @staticmethod
    def _reading(s, m):
        for k in ("reads", "searches"):
            s[k] += m[k]
            m[k] = 0

    def note(self, text):
        """A log line about a subagent, from the live proxy. Returns it with the character after the subagent's name."""
        got = LINE.match(text)
        if not got:
            return text
        name, verb, rest = got.groups()
        with self.lock:
            try:
                if verb == "startet":
                    self._start(name, rest.lstrip(": "))
                elif name not in self.busy:
                    self._go_on(name)
                m = self.busy.get(name)
                if not m:
                    return text
                if verb == "▸":
                    tool = rest.split(":")[0].strip().lower()
                    m["reads"] += tool in READS
                    m["searches"] += tool in SEARCHES
                elif verb == "færdig":
                    self._done(name, rest)
                return f"subagent {name}/{m['who']} {verb}{rest}"
            except Exception:
                return text     # only for fun: the log line is what counts

    def caught(self, name):
        """A subagent wanted to do more than read and search. Returns its name with the character."""
        with self.lock:
            m = self.busy.get(name) or self.gone.get(name)
            if not m or not m["who"]:
                return name
            self._update(lambda stats: stats[m["who"]].update(caught=stats[m["who"]]["caught"] + 1))
            return f"{name}/{m['who']}"

    def over(self):
        """The attempt is over. A subagent that never came back has failed."""
        with self.lock:
            left = [m for m in self.busy.values() if m["who"]]
            self.busy, self.gone = {}, {}

            def change(stats):
                for m in left:
                    s = stats[m["who"]]
                    self._reading(s, m)
                    if not m["counted"]:
                        s["failed"] += 1
                        s["last"] = {"title": m["title"], "project": self.project, "at": int(time.time()), "secs": None, "ok": False}
            if left:
                self._update(change)
