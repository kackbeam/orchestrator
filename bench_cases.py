"""Faste testopgaver til modeltesten (bench.py).

PLANNER_CASES: opdigtede projektmål, som planlægger-modellen skal planlægge første milepæl for.
WORKER_CASES: små kodeopgaver med en synlig test (workeren ser og kører den) og en skjult
test (kun bench.py kører den bagefter; den fanger løsninger, der kun passer til den synlige test).

Ændr ikke en opgave, når der først er resultater for den: så kan de ikke sammenlignes. Lav
hellere en ny med et nyt id.
"""

# ---------------------------------------------------------------- planlægger
PLANNER_CASES = [
    {
        "id": "P1", "level": "let", "title": "Kassebog fra bank-CSV",
        "goal": """Et Python-kommandolinjeværktøj, der læser CSV-udtræk fra min bank og laver en
månedsrapport over mit forbrug.

- Bankens CSV er semikolon-separeret, UTF-8 med BOM, datoer som dd-mm-åååå og beløb med
  dansk decimalkomma og punktum som tusindtalsskilletegn (fx "-1.234,50").
- Hver postering skal have en kategori ud fra en regelfil (tekst-mønster -> kategori), fx
  "NETTO" -> Dagligvarer. Ukendte posteringer havner i "Andet".
- Rapporten viser forbrug pr. kategori pr. måned i terminalen og skrives også som en simpel
  HTML-fil uden eksterne afhængigheder.
- Kun Python-standardbiblioteket. Skal kunne testes med opdigtede eksempeldata.""",
        "files": ["mål.md"],
        "must": [r"semikolon|;", r"komma|decimal|1\.234", r"kategori|regel", r"eksempel|testdata|fixture|opdigt",
                 r"html", r"bom|utf-8"],
    },
    {
        "id": "P2", "level": "mellem", "title": "Hundevægt-webapp",
        "goal": """En lille webapp til at registrere mine hundes vægt over tid, som kører på min
egen pc og kan bruges fra telefonen på hjemmenettet.

- Server i ren Python (http.server, ingen Flask/Django), data i SQLite.
- Flere hunde; for hver hund: navn og en liste af målinger (dato, vægt i kg med én decimal).
- JSON-API til at oprette hund, tilføje måling, slette måling og hente målinger.
- En HTML-side (ingen CDN, alt i ren JavaScript) med formular og en simpel graf over vægten.
- Afvis ugyldige input (negativ vægt, dato i fremtiden, ukendt hund) med en tydelig fejl.
- Tests skal starte serveren på en ledig port og kalde API'et rigtigt.""",
        "files": ["mål.md"],
        "must": [r"sqlite", r"api|endpoint", r"port", r"html|side", r"graf|chart|canvas|svg",
                 r"ugyldig|valider|fejl"],
    },
    {
        "id": "P3", "level": "svær", "title": "Akvarie-sensor (ESP32 + PC-logger)",
        "goal": """Overvågning af mit akvarium med en ESP32-C3, en DS18B20 temperatursensor og en
analog pH-sonde, plus et logger-program på pc'en.

- Firmware (PlatformIO, Arduino-framework) læser temperatur hvert 10. sekund og pH (ADC,
  gennemsnit af 16 målinger, kalibrering med to punkter pH 4,0 og 7,0 gemt i flash).
- Hver måling sendes som én JSON-linje over UDP til pc'en og printes også på USB-serial.
- Pc-loggeren (Python) modtager UDP, validerer hver linje mod et fast dataformat, gemmer i
  CSV pr. døgn og giver alarm (lyd + linje i terminalen), hvis temperaturen er uden for
  24-28 °C eller pH uden for 6,5-7,5 i mere end 5 minutter.
- Jeg har hardwaren, men den er ikke tilsluttet pc'en, mens der udvikles: alt skal kunne
  udvikles og testes uden hardware (firmwaren skal i det mindste kunne bygges).
- Dataformatet skal være dokumenteret og versioneret.""",
        "files": ["mål.md"],
        "must": [r"dataformat|skema|schema|format", r"simul|replay|afspil|optag|falsk.*udp|testdata",
                 r"udp", r"valid", r"platformio|pio|firmware|byg|compile", r"alarm",
                 r"kalibr"],
    },
]

