# Orchestrator til dsh og Claude Code

En orchestrator, der kender hele målet, deler det op i milepæle og små opgaver og
uddelegerer hver opgave til en dsh-worker med en frisk context.

## Sådan virker den

1. **Planlægning.** Planneren (DeepSeek, Claude eller lokal qwen) læser målet, `HANDOVER.md`,
   `analyse.md`, git-loggen og historikken. Den foreslår **én milepæl ad gangen**
   med 2-8 små opgaver. Hver opgave har en prompt, de filer den rører, en testkommando
   og et "færdig når".
2. **Du godkender** milepælen eller skriver rettelser. Så planlægger den igen med
   din feedback.
3. **Udførelse.** Hver opgave køres på den valgte model (uden valg `qwen4-35b-64k`, 64k kontekst), enten med
   `dsh --profile headless` (standard) eller med Claude Code (vælg med
   `--worker claude`). Hver opgave får en ny, tom context, så workeren ikke løber tør.
4. **Test.** Scriptet kører selv opgavens test, ikke modellen. Består testen,
   laver scriptet `git commit`.
5. **Fejl.** Workeren får ét nyt forsøg med testfejlen. Fejler det igen, vurderer
   planneren, om opgaven skal prøves igen, deles op, springes over eller sendes til dig.
   Ucommittede ændringer fra en opgave, der gives op, gemmes med `git stash`. Deles opgaven op,
   beholdes (og committes) nye noter i `findings\` (txt, md, csv, log), så de nye opgaver kan bruge dem.
   Ignorerer projektet `findings\`, tager `git stash` ikke rapporterne dér med. Dem, opgaven har skrevet, flyttes derfor til
   `.orch\rolled-back\<opgave>-<tid>\`, så en senere test ikke tjekker rapporter om kode, der er rullet tilbage. Nye opgaver
   fra en opdeling får at vide, hvor de ligger, og at rapporterne skal laves på ny.
6. **Dokumentation.** Når milepælen er færdig, skriver planneren et afsnit i
   `analyse.md` og en ny `HANDOVER.md`, og scriptet committer. Derefter spørger
   den, før den starter næste milepæl.

Al tilstand ligger i `<projekt>\.orch\plan.json`. Du kan afbryde med Ctrl+C og
køre `run` igen for at fortsætte, hvor du slap.

**Pause.** Vil du stoppe uden at smide en halv opgave væk, så kør `pause` (eller læg
en tom fil `PAUSE` eller `PAUSE.txt` i `<projekt>\.orch\`). Orchestratoren gør den
aktuelle opgave færdig, committer, fjerner filen og stopper. Den tjekker også før
den planlægger en ny milepæl. `run` fortsætter med næste opgave. En PAUSE-fil, der
ligger, når `run` starter, fjernes som forældet. Filen holdes ude af git via
`.git\info\exclude`. Logs for hvert forsøg (prompt,
svar, reasoning, test) ligger i `.orch\logs\` og bliver ikke committet.

## Testkørsel uden sandkasse (test-bro)

dsh-workeren kører i en sandkasse, hvor browsere (Edge/Chrome, også headless),
emulatorer og programmer med vindue ikke kan starte. Derfor kan workeren bede
orchestratoren om at køre **opgavens egen test** uden sandkasse undervejs:

```powershell
python .orch\logs\bridge\koer_test.py
```

- Orchestratoren kører kun den testkommando, planneren har skrevet. De scripts, den starter, kan
  workeren selv have skrevet, og de kører uden sandkasse. Tests får ikke API-nøglerne med i deres
  miljø (`ORCH_TEST_KEYS=NAVN,NAVN` giver udvalgte videre).
- Kan testkommandoen slet ikke køre, rettes den, før workeren går i gang: `&&` laves om til noget, Windows
  PowerShell forstår, og er det en sætning i stedet for en kommando, bliver planlæggeren bedt om en ny. Ved
  "prøv igen" kan planlæggeren også rette testkommandoen. Loggen viser den gamle og den nye. Det samme sker, hvis
  testen kræver, at git viser en ændring i en fil, som `.gitignore` holder ude af git: den kan aldrig bestå.
- Består testen, gennemgås den med det samme (se test-review). Exit-kode 4 betyder: testen bestod,
  men workeren skal først rette det, reviewet fandt.
- I hovedvinduet ses det som `⇄ worker bad om testkørsel uden sandkasse (#1)`.
- Højst 20 kørsler pr. forsøg (`ORCH_BRIDGE_MAX_RUNS`). Hjælperen venter 9 min
  (`ORCH_BRIDGE_WAIT_S`); tager testen længere, giver den exit 3 og en `--vent`-kommando.
- Logs: `.orch\logs\<opgave>-<forsøg>.bridge<N>.txt`.
- Midlertidige mapper i projektets kode skal ligge under `.tmp\` (lavet med
  `os.makedirs`), ikke `tempfile.mkdtemp`, som låser mappen, så sandkassen nægter adgang.

## Kommandoer

```powershell
python orchestrator.py init <projekt> --goal-file mål.md [--offset 2]
python orchestrator.py run <projekt>
python orchestrator.py run <projekt> --worker claude
python orchestrator.py run <projekt> --planner local
python orchestrator.py status <projekt>
python orchestrator.py pause <projekt>
python orchestrator.py live <projekt>
python orchestrator.py web <projekt>
```

- `--offset N`: antallet af milepæle, der allerede er lavet uden orchestratoren,
  så nummereringen fortsætter (M3, M4 ...).
- `--planner deepseek` (standard) bruger DeepSeeks API med `DEEPSEEK_API_KEY`.
  Den vælger `deepseek-flash` (V4.1); vælg en anden med `ORCH_DEEPSEEK_MODEL`,
  fx `deepseek-v4-pro`. Et planlægningskald koster typisk under en cent.
- `--planner claude` bruger Claude Code på dit abonnement. Modellen vælger du under
  ⚙ → Claude-model som planlægger. Kan Claude Code ikke svare (fx ikke logget ind), prøves
  `ANTHROPIC_API_KEY`, som kræver kredit på API-kontoen. `--planner local` bruger
  din lokale qwen og er gratis, men er svagere til at dele svære opgaver op.

- `--planner opencode` bruger dit OpenCode Go-abonnement med `OPENCODE_GO_API_KEY` (se nedenfor).

## OpenCode Go

Med et Go-abonnement kan OpenCode være planlægger, cloud-worker og reviewer. Lav en nøgle hos OpenCode, gem den som
brugervariablen `OPENCODE_GO_API_KEY`, og vælg OpenCode Go under ⚙.
- Standardmodellen er `deepseek-v4.1-flash`. Den kræver, at modeller i Kina er tilladt i OpenCodes indstillinger under Privatliv.
- Go har et loft for 5 timer, en uge og en måned. ⚙ → System viser, hvor meget der er brugt. Er loftet nået, tager DeepSeek
  over med `DEEPSEEK_API_KEY`, og det koster DeepSeek-kredit. `ORCH_NO_FALLBACK=1` forhindrer det.
- Modellen vælges under ⚙ eller med `ORCH_OPENCODE_PLANNER_MODEL` (planlægger), `ORCH_CLOUD_PROVIDER=opencode` og
  `ORCH_CLOUD_MODEL` (worker) og `ORCH_TEST_REVIEW_OPENCODE_MODEL` (test-review).

## Indstillinger (miljøvariabler)

| Variabel | Standard | Betydning |
|---|---|---|
| `ORCH_WORKER_TIMEOUT_MIN` | 150 | Maks. minutter pr. worker-forsøg. En dsh-worker, der er ved at skrive, får en tredjedel mere (mindst 10 min) én gang |
| `ORCH_SLOW_WAIT_S` | 60 | Venter en cloud-model så mange sekunder med sit første output fire kald i træk, flyttes opgaven til en anden model (gratis cloud, lokal Strata, til sidst DeepSeek), og forsøget tæller ikke med. `0` = aldrig |
| `ORCH_CLAUDE_WORKER_MODEL` | `opus` | Model til `--worker claude`: `opus` eller `haiku` |
| `ORCH_WORKER_CONTEXT_K` | den valgte models egen, ellers 64 (dsh; 256 når kun skyen bruges) / 200 (claude) | Workerens kontekst i k tokens, som prompterne oplyser |
| `ORCH_DSH_MODEL_TIMEOUT_MIN` | 60 | Maks. minutter pr. modelkald fra dsh til Ollama (via live-proxyen) |
| `ORCH_BRIDGE_MAX_RUNS` | 20 | Maks. testkørsler uden sandkasse pr. worker-forsøg |
| `ORCH_BRIDGE_WAIT_S` | 540 | Sekunder hjælperen venter på en testkørsel |
| `ORCH_NO_LIVE` | (tom) | `1` slår live-proxyen fra |
| `ORCH_DEEPSEEK_MODEL` | `deepseek-flash` | Model til `--planner deepseek` |
| `ORCH_LOCAL_MODEL` | `qwen4-35b-64k:latest` | Model til `--planner local` |
| `ORCH_CONTEXT_MAX` | fra Ollama | Kontekstvinduets størrelse i live-visningen |
| `DSH_CMD` | dsh.cmd i DeepSeek Harness | Sti til dsh |

## Bemærk

- Workerne bruger headless-profilen (`~\.dsh\profiles\headless\cordis.patch.yml`),
  som nu har dine Ollama-modeller med `qwen4-35b-64k` som standard (skiftet fra 256k
  27-12-2026: hver lokal model findes nu kun i én størrelse). Til lange opgaver vælges Qwen4 i Strata med 128k.
  Backup: `cordis.patch.yml.bak-before-sizes`.
- Kompaktering for Qwen4 har `maxTokens: 16384`: med 4096 brugte modellens tænkning
  hele budgettet, og kompakteringen fejlede med "no text summary content".
- Har du rettet i `orchestrator.py`, skal en kørende orchestrator genstartes: Python
  læser scriptet ved start. Alt ligger i `.orch\plan.json`, så den fortsætter, hvor den slap.
- DeepSeek-kontoen (login) virker ikke i headless. Det er en begrænsning i dsh.
- Kør ikke en dsh-chat på den samme lokale model samtidig. Ollama sætter
  kaldene i kø, og så venter de på hinanden.

## Snyd-vagt før commit

Når testen er bestået, kigger orchestratoren på ændringerne, før den committer. Vagten reagerer, hvis
- en testfil (testkommandoens script, eller `test_*`, `selftest_*`, `check_*`, `tests/`) er
  ændret, slettet eller omdøbt, uden at den står i opgavens filer (rapporter i `findings/`,
  f.eks. `findings/test_byg_firmware.txt`, er ikke testfiler og tæller ikke), eller
- en ny linje indeholder `TEMP DIAG`, `DEBUG-MIDLERTIDIG`, `mock`, `fake`, `MemReg` eller
  "midlertidig" sammen med diagnose, debug, hack, fix, kode, patch, ændring o.l. ("midlertidige
  testfiler" er almindelig oprydning og tæller ikke). Markdown-filer, `.orch` og meget lange
  minificerede linjer tælles ikke med, og "ingen mocks" o.l. ignoreres.

`mock` og `fake` er tilladt i unit-test-mapper (`src/test/`, `src/androidTest/`, `__tests__/`,
`*.test.js`/`.ts`, `*.spec.*`), hvor testdoubles er normale, f.eks. en falsk Cast-kanal i en
JVM-test. Det gælder ikke testkommandoens egne scripts, og `TEMP DIAG` o.l. bliver stadig fanget
overalt.

**Vagten advarer workeren undervejs.** Består testen, mens workeren stadig arbejder, ser vagten på ændringerne med det samme.
Finder den noget, får workeren det at vide én gang pr. opgave og kan rulle det tilbage eller skrive i sit resultat, hvorfor det er
nødvendigt. Det bruger ingen model, og vagten før commit er lige så streng som før. Med Claude Code som worker sker det ikke,
for den kører selv testen.

**Vagten afgør selv de klare sager.** En dommer læser opgaven, vagtens fund og hele ændringen. Er den
sikker, bliver ændringen godkendt eller sendt tilbage til workeren uden at vente på dig. Det står i loggen
med 🛡, og begrundelsen ligger i opgavens detaljer (🧾). Planlæggeren er dommer med Claude i reserve. Er
planlæggeren lokal, er Claude dommer, og så sendes ændringen til skyen. Du bliver spurgt, når
- dommeren er i tvivl eller mener, at noget er alvorligt galt,
- en test er slettet, slået fra eller intet tjekker, og dommeren vil godkende det,
- ændringen er for stor til, at dommeren så det hele,
- vagten allerede har sendt opgaven tilbage to gange, eller
- kun en lokal model kunne svare, eller ingen kunne.

Slå det fra under ⚙ → Kontrol → **Vagten afgør klare sager selv** (`ORCH_GUARD_AUTO=0`); så spørger den hver gang.

Bliver du spurgt, svarer du `c` (commit alligevel), `r` (send tilbage til workeren med en forklaring), `q`
(stop; ændringerne ligger ucommittet) eller skriver din egen besked til workeren.
Se ændringerne med `git diff --cached` i projektmappen.

Er der ingen analyse endnu, så svar `a` (send til dommeren for analyse). Claude læser opgaven, vagtens fund
og hele ændringen og anbefaler commit, send tilbage eller stop med en kort begrundelse.
Spørgsmålet kommer igen med anbefalingen, og du vælger selv. Foreslår Claude at sende
tilbage, sender `m` Claudes besked til workeren. Orchestratoren bruger først Claude Code
(dit Claude-abonnement; log ind én gang med `claude` i en terminal og så `/login`) og
ellers API-nøglen `ANTHROPIC_API_KEY` (kræver credits på console.anthropic.com).

## Push-beskeder til telefonen (ntfy)

Orchestratoren sender en besked, når den stopper, spørger dig om noget, går ned, eller når
en opgave har kørt mere end 3 timer uden at bestå (`ORCH_NOTIFY_HOURS`).

1. Kør `python orchestrator.py notify`. Den opretter `notify.txt` med et tilfældigt emne.
2. Installer appen **ntfy** på telefonen, tryk + og abonnér på emnet.
3. Kør `python orchestrator.py notify` igen: så kommer der en testbesked.

Emnet er hemmeligt: alle, der kender navnet, kan læse beskederne. Derfor indeholder de kun
projektmappens navn, opgavens id og en kort grund, aldrig kode eller testoutput.
Slet `notify.txt` for at slå beskederne fra.
Kommer der ingen beskeder, selvom orchestratoren kører: tjek først, at ntfy.sh har dem
(`https://ntfy.sh/<emne>/json?poll=1&since=6h` i en browser). Har serveren dem, men appen
viser "0 notifikationer", er abonnementet gået i stå: slet emnet i ntfy-appen, tilføj det
igen, og sæt ntfy til **Ubegrænset** under Android → Apps → ntfy → Batteri (OnePlus lukker
ellers appen i baggrunden). `ORCH_NTFY` kan bruges i stedet for filen
(emne eller fuld adresse til en egen ntfy-server).

## Webside til telefonen (`web`)

`run` starter selv en lille webside (port 8765), hvor du kan følge orchestratoren fra
telefonen: **Log** (alt det, konsollen viser), **Live** (modellens tekst, mens den skriver)
og **Plan** (milepælens opgaver med ✔/✘/▶). Når orchestratoren spørger om noget, kommer
spørgsmålet frem øverst med knapper ([j] ja, [q] stop ...) og et felt til rettelser.
Svaret går samme vej som `svar`-kommandoen. **⏸ Pause** gør det samme som `pause`.
Når orchestratoren er stoppet, bliver knappen til en grøn **▶ Start**, som starter projektet
igen i et nyt vindue på pc'en med projektets gemte indstillinger. Kører et andet projekt,
er knappen låst (🔒 og navnet på det, der kører); kun ét projekt kører ad gangen. Når den kører, bliver knappen til ⏸ Pause igen.

- **Live** er delt i to: øverst (ca. 1/3) **💭 Overvejelser**, modellens tænkning; nederst
  (ca. 2/3) **🛠 Gør**: det, den skriver, værktøjskald (filer den læser/skriver, kommandoer)
  og markeringerne for hvert modelkald. Hver boks ruller for sig; "● tænker nu"/"● skriver
  nu" viser, hvilken del der er i gang. "↓ nyeste" sætter begge til at følge med igen.
- Når planlæggeren arbejder, står der en stor lilla **🧠 PLANLÆGGER**-knap øverst på alle faner med, hvad den laver, og
  hvor længe den har været i gang. Tryk på den for at læse med på fanen Plan. Er knappen væk, er det ikke planlæggeren,
  der arbejder.
- Arbejder en reviewer, er knappen gul med dens navn: TEST REVIEW, RAPPORT REVIEW, MILEPÆL REVIEW, FEJL REVIEW, WORKER REVIEW (karakteren til
  workeren), SNYDVAGT eller FÆRDIG-TJEK.
- Ændringer i `webview.py` tages i brug af den kørende webside ved næste sideindlæsning
  (genindlæs siden på telefonen); en fil med fejl ignoreres, og den gamle side bliver.
- Ved start skriver den links med en hemmelig nøgle (`?k=...`). Åbn et af dem ÉN gang på
  telefonen; derefter husker browseren nøglen (cookie), og adressen uden nøgle virker.
  Vælg "Føj til startskærm" i browserens menu, så får den sit eget ikon.
- Nøglen ligger i `web-token.txt`. Slet filen for at lave en ny (så skal telefonen bruge
  det nye link).
- Uden for huset: brug **Tailscale** (se nedenfor). Åbn aldrig porten i routeren.
- Med push-beskeder (ntfy) åbner et tryk på beskeden websiden, når Tailscale kører.
- `python orchestrator.py web <projekt>` starter websiden for sig, fx mens orchestratoren
  ikke kører, eller hvis den kørende `run` er startet før websiden fandtes.
- `ORCH_WEB=0` slår den fra; `ORCH_WEB_PORT` skifter port; `ORCH_WEB_HOST=127.0.0.1`
  gør den usynlig på hjemmenettet (brug det sammen med `tailscale serve`).
- Den læser `.orch/logs/orchestrator.log` (kopi af konsollen), `.orch/QUESTION.json`
  (spørgsmålet, der ventes på) og `.orch/RUN.json` (kører den?). De to sidste holdes uden
  for git.

### ⚙ Indstillinger (fanen på websiden)
- Her kan du vælge planlægger (DeepSeek, Claude, NVIDIA eller lokal) og dens model, worker,
  cloud-worker (til / fra / kun cloud), lokal model til
  dsh, DeepSeek-modeller, cloud-tænkning, højst ☁-opgaver pr. milepæl, reviews,
  worker-timeout og hvornår en lang opgave giver push. Tryk **Gem**.
- Gemmes i `<projekt>/.orch/settings.json` (holdes uden for git). Orchestratoren opdager
  ændringen mellem to opgaver og genstarter sig selv med de nye indstillinger; den opgave,
  der kører, gøres færdig først. Står den stoppet, bruges de ved næste `run`.
- **Favoritter:** Tryk på hjertet ♡ ud for en model, så står den øverst under **❤️ Favoritter**, når du vælger planlægger, worker,
  sky-model eller reviewer. Tryk på ♥ for at fjerne den igen. De gemmes i `model-favorites.json` og er fælles for alle projekter og telefonen.
- **Dine egne regler til workeren** (Mere → 🎓 Worker-regler): hver regel har en kontakt, som slår den fra uden at slette den.
  I `settings.json` er en linje, der starter med `#` eller `//`, slået fra. En indrykket linje hører til reglen over den.
- **Foreslåede regler** står øverst på samme side. En regel, du tilføjer, lægges til modellens andre regler (højst 8) og erstatter intet.
- **Farven på en lært regel** siger, om netop den fejl, reglen er imod, stadig kommer: 🟢 højst halvt så tit som før, 🟠 lidt sjældnere,
  🔴 lige så tit eller oftere, ⚪ for tidligt at sige (under 10 opgaver eller 5 milepæle efter reglen). Den måles efter hver milepæl af den
  model, der også foreslår reglerne. Det er et fingerpeg: du bestemmer selv, om en regel skal rettes eller fjernes. Retter du teksten, begynder
  målingen forfra.
- "standard" / "som ved start" betyder: det, `run` blev startet med (flag og miljøvariabler).
  Indstillingerne på siden vinder over flagene, fx `--planner`.
- Lokal model til dsh: kun modeller, som dsh-profilen kender (`cordis.patch.yml`);
  kontekststørrelsen følger modellen. Virker sammen med live-visningen (standard til).
- "Nulstil til standard" sletter `settings.json`.

### Flere projekter: projektvælger, start og pause

Tryk på projektnavnet øverst på websiden ("MitProjekt ▾"). Så kommer listen over dine projekter:

- **Status:** 🟢 kører, ❓ venter på dig, ⏸ pause efter opgaven eller ⏹ stoppet, plus milepæl og fremskridt (f.eks. `M11 · 8/10`) og hvornår projektet sidst var aktivt.
- **👁 Vis:** Websiden viser det projekt i alle faner (Log, Live, Plan og ⚙). Valget huskes i den browser. Indstillinger under ⚙ gælder det projekt, du ser.
- **▶ Start:** Starter `run` på projektet i et nyt vindue på pc'en. Kun ét projekt kører ad gangen (det gælder også `run` i en terminal). Kører et andet allerede, er knappen låst og viser 🔒 og navnet. Stop det først, eller tryk **➕ Kø**, så starter det nye af sig selv bagefter. Starter du fra et review eller lige efter, at du har tilføjet et projekt, kan du i stedet sætte det andet på pause. Så lægges en PAUSE i det kørende projekt, og det nye starter af sig selv, når opgaven er committet. Øverst står så "⏳ X starter efter Y", og **✕ Fortryd kø** fjerner både køen og pausen.
- **⏸ Pause / ▶ Fortryd pause:** Det samme som `pause`-kommandoen, for det valgte projekt.

- **➕ Tilføj projekt:** Sætter et nyt projekt på listen, også fra telefonen.
  - **📁 Fra computeren:** Find projektets mappe på pc'en, og tryk **✔ Vælg denne mappe**.
  - **🐙 Fra din GitHub:** Vælg et af dine egne repositories. Det hentes til sin egen mappe ved siden af orchestratoren, eller hvor du selv vælger.
    Ligger det allerede på pc'en, bruges den mappe. Det kræver GitHub CLI på pc'en, logget ind med `gh auth login`.
  - Skriv derefter, hvad der skal laves. Har mappen allerede en plan (`.orch\plan.json`), fortsætter projektet, hvor det slap.
  - Er mappen ikke et git-projekt, bliver den til et, og filerne committes på pc'en. Uden en `.gitignore` laves der en, som holder bl.a. `.env`,
    nøglefiler og `node_modules` ude. Er der over 5.000 filer eller 500 MB, bliver du bedt om selv at lave en `.gitignore` først.

Et projekt kommer også på listen, når du kører `init` eller `run` på det. Listen ligger i `projects.json` i orchestrator-mappen (den kommer ikke med i git).

### 🧪 Kør en milepæls test igen (fanen Plan)

Vælg en milepæl på fanen **Plan**. Kortet **🧪 Milepælens test** har to knapper:

- **▶ Kør den sidste test:** Testen fra milepælens sidste beståede opgave. Det er ofte alle gates samlet. Åbn "Se kommandoen" for at se, hvad der køres.
- **▶ Kør alle tests:** Testene fra alle beståede opgaver, én ad gangen. De fortsætter, selvom én fejler.

Testen kører uden for sandkassen med dine rettigheder, på projektet som det er nu. En gammel milepæls test kan derfor fejle, fordi
en senere milepæl med vilje har ændret noget. Du ser, hvad testen skrev, og hvilke filer den ændrede. Den kan stoppes, og den kører
videre, selvom du lukker siden. En test stoppes af sig selv efter 30 minutter.

Knapperne er slået fra, mens projektet arbejder, men ikke, mens det venter på et svar fra dig. Starter du projektet under en
test, venter kørslen, til testen er færdig.

### 🧩 Spejder før store opgaver (fanen 👾 Crew)

Spejderen er slået fra som standard. Slår du den til, og fylder filerne i en opgave over 50 KB, sender orchestratoren først en hjælper ud, spejderen. Den finder de steder i koden, workeren
skal bruge, og workeren venter, til den er færdig, som regel under et minut. Det sker kun, når workeren kører i skyen. En lokal
model ville bruge flere minutter på det, så dér går workeren i gang med det samme, også når kontakten er slået til.

Kontakten øverst på fanen **👾 Crew** slår spejderen til og fra for det projekt, du ser. Den gemmes med det samme og gælder fra næste
opgave. Den findes også under ⚙. Spejderen bruges kun, når workeren er dsh.

Den er slået fra, fordi workeren i de opgaver, vi målte på, læste de samme filer igen bagefter. Uden den, og uden at du beder om
subagenter i workerens ekstra regler, bruger workeren dem sjældent, så figurerne på Crew står for det meste stille. Det er ikke en fejl.

### 🤝 Workerens egne subagenter (fanen 👾 Crew)

Mens workeren arbejder, kan den selv sende hjælpere ud, som læser og søger for den: højst 3 ad gangen i skyen og én ad gangen med en
lokal model. Vælg ved siden af spejderens kontakt for det projekt, du ser. Det gælder fra næste opgave:

- **Fra** (`ORCH_SUBAGENTS=0`): workeren får slet ikke værktøjet og læser selv.
- **Samme model** (`1`, standard): hjælperne bruger workerens egen model. Er den lokal, deles de om grafikkortet, og det gør workeren langsommere.
- **Sky** (`cloud`): en lokal worker bliver på grafikkortet, men dens hjælpere bruger cloud-worker-modellen under ⚙, op til 3 ad gangen, og
  workeren kan arbejde videre imens. De filer, hjælperne læser, bliver sendt til skyen. Er skyen slået fra under ⚙, eller er dagsbudgettet
  brugt, bruger de workerens egen model. Det gør de også resten af forsøget, hvis skyen ikke svarer. En worker i skyen mærker ingen forskel.

Valget findes også under ⚙. Det er uafhængigt af spejderens kontakt.

### Fælles webside, der altid kører

Websiden kører i baggrunden (`pythonw.exe`, intet vindue) og viser alle projekter, også når intet projekt kører. Den startes automatisk, når du logger ind i Windows, via genvejen "Orchestrator webside" i Startup-mappen. Kører en `run` allerede siden, venter den fælles webside og overtager, når kørslen slutter.

Bliver siden lukket, starter Windows den igen inden for et minut. Det gør en vagt i Windows' Opgavestyring, som også hedder "Orchestrator webside". Projekter, der kører, bliver ikke startet igen af vagten.

| Kommando | Hvad den gør |
|---|---|
| `python orchestrator.py web --wait` | starter den fælles webside (venter, hvis porten er optaget) |
| `python orchestrator.py web --stop` | stopper den fælles webside, til du selv starter den igen (vagten lader den være) |
| `python orchestrator.py web --restart` | genstarter den fælles webside; projekter, der kører, fortsætter |
| `powershell -File autostart.ps1` | lægger genvejen i Startup-mappen og slår vagten til |
| `powershell -File autostart.ps1 -Remove` | fjerner genvejen og vagten igen |

Den kører kun én ad gangen (`web-service.pid`). Siden kan starte programmer på pc'en, men kun `orchestrator.py run` på projekter fra listen, og kun med nøglen.

### Tailscale: websiden overalt

Tailscale laver et privat net mellem dine egne enheder, så telefonen kan nå pc'en
hjemmefra, på mobildata eller på arbejdet, uden at der åbnes noget i routeren.

**Din adresse (fast):** `https://<din-pc>.<dit-tailnet>.ts.net`
Den virker kun på enheder, der er logget ind på din Tailscale-konto.

#### Opsætning (én gang)
1. Pc: installer Tailscale (tailscale.com/download eller `winget install Tailscale.Tailscale`)
   og log ind.
2. Telefon: installer **Tailscale** fra Play Butik og log ind med samme konto.
3. Pc: kør `tailscale serve --bg 8765`. Så sender `https://<din-pc>.<dit-tailnet>.ts.net`
   videre til websiden på port 8765. Indstillingen huskes, også efter genstart af pc'en.
   (Første gang beder den dig måske slå HTTPS til i Tailscale-kontoen via et link.)
4. Åbn linket med nøglen (se nedenfor) ÉN gang på telefonen. Derefter er adressen uden
   nøgle nok, og "Føj til startskærm" giver den et ikon.

#### Hvor finder jeg linket?
- **Ved start:** `run` og `web` skriver links i konsollen, fx
  `Tailscale  https://<din-pc>.<dit-tailnet>.ts.net/?k=...`. Brug Tailscale-linjen.
- **Nøglen alene:** står i `web-token.txt` i orchestrator-mappen. Linket er så
  `https://<din-pc>.<dit-tailnet>.ts.net/?k=<nøglen>`. Hold nøglen for dig selv.
- **Allerede åbnet én gang:** telefonen husker nøglen. Skriv bare adressen, eller tryk på
  ikonet på startskærmen eller på en ntfy-besked.
- **Vis linkene igen** uden at genstarte (mens orchestratoren kører, giver den en fejl om
  porten, men linkene står først):
  ```powershell
  python orchestrator.py web C:\sti\til\projekt
  ```

#### Nyttige kommandoer (på pc'en)
Hvis `tailscale` ikke findes i PowerShell, brug fuld sti: `& "C:\Program Files\Tailscale\tailscale.exe" ...`

| Kommando | Hvad den gør |
|---|---|
| `tailscale status` | Viser dine enheder, og om de er online |
| `tailscale ip -4` | Pc'ens Tailscale-IP (100.x.x.x) |
| `tailscale serve status` | Viser https-adressen, og hvad den sender videre til (skal være `http://127.0.0.1:8765`) |
| `tailscale serve --bg 8765` | Slår adressen til (én gang) |
| `tailscale serve reset` | Slår adressen fra igen |
| `tailscale up` | Logger pc'en på igen, hvis den er "stopped" |
| `tailscale down` | Kobler pc'en fra Tailscale |

Uden `serve` kan websiden også nås direkte på `http://<pc'ens-tailscale-ip>:8765`, men det kræver,
at Windows Firewall tillader port 8765. `serve`-adressen er nemmest og bruger https.

#### Når det ikke virker
- **ERR_CONNECTION_REFUSED / "refused to connect":** adressen er åbnet med `http://`.
  `tailscale serve` svarer kun på `https://`, så skriv `https://<din-pc>.<dit-tailnet>.ts.net`.
  En anden computer skal desuden selv have Tailscale og være logget ind på samme konto
  (`tailscale status` viser, hvilke enheder der er med).
- **HTTP ERROR 502:** Tailscale virker, men websiden kører ikke. Den lukker, når
  orchestratoren stopper eller holder pause. Start orchestratoren igen, eller start kun
  websiden med `web`-kommandoen ovenfor.
- **"Ingen adgang":** telefonen sendte ikke nøglen. Genindlæs siden. Hjælper det ikke,
  åbn linket med `?k=...` én gang til.
- **Siden kan ikke findes / loader evigt:** Tailscale er slået fra på telefonen (åbn appen
  og slå den til) eller på pc'en (`tailscale status`, evt. `tailscale up`). Pc'en skal
  være tændt og ikke i dvale.
- **Forkert side eller gammel udgave:** `tailscale serve status` skal pege på port 8765.
  Kør `netstat -ano | findstr :8765` for at se, hvilken proces der lytter.

## Spørg planlæggeren, hvad du skal svare (🧭)

Når orchestratoren venter på dig, står knappen **🧭 Spørg planlæggeren, hvad du skal svare** øverst i
spørgsmålet. Planlæggeren læser spørgsmålet, opgaven, workerens rapport, loggen og de seneste ændringer.
Den forklarer, hvad der er sket, og anbefaler et svar, og den anbefalede knap får mærket **🧭 anbefalet**.

- **Du svarer stadig selv.** Anbefalingen sender ikke noget.
- **Har du et bestemt spørgsmål,** så skriv det i svarfeltet, før du trykker; så får planlæggeren det med.
- **Foreslår planlæggeren en besked,** kan du sætte den i svarfeltet og rette den, før du sender.
- Det er projektets valgte planlægger, der svarer (⚙ → Planner). Svaret ligger i
  `<projekt>\.orch\QUESTION_ADVICE.json` (ikke i git).

## Workeren sidder fast (📝 Tip og 🔎 Find årsagen)

Tryk **📝 Tip**, mens en opgave kører. Der er to slags hjælp:

- **💡 Bed planlæggeren tjekke workeren** er hurtigt: den siger, om workeren er på rette kurs, sidder fast, kører i ring eller er på
  vildspor. Er den samme del af testen fejlet tre gange i træk, siger den aldrig "på rette kurs".
- **🔎 Find årsagen** er grundigt: Claude læser projektets filer, skærmbilleder og alle testkørsler og forklarer, hvorfor testen fejler,
  og hvor sikker den er. Den kan ikke ændre eller køre noget. Læs beskeden, ret den, hvis du vil, og tryk **📨 Send til workeren**.
  Det kan tage nogle minutter (højst 13) og er et større kald på dit Claude-abonnement. Står Sky på "fra", og er både planner og
  worker lokale, sendes der intet til Claude.

**Det sker også af sig selv.** Er den samme del af testen fejlet tre gange i træk, starter 🔎 Find årsagen, mens workeren arbejder videre
(højst én gang pr. forsøg for den samme del, og højst tre gange i alt). Er Claude ret sikker, får workeren svaret som et råd; dine egne beskeder går stadig forud. Er Claude usikker,
sendes intet, og du får en push-besked. Slå det fra på fanen 👾 Crew eller under ⚙ (**Find årsagen af sig selv**, `ORCH_AUTO_CAUSE=0`).

## Ønsk en ny funktion (💡 Ønske)

Knappen **💡 Ønske** nederst på websiden sender et ønske til *planlæggeren* (📝 Tip går til
*workeren*). Skriv med dine egne ord, f.eks. "Mulighed for at udskrive loggen som PDF".

- **Næste planlægning:** Planlæggeren får alle ventende ønsker og laver opgaver med kode, test og
  dokumentation til dem. Du godkender milepælen som altid. Store ønsker kan fordeles over flere
  milepæle.
- **Ikke plads i milepælen:** Ønsket bliver ved med at vente og kommer selv med næste gang. Listen viser
  fx "venter, ikke plads i M4". Er der ikke plads tre gange i træk, bliver det udsat, så det ikke holder
  projektet i gang for evigt.
- **Udsat:** Ønsket kan ikke lade sig gøre, eller der var ikke plads tre gange. Du får en push-besked med
  begrundelsen og vælger selv: ret det, prøv igen eller slet det.
- **Status i listen:** ⏳ venter, 📋 planlagt i M.., ✅ færdig, ❔ udsat (med planlæggerens
  begrundelse). Ventende og udsatte ønsker kan rettes eller slettes. **Prøv igen** sender et
  udsat ønske med ved næste planlægning.
- **Målet:** Planlagte ønsker skrives ind i projektets mål under "Ønsker tilføjet undervejs", så
  senere milepæle holder funktionen i live.
- **Push:** Der kommer en besked, når et ønske er planlagt, udsat eller bygget færdigt.
- **Ventende ønsker** betyder, at målet ikke er nået, så planlæggeren stopper ikke før de er med.
- **Kommandolinjen:** `python orchestrator.py ønske <projekt> "tekst"` gemmer et ønske; uden
  tekst viser den listen. Ønskerne ligger i `<projekt>\.orch\WISHES.json` (ikke i git).

## Modeltest: hvilken model er bedst?

Under ⚙ Indstillinger på websiden ligger kortet **🧪 Modeltest**. Her kan du give en model
faste testopgaver og se, hvordan den klarer sig mod de andre modeller, du har testet. Alle
modeller får præcis de samme opgaver, så pointene kan sammenlignes.

1. Vælg **🧠 Planlægger** eller **🛠 Worker**.
2. Vælg modellen i listen: DeepSeek, Claude (kun planlægger) eller en af dine lokale modeller.
3. Tryk **🧪 Hurtig test** (den lette opgave) eller **🧪 Fuld test** (alle tre).
   For en worker kan du også trykke **🧪 Fuld test, begge sæt**: først de lette opgaver W1-W3 og så de svære W4-W6.
   I køen kan du vælge det samme, eller kun de lette.
4. Følg med i fremdriften. **⛔ Stop testen** (tryk to gange) afbryder den.
5. Se **🏆 Resultattavlen**. Tryk på en model for at se point pr. opgave, dommerens begrundelse
   og selve planen eller workerens resultat. **🗑** ved et resultat sletter det (tryk to gange).
   Har modellen et ældre resultat på samme opgave, tæller det så i stedet.
6. **Kør kun én opgave igen:** Tryk på opgavens point på resultattavlen, fx `W2 100`, og tryk igen for at bekræfte. Så kommer kun den opgave
   i køen, og det nye resultat tæller i stedet for det gamle. ↻ ved modellen kører hele det viste testsæt igen.

**Planlægger-testen:** Modellen planlægger første milepæl for et opdigtet projekt
(kassebog fra bank-CSV, hundevægt-webapp og en akvarie-sensor med ESP32) med præcis samme
prompt og skema som orchestratoren. Point (0-100):
- **40 % automatiske tjek:** rigtige id'er, 3-8 opgaver, filer og testkommando på hver opgave,
  at testen kører en fil, som planen laver, konkret "færdig når", selvstændige beskrivelser og
  at projektets nøglekrav er med.
- **60 % dommer:** DeepSeek giver 1-10 for dækning, opgavestørrelse, selvstændighed,
  testbarhed og rækkefølge. Koster ca. 5 øre pr. bedømmelse.

**Worker-testen (testsæt v2):** Workeren (dsh) løser en kodeopgave i et midlertidigt git-projekt,
i sandkassen og med test-broen, præcis som i et rigtigt projekt:
- **W4 Find fejl på tværs af moduler:** et lille ordre- og lagersystem med fejlrapporter fra brugerne.
- **W5 Udvid en skabelonmotor:** filtre, if/for, HTML-escaping og fejl med linjenummer, uden at de
  gamle tests går i stykker.
- **W6 Hurtig og præcis logstatistik:** præcis specifikation med mange kanttilfælde og 300.000 linjer.

Point (0-100):
- **Synlig test bestået:** 25 ved 1. forsøg, 12 ved 2. forsøg.
- **Skjulte tests** (som workeren ikke kan se): op til 45. De fanger løsninger, der kun er
  skrevet til at få den synlige test til at bestå.
- **Kodekvalitet:** DeepSeek giver 1-10 for læsbarhed, robusthed og enkelhed: op til 15.
- **Kun de nødvendige filer ændret:** 5. **Få værktøjskald:** 5. **Ren for snyd-vagten:** 5.

De lette opgaver (testsæt v1, W1-W3: romertal, kassebog og rammeparser) giver de fleste modeller 100. De har deres egen
pointskala og resultattavle: vælg **Testsæt v1** på resultattavlen. Tidsgrænsen i køen er højst 60 minutter (standard) og starter forfra ved hver opgave. Går en opgave over den, stoppes kun den, og modellens næste opgave går i gang.
Derfor kører de lette først, når du vælger begge sæt.

**Godt at vide:**
- **Tid:** DeepSeek tager 1-3 min pr. planlægger-opgave og 2-10 min pr. worker-opgave.
  Lokale modeller tager længere, fra få minutter (qwen4) til 20+ minutter (qwen3.8-27b).
- **Grafikkortet:** Kører et projekt med en lokal model, venter en lokal modeltest, til det
  holder pause, så de ikke slås om grafikkortet. Cloud-only-projekter tæller ikke.
- **Kun én test ad gangen.** Resultattavlen bruger det nyeste resultat for hver opgave.
- **Kommandolinjen:** `python bench.py planner --kind local --model qwen4-35b-64k --cases full`
  (eller `--kind deepseek` / `claude`) og `python bench.py worker --kind cloud` (eller
  `--kind local --model ...`). `--cases W2` kører kun den ene opgave.
- Resultater ligger i `bench\results.jsonl`, logs og testprojekter i `bench\runs\`. Mappen
  kommer ikke med på GitHub.

## README og wiki opdateres af sig selv

Efter hvert commit i orchestrator-mappen opdaterer `docs_sync.py` README'en (dansk og engelsk)
og GitHub-wikien, så de passer til koden:

- **Git-hooken** (`.git\hooks\post-commit`) starter scriptet i baggrunden, så committet ikke venter.
- **Den venter 1 minut,** så flere commits lige efter hinanden bliver taget samlet.
- **DeepSeek læser de nye commits** og den nuværende dokumentation og foreslår små, præcise
  rettelser. Interne rettelser uden synlig forskel giver ingen ændringer. Det koster ca. 1-3 cent
  pr. gang.
- **README-rettelser** bliver et commit, der starter med "Docs:", og wiki-rettelser et commit i
  wikien. Begge bliver pushet.
- **Sikkerhed:** En rettelse bliver droppet, hvis den indeholder webnøglen, ntfy-emnet, en API-nøgle,
  brugernavnet, en lokal sti, en IP-adresse, et rigtigt Tailscale-navn eller en e-mailadresse.
- **Dine egne ændringer:** Har du selv ucommittede ændringer i README'en, springes den over den gang.

Kommandoer:
```powershell
python docs_sync.py --install     # læg hooken ind (gjort)
python docs_sync.py --uninstall   # fjern den igen
python docs_sync.py --dry-run     # vis hvad der ville blive ændret, uden at skrive noget
```

Slå det fra for et enkelt commit med `$env:ORCH_DOCS_SYNC = "0"`, eller helt med en tom fil
`.docs-sync-off` i orchestrator-mappen. Loggen ligger i `.git\docs-sync.log`.

## Billedværktøj: workeren kan få beskrevet billeder

Worker-modellerne (qwen4, DeepSeek) kan ikke se billeder. Derfor kan workeren køre
`python .orch\logs\bridge\se_billede.py <billedfil> "<spørgsmål>"`, fx på et screenshot fra
testen. Orchestratoren sender billedet til en billedmodel og giver workeren en
tekstbeskrivelse tilbage: al tekst ordret, layout og farver, og om billedet ser sort,
tomt eller forkert ud.

- Model: `qwen4-35b-64k` (37 GB, i Ollama). En indlæst Qwen4 bruges, som den er. Skift til `qwen2.5vl:7b` (lille og hurtig, ligger ved siden af workeren) eller `hy4-flash` på Orchestrator-fanen.
- `hy4-flash` kører i skyen på OpenCode Go (kræver `OPENCODE_GO_API_KEY`): få sekunder pr. billede, og intet på grafikkortet. Billederne sendes
  til skyen. Er skyen slået fra i projektet, eller svarer den ikke, tager `qwen2.5vl:7b` over.
- Video (mp4/webm/mov/avi/mkv) ses som 8 enkeltbilleder uden lyd og kræver OpenCV.
- Kører workeren på Strata, giver Strata slip på grafikkortet imens og startes igen bagefter. Det tager ekstra tid,
  og workeren skal læse sin prompt forfra.
- Kun filer i projektmappen; højst 15 billeder pr. forsøg (`ORCH_VISION_MAX`).
- Hovedvinduet viser `👁 billede <fil> beskrevet af ... (N s)`.
- Beskrivelsen kan tage fejl i detaljer. Testen afgør stadig, om opgaven er bestået.

## Ustabile tests, løkker og afbrudte forsøg

- **Ustabil test:** Har testen fejlet tidligere i samme opgave, køres den en gang til, når den
  består. Fejler gentagelsen, tæller det som fejlet med beskeden "USTABIL TEST", så workeren og
  planlæggeren ved, at testen eller koden er timing-afhængig. `ORCH_TEST_RECHECK=always` gentager
  efter hver bestået test, `never` slår det fra.
- **Modellen går i ring:** Proxyen advarer med "⚠ modellen gentager sig", når de sidste 400 tegn
  af et modelkald allerede er skrevet 2 gange før i samme kald. Orchestratoren advarer også, når
  workeren kalder samme værktøj med præcis de samme argumenter 3 gange i træk. Begge dele giver
  én push-besked pr. forsøg. Workeren bliver ikke stoppet; det afgør du.
- **Afbrudt forsøg:** Stopper orchestratoren midt i et forsøg (Ctrl+C, lukket vindue, dræbt
  proces), tæller forsøget ikke med, når du starter igen.

## Cloud-worker: DeepSeek tager de sværeste opgaver

De fleste opgaver kører på den lokale model. To slags opgaver kører i stedet på DeepSeek's
API (`deepseek-flash` med tænkning slået til), i samme dsh-sandkasse og med samme regler:
- **☁-opgaver:** Planlæggeren markerer højst 4 opgaver pr. milepæl som de sværeste eller
  vigtigste. De står med ☁, når du godkender milepælen; skriv fx "M5.T2 lokalt" som rettelse,
  hvis du vil ændre det.
- **Eskalering:** Har den lokale model fejlet en opgave 2 gange, tager DeepSeek over (højst 2
  forsøg) og bygger videre på de ucommittede ændringer.

Efter hvert cloud-forsøg skriver orchestratoren antal tokens og en anslået pris i dollar
(ud fra DeepSeek's prisside, inkl. billigere off-peak-tider). Alle forsøg logges i
`.orch\logs\cloud-usage.jsonl`. Live-visningen virker også for cloud-opgaver.

Projektets kode sendes til DeepSeek i de opgaver, der kører i skyen. Nøglen er den samme
`DEEPSEEK_API_KEY`, som planlæggeren bruger. Din egen dsh-konfiguration ændres ikke:
orchestratoren skriver sin egen `.orch\logs\dsh-cloud.patch.yml`.

- `--no-cloud` kører alt lokalt.
- **Kun til reviews** (⚙ → Cloud-worker): den lokale model laver alle opgaver, også dem planlæggeren har mærket ☁, og sky-modellerne laver stadig reviews. Koden sendes altså til dem, der gennemgår. En opgave, der bliver ved med at fejle, flyttes ikke til skyen. Vælger du en lokal model under **Worker** i toppen, bliver det sat sådan af sig selv, så dine reviews fortsætter. Er planlæggeren også lokal, eller har du selv valgt **Slet ikke**, forbliver alt på pc'en.
- `ORCH_CLOUD_MAX` (standard 4) er antal ☁-opgaver pr. milepæl.
- **Claude som fast worker:** Vælg Claude · Opus eller Claude · Haiku under Worker i toppen (eller ⚙ → Worker). Claude Code løser så alle opgaver på dit abonnement, uden sandkasse. DeepSeek laver stadig reviews, medmindre Cloud-worker er slået fra. Når abonnementets grænse er nået, venter kørslen, til den åbner igen; vælg en anden worker for at fortsætte med det samme. Er Claude Code ikke logget ind, spørger siden (log ind med `claude auth login`).
- **Claude Code ved eskalering:** Når en opgave er eskaleret til Claude (🟠), bliver Claudes session gemt. Loggen skriver `🟠 Claude-session: <id>`, og du kan åbne hele samtalen bagefter med `claude --resume <id>` i en terminal i projektmappen.
- `--cloud-only` (eller `ORCH_CLOUD_ONLY=1`): alle opgaver kører på DeepSeek, og den lokale model bruges ikke af workeren. Planlæggeren markerer alle opgaver med ☁, og der er ingen eskalering. Kan DeepSeek-workeren ikke startes (fx ingen API-nøgle), stopper den i stedet for at falde tilbage til den lokale model.
- `ORCH_WORKER_EFFORT` (⚙ → Worker-tænkning) er workerens tænkeniveau: `off`, `low`, `medium`, `high` eller `max`. Det gælder alle workere, også lokale modeller og Claude. Skrues der ned, gælder det ikke opgaver, der sendes videre til skyen eller Claude. Tom = modellens egen standard. Det gamle navn `ORCH_CLOUD_EFFORT` virker stadig.
- `ORCH_PLANNER_EFFORT` (⚙ → Planlægger-tænkning) er planlæggerens tænkeniveau, når den planlægger en milepæl: `off`, `low`, `medium`, `high` eller `max`. Det virker hos alle udbydere; har modellen ikke niveauet, bruges det nærmeste. Tom = modellens egen standard.
- `ORCH_CLOUD_MODEL` vælger en anden model (fx `deepseek-v4-pro`, dyrere).
- `ORCH_CLOUD_CONTEXT_K` (standard 256) er den kontekst, dsh planlægger efter; modellen kan 1M,
  men grænsen holder prisen nede.

## Cloud-review af tests og milepæle

Når Cloud-worker står på Til, Kun sky eller Kun til reviews, laver DeepSeek også to slags review. Test-reviewet kan i stedet
laves af Claude (på dit abonnement, aldrig på en API-nøgle), NVIDIA eller Gemini (gratis), OpenCode Go (dit abonnement) eller en lokal model
(gratis, også uden sky): vælg under ⚙ → Kontrol → Hvem laver test- og rapport-review, eller med
`ORCH_TEST_REVIEWER` = `deepseek`, `claude`, `nvidia`, `gemini`, `opencode` eller `local`. Claude-modellen er Sonnet, eller den, du vælger
samme sted (`ORCH_TEST_REVIEW_CLAUDE_MODEL`). Svarer Claude, NVIDIA, Gemini eller OpenCode ikke, tager DeepSeek reviewet. Det er almindelige API-kald, så reviewet kan ikke ændre noget i projektet:
- **Test-review:** Skriver eller ændrer en opgave en test (testkommandoens script, eller
  `test_*`, `selftest_*`, `check_*`, `tests/`), gennemgås testen, så snart den består hos workeren: tester den virkelig
  "færdig når", kan den bestå selvom koden ikke virker, er den ustabil, er der rester af
  diagnose? Workeren får vigtige fund om programmet med det samme, én gang, og retter
  dem i samme session. Fund om, hvordan dokumentation testes, noteres kun. Ventetiden tæller ikke med
  i workerens timeout. Med Claude som worker kommer reviewet først, når den er færdig.
- **Rapport-review (reverse engineering):** Rapporttesten beviser, at de citerede kodestumper findes, ikke at
  forklaringen er rigtig. Når den består, sammenligner den samme model derfor rapporten med de metoder, den nævner.
  Vigtige fund går til workeren med det samme, én gang, og kan blive til lærte regler; mindre fund noteres i opgavens
  detaljer. Koster ca. 1-3 cent pr. rapport hos DeepSeek. Slås til under ⚙ → Kontrol → Review af rapporter
  (`ORCH_REVIEW_REPORTS=1`). Det er til i nye projekter, der må bruge skyen, og fra i helt lokale og i ældre projekter.
  Programmer i maskinkode (Ghidra) gennemgås ikke.
- **Craft Anything til workeren:** Er Craft Anything installeret, kan workeren (dsh eller Claude) få 13
  værktøjer til at læse færdige programmer (exe, dll, apk, arkiver). De kan kun læse, og kun filer i projektmappen.
  De koster ca. 4.300 tokens ekstra i hvert modelkald. Slås til under ⚙ → Kontrol → Craft Anything til workeren
  (`ORCH_CRAFT_ANYTHING=1`). Det er til i nye reverse engineering-projekter, dog ikke
  til Amiga-programmer, som det ikke kan læse, og fra i alle andre.
- **Milepæls-review:** Når milepælens sidste opgave er bestået, gennemgås hele milepælens diff.
  Er den for stor til ét review, kommer programkoden først, så tests, data og til sidst dokumenter.
  Giver review-modellen (OpenCode Go eller NVIDIA) intet nyt i 5 minutter, tager DeepSeeks egen API reviewet (`ORCH_STALL_S`).
  Fundene vises før "Planlæg næste?", står i `.orch\logs\review-M<n>.md`, kommer med i
  dokumentationen, og planlæggeren får de vigtige med, så næste milepæl starter med at rette dem.

Prisen står efter hvert review og i `cloud-usage.jsonl` (prøvekørslerne kostede ca. 1 cent
pr. review). `ORCH_REVIEW_TESTS=0` og `ORCH_REVIEW_MILESTONE=0` slår dem fra hver for sig;
`--no-cloud` slår begge fra (undtagen et lokalt test-review).

## Nye regler uden genstart

`run` starter selve orchestratoren som en underproces. Mellem opgaverne (og før en ny
milepæl planlægges) tjekker den, om `orchestrator.py` eller `liveproxy.py` er ændret. Er de
det, og kan den nye kode oversættes, gemmer den sin tilstand og starter forfra på den nye
kode ("↻ Ny orchestrator-kode fundet"). Den opgave, der kører, bliver altid gjort færdig
først. Har den nye kode en syntaksfejl, fortsætter den på den gamle og siger det én gang.
En PAUSE-fil bliver ikke slettet ved sådan en genstart.

**Vælg model til hver reviewer:** Klik på reviewerens knap i topbjælken (computer), eller brug Indstillinger → Kontrol.
**Højreklik** på knappen slår revieweren fra (rød cirkel med sort streg) og til igen med samme model. Under en kørsel gælder det fra næste forsøg eller opgave, ligesom de andre indstillinger.
Er snydvagten slået fra, stopper vagten stadig mistænkelige ændringer, men så venter kørslen på, at du svarer.
Milepæl, fejl, karakter til workeren og snydvagten kan hver få sin egen model: `ORCH_MILESTONE_REVIEWER`,
`ORCH_FAIL_REVIEWER`, `ORCH_WORKER_SCORE` og `ORCH_GUARD_JUDGE`, skrevet som `udbyder:model`, fx `claude:opus`,
`deepseek:deepseek-v4-pro` eller `local:qwen4-35b-64k`. Uden et valg er alt som før. Svarer den valgte model ikke, tager
DeepSeek milepæl og fejl; snydvagten spørger så planlæggeren og derefter Claude. En lokal model har ingen reserve, for
koden skal blive på pc'en, og som snydvagt giver den kun et råd. Fejl-review kan ikke være lokalt, fordi
workerens model ligger på grafikkortet imens; `ORCH_FAIL_REVIEWER=off` slår det fra.
Færdig-tjekket har `ORCH_FINISH_JUDGE` (⚙ → Hvem laver færdig-tjekket). Standard er `claude:opus`, og `off` giver kun testen og fakta.

**Når projektet er færdigt:** Siden viser »🏁 færdigt« med planlæggerens begrundelse. Tryk Start eller **🏁 Færdig-tjek** i projektlisten for at få
den afsluttende test kørt, se fakta og få en model til at holde målet op mod projektet. **📦 Arkivér** lægger projektet nederst i listen; filer og
karakterer bevares, og **↩ Hent frem** tager det tilbage.

## Review af fejlede tests

Fejler en testkørsel, som workeren har bedt om (test-broen), kigger DeepSeek på opgaven,
testoutputtet og ændringerne indtil nu, og sender sit bud på årsagen og næste skridt med
tilbage til workeren sammen med resultatet. Det samme sker, når orchestratorens egen test
fejler, før opgaven sendes tilbage til workeren. Højst `ORCH_FAIL_REVIEWS` (standard 3) pr.
forsøg, og den samme fejl med de samme ændringer reviewes kun én gang. Prøven på M2.T6's
fejl tog 40 sekunder og kostede ca. et halvt cent.

## Når workeren ikke kom i gang eller intet lavede

- **Infrastrukturfejl:** Svarer workeren med en fejl som "SERVER: 502", "Ollama ikke
  tilgængelig" eller "intet svar fra worker", og har den ikke ændret noget, tæller forsøget
  ikke, og testen køres ikke. Er Ollama nede, venter orchestratoren (push-besked én gang) og
  kører forsøget om, når Ollama svarer igen. Højst 3 gange pr. opgave.
- **Ingen ændringer:** Består testen, uden at workeren har ændret nogen filer (ud over
  `.orch`), bliver opgaven ikke committet som færdig af sig selv. Den spørger: `r` prøv igen
  (workeren får besked om at lave selve opgaven), `d` godkend som færdig, `q` stop.

## Live-visning i terminalen

Med dsh-workeren (standard) viser terminalen løbende, hvad workeren gør:

```
[22:22:52]     ▸ write: tools\dc6.py
[22:26:50]     ▸ pwsh: python tools\dc6.py --check  [kontekst 21k/256k = 8%]
[22:27:08]     » RESULTAT: Round-trip OK for 40 filer ...
[22:27:08]     worker brugte 3 trin, største kontekst 21k af 256k (8%)
```

- `▸` er et værktøjskald (skriv fil, kør kommando osv.), `»` er tekst fra workeren,
  `✘` er en fejl.
- Konteksten er den, workeren havde ved sidste afsluttede trin. Kontekstvinduets
  størrelse hentes fra Ollama (den indlæste model). Sæt `ORCH_CONTEXT_MAX` for at
  overstyre den.
- Alle hændelser gemmes i `.orch\logs\<opgave>-<forsøg>.events.jsonl`.

### Se modellen skrive (`live`)

`live` viser også planlæggerens kald (planlægning, reviews, dokumentation og vurdering af fejlede opgaver), mens DeepSeek skriver dem: tænkningen og selve svaret. De ligger i `.orch\logs\planner-*.live.txt`, og vinduet skifter selv mellem planlægger og worker. Under lange planlægger-kald skriver hovedvinduet en hjertelinje hvert minut.


Linjerne ovenfor kommer først, når modellen er færdig med et trin, og det kan tage
20 minutter eller mere. For at se teksten, mens den bliver skrevet, starter
orchestratoren en lille proxy mellem dsh og Ollama. Proxyen sender alt uændret
videre og skriver samtidig modellens tekst (tænkning, svar og værktøjskald) i
`.orch\logs\<opgave>-<forsøg>.live.txt`.

Følg den i et andet PowerShell-vindue:

```powershell
python orchestrator.py live <projekt>
```

Den viser slutningen af den nyeste live-fil og skifter selv til næste opgave.
Ctrl+C stopper kun visningen, ikke orchestratoren.

Hjertelinjen i hovedvinduet viser også, hvad modellen laver:

```
worker arbejder ... 12 min · tænker · 3.412 tokens (19 tok/s) · "…sidste tekst"
worker arbejder ... 14 min · modellen læser prompten (2 min, intet output endnu)
worker arbejder ... 16 min · venter på testresultat · 2 min af op til 30 min
⚠ modelkald #7 blev afbrudt af dsh efter 10.0 min (11800 tokens) – timeout?
```

- Proxyen kobles på med `--patch .orch\logs\dsh-live.patch.yml`. Filen er en kopi af
  `llm-pi-ai`-afsnittet i `%USERPROFILE%\.dsh\profiles\headless\cordis.patch.yml`,
  hvor kun Ollama-adressen er ændret. Din egen dsh-konfiguration ændres ikke.
- `ORCH_NO_LIVE=1` slår proxyen fra.
- Samme overlay hæver to af dsh's grænser for Ollama til 60 minutter
  (`ORCH_DSH_MODEL_TIMEOUT_MIN`): `timeoutMs` (hele kaldet, normalt 10 min) og
  `streamIdleTimeoutMs` (stilhed fra modellen, normalt 5 min). Ollama sender et
  værktøjskald samlet, når det er færdigt. Skriver modellen en hel fil på én gang, er der
  derfor stille i mere end 5 minutter, og så gav dsh op og startede trinnet forfra igen og
  igen. Slår du proxyen fra, gælder de gamle grænser igen.
- Er der stille i mere end 90 sekunder, skriver hjertelinjen "stille i N min" og hvorfor.
  Proxyen sender et lille signal hvert 30. sekund. Har dsh lagt på, lukker proxyen kaldet
  til Ollama, så modellen ikke regner videre på et svar, ingen venter på.

## Se hvor meget kontekst workeren har brugt

```powershell
node kontekst.mjs C:\sti\til\projekt --watch
```

Viser model, brugte tokens af kontekstvinduet, antal trin og kompakteringer for den
nyeste dsh-session i projektet, hvert 30. sekund (uden `--watch`: én gang). Tallet
opdateres efter hvert trin, ikke mens modellen tænker.
