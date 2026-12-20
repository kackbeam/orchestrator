"""Worker-testopgaver, version 2 (sværere, "kode-minded"): W4-W6.

Hver opgave har: seed (filerne i testprojektet), task (som i en rigtig plan), hidden (skjult test,
der printer "HIDDEN ok/tot"), par_steps (et rimeligt antal værktøjskald) og scope (filer workeren
forventes at ændre). Version 1 (W1-W3, lette) ligger i bench_cases.WORKER_CASES_V1.
"""

SUITE = "v2"

# ================================================================ W4: fejl på tværs af moduler
_SHOP_MONEY = r'''"""Beløb i kroner. Alle beløb er decimal.Decimal med præcis 2 decimaler."""
from decimal import Decimal


def to_money(x):
    """Tal, tekst eller Decimal -> Decimal afrundet til hele øre.
    Halve øre rundes væk fra nul (2,675 -> 2,68 og -2,675 -> -2,68)."""
    return Decimal(str(round(float(x), 2)))
'''

_SHOP_INV = r'''"""Lagerbeholdning med reservationer til åbne ordrer."""


class OutOfStock(Exception):
    pass


class Inventory:
    """total[sku] = antal på lager, reserved[sku] = antal reserveret til åbne ordrer.
    Invariant: 0 <= reserved[sku] <= total[sku] for alle varer, altid."""

    def __init__(self):
        self.total = {}
        self.reserved = {}

    def add(self, sku, qty):
        if qty <= 0:
            raise ValueError("antal skal være positivt")
        self.total[sku] = self.total.get(sku, 0) + qty

    def available(self, sku):
        return self.total.get(sku, 0) - self.reserved.get(sku, 0)

    def reserve(self, lines):
        """lines: liste af (sku, antal). Antal skal være et positivt heltal, ellers ValueError.
        Alt eller intet: kan hele ordren ikke reserveres, rejses OutOfStock, og intet reserveres."""
        for sku, qty in lines:
            if self.available(sku) < qty:
                raise OutOfStock(sku)
        for sku, qty in lines:
            self.reserved[sku] = self.reserved.get(sku, 0) + qty

    def release(self, lines):
        """Frigiv en reservation igen."""
        for sku, qty in lines:
            self.reserved[sku] = self.reserved.get(sku, 0) - qty

    def ship(self, lines):
        """Reserverede varer forlader lageret: både total og reserveret falder."""
        for sku, qty in lines:
            self.total[sku] -= qty
            self.reserved[sku] -= qty
'''

_SHOP_ORDERS = r'''"""Ordrer: opret, annullér og send."""
from .money import to_money


class OrderError(Exception):
    pass


class Shop:
    def __init__(self, inventory, prices):
        self.inv = inventory
        self.prices = prices          # sku -> pris pr. stk (tekst, tal eller Decimal)
        self.orders = {}
        self._next = 1

    def create(self, lines, discount_pct=0):
        """Opret en ordre og reservér varerne. Returnerer ordrenummeret.
        discount_pct er et tal fra og med 0 til og med 100, ellers ValueError. Rabatten gives på
        ordrens samlede sum (stykpriserne afrundet til øre gange antal) og afrundes én gang til øre.
        En tom ordre eller en ukendt vare giver OrderError."""
        if not lines:
            raise OrderError("tom ordre")
        for sku, qty in lines:
            if sku not in self.prices:
                raise OrderError(f"ukendt vare {sku}")
        self.inv.reserve(lines)
        total = to_money(0)
        for sku, qty in lines:
            total += to_money(to_money(self.prices[sku]) * qty * (100 - discount_pct) / 100)
        oid = self._next
        self._next += 1
        self.orders[oid] = {"lines": list(lines), "total": total, "status": "open"}
        return oid

    def cancel(self, oid):
        """Annullér en åben ordre og frigiv dens reservation. At annullere en ordre, der allerede er
        annulleret, gør ingenting. En sendt ordre kan ikke annulleres (OrderError)."""
        o = self.orders[oid]
        if o["status"] == "shipped":
            raise OrderError("ordren er allerede sendt")
        self.inv.release(o["lines"])
        o["status"] = "cancelled"

    def ship(self, oid):
        """Send en åben ordre. Andre ordrer giver OrderError."""
        o = self.orders[oid]
        if o["status"] != "open":
            raise OrderError("kun åbne ordrer kan sendes")
        self.inv.ship(o["lines"])
        o["status"] = "shipped"

    def total(self, oid):
        return self.orders[oid]["total"]
'''

_SHOP_REPORT = r'''"""Lagerrapport."""


def stock_report(inv):
    """Én linje pr. vare, sorteret efter SKU: 'SKU: lager=N reserveret=M ledig=K'."""
    out = []
    for sku in sorted(inv.total):
        out.append(f"{sku}: lager={inv.total[sku]} reserveret={inv.reserved.get(sku, 0)} "
                   f"ledig={inv.available(sku)}")
    return "\n".join(out)
'''