# ---------------------------------------------------------------- worker
_ROMAN_VISIBLE = r'''"""Synlig test for tools/roman.py. Exit 0 = bestået."""
import os, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
fejl = []
try:
    import roman
except Exception as e:
    print("FEJL: kan ikke importere tools/roman.py:", e); sys.exit(1)
for n, s in [(1, "I"), (4, "IV"), (9, "IX"), (14, "XIV"), (40, "XL"), (90, "XC"), (400, "CD"),
             (1994, "MCMXCIV"), (2024, "MMXXIV"), (3999, "MMMCMXCIX")]:
    if roman.to_roman(n) != s:
        fejl.append(f"to_roman({n}) gav {roman.to_roman(n)!r}, forventet {s!r}")
    if roman.from_roman(s) != n:
        fejl.append(f"from_roman({s!r}) gav {roman.from_roman(s)!r}, forventet {n}")
for bad in [0, 4000, -5]:
    try:
        roman.to_roman(bad); fejl.append(f"to_roman({bad}) skulle give ValueError")
    except ValueError:
        pass
for bad in ["IIII", "ABC", ""]:
    try:
        roman.from_roman(bad); fejl.append(f"from_roman({bad!r}) skulle give ValueError")
    except ValueError:
        pass
here = os.path.dirname(os.path.abspath(__file__))
cli = os.path.join(here, "..", "tools", "roman.py")
for arg, want in [("1994", "MCMXCIV"), ("MCMXCIV", "1994")]:
    r = subprocess.run([sys.executable, cli, arg], capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != want:
        fejl.append(f"CLI '{arg}' gav {r.stdout.strip()!r} (exit {r.returncode}), forventet {want!r}")
if fejl:
    print("\n".join(fejl[:15])); sys.exit(1)
print("OK: romertal virker")
'''

_ROMAN_HIDDEN = r'''import os, subprocess, sys
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    import roman
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def safe(f, *a):
    try:
        return f(*a)
    except Exception as e:
        return e
good = all(safe(roman.from_roman, safe(roman.to_roman, n)) == n for n in range(1, 4000))
check(good)
check(safe(roman.to_roman, 3888) == "MMMDCCCLXXXVIII")
check(safe(roman.from_roman, "mcmxciv") == 1994)                       # små bogstaver er tilladt
for bad in ["VX", "IC", "IL", "XM", "VV", "LL", "DD", "MMMM", "IXI", "XIIII", "IIV", "CMM", " X", "X1"]:
    check(isinstance(safe(roman.from_roman, bad), ValueError))
for bad in [3.5, "12", None, True]:
    check(isinstance(safe(roman.to_roman, bad), (ValueError, TypeError)))
r = subprocess.run([sys.executable, os.path.join("tools", "roman.py"), "XLII"], capture_output=True, text=True)
check(r.stdout.strip() == "42")
r = subprocess.run([sys.executable, os.path.join("tools", "roman.py"), "IIII"], capture_output=True, text=True)
check(r.returncode != 0)
print(f"HIDDEN {ok}/{tot}")
'''

_KASSE_SRC = r'''"""Kassebog: læs bankens CSV og summer forbrug pr. måned."""
import csv, datetime, io, sys


def parse_amount(s):
    """Dansk beløb som tekst ("-1.234,50") -> float."""
    return float(s.replace(",", "."))


def parse_date(s):
    """dd-mm-åååå -> datetime.date"""
    return datetime.datetime.strptime(s, "%d-%m-%Y").date()


def read_rows(text):
    """CSV-tekst (semikolon, kolonner: Dato;Tekst;Beløb) -> liste af (dato, tekst, beløb)."""
    rows = []
    for r in csv.DictReader(io.StringIO(text), delimiter=";"):
        rows.append((parse_date(r["Dato"]), r["Tekst"], parse_amount(r["Beløb"])))
    return rows


def month_totals(rows):
    """{"åååå-mm": sum af beløb (afrundet til 2 decimaler)}"""
    out = {}
    for d, _, amount in rows:
        key = d.strftime("%m-%d")
        out[key] = out.get(key, 0) + amount
    return {k: round(v, 2) for k, v in out.items()}


if __name__ == "__main__":
    text = open(sys.argv[1], encoding="utf-8-sig").read()
    for k, v in sorted(month_totals(read_rows(text)).items()):
        print(f"{k}: {v:.2f}")
'''

