# Orchestrator <a href="README.en.md"><img src="docs/flags/gb.svg" align="right" height="22" alt="English" title="English"></a> <a href="README.md"><img src="docs/flags/dk.svg" align="right" height="22" alt="Dansk" title="Dansk"></a>

**En "slavepisker" til AI-kodeagenter.** Du skriver et mål for et projekt. Orchestratoren
deler målet op i milepæle og små opgaver og giver hver opgave til en kodeagent med en
frisk, tom kontekst. Derefter kører den selv opgavens test, committer i git, når testen
består, og spørger dig ved hver milepæl.

Den er lavet til at køre i mange timer uden opsyn, fx om natten, på en lokal model
(Ollama), i skyen (DeepSeek) eller en blanding. Du følger med og svarer fra telefonen.

> Brugerfladen og dokumentationen er på dansk. Den fulde manual står i [BRUG.md](BRUG.md).
> *[Read this in English](README.en.md).* · 📖 [Wiki (engelsk)](https://github.com/kackbeam/orchestrator/wiki)

![Websiden på en computer: milepælens fremskridt, tid, pris og opgaver](docs/screenshots/desktop-plan.png)

<p align="center">
  <img src="docs/screenshots/phone-plan.png" width="32%" alt="Plan på telefonen">
  <img src="docs/screenshots/phone-live.png" width="32%" alt="Live-visning med to-do på telefonen">
  <img src="docs/screenshots/phone-plan-tasks.png" width="32%" alt="Opgaver i milepælen på telefonen">
</p>

---

## Indhold

- [Hvorfor](#hvorfor)
- [Sådan virker den](#sådan-virker-den)
- [Funktioner](#funktioner)
- [Krav](#krav)
- [Installation](#installation)
- [Kom i gang](#kom-i-gang)
- [Målfilen](#målfilen)
- [Kommandoer](#kommandoer)
- [Websiden](#websiden)
- [Adgang hjemmefra (Tailscale)](#adgang-hjemmefra-tailscale)
- [Push-beskeder (ntfy)](#push-beskeder-ntfy)
- [Sikkerhed og kontrol](#sikkerhed-og-kontrol)
- [Hvor ligger tingene](#hvor-ligger-tingene)
- [Indstillinger](#indstillinger)
- [Pris](#pris)
- [Begrænsninger](#begrænsninger)
- [Filer i repoet](#filer-i-repoet)

---

## Hvorfor

Kodeagenter er gode til små, afgrænsede opgaver, men de får problemer med store projekter:
- konteksten løber fuld
- de glemmer målet
- de erklærer opgaven løst uden at den er det
- de svækker testen, så den består

Orchestratoren løser det ved at dele arbejdet op:

- **Planlæggeren** kender hele målet, men skriver ikke kode. Hvert kald starter forfra
  fra filerne, så den løber aldrig tør for kontekst.
- **Workeren** får én lille opgave ad gangen med en tom kontekst.
- **Scriptet selv** kører testen og afgør, om opgaven er bestået. Det er ikke modellen,
  der afgør det.
- **Du** godkender hver milepæl og bliver spurgt, når noget ser mistænkeligt ud.

## Sådan virker den

```mermaid
flowchart TD
    G[Målfil: mål.md] --> P[Planlægger<br/>DeepSeek / Claude / lokal]
    P -->|én milepæl med 2-8 opgaver| A{Du godkender<br/>eller retter}
    A -->|rettelser| P
    A -->|ja| W[Worker<br/>dsh eller Hermes, frisk kontekst]
    W --> T[Orchestratoren kører opgavens test]
    T -->|fejler| R[Nyt forsøg med fejlen<br/>eller eskalering til skyen]
    R --> W
    T -->|består| V[Test-review + snyd-vagt]
    V -->|ok| C[git commit]
    V -->|mistænkeligt| A2{Du afgør}
    A2 --> C
    C -->|næste opgave| W
    C -->|milepæl færdig| M[Milepæls-review,<br/>analyse.md + HANDOVER.md]
    M --> P
```

1. **Planlægning.** Planlæggeren læser målet, `HANDOVER.md`, `analyse.md`, git-loggen og
   tidligere forløb. Den foreslår **én milepæl ad gangen** med 2-8 små opgaver. Hver opgave
   har en prompt, de filer den må røre, en testkommando og et "færdig når".
2. **Godkendelse.** Du svarer ja, stop eller skriver rettelser, og så planlægger den igen.
3. **Udførelse.** Hver opgave kører i en ny worker-session med tom kontekst.
4. **Test.** Orchestratoren kører selv testen. Består den, bliver ændringerne gennemgået og
   committet.
5. **Fejl.** Workeren får et nyt forsøg med testfejlen. Fejler den igen, kan en stærkere
   cloud-model tage over, eller planlæggeren deler opgaven op, springer den over eller
   spørger dig.
6. **Dokumentation.** Når en milepæl er færdig, bliver dens diff gennemgået. Planlæggeren
   skriver så et afsnit i `analyse.md` og en ny `HANDOVER.md`, før næste milepæl
   planlægges.

Al tilstand ligger i `<projekt>/.orch/`. Du kan stoppe når som helst og fortsætte senere,
hvor du slap.

## Funktioner

| | |
|---|---|
| 🧭 **Milepæl for milepæl** | Planlæggeren planlægger kun næste skridt og bruger det, der faktisk skete. |
| 🧪 **Testen afgør** | En opgave er først færdig, når orchestratorens egen kørsel af testen består. |
| 🔁 **Nye forsøg og eskalering** | Efter 2 lokale fejl kan sky-modellen tage over og bygge videre på ændringerne. |
| ☁️ **Lokal, sky eller blandet** | Ollama-model lokalt, sky-model (DeepSeek eller NVIDIA NIM), eller kun sky (`--cloud-only`). |
| 🌐 **Valgfri sky-provider** | DeepSeek er standard; med `ORCH_CLOUD_PROVIDER=nvidia` bruger planlægger, cloud-worker og reviews NVIDIA NIM — eller en anden OpenAI-kompatibel API via `ORCH_CLOUD_BASE_URL`. |
| 🕵️ **Snyd-vagt** | Stopper, hvis testfiler ændres uden lov, eller der dukker diagnose- og mock-kode op. |
| 🔍 **Review** | En cloud-model gennemgår nye tests og hver færdig milepæl. |
| 📱 **Webside til telefonen** | Log, live-visning af modellen, plan, svar på spørgsmål, pause og indstillinger. |
| 🔔 **Push-beskeder** | Besked via ntfy, når den stopper, spørger om noget eller sidder fast. |
| 🗂️ **Flere projekter** | Én fælles webside til alle projekter. Start og pause fra telefonen. |
| 🌉 **Test-bro** | Workeren kører i en sandkasse, men kan få opgavens egen test kørt uden for den, fx til browsertests. |
| 👁️ **Billedværktøj** | Workeren kan få et screenshot beskrevet af en lille billedmodel. |
| ⏸️ **Pause og genoptag** | Stop efter opgaven, efter milepælen eller på et klokkeslæt. `run` fortsætter, hvor den slap. |
| 💰 **Prisoverblik og budgetloft** | Tokens og pris efter hvert cloud-kald (DeepSeek-priser; NVIDIA vises som $0,00 uden priskonfiguration). Med et dagsbudget kører resten af døgnet lokalt, når det er brugt. |
| 📝 **Tip til workeren** | Send en besked fra websiden; den kommer med i workerens næste modelkald og senere forsøg. |
| 🌅 **Morgenrapport** | Push og kort på websiden med nattens resultat: bestået, fejlet, pris og om noget venter. |
| 🧾 **Opgavedetaljer og tidslinje** | Commit-diff, testoutput og review pr. opgave, og en tidslinje over forsøgene i Plan. |
| ⏭️ **Projektkø** | Flere projekter i kø, der starter af sig selv, når det kørende stopper. |
| 👆 **Svar fra push** | Spørgsmålets valg (fx Ja / Commit) er knapper i push-beskeden, med engangskoder. |
| 🧪 **Modeltest** | Giv planlægger- og worker-modeller de samme testopgaver, få point og sammenlign dem på en resultattavle. |
| 📟 **Modelstatus** | Øverst på siden: hvad workeren laver i almindeligt sprog (også testkørsler og en igangværende test uden for sandkassen), og en bjælke med ur, når den venter på et job. |
| 🛑 **Stop-årsag** | Når kørslen stopper, viser statuskortet hvorfor og hvornår — fx »Du satte pause efter opgaven«, en planlagt pause eller en fejl. |
| 🧭 **Stående instrukser** | Skriv regler under ⚙, som planlæggeren følger ved hver milepæl. |

## Krav

- **Windows 10/11.** Den er udviklet og testet på Windows med PowerShell. Det meste er
  ren Python, men stier og hjælpescripts går ud fra Windows.
- **Python 3.12+.** Kun standardbiblioteket; der er ingen `pip install` til selve orchestratoren.
  `--planner claude` og Claude-analysen kræver dog pakken `anthropic` (`pip install anthropic`).
- **Git** i PATH. Projektet skal være et git-repo, eller blive det ved `init`.
- **En worker:**
  - DeepSeek Harness (`dsh`) med en `headless`-profil (standard), eller
  - Hermes Agent (`hermes -z`), valgt med `--worker hermes`.
- **En planlægger** (mindst én):
  - DeepSeek API, med `DEEPSEEK_API_KEY` (standard; billig)
  - NVIDIA NIM, med `NVIDIA_API_KEY` og `ORCH_CLOUD_PROVIDER=nvidia` (samme OpenAI-kompatible API)
  - Claude, via `ANTHROPIC_API_KEY` eller Claude Code
  - en lokal model i Ollama (`--planner local`; gratis, men svagere)
- **Valgfrit:**
  - [Ollama](https://ollama.com) til lokale worker-modeller og billedmodellen
  - [ntfy](https://ntfy.sh) til push-beskeder
  - [Tailscale](https://tailscale.com) til at bruge websiden uden for huset (se [Adgang hjemmefra](#adgang-hjemmefra-tailscale))
  - Node.js til `kontekst.mjs`

## Installation

```powershell
git clone https://github.com/kackbeam/orchestrator.git
cd orchestrator

# API-nøgle til planlæggeren (og cloud-workeren)
setx DEEPSEEK_API_KEY "din-nøgle"

# Valgfrit: NVIDIA NIM i stedet for DeepSeek (OpenAI-kompatibel)
# setx ORCH_CLOUD_PROVIDER nvidia
# setx NVIDIA_API_KEY "din-nøgle"

# Valgfrit: den fælles webside starter automatisk ved login
.\autostart.ps1
```

Åbn en ny terminal efter `setx`, så nøglen er tilgængelig.

## Kom i gang

1. **Skriv en målfil** til dit projekt, fx `mål.md` (se [Målfilen](#målfilen)).
2. **Initialisér projektet:**
   ```powershell
   python orchestrator.py init C:\sti\til\projekt --goal-file C:\sti\til\projekt\mål.md
   ```
3. **Start:**
   ```powershell
   python orchestrator.py run C:\sti\til\projekt
   ```
4. **Godkend** den første milepæl i terminalen eller på websiden (linket bliver skrevet ved
   start).
5. **Følg med** fra telefonen, og svar, når den spørger.

Stop pænt med `python orchestrator.py pause C:\sti\til\projekt`. Den gør den aktuelle opgave
færdig, committer og stopper. `run` fortsætter bagefter.

## Målfilen

Målfilen er det vigtigste input. Jo klarere rammer, jo bedre planer. Et godt mål har:

- **Mål:** hvad projektet skal kunne, i et par sætninger.
- **Faste rammer:** sprog, framework, hvad der ikke må ændres, hvad der kræver brugerens ja.
- **Mappestruktur:** hvor tingene skal ligge.
- **Faser:** den grove rækkefølge. Planlæggeren laver milepæle ud fra dem.
- **Test-miljø og begrænsninger:** hvad der kan testes automatisk, og hvad der ikke kan.
- **Brugerens regler:** fx "commit pr. trin", "dokumentér i analyse.md", "ingen downloads".

Der er et kort eksempel i [examples/mål-eksempel.md](examples/mål-eksempel.md).

## Kommandoer

```powershell
python orchestrator.py init   <projekt> --goal-file mål.md [--offset N]
python orchestrator.py run    <projekt> [--planner deepseek|claude|local] [--worker dsh|hermes] [--no-cloud | --cloud-only]
python orchestrator.py status <projekt>
python orchestrator.py pause  <projekt>
python orchestrator.py svar   <projekt> <tekst>
python orchestrator.py live   <projekt>
python orchestrator.py web    [<projekt>] [--port N] [--wait] [--stop]
python orchestrator.py notify
python orchestrator.py doctor [<projekt>]

python bench.py planner --kind deepseek|claude|local [--model M] [--cases quick|full]
python bench.py worker  --kind cloud|local [--model M] [--cases quick|full]
```

| Kommando | Gør |
|---|---|
| `init` | Opretter `.orch/` med målet. `--offset N` hvis N milepæle allerede er lavet uden orchestratoren. |
| `run` | Planlægger, udfører, tester og committer, til du stopper den, eller den spørger dig. |
| `status` | Viser milepæl, opgaver og status. |
| `pause` | Stopper efter den opgave, der kører nu. |
| `svar` | Besvarer et ventende spørgsmål fra et andet vindue. |
| `live` | Viser modellens tekst og tænkning i terminalen, mens den skriver. |
| `web` | Starter websiden. Uden projekt: den fælles side for alle projekter. |
| `notify` | Opsætter og tester push-beskeder. |
| `doctor` | Tjekker opsætningen uden at starte en kørsel: git, dsh, PowerShell, Ollama, nøgler, port, web-token og evt. et projekt. |
| `bench.py` | Modeltest af en planlægger- eller worker-model; resultaterne vises under ⚙ på websiden. |

## Websiden

`run` starter selv en webside på port 8765. Der er også en fælles side, der kører altid og
viser alle projekter.

- **Modelstatus (top-kortet):** hvad workeren laver lige nu i almindeligt sprog ("Retter kode",
  "Kører tests", "Venter på et baggrundsjob" …) med et lille sjovt ord ved siden af, tid,
  kontekstforbrug og milepælens fremskridt. Venter workeren på et værktøj med en tidsgrænse,
  fyldes en bjælke op med et ur, fx ⏳ 3:12 / 10:00. Kører en test uden for sandkassen, står det
  med et ur i statuskortet (den aktive del af fremskridtsbjælken bliver gulstribet).
  Når orchestratoren er stoppet, viser kortet hvorfor og hvornår ("kl. 22:14 · Du satte pause
  efter opgaven …"), så du kan se forskel på, om det var dig, en fejl eller en planlagt pause.
- **☀️ Skærm:** holder telefonens skærm tændt, mens siden er åben (kræver https via Tailscale).
- **Log:** alt det, konsollen viser, med filtrene Alle, Vigtige og Fejl.
- **Live:** modellens overvejelser og handlinger, mens den skriver.
- **Plan:** milepælens opgaver med status.
- **⚙ Indstillinger:** planlægger, worker, modeller, cloud, reviews, timeouts og dagsbudget.
  Ændringer slår igennem fra næste opgave. Her ligger også **🧪 Modeltest** (se nedenfor).
- **Spørgsmål:** knapper til godkendelse og et felt til rettelser.
- **Projektvælger:** skift mellem projekter, og start eller sæt dem på pause. Der kører kun ét
  ad gangen; et nyt kan sættes i kø.
- **▶ Start:** når det viste projekt er stoppet, bliver **⏸ Pause** nederst på siden til **▶ Start**.
- **Forbindelse:** pillen ved projektnavnet viser "kører", "stoppet", "venter på dig" … eller
  "ingen forbindelse", hvis siden to gange i træk ikke kan nå webside-processen. Den fælles
  webside logger til `web-service.log`, så det kan ses, hvorfor den stoppede eller ikke kom op.

Siden følger med, mens modellen arbejder, og opdaterer sig selv, når `webview.py` ændres.
Den er bygget til telefonen først, men fungerer også på en stor skærm. På en bred skærm står
alle faner i én fælles kolonne på midten, og Live viser sine tre vinduer side om side.

| Plan | Live | Indstillinger |
|---|---|---|
| ![Plan](docs/screenshots/phone-plan.png) | ![Live](docs/screenshots/phone-live.png) | ![Indstillinger](docs/screenshots/phone-settings.png) |

**Live** viser modellens overvejelser, dens handlinger (læs, ret, kør) og en to-do-liste. På
telefonen står de over hinanden, og skillelinjerne kan trækkes. På computeren står de som tre
lige store vinduer side om side.

![Live-visning på en computer](docs/screenshots/desktop-live.png)

**Log** samler hver opgave i en sektion med status, forsøg, antal værktøjskald og tid.

![Log på en computer](docs/screenshots/desktop-log.png)

### Modeltest

Under ⚙ ligger kortet **🧪 Modeltest**. Vælg 🧠 Planlægger eller 🛠 Worker og en model, og tryk
**Hurtig test** (én opgave) eller **Fuld test** (let, mellem og svær). Alle modeller får præcis
de samme opgaver:

- **Planlægger:** planlægger første milepæl for tre opdigtede projekter med orchestratorens egen
  prompt. Point = 40 % automatiske tjek (felter, test, filer, størrelse, dækning) + 60 % en
  dommer fra den valgte sky-provider (DeepSeek eller NVIDIA NIM), der bedømmer dækning,
  opgavestørrelse, selvstændighed, testbarhed og rækkefølge.
- **Worker:** løser fem små kodeopgaver i et midlertidigt git-projekt, i sandkassen og med
  test-broen: romertal med CLI, fejlretning af en kassebog, en binær rammeparser, en
  faktura-motor med øre-præcision, moms/rabat og CLI samt en korteste-vej-algoritme med
  leksikografisk tie-break. Point = synlig test (30 ved 1. forsøg, 20 ved 2.), en skjult test,
  som workeren ikke kan se (op til 60), og en ren ændring for snyd-vagten (10).

Sky-valgene i listen kommer fra den valgte sky-provider (`ORCH_CLOUD_PROVIDER`): DeepSeek
eller NVIDIA NIM med providerens modeller fra `/models` — både som planlægger og worker.

**🏆 Resultattavlen** sorterer modellerne efter point og viser provider og model, tid,
point pr. minut, tokens/s og pris; ved lige point rangeres den hurtigste først. Tryk på en
model for dommerens begrundelse og selve planen. Tryk 🗑 to gange på et enkelt testresultat for
at slette det. En lokal test venter, hvis et projekt bruger grafikkortet. Det samme kan køres fra
kommandolinjen med `bench.py` (se Kommandoer).

**Adgang** kræver en hemmelig nøgle. Første gang åbner du linket med `?k=…`, og derefter
husker browseren den. Åbn aldrig porten i routeren; brug Tailscale (se nedenfor).

## Adgang hjemmefra (Tailscale)

Med [Tailscale](https://tailscale.com) kan du nå websiden fra telefonen overalt, uden at
åbne noget i routeren. Installer Tailscale på PC'en og telefonen, log ind med samme konto,
og kør på PC'en:

```powershell
tailscale serve --bg 8765
```

Siden ligger så på `https://<pc-navn>.<dit-tailnet>.ts.net`, med et rigtigt https-certifikat,
og kan kun nås fra dine egne enheder. Orchestratoren finder selv adressen og bruger den i
push-beskederne, så et tryk på en besked åbner siden.

**Bruger telefonen en anden VPN (fx Mullvad)?** Android tillader kun én VPN ad gangen, så
Tailscale og Mullvad kan ikke køre samtidig. Så kan du bruge **Tailscale Funnel** i stedet:

```powershell
tailscale funnel --bg 8765
```

Det gør samme adresse tilgængelig fra hele internettet, så telefonen kan nå den gennem
Mullvad. Siden er stadig beskyttet af den hemmelige nøgle (uden den får man kun "Ingen
adgang"), og ændringer som svar og pause kræver desuden cookien. Slå det fra igen med
`tailscale funnel --https=443 off` og derefter `tailscale serve --bg 8765`.

Hjemme på samme Wi-Fi kan du også slå *Lokal netværksdeling* til i Mullvad og bruge
`http://<pc-ens-ip>:8765` direkte.

## Push-beskeder (ntfy)

```powershell
python orchestrator.py notify   # opretter et tilfældigt emne i notify.txt
# abonnér på emnet i ntfy-appen
python orchestrator.py notify   # sender en testbesked
```

Du får besked, når orchestratoren stopper, spørger om noget, går ned, eller når en opgave
har kørt for længe uden at bestå. Beskederne indeholder kun projektnavn, opgave-id og en
kort grund, aldrig kode.

## Sikkerhed og kontrol

- **Testen kører uden for modellen.** Workeren kan ikke selv erklære en opgave bestået.
- **Snyd-vagt før commit.** Orchestratoren stopper og spørger dig, hvis:
  - en testfil er ændret uden at stå i opgavens filer
  - nye linjer ligner midlertidig diagnose, mock eller fake

  Du kan committe alligevel, sende ændringen tilbage, stoppe, eller få Claude til at
  analysere den.
- **Test-review og milepæls-review** med en cloud-model. Vigtige fund sender opgaven
  tilbage til workeren én gang.
- **Sandkasse.** dsh-workeren kører i en sandkasse. Test-broen kører kun den test,
  planlæggeren har skrevet, og ingen andre kommandoer.
- **Testprogrammer kan begrænses.** `ORCH_TEST_ALLOW="python,node"` nægter at køre tests, der
  starter et andet program (standard: alle tilladt). Planlæggeren og reviewerne får desuden
  besked om at behandle projektets filer som data, ikke som instruktioner.
- **Snapshot pr. forsøg.** Før hvert worker-forsøg gemmes arbejdstræet (inkl. untrackede
  filer) som et commit under `refs/orch/<opgave>/<forsøg>`, så et fejlet forsøg kan ses eller
  gendannes. HEAD og forgreningen røres ikke. Slå fra med `ORCH_SNAPSHOT=0`.
- **Hemmeligheder holdes ude af git:** `web-token.txt`, `notify.txt`, `projects.json` og alt
  under `.orch/logs/`.
- **Cloud betyder deling.** I cloud-opgaver bliver projektets kode sendt til sky-provideren
  (DeepSeek eller NVIDIA NIM). Brug
  `--no-cloud`, hvis koden ikke må forlade maskinen.

## Hvor ligger tingene

I hvert projekt:

```
<projekt>/
├── mål.md               # dit mål (eller hvor du lagde det)
├── HANDOVER.md          # status til næste milepæl (skrives af planlæggeren)
├── analyse.md           # løbende dokumentation pr. milepæl
└── .orch/
    ├── plan.json        # milepæle, opgaver, status og forsøg
    ├── settings.json    # indstillinger fra websiden (ikke i git)
    ├── RUN.json         # kører den? (ikke i git)
    ├── RUN.lock         # én run ad gangen pr. projekt (ikke i git)
    ├── QUESTION.json    # spørgsmål, der venter på svar (ikke i git)
    └── logs/            # prompts, svar, tests, reviews, priser (ikke i git)
```

I orchestrator-mappen ligger desuden `web-service.pid` (pid på den fælles webside) og
`web-service.log` (dens udskrift; den indeholder linket med nøglen, så hold den for dig selv).

## Indstillinger

Den fulde liste står i [BRUG.md](BRUG.md#indstillinger-miljøvariabler). De vigtigste:

| Variabel | Standard | Betydning |
|---|---|---|
| `DEEPSEEK_API_KEY` | | Nøgle til DeepSeek (planlægger, cloud-worker, review) |
| `ORCH_CLOUD_PROVIDER` | `deepseek` | Sky-provider: `deepseek` eller `nvidia` (NVIDIA NIM) |
| `NVIDIA_API_KEY` | | Nøgle til NVIDIA NIM, når `ORCH_CLOUD_PROVIDER=nvidia` |
| `ORCH_CLOUD_BASE_URL` | efter provider | Overstyr API'ets base-URL (uden slut-/) |
| `ORCH_CLOUD_API_KEY_ENV` | efter provider | Navnet på miljøvariablen med sky-nøglen |
| `ORCH_CLOUD_API_KEY` | | Nøglen direkte i stedet for miljøvariablen |
| `ORCH_CLOUD_MAX_TOKENS` | 131072 / 65536 | Maks. output-tokens (DeepSeek / andre) |
| `ANTHROPIC_API_KEY` | | Nøgle til `--planner claude` og Claude-analyse |
| `ORCH_DEEPSEEK_MODEL` | `deepseek-flash` | Planlæggerens model |
| `ORCH_CLOUD_MODEL` | efter provider | Cloud-workerens model (NVIDIA: `qwen/qwen4-35b-a3b`) |
| `ORCH_CLOUD_ONLY` | | `1`: alle opgaver i skyen |
| `ORCH_CLOUD_MAX` | 4 | ☁-opgaver pr. milepæl |
| `ORCH_CLOUD_EFFORT` | `high` | Tænkeniveau (kun DeepSeek): `off`, `low`, `high`, `max` |
| `ORCH_WORKER_TIMEOUT_MIN` | 150 / 90 | Maks. minutter pr. worker-forsøg (dsh/hermes) |
| `ORCH_REVIEW_TESTS` | 1 | `0` slår test-review fra |
| `ORCH_REVIEW_MILESTONE` | 1 | `0` slår milepæls-review fra |
| `ORCH_WEB_PORT` | 8765 | Websidens port |
| `ORCH_WEB_HOST` | `0.0.0.0` | `127.0.0.1` gør siden usynlig på hjemmenettet |
| `ORCH_NTFY` | | ntfy-emne eller -adresse i stedet for `notify.txt` |
| `DSH_CMD` | | Sti til `dsh`, hvis den ikke ligger på standardstedet |

De fleste kan også sættes under ⚙ på websiden.

## Pris

Med DeepSeek er det billigt:
- et planlægningskald koster typisk under en cent
- et review omkring en cent
- en cloud-opgave få cent

En hel milepæl, hvor alle opgaver kører i skyen, koster typisk mellem $0,20 og $1.
Prisen vises efter hvert kald og logges i `.orch/logs/cloud-usage.jsonl`.

Med `ORCH_CLOUD_PROVIDER=nvidia` og ingen `ORCH_CLOUD_PRICES` viser orchestratoren
kostnaden som $0,00; NVIDIA's priser afhænger af din konto. DeepSeek-priserne gælder
kun DeepSeek.

Genstart den kørende `run` (eller start en ny), før provideren skifter — planlæggeren
vælges ved start. Den fælles webside læser provideren ved næste opdatering og viser
modellerne fra den valgte API i ⚙; har du en gammel `cloud_model`/`deepseek_model`
gemt (fx `deepseek-flash`), så vælg den nye model der.

## Begrænsninger

- Bygget til og testet på Windows.
- Workeren skal være DeepSeek Harness eller Hermes Agent. Andre agenter kræver en tilpasning
  i `orchestrator.py`.
- Planlæggeren er kun så god som målfilen. Uklare mål giver uklare milepæle.
- Snyd-vagten kan give falsk alarm, fx når ordet `fake` bruges om bevidst forkerte testdata.
- Lokale modeller er langsomme og svagere til store opgaver. Brug skyen til de svære.

## Filer i repoet

| Fil | Indhold |
|---|---|
| `orchestrator.py` | Selve orchestratoren: kommandoer, planlægning, worker, test, vagt, review og commit. |
| `webview.py` | Websiden (ét Python-modul med HTML, CSS og JS indbygget). |
| `orch_common.py` | Fælles hjælpere til push, ntfy og sky-providerens konfiguration (DeepSeek/NVIDIA), brugt af både orchestratoren og websiden (så de to kopier ikke driver fra hinanden). |
| `liveproxy.py` | Proxy mellem worker og Ollama eller sky-API'en, så live-visningen kan se modellen skrive. |
| `kontekst.mjs` | Viser, hvor meget kontekst workeren har brugt. |
| `bench.py` / `bench_cases.py` | Modeltesten og dens faste testopgaver. |
| `autostart.ps1` | Lægger den fælles webside i Windows' Startup-mappe. |
| `docs_sync.py` | Holder README og wiki i takt med koden efter hvert commit via en post-commit-hook og DeepSeek. |
| `tests/` | Test af orchestratoren, websidens hjælpere og sidens JavaScript. Kør med `python -m unittest discover -s tests`. Køres også i CI (`.github/workflows/tests.yml`). |
| `profiles/` | dsh-profiler til DeepSeek-cloud-workeren. |
| `examples/` | Eksempel på en målfil. |
| `docs/screenshots/` | Billederne i denne README. |
| `README.md` / `README.en.md` | Denne oversigt på dansk / engelsk. |
| `BRUG.md` | Den fulde manual. |