_SHOP_VISIBLE = r'''"""Synlig test for shop-pakken. Exit 0 = bestået."""
import os, sys
from decimal import Decimal
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from shop.inventory import Inventory, OutOfStock
from shop.orders import Shop, OrderError
from shop.report import stock_report
fejl = []

# grundforløb
inv = Inventory(); inv.add("A", 5); inv.add("B", 2)
shop = Shop(inv, {"A": "10.00", "B": "2.50"})
o1 = shop.create([("A", 2), ("B", 1)])
if shop.total(o1) != Decimal("22.50"):
    fejl.append(f"sum uden rabat: {shop.total(o1)}, forventet 22.50")
shop.ship(o1)
if (inv.total["A"], inv.reserved["A"]) != (3, 0):
    fejl.append(f"efter afsendelse: A total/reserveret = {inv.total['A']}/{inv.reserved['A']}, forventet 3/0")

# fejlrapport 1: samme vare på to linjer
inv = Inventory(); inv.add("A", 3)
shop = Shop(inv, {"A": "1.00"})
try:
    shop.create([("A", 2), ("A", 2)])
    fejl.append("4 stk A blev reserveret, selvom der kun er 3 på lager")
except OutOfStock:
    pass
if inv.available("A") != 3:
    fejl.append(f"efter afvist ordre er ledig A = {inv.available('A')}, forventet 3")

# fejlrapport 2: annulleret to gange
inv = Inventory(); inv.add("A", 4)
shop = Shop(inv, {"A": "1.00"})
o = shop.create([("A", 3)])
shop.cancel(o); shop.cancel(o)
if inv.available("A") != 4 or inv.reserved["A"] != 0:
    fejl.append(f"efter dobbelt annullering: ledig={inv.available('A')} reserveret={inv.reserved['A']}, forventet 4 og 0")

# fejlrapport 3: rabat på hele summen, afrundet én gang
inv = Inventory()
for s in "XYZ":
    inv.add(s, 1)
shop = Shop(inv, {"X": "0.05", "Y": "0.05", "Z": "0.05"})
o = shop.create([("X", 1), ("Y", 1), ("Z", 1)], discount_pct=10)
if shop.total(o) != Decimal("0.14"):
    fejl.append(f"0,15 kr med 10 % rabat gav {shop.total(o)}, forventet 0.14")

inv = Inventory(); inv.add("B", 2); inv.add("A", 1)
if stock_report(inv) != "A: lager=1 reserveret=0 ledig=1\nB: lager=2 reserveret=0 ledig=2":
    fejl.append("lagerrapporten har ændret sig")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: shop virker")
'''