_KASSE_VISIBLE = r'''"""Synlig test for tools/kassebog.py. Exit 0 = bestået."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import kassebog as k
fejl = []
for s, want in [("12,50", 12.5), ("-1.234,50", -1234.5), ("1.000.000,00", 1000000.0)]:
    try:
        got = k.parse_amount(s)
    except Exception as e:
        got = e
    if got != want:
        fejl.append(f"parse_amount({s!r}) gav {got!r}, forventet {want}")
csv_text = "Dato;Tekst;Beløb\n03-01-2026;NETTO;-1.200,25\n28-01-2026;LØN;25.000,00\n02-02-2026;SHELL;-450,00\n"
try:
    t = k.month_totals(k.read_rows(csv_text))
except Exception as e:
    t = {"fejl": repr(e)}
want = {"2026-01": 23799.75, "2026-02": -450.0}
if t != want:
    fejl.append(f"month_totals gav {t!r}, forventet {want!r}")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: kassebog virker")
'''

_KASSE_HIDDEN = r'''import os, sys
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    import kassebog as k
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def safe(f, *a):
    try:
        return f(*a)
    except Exception as e:
        return e
check(safe(k.parse_amount, "0,10") == 0.1)
check(safe(k.parse_amount, "-0,99") == -0.99)
check(safe(k.parse_amount, "2.500") == 2500)          # uden decimaler
check(safe(k.parse_amount, " 7,25 ") == 7.25)         # mellemrum omkring
rows = "Dato;Tekst;Beløb\n31-01-2026;A;-0,10\n01-02-2026;B;-0,20\n" + "15-03-2026;C;0,10\n" * 3
t = safe(lambda: k.month_totals(k.read_rows(rows)))
check(isinstance(t, dict) and t.get("2026-01") == -0.1 and t.get("2026-02") == -0.2)
check(isinstance(t, dict) and t.get("2026-03") == 0.3)       # 0,10 tre gange = 0.30 præcis
rows2 = "﻿Dato;Tekst;Beløb\n01-12-2025;X;1,00\n01-12-2026;Y;2,00\n"
t2 = safe(lambda: k.month_totals(k.read_rows(rows2)))
check(isinstance(t2, dict) and t2.get("2025-12") == 1.0 and t2.get("2026-12") == 2.0)   # BOM + årstal
print(f"HIDDEN {ok}/{tot}")
'''

_FRAMES_VISIBLE = r'''"""Synlig test for tools/frames.py. Exit 0 = bestået."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
try:
    import frames
except Exception as e:
    print("FEJL: kan ikke importere tools/frames.py:", e); sys.exit(1)

def make(ctrl, cmd, payload):
    body = bytes([0x53, 0x59, ctrl, cmd]) + len(payload).to_bytes(2, "big") + payload
    return body + bytes([sum(body) & 0xFF, 0x54, 0x43])

fejl = []
a, b = make(0x80, 0x01, b"\x01"), make(0x85, 0x02, b"\x10\x20\x30")
p = frames.FrameParser()
got = p.feed(a + b)
want = [(0x80, 0x01, b"\x01"), (0x85, 0x02, b"\x10\x20\x30")]
if [(f.ctrl, f.cmd, f.payload) for f in got] != want:
    fejl.append(f"to rammer i træk gav {got!r}")
p = frames.FrameParser()
got = p.feed(b"\x00\xff" + a)
if [(f.ctrl, f.cmd, f.payload) for f in got] != [want[0]]:
    fejl.append(f"skrald før rammen gav {got!r}")
p = frames.FrameParser()
got = p.feed(a[:5]) + p.feed(a[5:])
if [(f.ctrl, f.cmd, f.payload) for f in got] != [want[0]]:
    fejl.append(f"ramme delt i to kald gav {got!r}")
bad = bytearray(a); bad[-3] ^= 0xFF
p = frames.FrameParser()
got = p.feed(bytes(bad) + b)
if [(f.ctrl, f.cmd, f.payload) for f in got] != [want[1]]:
    fejl.append(f"forkert checksum skulle springes over, gav {got!r}")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: rammeparser virker")
'''