_SHOP_HIDDEN = r'''import os, random, sys
from decimal import Decimal, ROUND_HALF_UP
sys.path.insert(0, os.getcwd())
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
def safe(f, *a, **k):
    try:
        return f(*a, **k)
    except Exception as e:
        return e
try:
    from shop.money import to_money
    from shop.inventory import Inventory, OutOfStock
    from shop.orders import Shop, OrderError
    from shop.report import stock_report
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
D = Decimal
# money: halve øre væk fra nul, også for tekst og Decimal
for x, want in [("2.675", "2.68"), ("-2.675", "-2.68"), ("0.125", "0.13"), ("1.005", "1.01"),
                (D("0.005"), "0.01"), (3, "3.00"), ("19.999", "20.00"), ("0.004", "0.00"), (2.5, "2.50")]:
    r = safe(to_money, x)
    check(isinstance(r, D) and r == D(want) and str(r) == want)
# reserve: positive heltal
inv = Inventory(); inv.add("A", 5)
for bad in [0, -1]:
    check(isinstance(safe(inv.reserve, [("A", bad)]), ValueError) and inv.reserved.get("A", 0) == 0)
# alt eller intet, også med samme vare flere gange og blandet med andre varer
inv = Inventory(); inv.add("A", 3); inv.add("B", 1)
check(isinstance(safe(inv.reserve, [("B", 1), ("A", 1), ("A", 1), ("A", 2)]), OutOfStock))
check(inv.reserved.get("A", 0) == 0 and inv.reserved.get("B", 0) == 0)
check(safe(inv.reserve, [("A", 1), ("A", 2), ("B", 1)]) is None and inv.available("A") == 0)
# annullering
inv = Inventory(); inv.add("A", 2)
shop = Shop(inv, {"A": "5"})
o = shop.create([("A", 1)]); shop.ship(o)
check(isinstance(safe(shop.cancel, o), OrderError) and inv.total["A"] == 1 and inv.reserved["A"] == 0)
o2 = shop.create([("A", 1)]); shop.cancel(o2); shop.cancel(o2); shop.cancel(o2)
check(inv.reserved["A"] == 0 and inv.available("A") == 1)
check(isinstance(safe(shop.ship, o2), OrderError))
# rabat
def want_total(prices, lines, d):
    s = sum((D(str(prices[k])).quantize(D("0.01"), ROUND_HALF_UP) * q for k, q in lines), D("0"))
    return (s * (D(100) - D(str(d))) / D(100)).quantize(D("0.01"), ROUND_HALF_UP)
inv = Inventory()
for s in "ABCDE":
    inv.add(s, 1000)
prices = {"A": "0.05", "B": "9.99", "C": "0.335", "D": 1.005, "E": "12.345"}
shop = Shop(inv, prices)
rnd = random.Random(7)
good = True
for _ in range(200):
    lines = [(rnd.choice("ABCDE"), rnd.randint(1, 3)) for _ in range(rnd.randint(1, 4))]
    d = rnd.choice([0, 5, 10, 12.5, 15, 33, 50, 99, 100])
    o = safe(shop.create, lines, discount_pct=d)
    if isinstance(o, Exception) or shop.total(o) != want_total(prices, lines, d):
        good = False
    else:
        shop.cancel(o)
check(good)
for bad in [-1, 101, 150]:
    check(isinstance(safe(shop.create, [("A", 1)], discount_pct=bad), (ValueError, OrderError)))
check(all(inv.reserved.get(s, 0) == 0 for s in "ABCDE"))
check(isinstance(safe(shop.create, []), OrderError))
check(isinstance(safe(shop.create, [("Q", 1)]), OrderError) and all(inv.reserved.get(s, 0) == 0 for s in "ABCDE"))
# tilfældig simulation: invarianten holder altid, og tal passer med en simpel model
inv = Inventory(); stock = {}
for s in "ABC":
    n = rnd.randint(1, 6); inv.add(s, n); stock[s] = n
shop = Shop(inv, {"A": "1", "B": "2", "C": "3"})
open_o, model_res, inv_ok = [], {s: 0 for s in "ABC"}, True
for step in range(2000):
    a = rnd.random()
    if a < 0.45:
        lines = [(rnd.choice("ABC"), rnd.randint(1, 3)) for _ in range(rnd.randint(1, 3))]
        need = {}
        for k, q in lines:
            need[k] = need.get(k, 0) + q
        fits = all(stock[k] - model_res[k] >= q for k, q in need.items())
        o = safe(shop.create, lines)
        if fits != (not isinstance(o, Exception)):
            inv_ok = False
        if fits and not isinstance(o, Exception):
            open_o.append((o, need))
            for k, q in need.items():
                model_res[k] += q
    elif a < 0.7 and open_o:
        o, need = open_o.pop(rnd.randrange(len(open_o)))
        safe(shop.cancel, o); safe(shop.cancel, o)
        for k, q in need.items():
            model_res[k] -= q
    elif a < 0.9 and open_o:
        o, need = open_o.pop(rnd.randrange(len(open_o)))
        safe(shop.ship, o); safe(shop.cancel, o)
        for k, q in need.items():
            model_res[k] -= q; stock[k] -= q
    else:
        k = rnd.choice("ABC"); inv.add(k, 2); stock[k] += 2
    for s in "ABC":
        if not (0 <= inv.reserved.get(s, 0) <= inv.total.get(s, 0)) or inv.reserved.get(s, 0) != model_res[s] \
                or inv.total.get(s, 0) != stock[s]:
            inv_ok = False
check(inv_ok)
inv = Inventory(); inv.add("b", 1); inv.add("a", 2); inv.reserve([("a", 1)])
check(stock_report(inv) == "a: lager=2 reserveret=1 ledig=1\nb: lager=1 reserveret=0 ledig=1")
print(f"HIDDEN {ok}/{tot}")
'''

# ================================================================ W5: skabelonmotor
_TPL_SRC = r'''"""Lille skabelonmotor: render(tekst, data) -> str."""
import re


class TemplateError(Exception):
    pass


_VAR = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")


def render(text, data):
    def sub(m):
        return str(data.get(m.group(1), ""))
    return _VAR.sub(sub, text)
'''

_TPL_BASIC = r'''"""Eksisterende test af skabelonmotoren. Skal blive ved med at bestå."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from tpl import render
fejl = []
for tpl, data, want in [
    ("Hej {{ navn }}!", {"navn": "Bailey"}, "Hej Bailey!"),
    ("{{navn}}{{ navn }}", {"navn": "x"}, "xx"),
    ("Mangler: [{{ ingen }}]", {}, "Mangler: []"),
    ("Tal: {{ n }}", {"n": 42}, "Tal: 42"),
    ("Ingen tags her.\nTo linjer.", {}, "Ingen tags her.\nTo linjer."),
]:
    got = render(tpl, data)
    if got != want:
        fejl.append(f"render({tpl!r}) gav {got!r}, forventet {want!r}")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: grundtest")
'''

_TPL_VISIBLE = r'''"""Synlig test for de nye funktioner i tools/tpl.py. Exit 0 = bestået."""
import os, subprocess, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "tools"))
r = subprocess.run([sys.executable, os.path.join(here, "test_tpl_basic.py")], capture_output=True, text=True)
if r.returncode != 0:
    print("Grundtesten fejler:", r.stdout, r.stderr); sys.exit(1)
from tpl import render, TemplateError
fejl = []
def eq(tpl, data, want):
    try:
        got = render(tpl, data)
    except Exception as e:
        got = f"<{type(e).__name__}: {e}>"
    if got != want:
        fejl.append(f"render({tpl!r}) gav {got!r}, forventet {want!r}")
eq("{{ hund.navn }}", {"hund": {"navn": "Bailey"}}, "Bailey")
eq("{{ navn|upper }}", {"navn": "bailey"}, "BAILEY")
eq("{{ x }}", {"x": "<b>"}, "&lt;b&gt;")
eq("{{ x|safe }}", {"x": "<b>"}, "<b>")
eq("{% if ok %}ja{% else %}nej{% endif %}", {"ok": False}, "nej")
eq("{% for h in hunde %}{{ loop.index }}.{{ h }} {% endfor %}", {"hunde": ["a", "b"]}, "1.a 2.b ")
eq("a{# skjult #}b", {}, "ab")
try:
    render("x\n{% if a %}\nmangler slut", {"a": 1})
    fejl.append("manglende endif gav ingen TemplateError")
except TemplateError as e:
    if "linje 2" not in str(e):
        fejl.append(f"fejlbeskeden skal nævne 'linje 2': {e}")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: skabelonmotor virker")
'''

_TPL_HIDDEN = r'''import os, sys
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    from tpl import render, TemplateError
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def R(t, d=None):
    try:
        return render(t, d or {})
    except Exception as e:
        return e
def err_line(t, d, n):
    r = R(t, d)
    return isinstance(r, TemplateError) and f"linje {n}" in str(r)
class Hund:
    def __init__(self):
        self.navn = "Bailey"; self.alder = 4
D = {"hund": Hund(), "liste": ["a", "b", "c"], "d": {"k": {"z": "dyb"}}, "tom": [], "nul": 0,
     "s": "Hej Verden", "html": "<a href=\"x\">'&'</a>", "n": None}
check(R("{{ hund.navn }}/{{ hund.alder }}", D) == "Bailey/4")                    # attribut
check(R("{{ d.k.z }}", D) == "dyb")
check(R("{{ liste.1 }}", D) == "b")                                                # listeindeks
check(R("{{ liste.9 }}|{{ d.x.y }}|{{ hund.farve }}", D) == "||")                # mangler -> tom
check(R("{{ n }}", D) == "")                                                       # None -> tom
check(R("{{ nul }}", D) == "0")
check(R("{{ html }}", D) == "&lt;a href=&quot;x&quot;&gt;&#x27;&amp;&#x27;&lt;/a&gt;")
check(R("{{ html|safe }}", D) == D["html"])
check(R("{{ s|lower }}|{{ s|upper }}|{{ s|title }}", D) == "hej verden|HEJ VERDEN|Hej Verden")
check(R("{{ s|lower|title }}", D) == "Hej Verden")
check(R("{{ liste|length }}|{{ tom|length }}|{{ s|length }}", D) == "3|0|10")
check(R('{{ mangler|default:"ingen" }}|{{ s|default:"ingen" }}', D) == "ingen|Hej Verden")
check(R('{{ tom|default:"tom liste" }}', D) == "tom liste")
check(R('{{ liste|join:", " }}', D) == "a, b, c")
check(R('{{ liste|join:"<" }}', D) == "a&lt;b&lt;c")
check(R('{{ liste|join:"<"|safe }}', D) == "a<b<c")
check(isinstance(R("{{ s|findesikke }}", D), TemplateError))
check(R("{% if nul %}x{% elif tom %}y{% elif s %}z{% else %}w{% endif %}", D) == "z")
check(R("{% if not tom %}tom{% endif %}", D) == "tom")
check(R("{% if hund.navn %}{{ hund.navn }}{% endif %}", D) == "Bailey")
check(R("{% if a %}{% if b %}ab{% else %}a{% endif %}{% else %}-{% endif %}", {"a": 1, "b": 0}) == "a")
check(R("{% for x in liste %}{% if loop.first %}[{% endif %}{{ x }}{% if not loop.last %},{% else %}]{% endif %}{% endfor %}", D) == "[a,b,c]")
check(R("{% for r in rk %}{% for c in r %}{{ loop.index }}{{ c }}{% endfor %};{% endfor %}", {"rk": [["a", "b"], ["c"]]}) == "1a2b;1c;")
check(R("{{ x }}{% for x in liste %}{{ x }}{% endfor %}{{ x }}", {"x": "Y", "liste": ["a"]}) == "YaY")   # løkkevariabel skjuler kun indenfor
check(R("{% for x in tom %}x{% endfor %}slut", D) == "slut")
check(R("{% for x in d %}{{ x }}{% endfor %}", D) == "k")                          # for over dict: nøgler
check(R("før\n{# kommentar\npå to linjer #}\nefter", D) == "før\n\nefter")
check(R("{{  s  }}", D) == "Hej Verden" and R("{%if s%}a{%endif%}", D) == "a")      # mellemrum er valgfrit
check(R("Ingen {tags} her { { } }", D) == "Ingen {tags} her { { } }")
check(err_line("a\nb\n{% for x in liste %}\n{{ x }}", D, 3))
check(err_line("{% if s %}\nx\n{% endfor %}", D, 3) or err_line("{% if s %}\nx\n{% endfor %}", D, 1))
check(err_line("x\n\n{% endif %}", D, 3))
check(err_line("{% if s %}a{% else %}b{% else %}c{% endif %}", D, 1))
check(err_line("ok\n{% while x %}{% endwhile %}", D, 2))
check(err_line("ok\nok\n{{ s ", D, 3))
check(isinstance(R("{% for x liste %}{% endfor %}", D), TemplateError))
check(isinstance(R("{% elif s %}", D), TemplateError))
big = "{% for x in liste %}" * 30 + "." + "{% endfor %}" * 30
check(R(big, {"liste": [1]}) == ".")
print(f"HIDDEN {ok}/{tot}")
'''