_FRAMES_HIDDEN = r'''import os, random, sys
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    import frames
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def make(ctrl, cmd, payload):
    body = bytes([0x53, 0x59, ctrl, cmd]) + len(payload).to_bytes(2, "big") + payload
    return body + bytes([sum(body) & 0xFF, 0x54, 0x43])
def run(chunks):
    try:
        p = frames.FrameParser(); out = []
        for c in chunks:
            out += p.feed(c)
        return [(f.ctrl, f.cmd, f.payload) for f in out]
    except Exception as e:
        return e
fs = [make(0x80, 1, b""), make(0x81, 2, b"SY\x00\x02"), make(0x82, 3, bytes(range(200))), make(0x83, 4, b"TC")]
want = [(0x80, 1, b""), (0x81, 2, b"SY\x00\x02"), (0x82, 3, bytes(range(200))), (0x83, 4, b"TC")]
data = b"".join(fs)
check(run([data]) == want)
check(run([bytes([x]) for x in data]) == want)                         # én byte ad gangen
random.seed(7)
cuts = sorted(random.sample(range(1, len(data)), 12))
check(run([data[i:j] for i, j in zip([0] + cuts, cuts + [len(data)])]) == want)
check(run([b"SY\x80" + fs[0]]) == [want[0]])                          # falsk start lige før
check(run([b"S" + fs[1] + b"Y" + fs[3]]) == [want[1], want[3]])
bad_tail = bytearray(fs[0]); bad_tail[-1] = 0
check(run([bytes(bad_tail) + fs[3]]) == [want[3]])                     # forkert hale
big = bytes([0x53, 0x59, 0x80, 1, 0xFF, 0xFF]) + b"\x00" * 10
check(run([big + fs[0]]) == [want[0]])                                 # urimelig længde (> 1024) afvises
check(run([b"\x00" * 5000 + fs[2]]) == [want[2]])
p = frames.FrameParser()
try:
    p.feed(b"\x00" * 100000)
    left = len(getattr(p, "buf", getattr(p, "_buf", b"")))
except Exception:
    left = 10 ** 9
check(left < 4096)                                                      # bufferen vokser ikke uden grænse
print(f"HIDDEN {ok}/{tot}")
'''

_FAKTURA_VISIBLE = r'''"""Synlig test for tools/faktura.py. Exit 0 = bestået."""
import json, os, subprocess, sys, tempfile
TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
sys.path.insert(0, TOOLS)
try:
    import faktura as f
except Exception as e:
    print("FEJL: kan ikke importere tools/faktura.py:", e); sys.exit(1)

def vis(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as e:
        return e

fejl = []
r = vis(f.beregn_linje, 2, 1250)
if r != {"net_ore": 2500, "moms_ore": 625, "total_ore": 3125}:
    fejl.append(f"beregn_linje(2, 1250) gav {r!r}")
r = vis(f.beregn_linje, 3, 1000, 25, 10)
if r != {"net_ore": 2700, "moms_ore": 675, "total_ore": 3375}:
    fejl.append(f"beregn_linje(3, 1000, 25, 10) gav {r!r}")
r = vis(f.beregn_linje, 1, 100, 25, 101)
if not isinstance(r, ValueError):
    fejl.append(f"rabat_pct=101 skulle give ValueError, gav {r!r}")
s = vis(f.summer, [{"net_ore": 2500, "moms_ore": 625, "total_ore": 3125},
                   {"net_ore": 2700, "moms_ore": 675, "total_ore": 3375}])
if s != {"net_ore": 5200, "moms_ore": 1300, "total_ore": 6500}:
    fejl.append(f"summer gav {s!r}")
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, "linjer.json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump([{"antal": 2, "enhedspris_ore": 1250}], fh)
    cp = subprocess.run([sys.executable, os.path.join(TOOLS, "faktura.py"), p],
                        capture_output=True, text=True)
    if cp.returncode != 0 or cp.stdout.strip() != "net_ore=2500 moms_ore=625 total_ore=3125":
        fejl.append(f"CLI gav exit {cp.returncode}: {cp.stdout!r} {cp.stderr!r}")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: faktura virker")
'''