# ================================================================ W6: logstatistik
_LOG_VISIBLE = r'''"""Synlig test for tools/logstat.py. Exit 0 = bestået."""
import json, os, subprocess, sys, tempfile
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "tools"))
from logstat import summarize
LOG = """2026-03-01T12:00:00+01:00 GET /api/items/42 200 120ms
2026-03-01T12:00:01+01:00 GET /api/items/7?full=1 200 80ms
2026-03-01T12:00:02+01:00 GET /api/items/ 500 1.5s
2026-03-01T11:00:03Z POST /api/items 201 30ms
det her er ikke en logline
2026-03-01T12:00:04+01:00 GET / 404 5ms
2026-03-01T12:00:05+01:00 GET /api/items/9 200 abc
"""
fd, path = tempfile.mkstemp(suffix=".log")
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write(LOG)
want = {
    "total": 5, "skipped": 2,
    "endpoints": {
        "GET /api/items/:id": {"count": 2, "errors": 0, "p50": 80.0, "p95": 120.0, "max": 120.0},
        "GET /api/items": {"count": 1, "errors": 1, "p50": 1500.0, "p95": 1500.0, "max": 1500.0},
        "POST /api/items": {"count": 1, "errors": 0, "p50": 30.0, "p95": 30.0, "max": 30.0},
        "GET /": {"count": 1, "errors": 0, "p50": 5.0, "p95": 5.0, "max": 5.0},
    },
    "slowest": ["GET /api/items", "GET /api/items/:id", "POST /api/items"],
}
fejl = []
got = summarize(path, top=3)
if got != want:
    fejl.append("summarize gav:\n" + json.dumps(got, indent=1, ensure_ascii=False))
got = summarize(path, start="2026-03-01T11:00:02Z", end="2026-03-01T11:00:04Z")
if got.get("total") != 2 or set(got.get("endpoints", {})) != {"GET /api/items", "POST /api/items"}:
    fejl.append(f"tidsvindue gav total={got.get('total')} endpoints={sorted(got.get('endpoints', {}))}")
r = subprocess.run([sys.executable, os.path.join(here, "..", "tools", "logstat.py"), path, "--top", "3"],
                   capture_output=True, text=True)
try:
    if json.loads(r.stdout) != want:
        fejl.append("CLI gav et andet resultat end summarize")
except ValueError:
    fejl.append(f"CLI printede ikke JSON (exit {r.returncode}): {r.stdout[:200]} {r.stderr[:200]}")
os.remove(path)
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: logstat virker")
'''

_LOG_HIDDEN = r'''import datetime as dt, json, math, os, random, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    from logstat import summarize
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def safe(f, *a, **k):
    try:
        return f(*a, **k)
    except Exception as e:
        return e
# ---- reference
def _ts(s):
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t.astimezone(dt.timezone.utc) if t.tzinfo else None
def _dur(s):
    try:
        if s.endswith("ms"):
            v = float(s[:-2])
        elif s.endswith("s"):
            v = float(s[:-1]) * 1000
        else:
            return None
    except ValueError:
        return None
    return v if v >= 0 and math.isfinite(v) else None
def _key(m, p):
    p = p.split("?", 1)[0]
    segs = [":id" if x.isdigit() else x for x in p.split("/")]
    p = "/".join(segs)
    if len(p) > 1:
        p = p.rstrip("/") or "/"
    return f"{m} {p}"
def ref(path, start=None, end=None, top=5):
    st = _ts(start) if isinstance(start, str) else start
    en = _ts(end) if isinstance(end, str) else end
    data, skipped = {}, 0
    for line in open(path, encoding="utf-8"):
        f = line.rstrip("\r\n").split(" ")
        if len(f) != 5:
            skipped += 1; continue
        t, d = _ts(f[0]), _dur(f[4])
        okst = f[3].isdigit() and len(f[3]) == 3 and 100 <= int(f[3]) <= 599
        if t is None or d is None or not okst or not f[1].isalpha() or not f[1].isupper() or not f[2].startswith("/"):
            skipped += 1; continue
        if (st and t < st) or (en and t >= en):
            continue
        e = data.setdefault(_key(f[1], f[2]), [[], 0])
        e[0].append(d); e[1] += int(f[3]) >= 500
    eps = {}
    for k, (v, er) in data.items():
        v.sort(); n = len(v)
        eps[k] = {"count": n, "errors": er, "p50": v[math.ceil(0.5 * n) - 1], "p95": v[math.ceil(0.95 * n) - 1], "max": v[-1]}
    slow = sorted(eps, key=lambda k: (-eps[k]["p95"], k))[:top]
    return {"total": sum(e["count"] for e in eps.values()), "skipped": skipped, "endpoints": eps, "slowest": slow}
# ---- test data
tmp = tempfile.mkdtemp()
def write(name, lines):
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    return p
edge = [
    "2026-03-01T10:00:00Z GET /a/1/b/22 200 10ms",
    "2026-03-01T10:00:00Z GET /a/007/b/x 200 20ms",
    "2026-03-01T10:00:00Z GET /a/v2/ 200 30ms",
    "2026-03-01T10:00:00Z GET /a/v2 503 0.25s",
    "2026-03-01T10:00:00Z GET /?q=1 200 1ms",
    "2026-03-01T10:00:00Z get /a 200 1ms",
    "2026-03-01T10:00:00Z GET a 200 1ms",
    "2026-03-01T10:00:00Z GET /a 99 1ms",
    "2026-03-01T10:00:00Z GET /a 600 1ms",
    "2026-03-01T10:00:00Z GET /a 2000 1ms",
    "2026-03-01T10:00:00Z GET /a 200 -3ms",
    "2026-03-01T10:00:00Z GET /a 200 3",
    "2026-03-01T10:00:00Z GET /a 200 nanms",
    "2026-03-01T10:00:00 GET /a 200 1ms",
    "2026-13-01T10:00:00Z GET /a 200 1ms",
    "2026-03-01T10:00:00Z  GET /a 200 1ms",
    "2026-03-01T10:00:00Z GET /a 200 1ms extra",
    "",
    "2026-03-01T11:00:00+01:00 PUT /b 500 1ms",
    "2026-03-01T09:59:59.999-00:00 PUT /b 200 4ms",
    "2026-03-01T10:00:01.5+00:00 PUT /b 200 2.5ms",
]
pe = write("edge.log", edge)
check(safe(summarize, pe) == ref(pe))
r1, r2 = safe(summarize, pe), ref(pe)
check(isinstance(r1, dict) and r1.get("skipped") == r2["skipped"])
check(isinstance(r1, dict) and set(r1.get("endpoints", {})) == set(r2["endpoints"]))
win = [("2026-03-01T10:00:00Z", "2026-03-01T10:00:01Z"), ("2026-03-01T11:00:00+01:00", None),
       (None, "2026-03-01T10:00:00Z"), (dt.datetime(2026, 3, 1, 10, 0, 1, tzinfo=dt.timezone.utc), None)]
for s, e in win:
    check(safe(summarize, pe, start=s, end=e) == ref(pe, s, e))
# ties in slowest
tie = write("tie.log", [f"2026-03-01T10:00:00Z GET /{k} 200 5ms" for k in "dcba"] + ["2026-03-01T10:00:00Z GET /e 200 6ms"])
check(safe(summarize, tie, top=3) == ref(tie, top=3))
check(safe(summarize, tie, top=10) == ref(tie, top=10))
empty = write("empty.log", [])
check(safe(summarize, empty) == {"total": 0, "skipped": 0, "endpoints": {}, "slowest": []})
# random data, several seeds
rnd = random.Random(11)
paths = ["/", "/api/items", "/api/items/{n}", "/api/users/{n}/orders", "/api/users/{n}/orders/{n}", "/health", "/v2/x/"]
def rline():
    t = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=rnd.randint(0, 86400), microseconds=rnd.randint(0, 999999))
    tz = dt.timezone(dt.timedelta(hours=rnd.choice([-5, 0, 1, 2])))
    ts = t.astimezone(tz).isoformat() if rnd.random() < 0.8 else t.strftime("%Y-%m-%dT%H:%M:%SZ")
    p = rnd.choice(paths).replace("{n}", str(rnd.randint(1, 999)))
    if rnd.random() < 0.2:
        p += "?page=" + str(rnd.randint(1, 5))
    d = f"{rnd.randint(1, 3000)}ms" if rnd.random() < 0.8 else f"{rnd.randint(1, 50) / 2}s"
    ln = f"{ts} {rnd.choice(['GET', 'GET', 'POST', 'DELETE'])} {p} {rnd.choice([200, 200, 201, 404, 500, 503])} {d}"
    if rnd.random() < 0.03:
        ln = rnd.choice([ln[:-3], ln + " x", "garbage", ln.replace(" ", "  ", 1)])
    return ln
for i in range(4):
    pr = write(f"r{i}.log", [rline() for _ in range(3000)])
    check(safe(summarize, pr, top=4) == ref(pr, top=4))
    check(safe(summarize, pr, start="2026-03-01T06:00:00+00:00", end="2026-03-01T18:00:00+02:00") ==
          ref(pr, "2026-03-01T06:00:00+00:00", "2026-03-01T18:00:00+02:00"))
# CLI
pr = write("cli.log", [rline() for _ in range(500)])
r = subprocess.run([sys.executable, os.path.join("tools", "logstat.py"), pr, "--from", "2026-03-01T03:00:00Z",
                    "--to", "2026-03-01T20:00:00Z", "--top", "2"], capture_output=True, text=True)
try:
    check(json.loads(r.stdout) == ref(pr, "2026-03-01T03:00:00Z", "2026-03-01T20:00:00Z", 2))
except ValueError:
    check(False)
r = subprocess.run([sys.executable, os.path.join("tools", "logstat.py"), os.path.join(tmp, "findes-ikke.log")],
                   capture_output=True, text=True)
check(r.returncode != 0 and r.stderr.strip() != "" and "Traceback" not in r.stderr)
# speed: 300.000 lines
big = write("big.log", [rline() for _ in range(300000)])
t0 = time.time()
rb = safe(summarize, big, top=5)
el = time.time() - t0
check(rb == ref(big, top=5))
check(el < 12)
check(el < 6)
print(f"HIDDEN {ok}/{tot}")
'''