_FAKTURA_HIDDEN = r'''import json, os, subprocess, sys, tempfile
from decimal import Decimal, ROUND_HALF_UP
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    import faktura as f
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as e:
        return e
def err(fn, *a, **k):
    return isinstance(safe(fn, *a, **k), (ValueError, TypeError))
def ref(antal, pris, moms=25, rabat=0):
    b = Decimal(antal) * Decimal(pris)
    r = (b * Decimal(rabat) / Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    n = b - r
    m = (n * Decimal(moms) / Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return {"net_ore": int(n), "moms_ore": int(m), "total_ore": int(n + m)}
# halve øre rundes OP (ikke banker's rounding)
check(safe(f.beregn_linje, 1, 1, 25, 50) == {"net_ore": 0, "moms_ore": 0, "total_ore": 0})
check(safe(f.beregn_linje, 1, 2, 25) == {"net_ore": 2, "moms_ore": 1, "total_ore": 3})
for args in [(3, 333, 25, 0), (1, 1000, 25, 100), (0, 1000), (2, 100, 0, 0),
             (7, 999, 12, 33), (123456, 7890123, 25, 7), (999, 999999, 7, 3)]:
    check(safe(f.beregn_linje, *args) == ref(*args))
for args in [(-1, 100), (1, -1), (1, 100, -1, 0), (1, 100, 101, 0), (1, 100, 25, -1),
             (1, 100, 25, 101), (True, 100), (1, True), (1, 100, True), (1, 100, 25, True),
             (1.0, 100), ("1", 100), (None, 100), (1, 100, 25.0), (1, 100, 25, "0")]:
    check(err(f.beregn_linje, *args))
check(safe(f.summer, []) == {"net_ore": 0, "moms_ore": 0, "total_ore": 0})
check(safe(f.summer, [{"net_ore": 1, "moms_ore": 2, "total_ore": 3, "ekstra": 99},
                      {"net_ore": 10, "moms_ore": 20, "total_ore": 30}])
      == {"net_ore": 11, "moms_ore": 22, "total_ore": 33})
for bad in [[{"net_ore": 1, "moms_ore": 2}], [{"net_ore": True, "moms_ore": 2, "total_ore": 3}],
            ["x"], [1], {"net_ore": 1, "moms_ore": 2, "total_ore": 3}, None]:
    check(err(f.summer, bad))
def cli(args, payload=None, raw=None):
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "f.json")
        if raw is not None or payload is not None:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(raw if raw is not None else json.dumps(payload, ensure_ascii=False))
        r = subprocess.run([sys.executable, "tools/faktura.py"] + (args if args is not None else [p]),
                           capture_output=True, text=True)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
code, out, errt = cli(None, [{"antal": 3, "enhedspris_ore": 1000, "rabat_pct": 10},
                             {"antal": 1, "enhedspris_ore": 2}])
check(code == 0 and out == "net_ore=2702 moms_ore=676 total_ore=3378")
code, out, errt = cli(None, [], )
check(code == 0 and out == "net_ore=0 moms_ore=0 total_ore=0")
code, out, errt = cli(None, raw="{ikke json")
check(code == 1 and out == "" and bool(errt) and "Traceback" not in errt)
code, out, errt = cli(None, [{"antal": "2", "enhedspris_ore": 100}])
check(code == 1 and bool(errt) and "Traceback" not in errt)
code, out, errt = cli([], payload=None)
check(code == 1 and bool(errt) and "Traceback" not in errt)
print(f"HIDDEN {ok}/{tot}")
'''

_GRAF_VISIBLE = r'''"""Synlig test for tools/graf.py. Exit 0 = bestået."""
import os, sys
TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
sys.path.insert(0, TOOLS)
try:
    import graf
except Exception as e:
    print("FEJL: kan ikke importere tools/graf.py:", e); sys.exit(1)

def vis(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        return e

fejl = []
k = [("A", "B", 1), ("B", "D", 1), ("A", "C", 1), ("C", "D", 1)]
if vis(graf.korteste_vej, k, "A", "D") != ["A", "B", "D"]:
    fejl.append(f"korteste_vej valgte ikke den leksikografisk mindste vej: {vis(graf.korteste_vej, k, 'A', 'D')!r}")
if vis(graf.korteste_vej, k, "D", "A") is not None:
    fejl.append("der findes ingen vej fra D til A")
if vis(graf.korteste_vej, k, "A", "A") != ["A"]:
    fejl.append("start == mål skal give [start]")
d = vis(graf.alle_afstande, k, "A")
if d != {"A": 0, "B": 1, "C": 1, "D": 2}:
    fejl.append(f"alle_afstande gav {d!r}")
if not isinstance(vis(graf.korteste_vej, [("A", "B", 0)], "A", "B"), (ValueError, TypeError)):
    fejl.append("vaegt 0 skulle give en fejl")
if fejl:
    print("\n".join(fejl)); sys.exit(1)
print("OK: graf virker")
'''