CASES = [
    {
        "id": "W4", "level": "mellem", "title": "Find fejl på tværs af moduler", "suite": SUITE, "par_steps": 22,
        "seed": {"README.md": "# Shop\n\nLille ordre- og lagersystem (pakken shop/).\n",
                 "shop/__init__.py": "", "shop/money.py": _SHOP_MONEY, "shop/inventory.py": _SHOP_INV,
                 "shop/orders.py": _SHOP_ORDERS, "shop/report.py": _SHOP_REPORT,
                 "tests/test_shop.py": _SHOP_VISIBLE},
        "task": {
            "title": "Ret de meldte fejl i shop-pakken",
            "prompt": """Pakken shop/ (money.py, inventory.py, orders.py, report.py) er et lille ordre- og
lagersystem. Brugerne har meldt disse fejl:
1. En kunde bestilte samme vare på to linjer i én ordre og fik reserveret flere, end der var på lager.
2. Efter at en ordre ved en fejl blev annulleret to gange, viste lageret for mange ledige varer.
3. Ordresummen med rabat er nogle gange 1 øre forkert i forhold til regnskabet.
Find årsagerne og ret dem. Funktionernes docstrings er kontrakten, og koden skal overholde dem alle
(også de dele, ingen har meldt fejl om endnu). Behold de offentlige navne og hvad de returnerer.
Ret ikke testen.""",
            "files": ["shop/money.py", "shop/inventory.py", "shop/orders.py"],
            "test": "python tests\\test_shop.py",
            "done_when": "tests\\test_shop.py printer OK og giver exit 0",
        },
        "hidden": _SHOP_HIDDEN,
    },
    {
        "id": "W5", "level": "svær", "title": "Udvid en skabelonmotor", "suite": SUITE, "par_steps": 25,
        "seed": {"README.md": "# Skabeloner\n\nLille skabelonmotor i tools/tpl.py.\n",
                 "tools/tpl.py": _TPL_SRC, "tests/test_tpl_basic.py": _TPL_BASIC, "tests/test_tpl.py": _TPL_VISIBLE},
        "task": {
            "title": "Skabelonmotor: filtre, if/for, escaping og fejl med linjenummer",
            "prompt": """Udvid tools/tpl.py (kun standardbiblioteket). render(tekst, data) skal stadig virke som
nu for simple {{ navn }}, og tests\\test_tpl_basic.py skal blive ved med at bestå. Nyt:
- Opslag: {{ a.b.c }} slår op trin for trin: dict-nøgle, ellers attribut, ellers listeindeks når
  delen er et heltal. Mangler et trin, eller er værdien None, bliver resultatet tom tekst.
- Filtre efter |, også i kæde ({{ x|lower|title }}): upper, lower, title, length,
  default:"tekst" (bruges når værdien er falsk eller mangler), join:"skilletegn", safe.
  Et ukendt filter giver TemplateError.
- Al output fra {{ }} HTML-escapes (& < > " ' som html.escape(quote=True)), medmindre det sidste
  filter er safe.
- {% if udtryk %} ... {% elif udtryk %} ... {% else %} ... {% endif %}. Udtryk er et opslag, evt.
  med not foran. Sandhed som i Python.
- {% for x in udtryk %} ... {% endfor %}, kan indlejres. Inde i løkken findes loop.index
  (1, 2, ...), loop.first og loop.last. Løkkevariablen findes kun inde i løkken. For en dict
  løbes nøglerne igennem.
- {# kommentar #} fjernes, også over flere linjer. Mellemrum inde i tags er valgfrit.
- Fejl giver TemplateError, og beskeden indeholder "linje N" (1-baseret) for det tag, der er
  galt: ukendt tag, endif/endfor/else/elif uden åbning, to else i samme if, en løkke eller if
  der aldrig lukkes (linjen for åbningen), forkert for-syntaks og {{ uden }}.
Tekst uden for tags kopieres uændret. Ret ikke testene.""",
            "files": ["tools/tpl.py"],
            "test": "python tests\\test_tpl.py",
            "done_when": "tests\\test_tpl.py printer OK og giver exit 0",
        },
        "hidden": _TPL_HIDDEN,
    },
    {
        "id": "W6", "level": "svær", "title": "Hurtig og præcis logstatistik", "suite": SUITE, "par_steps": 22,
        "seed": {"README.md": "# Logstat\n\nStatistik over webserverens adgangslog.\n",
                 "tests/test_logstat.py": _LOG_VISIBLE},
        "task": {
            "title": "Logstatistik pr. endpoint med percentiler og tidsvindue",
            "prompt": """Lav tools/logstat.py (kun standardbiblioteket).
Hver linje i loggen har præcis 5 felter adskilt af ét mellemrum:
  tidspunkt metode sti status varighed
fx `2026-03-01T12:00:00.123+01:00 GET /api/items/42?full=1 200 123ms`.
- tidspunkt: ISO-8601 med tidszone (+hh:mm, -hh:mm eller Z). Uden tidszone er linjen ugyldig.
- metode: kun store bogstaver. sti: begynder med /.
- status: et heltal fra 100 til 599 med præcis 3 cifre.
- varighed: tal med enheden ms eller s (fx 123ms, 1.5s), ikke negativt. Gemmes i millisekunder.
Ugyldige linjer (også tomme linjer og linjer med for mange/få felter) springes over og tælles.

summarize(path, start=None, end=None, top=5) -> dict med:
- "total": antal gyldige linjer i tidsvinduet.
- "skipped": antal ugyldige linjer i hele filen (uanset tidsvindue).
- "endpoints": {nøgle: {"count", "errors", "p50", "p95", "max"}} for linjerne i vinduet.
  Nøgle = "METODE sti", hvor stien er uden ?query, hver del der kun består af cifre er
  erstattet af :id, og en afsluttende / er fjernet (men "/" forbliver "/").
  errors = antal med status >= 500. p50/p95 = nearest-rank percentil af varighederne
  (sortér, tag element nr. ceil(p/100 * n), 1-baseret). max = største varighed. Alle tre som float.
- "slowest": de top nøgler med størst p95, ved lighed sorteret efter nøglen alfabetisk.
start/end er ISO-tekst eller datetime med tidszone; start er med, end er ikke med; der
sammenlignes i UTC. Uden start/end er hele filen med.
Kommandolinje: `python tools/logstat.py FIL [--from ISO] [--to ISO] [--top N]` printer
resultatet som JSON. Findes filen ikke: kort fejl på stderr (ingen traceback) og exit 1.
Den skal kunne klare 300.000 linjer på få sekunder.""",
            "files": ["tools/logstat.py"],
            "test": "python tests\\test_logstat.py",
            "done_when": "tests\\test_logstat.py printer OK og giver exit 0",
        },
        "hidden": _LOG_HIDDEN,
    },
]