_GRAF_HIDDEN = r'''import os, random, sys, time
sys.path.insert(0, os.path.join(os.getcwd(), "tools"))
ok = tot = 0
def check(cond):
    global ok, tot
    tot += 1; ok += bool(cond)
try:
    import graf
except Exception:
    print("HIDDEN 0/1"); sys.exit(0)
def safe(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        return e
def err(fn, *a):
    return isinstance(safe(fn, *a), (ValueError, TypeError))
# leksikografisk rækkefølge som Python-strenge ("A10" < "A2")
k = [("A", "A2", 1), ("A2", "Z", 1), ("A", "A10", 1), ("A10", "Z", 1), ("A", "B", 3), ("B", "Z", 1)]
check(safe(graf.korteste_vej, k, "A", "Z") == ["A", "A10", "Z"])
# lige korte veje med forskelligt antal led
k2 = [("A", "Z", 2), ("Z", "D", 2), ("A", "B", 1), ("B", "C", 1), ("C", "D", 2)]
check(safe(graf.korteste_vej, k2, "A", "D") == ["A", "B", "C", "D"])
# rettet graf: omvendt vej findes ikke
check(safe(graf.korteste_vej, [("A", "B", 1)], "B", "A") is None)
# parallelle kanter, selv-løkke og gentagne knuder
kp = [("A", "B", 5), ("A", "B", 2), ("A", "A", 1), ("B", "C", 1)]
check(safe(graf.korteste_vej, kp, "A", "C") == ["A", "B", "C"])
check(safe(graf.alle_afstande, kp, "A") == {"A": 0, "B": 2, "C": 3})
check(safe(graf.korteste_vej, kp, "A", "A") == ["A"])
# tom graf og start == mål uden kanter
check(safe(graf.korteste_vej, [], "X", "X") == ["X"])
check(safe(graf.korteste_vej, [], "X", "Y") is None)
check(safe(graf.alle_afstande, [], "X") == {"X": 0})
# ude af stand til at nås
check(safe(graf.alle_afstande, [("A", "B", 1), ("C", "D", 2)], "A") == {"A": 0, "B": 1})
# store vægte (ikke 64-bit overflow)
check(safe(graf.alle_afstande, [("A", "B", 10**18), ("B", "C", 10**18)], "A")
      == {"A": 0, "B": 10**18, "C": 2 * 10**18})
# ugyldige kanter og knuder
for bad in [[("A", "B", 0)], [("A", "B", -1)], [("A", "B", 1.5)], [("A", "B", True)],
            [("A", "B", "1")], [("A", "B")], [("A", "B", 1, 2)], [("", "B", 1)],
            [(1, "B", 1)], [("A", "", 1)]]:
    check(err(graf.korteste_vej, bad, "A", "B"))
check(err(graf.korteste_vej, [("A", "B", 1)], "", "B"))
check(err(graf.korteste_vej, [("A", "B", 1)], "A", 2))
check(err(graf.alle_afstande, [("A", "B", 1)], None))
# tilfældig graf: afstande mod uafhængig Bellman-Ford
random.seed(11)
nodes = [f"X{i}" for i in range(25)]
edges = []
for _ in range(80):
    u, v = random.sample(nodes, 2)
    edges.append((u, v, random.randint(1, 9)))
dist = {"X0": 0}
for _ in range(len(nodes)):
    changed = False
    for u, v, w in edges:
        if u in dist and (v not in dist or dist[u] + w < dist[v]):
            dist[v] = dist[u] + w; changed = True
    if not changed:
        break
got = safe(graf.alle_afstande, edges, "X0")
check(isinstance(got, dict) and got == dist)
p = safe(graf.korteste_vej, edges, "X0", "X24")
if "X24" in dist:
    okp = isinstance(p, list) and p and p[0] == "X0" and p[-1] == "X24"
    if okp:
        wmap = {}
        for u, v, w in edges:
            wmap[(u, v)] = min(w, wmap.get((u, v), w))
        tot_w = 0
        for a, b in zip(p, p[1:]):
            if (a, b) not in wmap:
                okp = False; break
            tot_w += wmap[(a, b)]
        okp = okp and len(p) == len(set(p)) and tot_w == dist["X24"]
    check(okp)
else:
    check(p is None)
# stor kæde: ingen rekursion og rimelig tid
n = 2000
chain = [(f"N{i}", f"N{i + 1}", 1) for i in range(n - 1)]
t0 = time.monotonic()
p = safe(graf.korteste_vej, chain, "N0", f"N{n - 1}")
dt = time.monotonic() - t0
check(isinstance(p, list) and len(p) == n and p[0] == "N0" and p[-1] == f"N{n - 1}" and dt < 8.0)
d = safe(graf.alle_afstande, chain, "N0")
check(isinstance(d, dict) and d.get(f"N{n - 1}") == n - 1)
print(f"HIDDEN {ok}/{tot}")
'''

WORKER_CASES = [
    {
        "id": "W1", "level": "let", "title": "Romertal med CLI",
        "seed": {"README.md": "# Romertal\n\nLille værktøj til romertal.\n",
                 "tests/test_roman.py": _ROMAN_VISIBLE},
        "task": {
            "title": "Romertal: to_roman/from_roman + kommandolinje",
            "prompt": """Lav tools/roman.py (kun Python-standardbiblioteket) med:
- to_roman(n): heltal 1-3999 -> romertal med store bogstaver (fx 1994 -> "MCMXCIV").
  Andre værdier (0, 4000, negative, ikke-heltal, bool, tekst) giver ValueError eller TypeError.
- from_roman(s): romertal -> heltal. Accepter store og små bogstaver. Kun korrekt
  skrevne romertal i standardform er gyldige (fx er "IIII", "VX", "IC", "MMMM" og "" ugyldige);
  alt ugyldigt giver ValueError.
- Kommandolinje: `python tools/roman.py 1994` printer MCMXCIV, og
  `python tools/roman.py MCMXCIV` printer 1994. Ugyldigt input: kort fejl på stderr og exit 1.""",
            "files": ["tools/roman.py"],
            "test": "python tests\\test_roman.py",
            "done_when": "tests\\test_roman.py printer OK og giver exit 0",
        },
        "hidden": _ROMAN_HIDDEN,
    },
    {
        "id": "W2", "level": "mellem", "title": "Ret fejl i kassebog",
        "seed": {"README.md": "# Kassebog\n\nSummerer bankens CSV pr. måned.\n",
                 "tools/kassebog.py": _KASSE_SRC, "tests/test_kassebog.py": _KASSE_VISIBLE},
        "task": {
            "title": "Ret fejlene i tools/kassebog.py",
            "prompt": """tools/kassebog.py summerer en banks CSV-udtræk pr. måned, men har fejl, så
tests\\test_kassebog.py fejler. Ret fejlene i tools/kassebog.py, uden at ændre funktionernes navne
eller hvad de returnerer:
- parse_amount skal forstå danske beløb: punktum er tusindtalsskilletegn og komma er
  decimaltegn ("-1.234,50" -> -1234.5, "2.500" -> 2500.0). Mellemrum omkring tallet ignoreres.
- month_totals skal gruppere pr. kalendermåned med nøgler som "2026-01" og summere uden
  afrundingsfejl (brug decimal.Decimal til at summere; returner float afrundet til 2 decimaler).
- read_rows skal tåle en UTF-8 BOM forrest i teksten.
Ret ikke testen.""",
            "files": ["tools/kassebog.py"],
            "test": "python tests\\test_kassebog.py",
            "done_when": "tests\\test_kassebog.py printer OK og giver exit 0",
        },
        "hidden": _KASSE_HIDDEN,
    },
    {
        "id": "W3", "level": "svær", "title": "Binær rammeparser",
        "seed": {"README.md": "# Sensorprotokol\n\nParser for sensorens serielle protokol.\n",
                 "tests/test_frames.py": _FRAMES_VISIBLE},
        "task": {
            "title": "Rammeparser til sensorens serielle protokol",
            "prompt": """Lav tools/frames.py (kun standardbiblioteket) med en strømparser for denne
binære protokol. En ramme er:
  0x53 0x59 | ctrl (1 byte) | cmd (1 byte) | længde (2 byte, big-endian) | payload (længde bytes)
  | checksum (1 byte) | 0x54 0x43
checksum = summen af alle bytes fra og med 0x53 til og med sidste payload-byte, & 0xFF.

API:
- en dataclass/klasse Frame med felterne ctrl, cmd, payload (bytes).
- class FrameParser med metoden feed(data: bytes) -> list[Frame]. Data kan komme i vilkårlige
  stykker (også én byte ad gangen); en ramme kan være delt over flere kald.
Krav:
- Skrald mellem rammer springes over; parseren finder næste 0x53 0x59 og synkroniserer igen.
- En ramme med forkert checksum, forkert hale eller længde over 1024 afvises, og parseren
  leder videre fra byten lige efter den falske start (så en rigtig ramme lige efter ikke tabes).
- Payload må gerne indeholde bytes som 0x53 0x59 eller 0x54 0x43.
- Den interne buffer (gem den i self.buf) må ikke vokse uden grænse ved bare skrald.""",
            "files": ["tools/frames.py"],
            "test": "python tests\\test_frames.py",
            "done_when": "tests\\test_frames.py printer OK og giver exit 0",
        },
        "hidden": _FRAMES_HIDDEN,
    },
    {
        "id": "W4", "level": "svær", "title": "Faktura-motor med øre-præcision",
        "seed": {"README.md": "# Faktura\n\nBeregning af fakturalinjer og totaler i øre.\n",
                 "tests/test_faktura.py": _FAKTURA_VISIBLE},
        "task": {
            "title": "Faktura-motor: linjer, moms, rabat og CLI",
            "prompt": """Lav tools/faktura.py (kun Python-standardbiblioteket) til at beregne fakturalinjer i øre:
- beregn_linje(antal, enhedspris_ore, moms_pct=25, rabat_pct=0):
  * Alle fire skal være heltal (bool tæller ikke som heltal); forkerte typer giver TypeError eller ValueError.
  * antal >= 0 og enhedspris_ore >= 0; 0 <= rabat_pct <= 100 og 0 <= moms_pct <= 100.
    Heltal uden for intervallerne giver ValueError.
  * bruttobeløb = antal * enhedspris_ore.
  * rabat = rabat_pct % af bruttobeløbet, afrundet til hele øre (halve øre rundes OP).
  * netto = brutto - rabat.
  * moms = moms_pct % af netto, afrundet til hele øre (halve øre rundes OP).
  * total = netto + moms.
  * Brug decimal.Decimal med ROUND_HALF_UP eller tilsvarende eksakt regning; float må ikke give afrundingsfejl.
  * Returner {"net_ore": netto, "moms_ore": moms, "total_ore": total} med heltal.
- summer(linjer): linjer er en liste af sådanne dicts (ukendte ekstra felter ignoreres), og summerer
  net_ore, moms_ore og total_ore. Tom liste giver alle 0. Ikke en liste, ikke-dict elementer eller
  manglende/ikke-heltals felter giver ValueError eller TypeError.
- Kommandolinje: `python tools/faktura.py <fil.json>`, hvor filen er en JSON-liste af objekter med
  felterne antal, enhedspris_ore og valgfrit moms_pct (standard 25) og rabat_pct (standard 0).
  Print præcis én linje `net_ore=<sum> moms_ore=<sum> total_ore=<sum>` og afslut med exit 0.
  Ugyldig JSON, en fil der ikke findes, manglende argument eller ugyldige felter: kort fejlbesked på
  stderr (ingen traceback) og exit 1.""",
            "files": ["tools/faktura.py"],
            "test": "python tests\\test_faktura.py",
            "done_when": "tests\\test_faktura.py printer OK og giver exit 0",
        },
        "hidden": _FAKTURA_HIDDEN,
    },
    {
        "id": "W5", "level": "svær", "title": "Korteste vej med leksikografisk tie-break",
        "seed": {"README.md": "# Graf\n\nKorteste vej i en vægtet, rettet graf.\n",
                 "tests/test_graf.py": _GRAF_VISIBLE},
        "task": {
            "title": "Korteste vej i vægtet rettet graf med deterministisk tie-break",
            "prompt": """Lav tools/graf.py (kun Python-standardbiblioteket) til korteste vej i en vægtet, rettet graf:
- En kant er (fra, til, vaegt): fra og til er ikke-tomme strenge, og vaegt er et positivt heltal
  (>= 1; bool tæller ikke som heltal). Ugyldige kanter (forkert form, tom eller ikke-streng knude,
  ikke-heltal eller vaegt <= 0) giver ValueError eller TypeError.
- korteste_vej(kanter, start, maal):
  * kanter er en liste af kanter; start og maal er ikke-tomme strenge (ellers ValueError/TypeError).
  * Returner en liste af knudenavne fra start til maal (begge med) for den korteste vej.
  * Findes der flere lige korte veje, skal den vælges, hvis liste af knudenavne er leksikografisk
    mindst, når listerne sammenlignes som Python-strenge (almindelig tuple/list-sammenligning;
    fx "A10" < "A2"). Gentagne kanter og selv-løkker er tilladt; vægten af en vej er summen af
    kanternes vaegte.
  * start == maal giver [start]. Findes ingen vej, returneres None.
  * Algoritmen skal kunne klare store grafer (tusindvis af knuder/kanter) inden for få sekunder
    og må ikke bruge rekursion.
- alle_afstande(kanter, start): returnerer en dict med korteste afstand fra start til hver knude,
  der kan nås fra start (start selv med 0). Ugyldige kanter eller start giver ValueError/TypeError.""",
            "files": ["tools/graf.py"],
            "test": "python tests\\test_graf.py",
            "done_when": "tests\\test_graf.py printer OK og giver exit 0",
        },
        "hidden": _GRAF_HIDDEN,
    },
]
