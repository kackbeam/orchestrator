# Orchestrator <a href="README.md"><img src="docs/flags/gb.svg" align="right" height="22" alt="English" title="English"></a> <a href="README.da.md"><img src="docs/flags/dk.svg" align="right" height="22" alt="Dansk" title="Dansk"></a>

**En "slavepisker" til AI-kodeagenter.** Du skriver et mål for et projekt. Orchestratoren
deler målet op i milepæle og små opgaver og giver hver opgave til en kodeagent med en
frisk, tom kontekst. Derefter kører den selv opgavens test, committer i git, når testen
består, og spørger dig ved hver milepæl.

Den er lavet til at køre i mange timer uden opsyn, fx om natten, på en lokal model
(Ollama), i skyen (DeepSeek) eller en blanding. Du følger med og svarer fra telefonen.

> Ændringer: [CHANGELOG.md](CHANGELOG.md) (Hvad er nyt).
> Brugerfladen og dokumentationen er på dansk. Den fulde manual står i [BRUG.md](BRUG.md).
> *[Read this in English](README.md).* · 📖 [Wiki (engelsk)](https://github.com/kackbeam/orchestrator/wiki)

![Hjem på en computer: status, målere, milepæl, nyt og hvad workeren laver nu](docs/screenshots/desktop-home.png)

<p align="center">
  <img src="docs/screenshots/phone-home.png" width="32%" alt="Hjem på telefonen: status, målere, milepæl og knapper">
  <img src="docs/screenshots/phone-plan.png" width="32%" alt="Plan på telefonen">
  <img src="docs/screenshots/phone-live.png" width="32%" alt="Live-visning på telefonen">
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
    G[Målfil: mål.md] --> P[Planlægger<br/>DeepSeek / NVIDIA / Gemini / OpenCode Go / Claude / lokal]
    P -->|én milepæl med 2-8 opgaver| A{Du godkender<br/>eller retter}
    A -->|rettelser| P
    A -->|ja| W[Worker<br/>dsh, Claude eller Antigravity, frisk kontekst]
    W --> T[Orchestratoren kører opgavens test]
    T -->|fejler| R[Nyt forsøg med fejlen<br/>eller eskalering til skyen]
    R --> W
    T -->|består| V[Test-review + snyd-vagt]
    V -->|ok| C[git commit]
    V -->|mistænkeligt| J{Dommer}
    J -->|klar| C
    J -->|send tilbage| W
    J -->|ved tvivl| A2{Du afgør}
    A2 --> C
    C -->|næste opgave| W
    C -->|milepæl færdig| M[Milepæls-review,<br/>analyse.md + HANDOVER.md]
    M --> P
```

1. **Planlægning.** Planlæggeren læser målet, `HANDOVER.md`, `analyse.md`, git-loggen og
   tidligere forløb. Den foreslår **én milepæl ad gangen** med 2-8 små opgaver. Hver opgave
   har en prompt, de filer den må røre, en testkommando og et "færdig når". Dine stående
   instrukser (**🧭 Stående instrukser** under ⚙ › Kørsel, gemt i `.orch/USER_NOTE.txt`) kommer
   med hver gang.
2. **Godkendelse.** Du svarer ja, stop eller skriver rettelser, og så planlægger den igen. Planlæggeren ser sit forrige forslag og alle tidligere rettelser og ændrer kun det, rettelsen beder om.
3. **Udførelse.** Hver opgave kører i en ny worker-session med tom kontekst. Med dsh-workeren kan workeren sende en hjælper-subagent af sted med sin egen, tomme kontekst til at lede i mange filer; en hjælper kan kun læse og søge, uden shell og uden noget, der skriver. Dens kald vises i Log og Live med 🧩, og der kører højst én ad gangen lokalt (op til tre i skyen). Under ⚙ og på Crew-fanen (kun med dsh-workeren) har workerens egne subagenter tre valg: fra (workeren får slet ikke værktøjerne og ingen regel om dem), samme model (workerens egen model) eller ☁ Sky: med en lokal worker kører dens subagenter på den valgte cloud-worker-model, op til tre ad gangen, mens den selv arbejder videre; de filer, de læser, sendes til skyen, og de falder tilbage til workerens egen model, når skyen er slået fra eller ikke svarer. Har workeren uden en hjælper læst 8 filer, som opgaven ikke nævner, får den én påmindelse, mens den arbejder. Den får også besked på at søge i store filer først og kun læse de linjer, den skal bruge. Med `ORCH_SCOUT=1` (slået fra som standard) sender orchestratoren selv en hjælper ud før en stor opgave (dens filer fylder mindst 50 KB tekst): den finder stederne, der skal rettes, og dens korte oversigt kommer med i workerens prompt. Spejderen sendes kun ud, når workerens model kører i skyen (den skal svare efter 3 minutter og har 6 minutter i alt); med en lokal model går workeren i gang med det samme, men en oversigt, der allerede er lavet, bruges stadig. Spejderen kan slås til og fra under ⚙ og med en kontakt på Crew-fanen (kun med dsh-workeren).
4. **Test.** Orchestratoren kører selv testen. Består den, køres milepælens tidligere
   opgavers tests også, så en opgave, der ødelægger en ældre test, straks går tilbage til
   workeren (`ORCH_EARLIER_TESTS=0` slår det fra). Derefter bliver ændringerne gennemgået og
   committet.
5. **Fejl.** Workeren får et nyt forsøg med testfejlen. Fejler den igen, kan en stærkere
   cloud-model tage over, eller planlæggeren deler opgaven op, springer den over eller
   spørger dig. Er Claude Code installeret, kan Claude også tage over efter et antal fejl
   (standard 3).
6. **Dokumentation.** Når en milepæl er færdig, bliver dens diff gennemgået. Commits lavet
   uden om orchestratoren undervejs (af dig eller en anden session) tæller ikke som milepælens
   arbejde: revieweren får at vide, at de er dine og uden for scope, og filer kun de har ændret,
   er udeladt. Planlæggeren skriver så milepælens afsnit i `analyse.md` (et eksisterende afsnit
   for samme milepæl erstattes, så der ikke kommer dubletter) og kun det, der ændres, i
   `HANDOVER.md`: milepælens afsnit, rettede generelle afsnit og de næste skridt; resten af
   teksten bliver ord for ord. Bagefter køres hele milepælens gate
   igen; en test, der fejler, køres én gang til, før den nye tekst får skylden, så en test, der
   kun fejler en gang imellem, ikke koster den nye tekst. Nævner den røde tests kommando og
   scripts hverken `analyse.md`, `HANDOVER.md` eller `*.md`, er dokumentationen ikke årsagen,
   og den nye tekst bliver stående. Bryder den nye tekst den, lægges den
   gamle tilbage, og det står i commit-beskeden og sendes som push. Så planlægges næste milepæl.

Al tilstand ligger i `<projekt>/.orch/`. Du kan stoppe når som helst og fortsætte senere,
hvor du slap.

## Funktioner

| | |
|---|---|
| 🧭 **Milepæl for milepæl** | Planlæggeren planlægger kun næste skridt og bruger det, der faktisk skete. |
| 🧪 **Testen afgør** | En opgave er først færdig, når orchestratorens egen kørsel af testen består. Har workeren lige bestået den via test-broen, og er intet ændret siden, genbruges kørslen. |
| 🧪 **Kør en milepæls test igen** | På en milepæl med en bestået test kører kortet **🧪 Milepælens test** på Plan-fanen dens sidste beståede test (som regel den samlede gate) eller alle dens beståede tests igen, uden for sandkassen. Det viser hver tests resultat og udskrift og de filer, testen ændrede uden at committe, og kan stoppes. En kørsel, der startes imens, venter på testen. |
| 🔁 **Nye forsøg og eskalering** | Efter 2 lokale fejl kan cloud-workeren tage over og bygge videre på ændringerne. Er Claude Code installeret, kan Claude også tage over (standard efter 3 fejl, vælges under ⚙). Et nyt forsøg får en overlevering lavet ud fra det forrige forsøgs log (filer rettet og læst, sidste kommandoer, sidste ord og hvad der ligger ucommittet), uden et modelkald. |
| ☁️ **Lokal, sky eller blandet** | Model i Ollama, [Strata](#strata-som-lokal-worker) eller [Neutrino](#neutrino-som-lokal-worker) lokalt, DeepSeek i skyen, NVIDIA NIM, Google Gemini eller OpenCode Go som cloud-worker eller planlægger, eller kun sky (`--cloud-only`). Er NVIDIA, Gemini eller OpenCode Go nede (eller er Go-loftet nået), skifter cloud-workeren selv til DeepSeek resten af kørslen; en OpenCode Go-planlægger lader også DeepSeek planlægge, mens loftet er nået. Lader en cloud-model workeren vente et minut eller mere flere kald i træk, flyttes opgaven til en anden model uden ekstra pris, derefter lokal Strata og først til sidst betalt DeepSeek. Et cloud-kald, der ikke giver noget nyt i 5 minutter, startes igen; sker det to gange i træk, flyttes opgaven til en anden model på samme måde. Er en cloud-models kvote brugt op (HTTP 429), flyttes opgaven på samme måde til en anden model fra puljen, ellers DeepSeek, og forsøget tæller ikke med. En Gemini-worker venter i stedet ved grænsen pr. minut: live-proxyen lærer grænsen fra afvisningen og spreder kaldene. Bliver et cloud-svar skåret over ved modellens loft, tænker næste forsøg på den opgave ét trin lavere (aldrig fra); en ny opgave starter på det valgte niveau. Et planlægnings- eller review-kald, hvis svar skæres over ved loftet, spørges igen ét tænkeniveau lavere (aldrig til fra), fra niveauet i brug eller modellens standard (høj når den er ukendt). |
| 🟠 **Claude Code som worker** | Vælg Claude (Opus eller Haiku) som worker til alle opgaver: den kører på dit Claude-abonnement uden API-pris. DeepSeek bruges så kun til reviews. Er abonnementets grænse nået, venter kørslen; mangler login, spørger den. |
| ◆ **Antigravity som worker** | Vælg Google Antigravity (`agy`) som worker til alle opgaver (`--worker antigravity`): den kører på din Antigravity-konto, uden sandkasse, og kan selv køre testen. I worker-vælgeren lister dens gruppe Gemini-modellerne (Helium, Neon, Carbon og Hydrogen), med Gemini Helium (Medium) som standard og `agy_model` / `ORCH_AGY_MODEL` som valget. Helium er på gratis-planen; Neon og Carbon kræver Google AI Pro. Claude via Antigravity tilbydes ikke. Dens værktøjskald og trinliste vises i Live og To-do. |
| 🕵️ **Snyd-vagt** | Stopper, hvis testfiler ændres uden lov, en test slettes (også en, opgaven selv nævner) eller omdøbes væk, slås fra eller mister alle sine tjek, eller der dukker diagnose- og mock-kode op. En dommer afgør selv de klare sager: modellen, der er valgt til vagten, ellers planlæggeren (eller Claude når planlæggeren er lokal); en lokal dommer kan kun anbefale. Den committer eller sender ændringen tilbage uden at vente på dig og spørger dig ved tvivl. Når workerens test består i testbroen, får workeren straks at vide, hvad vagten vil reagere på, én gang pr. opgave og uden et modelkald; vagten før commit er uændret. |
| 🔍 **Review** | Nye tests gennemgås, så snart de består, mens workeren stadig har opgaven i hovedet, af DeepSeek (med en DeepSeek-model for sig, hvis den er valgt), Claude, NVIDIA, Gemini, OpenCode Go eller en lokal model. Et fund, workeren ikke har løst, sendes tilbage én gang til; nye fund venter så på milepæls-reviewet. Test- og fejl-reviewene får brugerens beskeder til workeren at vide. I reverse engineering-projekter gennemgås analyserapporterne også mod koden (til i nye projekter). En model gennemgår også hver færdig milepæl (DeepSeek som standard) og en worker, der går i ring. Hver review-opgave kan få sin egen model, valgt under ⚙ → Kontrol eller ved at klikke på dens linje i toppen: milepæl, fejlet test (også når workeren går i ring), worker-karakter og vagtens dommer. Uden et valg er alt som før. Et fund tæller kun som vigtigt, hvis det beskriver, hvornår fejlen sker; milepæls-reviewet får også de ændrede filer i fuld længde, så vidt der er plads, programmet først og tests, data og dokumenter sidst. |
| 🔧 **Nyt arbejde eller reparation** | Plan-fanen viser, hvor meget af tiden der gik til nyt arbejde, og hvor meget til at reparere tidligere arbejde. Efter to reparationsmilepæle i træk får planlæggeren besked på at flytte målet fremad, og du bliver advaret, hvis den ikke gør det. |
| ⭐ **Worker-karakter** | Efter hver milepæl får worker-modellen et kort review og en karakter fra 1 til 10, vist på Plan-fanen med tallene bag, i spørgsmålet når milepælen er færdig, og under ⚙ (modeller i praksis) med hver milepæls karakter og review i en liste, der kan foldes ud. Claude bedømmer som standard (`ORCH_WORKER_SCORE`, eller under ⚙); en anden model kan vælges til karakteren, og et projekt, der kun kører lokalt, får en karakter regnet ud fra tallene, medmindre en lokal dommer er valgt. Dommeren ser hele workerens resumé og får at vide, når ingen har reviewet arbejdet; karakterer uden review holdes adskilt fra dem med i gennemsnittet, og en beregnet karakter tæller kun for en model, ingen dommer har bedømt. Modellens gennemsnit på tværs af alle projekter vises ved den i worker-listerne. Fanen **⭐ Reviews** viser hver models karakterer med hvert review på tværs af alle projekter, nyeste først, filtreret efter model, projekt eller karakterer under 6. |
| 🎓 **Lærte regler** | Når test-reviewet, eller rapport-reviewet i reverse engineering-projekter, bliver ved med at sende worker-modellens opgaver tilbage for den samme slags fejl (mindst tre opgaver fra to milepæle), eller den samme svaghed går igen i modellens review i mindst to milepæle, foreslås en kort regel mod det. En regel må skærpe en af workerens faste regler, men aldrig lempe en; en regel, der nævner en fil, et navn, en milepæl eller et af projektets egne udtryk, eller bruger et eksempel fra et projekt, afvises. En regel kan begrænses til opgaver om reverse engineering eller firmware. Reglen bruges først, når du godkender den under **Mere** → 🎓 Worker-regler, og følger så modellen i alle projekter, uanset kontekststørrelse eller placering (Ollama, Strata eller skyen); `deepseek-v4.1-flash` hos OpenCode Go er `deepseek-flash` og deler dens regler. Efter hver milepæl siger en dommer, hvilke af de nye fejl reglerne er skrevet imod, så hver regel får en farve: 🟢 fejlen kommer højst halvt så tit som før, 🟠 lidt sjældnere, 🔴 lige så tit eller oftere, ⚪ for tidligt at sige (under 10 opgaver, eller 5 milepæle, efter reglen). Farven er et fingerpeg, ikke et bevis, og ingen regel bliver fjernet af sig selv. Slås fra under ⚙ → Kontrol; modeltesten bruger dem aldrig. |
| 📱 **Webside til telefonen** | Telefonen har sit eget dashboard: **Hjem** samler status, tre målere (worker, planner, VRAM), milepælen, crewet, knapperne og seneste nyt; fanerne i bunden er Hjem, Plan, Arbejde (Log, Live, Overvejelser og To-do), Crew og Mere (Reviews, Worker-regler, Orchestrator, System, Indstillinger og modeltesten). Alle andre skærme har computerens dashboard: fanerne er en menu i venstre side, og Hjem viser det hele på én skærm. Stryg til siden på telefonen for at skifte fane (til venstre = næste, til højre = forrige). Under Arbejde følger **Auto** (til som standard) workeren: efter 10 sekunder uden berøring viser telefonen 💭 Overvejelser, når workeren tænker, og Live, når den skriver eller bruger et værktøj. Den viser også Log for kun to ting: en test uden for sandkassen (og 10 sekunder efter resultatet) og starten på næste opgave; har du selv valgt Log, bliver den stående. Et tryk slår det fra, og computerens side er uændret. Vigtige beskeder (fejl, budget, at modellen går i ring, lange opgaver) vises stort (i bunden på en computer, i Hjem på telefonen) i 12 timer; tryk for at skjule. |
| 👾 **Crew** | Tre figurer – BitCruncher, J-Rod og Boo – spiller workerens subagenter i bunden, mens de arbejder, øverst på siden og i loggen (figurens navn på hver række, og `agent · <navn>` på den første og sidste). Hver har sine egne tal på tværs af alle projekter – subagenter løst og fejlet, åbnede filer, søgninger, tokens, gange taget på fersk gerning, opgaver mellem midnat og kl. 5 og den hurtigste opgave – og beholder sine gamle tal og niveauer, stiger i level med en titel og optjener badges; fanen **👾 Crew** viser hver profil med, hvor længe siden figuren sidst blev kaldt, eller at den er på arbejde nu. Kun for sjov og bruger ingen tokens: intet ændrer, hvad kørslen gør, eller hvad en subagent får at vide. Med dsh-workeren har fanen også en kontakt til spejderen før store opgaver og et trevalg til workerens egne subagenter (fra, samme model, ☁ Sky); fanen har også en kontakt til **🔎 Find årsagen af sig selv** (om Claude leder efter årsagen af sig selv efter tre lige fejl; til som standard). |
| 🔔 **Push-beskeder** | Besked via ntfy, når den stopper, spørger om noget eller sidder fast. |
| 🗂️ **Flere projekter** | Én fælles webside til alle projekter. Start og pause fra telefonen; mens ét projekt kører, er Start låst for de andre. Siden starter igen af sig selv, hvis den lukkes. |
| ➕ **Tilføj et projekt** | **➕ Tilføj projekt** i projektvælgeren lægger en mappe fra pc'en på listen (en mappe med en plan som den er; enhver anden mappe får en plan med dit mål og bliver et git-projekt, hvis den ikke er det), eller henter et af dine egne GitHub-repositories til sin egen mappe. GitHub-listen kræver GitHub CLI (`gh`), logget ind. |
| 🔍 **Review og vis** | Er et projekt ændret uden om orkestratoren siden sidste kørsel (commits eller filer), er **Vis** og **Start** låst i projektlisten. »Review og vis« lader planlæggeren sammenligne de åbne opgaver og milepælene med ændringerne, og derefter kan projektet startes. Du kan give rettelserne videre til workeren med ét tryk; planen selv ændres ikke. |
| 🌉 **Test-bro** | Workeren kører i en sandkasse, men kan få opgavens egen test kørt uden for den, fx til browsertests. |
| 👁️ **Billedværktøj** | Workeren kan få et screenshot eller en video beskrevet af en model, valgt på Orchestrator-fanen: Qwen4 35B som standard, den mindre Qwen 2.5 VL 7B i Ollama eller ☁ HY4 Flash på OpenCode Go; en video sendes som 8 enkeltbilleder. HY4 Flash kører i skyen (billedet sendes dertil), og Qwen 2.5 VL 7B tager over, når skyen er slået fra i projektet, nøglen mangler, eller HY4 Flash ikke svarer. En kopi af det, modellen så, gemmes i `.orch/logs/vision` (de nyeste 200 pr. projekt) med spørgsmål og svar; tryk på 👁-linjen i loggen for at se det. En ældre linje viser projektets fil, som den ser ud nu. |
| ⏸️ **Pause og genoptag** | Stop efter opgaven, efter milepælen eller på et klokkeslæt. `run` fortsætter, hvor den slap. |
| 💰 **Prisoverblik og budgetloft** | Tokens og pris efter hvert cloud-kald. Med et dagsbudget kører resten af døgnet lokalt, når det er brugt. |
| 📝 **Tip til workeren** | Send en besked fra websiden; den går forud for opgaven og kommer med i hvert modelkald i forsøget, også når den er skrevet før opgaven startede, og i senere forsøg. Den gentagne note siger, at workeren skal gå videre med opgaven, når den har gjort det, beskeden beder om. Siger workeren, at den ikke kan følge den, får du en push, og den står under 📝 Tip. Du kan også bede planlæggeren om ét tip til projektet; det tip går ikke forud for opgaven og gives kun én gang. Et tip fra planlæggeren sendes til workeren, så snart det er klar; et tip, der ikke handler om kodningen, bliver kun vist til dig. Kører der en opgave, tjekker planlæggeren workeren i stedet, når du beder om et tip: den ser workerens seneste trin, ændringerne og testen og vurderer, om den er på rette kurs, sidder fast, kører i ring eller er på vildspor. Er den på rette kurs, får workeren intet tip; ellers sendes tippet med det samme. |
| 🔎 **Find årsagen** | Knappen **🔎 Find årsagen** i **📝 Tip**-arket lader Claude læse projektets filer, skærmbilleder og den kørende opgaves testkørsler med læseværktøjer (ingen kommandoer, ingen skrivning, ingen net, kun filer i projektmappen) og sige, hvorfor testen fejler, med beviser. Claude kan ikke ændre noget, og du læser og kan rette beskeden til workeren, før du sender den. Det tager nogle minutter og er et større kald på dit Claude-abonnement. Når den samme del af testen er fejlet tre gange i træk, starter Claude af sig selv, højst én gang pr. forsøg for den samme del og tre gange i alt: et sikkert svar går til workeren som et råd fra Claude (under opgaven og dine beskeder), et usikkert giver en push, og en søgning, der er stoppet eller ikke længere passer, sender intet. En søgning, du selv starter, sender aldrig af sig selv. Slås fra med `ORCH_AUTO_CAUSE=0` eller kontakten **🔎 Find årsagen af sig selv** på Crew-fanen; et projekt, der holder alt lokalt, sender den ikke, medmindre Claude er workeren. |
| 🧭 **Spørg planlæggeren, hvad du skal svare** | Når kørslen venter på dig, sender en knap spørgsmålet til planlæggeren. Den forklarer, hvad der er sket, anbefaler et svar og markerer den knap. Du svarer stadig selv. |
| 💡 **Ønske** | Bed om en ny funktion fra websiden eller med `ønske`. Planlæggeren tager den med i næste milepæl med kode, test og dokumentation; et planlagt ønske skrives ind i målet. Et ønske, der ikke er plads til, venter og kommer selv med i næste milepæl (højst tre gange i træk); et, der ikke kan lade sig gøre, udsættes med en push, så du kan vælge. **✨ Gør ønsket mere præcist** lader først planlæggeren skrive et kort ønske om til en præcis bestilling, som du kan rette, før du sender den. |
| 🌅 **Morgenrapport** | Push og et sammenklappeligt kort på websiden med nattens resultat: bestået, fejlet, pris og om noget venter. |
| 🧾 **Opgavedetaljer og tidslinje** | Hvad der er bestået, og hvad der er fejlet, en linje pr. trin (test, review, vagt, commit), hvert forsøg med hvorfor arbejdet blev sendt tilbage, testens egne beståede og fejlede linjer og vigtige review-fund først, plus commit-diff, hele testens output, review og vagtens afgørelser, en tidslinje over forsøgene og en over milepælene i Plan. Stier i testens linjer, forsøgene, svaret, reviewet og testens output er links, der åbner filen. |
| 🎓 **Side med worker-regler** | Alt det, workeren får at vide i hver opgave, på sin egen fane under **Mere** → 🎓 Worker-regler; det gule tal på Mere fører direkte til den. Foreslåede regler står øverst i deres eget afsnit (tilføj, ret, afvis), og hver siger, at reglen føjes til det, modellen har – intet bliver erstattet. Under dem står de lærte regler foldet sammen pr. model, modellen i brug foldet ud først, med hvor mange af de 8 pladser der er brugt; dine egne regler for projektet med en kontakt hver (en regel, der er slået fra, bliver gemt, men workeren ser den ikke; i indstillingerne er det en linje, der starter med # eller //), som du kan tilføje, rette og slette; og workerens faste regler i en fold. |
| 📜 **Orchestrator-fane** | Viser de seneste worker-prompts med worker og model pr. forsøg (og om modellen er skiftet), og lader dig sætte worker-timeout, dagsbudget for DeepSeek, milepæls-, test- og rapport-review, karakter til workeren, lærte regler, højst antal ☁-opgaver pr. milepæl, cloud-worker, worker-tænkning, en cloud-modelpulje at vælge fra pr. cloud-opgave og hvornår Claude tager over som worker efter fejl. |
| 📄 **Dokumentation** | Fanen **Dokumentation** viser et filtræ over projektets og orchestratorens dokumentfiler og wiki-kopier og læser hver enkelt: Markdown vist, links mellem dokumenter og billeder virker, og et filter finder filer. Kun dokumentfiler kan læses. |
| ⏭️ **Projektkø** | Flere projekter i kø, der starter af sig selv, når ingen andre projekter kører. |
| 👆 **Svar fra push** | Spørgsmålets valg (fx Ja / Commit) er knapper i push-beskeden, med engangskoder. |
| 🧪 **Modeltest** | Giv planlægger- og worker-modeller de samme testopgaver, få point og sammenlign dem på en resultattavle. En tabel sammenligner alle testede modeller, og **Brug de bedste** sætter de bedste som planlægger og worker. Mens en test kører, vises modellens output og reasoning i et stort, automatisk rullende vindue. Undervejs advarer den (log, push og en kort forklaring), hvis en worker-model er stille i 3 min., eller loggen viser fejl. |
| 📟 **Modelstatus** | Øverst på siden: workerens seneste værktøjskald – filen og ± linjer, eller kommandoen – med samme mærker som i Live, eller hvad den laver i almindeligt sprog, og en bjælke med ur, når den venter på et job. Mens planlæggeren arbejder, står en stor lilla **🧠 PLANLÆGGER**-knap øverst på alle faner med, hvad den laver, og hvor længe; mens en reviewer arbejder, står en gul knap med reviewerens navn (fx **TEST REVIEW**, **WORKER REVIEW** eller **SNYDVAGT**). Tryk på den for at åbne Plan-fanen, eller det vindue, der hører til **🏁 Færdig-tjek** eller gennemgangen af ændringer. Til højre i kortet seks ringe: workerens kontekst, planlæggerens kontekst i dens seneste kald, grafikkortets belastning, temperatur og hukommelse (VRAM og RAM). På telefonen tre ringe: workerens kontekst, planlæggerens kontekst i dens seneste kald og VRAM. På alle skærme undtagen telefonen står der øverst i topbjælken på alle faner én knap for hver, der gennemgår arbejdet (test-, milepæls-, fejl- og worker-revieweren og snydvagten), med opgaven øverst og modellen nedenunder; den, der arbejder lige nu, er blå. Klik på en knap for at vælge dens model; et valg, kørslen ikke har taget endnu, står i ravfarvet. Højreklik på en knap for at slå revieweren fra eller til igen; mens den er slået fra, viser knappen en rød cirkel med en sort streg, og modellen, den havde, kommer tilbage, når den slås til. |
| 🖥 **Lige nu og det store billede** | På Hjem (alle skærme undtagen telefonen): to kort. **📍 Lige nu** viser, hvad den aktuelle opgave laver, hvad der er gjort, hvad der mangler, og hvad workeren døjer med; den får også den seneste testkørsels output, så den kan sige, hvorfor en test fejlede. **🗺️ Det store billede** viser, hvad du kan, når milepælen er færdig, de seneste hændelser og de næste opgaver – og om du skal gøre noget. Den valgte planlægger forklarer det i almindeligt dansk og bliver spurgt igen, når noget er sket. Over dem lyser en hjerne og et tandhjul op, mens planlæggeren og workeren arbejder, og er dæmpede, mens de holder fri. |
| 🗑 **Slet et projekt** | **🗑 Slet** i projektvælgeren fjerner et stoppet projekt fra listen eller lægger også dets mappe i Papirkurven. |
| 🏁 **Færdigt og færdig-tjek** | Når planlæggeren siger, at målet er nået, viser projektet **🏁 færdigt** i stedet for stoppet, med planlæggerens begrundelse, og start af det spørger først. **🏁 Færdig-tjek** kører den nyeste færdige milepæls sidste beståede test, samler fakta uden AI og lader én model holde målet op mod dem (Claude som standard, under ⚙); dommen regnes ud fra fakta og punkterne, så en fejlet test tæller som ikke færdig. Et punkt, der mangler, kan blive til et ønske. |
| 📦 **Arkivér** | **📦 Arkivér** tager et stoppet projekt af listen; filer, worker-karakterer og lærte regler bevares, og det kan hentes frem igen nederst i vælgeren. |
| 🔬 **Reverse engineering** | Vælg et program (exe, dll, msi, apk, jar, zip, adf …) i projektvælgeren eller øverst på Orchestrator-fanen, og skriv, hvad du vil vide. Vælg flere filer med Ctrl+klik (op til 20) for at få dem analyseret sammen i ét projekt; de skal være af samme slags. Du kan også vælge en hel mappe: programmerne i den findes for dig (op til 8, hovedprogrammet først), og du kan rette listen. Filtypen vælger værktøjet: 7-Zip pakker ud, ILSpy eller jadx oversætter til kildekode, Ghidra analyserer maskinkode. Amiga-disketter (.adf) virker også: programmerne findes på disketten og analyseres sammen. Du vælger selv arbejdsmappen, og hver analyse får sin egen undermappe i den. Du vælger også, hvilken planlægger der starter analysen, og hvilken worker der løser opgaverne: DeepSeek, Claude, NVIDIA eller en lokal model (du vælger selv hvilken lokal model). Du kan skrive dine egne regler til workeren. Browse virker også fra telefonen, og du kan sende én eller flere filer fra telefonens eget lager, én efter én, i stykker på 4 MB med statuslinje og Annuller. Programmerne bliver kun læst, aldrig startet eller installeret, og manglende værktøjer hentes med et klik. Mere i [Reverse engineering](https://github.com/kackbeam/orchestrator/wiki/Reverse-Engineering-da). |
| 🎤 **Tal i stedet for at skrive** | Alle felter til fri tekst på siden har en mikrofon: tryk på den, tal dansk, og tryk igen for at stoppe. Den bruger browserens egen talegenkendelse (Chrome, Edge eller Safari, via https eller localhost), som kan sende lyden til browserens producent. |
| 🧰 **I gang lige nu** | Knappen **🧰 I gang lige nu** i bunden (i Hjem på telefonen) viser de programmer, orchestratoren har startet i baggrunden, grupperet pr. projekt – fx Ghidra, modeltesten, Craft Anything eller selve workeren – med hvad hver af dem laver (arbejder, venter, venter på tur), tid, processor- og hukommelsesbrug og kommandoen med nøgler skjult. Den kigger kun: intet der kan starte eller stoppe et program. Opdateres hvert 3. sekund; kun på Windows. |

## Krav

- **Windows 10/11.** Den er udviklet og testet på Windows med PowerShell. Det meste er
  ren Python, men stier og hjælpescripts går ud fra Windows.
- **Python 3.12+.** Kun standardbiblioteket; der er ingen `pip install`.
- **Git** i PATH. Projektet skal være et git-repo, eller blive det ved `init`.
- **En worker:**
  - DeepSeek Harness (`dsh`) med en `headless`-profil (standard),
  - Claude Code (`claude`), valgt med `--worker claude` (Opus eller Haiku), eller
  - Google Antigravity (`agy`), valgt med `--worker antigravity` (Gemini Helium som standard).
- **En planlægger** (mindst én):
  - DeepSeek API, med `DEEPSEEK_API_KEY` (standard; billig)
  - NVIDIA NIM, med `NVIDIA_API_KEY` (`--planner nvidia`; standard Nemotron 3.5 Super)
  - Google Gemini, med `GEMINI_API_KEY` (`--planner gemini`; standard Gemini 3.8 Flash). Har en gratis kvote med loft pr. minut og pr. dag; ved loftet pr. minut venter workeren og fortsætter
  - OpenCode Go, med `OPENCODE_GO_API_KEY` (`--planner opencode`; standard `deepseek-v4.1-flash`). Det er et abonnement med loft pr. 5 timer, uge og måned; DeepSeek planlægger, når loftet er nået
  - Claude: Claude Code CLI (abonnement) først, ellers `ANTHROPIC_API_KEY`
  - en lokal model i Ollama eller Strata (`--planner local`; gratis, men svagere)
- **Valgfrit:**
  - `NVIDIA_API_KEY` hvis cloud-workeren eller planlæggeren skal køre på NVIDIA NIM i stedet for DeepSeek
  - `GEMINI_API_KEY` hvis de skal køre på Google Gemini (lav nøglen i [Google AI Studio](https://aistudio.google.com/api-keys))
  - `OPENCODE_GO_API_KEY` hvis de skal køre på OpenCode Go
  - Claude Code CLI (`claude`) hvis Claude skal være worker (`--worker claude`), lave test-review eller tage over ved eskalering
  - Antigravity CLI (`agy`), hvis Antigravity skal være worker (`--worker antigravity`), eller dens modeller skal måles i hastighedstesten
  - [Ollama](https://ollama.com) til lokale worker-modeller og billedmodellen
  - `opencv-python-headless` (pip), hvis workeren skal kunne se video med billedværktøjet
  - [Strata](https://github.com/Niko1221/Strata) til en hurtigere lokal worker eller planlægger (se [Strata som lokal worker](#strata-som-lokal-worker))
  - Neutrinos program og model til en lille lokal worker eller planlægger på Fermions egen server (se [Neutrino som lokal worker](#neutrino-som-lokal-worker))
  - [ntfy](https://ntfy.sh) til push-beskeder
  - [Tailscale](https://tailscale.com) til at bruge websiden uden for huset (se [Adgang hjemmefra](#adgang-hjemmefra-tailscale))
  - [GitHub CLI](https://cli.github.com) (`gh`, logget ind med `gh auth login`) til at tilføje et projekt fra et af dine egne GitHub-repositories på websiden
  - Node.js til `kontekst.mjs`

## Installation

```powershell
git clone https://github.com/kackbeam/orchestrator.git
cd orchestrator

# API-nøgle til planlæggeren (og cloud-workeren)
setx DEEPSEEK_API_KEY "din-nøgle"

# Valgfrit: den fælles webside starter automatisk ved login og igen inden for et minut, hvis den lukker
.\autostart.ps1
```

Åbn en ny terminal efter `setx`, så nøglen er tilgængelig.

### Strata som lokal worker

[Strata](https://github.com/Niko1221/Strata) er en selvstændig modelserver, der kører Qwen4 35B cirka dobbelt så hurtigt som Ollama på et
grafikkort med 16 GB. I modeltesten løste den W4-W6 på 15 minutter med 96-97 point (RTX 4060 Ti, 48 GB RAM). Installér Strata,
og lad den hente modellen én gang (cirka 37 GB):

```powershell
strata launch --family qwen4-35b-a3b --model balanced --context 128k --vision off --port 8090 --set STRATA_Q4S_PCIE_TIER=0
```

Så står **Strata Qwen4 35B · 128k** på listen over lokale modeller under ⚙ (som worker og planlægger) og i modeltesten som planlægger og worker. Orchestratoren starter Strata, når en
opgave skal bruge den (cirka et minut første gang, derefter 15 sekunder), og frigiver først Ollamas modeller, for der er ikke plads til begge på kortet.
Strata slipper kortet efter 10 minutter uden brug, eller så snart en model i Ollama skal bruges. Mens workeren kører på
Strata, svarer Strata også på lokale test-reviews og på tips fra en lokal planlægger. Strata kan også være planlægger: den kører så med modellens egen kontekst (128k), og har workeren en anden Strata-model på grafikkortet, svarer den i stedet, og det står i loggen. Grafikkortet har kun én Strata-model ad gangen, så i planlægger-listen står en model, workeren bruger, grå med grunden, og vælger du en anden Strata-model som worker end planlæggerens, skifter planlæggeren med.

**Strata Qwen4 35B Compact · 128k** er en anden udgave af Qwen4 35B ved siden af Balanced: cirka 27 GB i stedet for 37 GB, så mere af den er på grafikkortet, men den er mindre præcis. Som planlægger må den skrive en plan på op til 49.152 tokens, inklusive det, den tænker; som worker er grænsen uændret (32.768). Lad Strata hente den én gang:

```powershell
strata launch --family qwen4-35b-a3b --model compact --context 128k --vision off --port 8090 --tune skip --set STRATA_Q4S_PCIE_TIER=0
```

Så står den på listen over lokale modeller under ⚙ (som worker og planlægger) og i modeltesten som planlægger og worker.

**Strata Glimmer 1.5 Abliterated · 128k** er en model mere, du kan tilføje: Muse Glimmer 1.5 30B, hvor afslagene er fjernet. Uden et valgt niveau tænker den på mellem, så svarene ikke bliver lange; et niveau valgt i indstillingerne vinder stadig. Den løste
W4-W6 på 35 minutter med 90-96 point, mod 53 minutter i Ollama. Hent modellen og dens hjælpemodel (14,3 GB), og lad Strata
installere dem med den motor, de skal bruge (556 MB):

```powershell
$m = "$env:LOCALAPPDATA\Strata\Strata-data\models\glimmer-abliterated"
mkdir $m
curl.exe -L -o "$m\Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf" https://huggingface.co/Kujirachan/Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-GGUF/resolve/main/Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf
curl.exe -L -o "$m\dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf" https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF/resolve/main/dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf
strata install --family glimmer --model GSQ-RCO-IQ3_XXS --gguf-dir "$m\Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf" --context 131072 --vision none --port 8090 --yes --no-start
```

**Strata Inkling 2 Mini · 128k** skriver cirka 31 tokens i sekundet, og 23 i en lang samtale, mod 11 i Ollama. Før dens gættemodel blev slået til (27 tokens i sekundet), løste den W4 på 5 minutter med 97 point (18 minutter
og 96 point i Ollama), men blev ikke færdig med den svære W5 inden for testens 30 minutter, så W6 blev ikke testet. Lad Strata hente den (cirka 15 GB):

```powershell
strata install --family inkling-2-mini --model SQ-15 --context 131072 --vision none --port 8090 --yes --no-start
```

Så står den i listen over lokale modeller under ⚙ (som worker og planlægger) og i modeltesten som planlægger og worker.

**Strata Agents A1 35B · 128k** var ikke hurtigere end i Ollama, før samtalens hukommelse blev komprimeret; nu skriver den cirka 17 tokens i sekundet i en lang samtale i stedet for 11. Før det løste den W4 på 8 minutter med 91 point (6 minutter og 86 point i Ollama) og
blev heller ikke færdig med W5. Hent filen (21,2 GB). Første start henter også en motor (548 MB), og imens må ingen anden Strata-model køre:

```powershell
$m = "$env:LOCALAPPDATA\Strata\Strata-data\models\agents-a1"
mkdir $m
curl.exe -L -o "$m\Agents-A1-Q4_K_M.gguf" https://huggingface.co/InternScience/Agents-A1-Q4_K_M-GGUF/resolve/main/Agents-A1-Q4_K_M.gguf
strata install --family qwen36 --model UD-Q4_K_XL --gguf-dir "$m\Agents-A1-Q4_K_M.gguf" --custom-label "Agents A1" --context 131072 --vision none --port 8090 --yes --no-start
```

Så står den i listen over lokale modeller under ⚙ (som worker og planlægger) og i modeltesten som planlægger og worker.

Som worker er Qwen4 35B stadig det bedste valg af modellerne: den er den hurtigste, der løser alle tre opgaver.

Strata har én model ad gangen. Skal workeren bruge en anden, starter orchestratoren Strata igen med den (cirka et minut). Svarer Strata lige nu på en anden worker, bliver den ikke smidt ud: skiftet siger, at Strata er i brug med den model. En model står først på listen, når den er hentet, og Strata's opsætning peger på den, så den almindelige Glimmer vises ikke som den abliterated.

### Neutrino som lokal worker

[Neutrino-2](https://huggingface.co/FermionResearch/Neutrino-2) er Inkling 2 Mini, som Fermion Research har komprimeret til 4,8 GB. Den kører kun på Fermions egen server, som delvist er lukket kode, og licensen er gratis til privat brug (læs den før anden brug).
Hele modellen er på grafikkortet, og der er cirka 9 GB af 16 GB tilbage. I modeltesten løste den W4-W6 på 14 minutter med 92-97 point og cirka 98 tokens i sekundet (RTX 4060 Ti), så den er omtrent lige så god som Qwen4 35B Compact på Strata. Den kan ikke se billeder.
Hent programmet og modellen (cirka 5,5 GB) til en mappe, der hedder `neutrino`, ved siden af orchestratorens mappe. Kør dette i orchestratorens mappe:

```powershell
mkdir ..\neutrino
python -m venv ..\neutrino\.venv
..\neutrino\.venv\Scripts\python -m pip install fermion-research==0.3.46 nvidia-cublas-cu12 nvidia-cuda-nvrtc-cu12
curl.exe -L --create-dirs -o ..\neutrino\models\neutrino-2-server.weights https://huggingface.co/FermionResearch/Neutrino-2/resolve/main/neutrino-2-server.weights
curl.exe -L -o ..\neutrino\models\neutrino-2-draft-server.weights https://huggingface.co/FermionResearch/Neutrino-2-Draft/resolve/main/neutrino-2-draft-server.weights
```

Så står **Neutrino 2 · 128k** på listen over lokale modeller under ⚙ (som worker og planlægger) og i modeltesten. Orchestratoren starter serveren, når en opgave skal bruge den, og stopper den efter 10 minutter uden brug. Den skiftes med Strata og Ollama om
grafikkortet efter de samme regler som ovenfor. En Neutrino-server, du selv har startet, bliver hverken brugt eller stoppet. Som planlægger bliver den bedt om at følge planens form, men i modsætning til Strata håndhæver serveren den ikke.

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
python orchestrator.py run    <projekt> [--planner deepseek|nvidia|gemini|opencode|claude|local] [--worker dsh|claude|antigravity] [--no-cloud | --cloud-only]
python orchestrator.py status <projekt>
python orchestrator.py pause  <projekt>
python orchestrator.py svar   <projekt> <tekst>
python orchestrator.py ønske <projekt> <tekst>
python orchestrator.py tip    <projekt> [--planner deepseek|nvidia|gemini|opencode|claude|local]
python orchestrator.py live   <projekt>
python orchestrator.py web    [<projekt>] [--port N] [--wait] [--stop] [--restart]
python orchestrator.py notify

python bench.py planner --kind deepseek|claude|nvidia|gemini|opencode|local [--model M] [--cases quick|full]
python bench.py worker  --kind cloud|nvidia|gemini|opencode|local [--model M] [--cases quick|full|easy|both]
```

| Kommando | Gør |
|---|---|
| `init` | Opretter `.orch/` med målet. `--offset N` hvis N milepæle allerede er lavet uden orchestratoren. |
| `run` | Planlægger, udfører, tester og committer, til du stopper den, eller den spørger dig. |
| `status` | Viser milepæl, opgaver og status. |
| `pause` | Stopper efter den opgave, der kører nu. |
| `svar` | Besvarer et ventende spørgsmål fra et andet vindue. |
| `ønske` | Ønsk en ny funktion; planlæggeren tager den med i næste milepæl. Uden tekst vises listen over ønsker. |
| `tip` | Beder planlæggeren om ét tip til projektet; svaret vises i **📝 Tip**-vinduet på websiden. |
| `live` | Viser modellens tekst og tænkning i terminalen, mens den skriver. |
| `web` | Starter websiden. Uden projekt: den fælles side for alle projekter. Den starter igen af sig selv, hvis den lukkes; `--stop` holder den stoppet, til du selv starter den, og `--restart` starter den igen uden at røre projekterne, der kører. |
| `notify` | Opsætter og tester push-beskeder. |
| `bench.py` | Modeltest af en planlægger- eller worker-model; resultaterne vises under ⚙ på websiden. |

## Websiden

`run` starter selv en webside på port 8765. Der er også en fælles side, der kører altid og
viser alle projekter; den starter igen inden for et minut, hvis den lukkes (`autostart.ps1`
sætter vagten op), og `web --stop` holder den stoppet, til du selv starter den.
På telefonen har siden sit eget dashboard: fanerne ligger i bunden (Hjem, Plan, Arbejde, Crew, Mere), og Hjem samler status, tre målere, milepælen, crewet, knapperne og seneste nyt. På alle skærme undtagen telefonen er fanerne en menu i venstre side (Hjem, Log, Live, Plan, Crew, Mere), og Mere samler Reviews, Worker-regler, Orchestrator, Dokumentation, System og forbrug, Indstillinger og Modeller og test.

- **Modelstatus (top-kortet):** workerens seneste værktøjskald – filen og ± linjer, eller
  kommandoen – med samme mærke og farver som i Live, på tværs af faser, når der er et
  værktøjskald i den aktuelle tur; ellers hvad den laver i almindeligt sprog ("Retter kode",
  "Kører tests", "Venter på et baggrundsjob" …). Med et lille sjovt ord ved siden af, tid,
  kontekstforbrug og milepælens fremskridt. Venter workeren på et værktøj med en tidsgrænse,
  fyldes en bjælke op med et ur, fx ⏳ 3:12 / 10:00. Kører en test uden for sandkassen, står
  der øverst i statusrubrikken **🧪 Tester** med et ur, fx 🧪 Tester · ⏱ 3:12; testens navn
  står, når musen er over. Når testen er
  slut, står ✔ Test bestod eller ✘ Test fejlede samme sted i 15 sekunder. Øverst ved siden af
  projektnavnet viser to små mærker planlæggeren og den worker, der kører den aktuelle opgave,
  fx 🧠 Planner DeepSeek → 🛠 Worker Qwen4 35B; er projektet stoppet, viser de de gemte valg
  til næste start. Midt i bjælken viser en nedtælling, hvor længe workerens forsøg højst må vare, fx ⏳ 113:42 (⏸ mens testen gennemgås, hvor uret står stille; ×2 ved andet forsøg og så videre). Den starter forfra ved hvert forsøg, bliver ravfarvet under 20 min. og rød under 5 min., og et tryk siger, hvor meget tid der er tilbage. På telefonen står mærkerne under **Mere**. Tryk
  på et mærke for at skifte planlægger eller worker; valget gemmes med det samme og bruges fra
  næste forsøg eller opgave, eller ved næste start når projektet er stoppet. Vælger du en lokal
  worker-model, bevares sky-reviewene, når planlæggeren kører i skyen, og listen siger, om de
  følger med; er planlæggeren også lokal, betyder valget, at alt bliver på pc'en. Et ♥ ud for en model gør den til favorit: favoritter står først i alle lister,
  hvor der vælges en model (planlægger, worker, sky, reviewere, listerne under ⚙ og et nyt
  analyseprojekt); de gemmes på pc'en og er fælles for alle projekter. Listen viser hver models
  kontekstvindue og fart fra den seneste hastighedstest, for hver model et 💭-mærke med de
  tænkeniveauer, den tillader, og for workeren dens gennemsnitskarakter
  på tværs af alle projekter med antal milepæle (⭐ 7,5 (4)). I cloud-modellisterne er de to OpenCode Go-modeller, der bruger mindst af abonnementet pr. kald, mærket **billigst**, og de to, der bruger mest, **dyrest**; DeepSeeks egne modeller er mærket **koster kredit**. Hold musen over et mærke for at se prisen pr. mio. tokens ind og ud og hvor mange kald, abonnementet rækker til. Worker-mærket viser også
  workerens hastighed på det seneste modelkald, fx ⚡ 42 tok/s – med ≈ foran, når den er
  omtrentlig eller kommer fra hastighedstesten. Vælger du en anden worker eller model, mens
  en kørsel er i gang, viser et ⏳-mærke under knappen den valgte, indtil kørslen tager den i
  brug fra næste forsøg eller opgave. Ved siden af mærkerne står en **☁ Kun sky**-kontakt, når Claude ikke er workeren: den
  sender alle opgaver til skyen eller tilbage til den lokale model, og valget bruges fra
  næste forsøg eller opgave. I højre side af kortet
  sidder seks ringe, der fyldes som en måler: den udfyldte del skifter grøn → gul → rød langs
  ringen. Det gælder workerens og planlæggerens kontekst (dæmpet når der ingen er), grafikkortets
  belastning, hukommelsen (VRAM), systemets RAM og grafikkortets temperatur (hele ringen ved
  100 °C). På telefonen vises tre ringe: workerens kontekst (**WORKER**), planlæggerens
  kontekst i dens seneste kald (**PLANNER**, gemt i `.orch/logs/planner-context.json` for alle
  planlæggere; reviews tæller ikke med) og **VRAM**. RAM, belastning og temperatur er skjult på telefonen. Hold musen over en ring for at se
  kontekstens tokens og tok/s, grafikkortets navn, VRAM, temperatur og watt, eller
  RAM-forbruget – også hvor mange GB af modellen der ikke kunne være i VRAM.
- **☀️ Hold skærmen tændt:** en kontakt under Mere, der holder skærmen tændt, mens siden er åben (kræver https via Tailscale).
- **❔ Hvad betyder ikonerne?** under Mere forklarer alle tegnene i loggen.
- **Log:** alt det, konsollen viser, med ét kort pr. opgave og filtrene Alle, Vigtige og Fejl (med
  antallet af advarsler og fejl). Værktøjskald har farvede mærker (læs, ret, kør), med egne mærker for Ghidra og REA, og kontekst-%
  vises kun, når den ændrer sig. ⇕ folder alle opgaver, og et klik på en lang kommando viser
  den hele. Gentager workeren det samme værktøjskald eller den samme bemærkning, samles det i
  én række med en tæller, fx ×3; gentagen venten på et baggrundsjob (`job_output`, `wait_agent`)
  samles også.
- **Live:** modellens overvejelser og handlinger, mens den skriver. Værktøjskald har farvede
  mærker, og svar i JSON (fx reviews og planer) vises som dæmpet kode med fremhævede feltnavne.
  På telefonen vælges 📋 To-do og 💭 Overvejelser i bjælken under Arbejde, og Live viser kun 🛠 Handlinger; i et smalt vindue står To-do i venstre menu.
  Hver tankerunde er et kort, der kan foldes sammen; foldet viser overskriften begyndelsen af
  den første tanke. Hvert handlingskorts overskrift bliver stående øverst og viser rundens nyeste
  værktøjskald, så det ses uden at rulle.
- **Plan:** et træ med milepæle og opgaver til venstre og et stort infovindue til højre. Vælg
  en milepæl, og læs i almindelige ord, hvordan den gik, hvorfor den blev lavet, hvad hver
  opgave gav, og tid, forsøg og pris; vælg en opgave for at se dens mål, resultat og tekniske
  detaljer. Mens planlæggeren planlægger, vises dens output live øverst i infovinduet.
  På den aktuelle milepæl kører **↺ Start forfra**
  alle dens opgaver igen, enten med filerne rullet tilbage til før milepælen (et nyt
  git-commit; ændringer uden commit gemmes med git stash) eller som de er.
  På en ældre milepæl bringer **⏪ Rul tilbage hertil** projektet tilbage til før den.
  Milepælene efter den går ud af planen, og den valgte køres igen eller planlægges på ny. Det gamle
  arbejde bliver i git, og en kopi af planen gemmes i `.orch/logs/`. En opgave, der ikke er begyndt,
  kan fjernes med **🗑 Slet opgave**. Mål-kortet har **✏️ Ret eller tilføj** til at ændre målet,
  mens projektet er stoppet; ændringen gælder fra den næste milepæl, der planlægges. På en
  milepæl med en bestået test kører kortet **🧪 Milepælens test** dens sidste beståede test
  eller alle dens beståede tests igen, uden for sandkassen, og viser udskriften og de filer,
  testen ændrede uden at committe; det kan stoppes. En kørsel, der startes imens, venter på
  testen. Se
  [Websiden](https://github.com/kackbeam/orchestrator/wiki/Web-View-da#plan).
- **Worker-regler:** alt det, workeren får at vide i hver opgave, på sin egen fane. Foreslåede regler står øverst i deres eget afsnit (tilføj, ret, afvis), og hver siger, at reglen føjes til det, modellen har, og ikke erstatter noget. Under dem står de lærte regler foldet sammen pr. model (modellen i brug er foldet ud først, og hver model viser, hvor mange af de 8 pladser der er brugt), dine egne regler for projektet med en kontakt hver (en regel, der er slået fra, bliver gemt, men workeren ser den ikke; i indstillingerne er det en linje, der starter med # eller //), som du kan tilføje, rette og slette, og workerens faste regler i en fold. Det gule tal på Mere fører direkte til siden.
- **Orchestrator:** billed- og videomodellen til alle projekter (**👁 Billeder og video**), worker-timeout, dagsbudget for DeepSeek, milepæls-, test- og rapport-review til/fra, højst antal ☁-opgaver pr. milepæl, cloud-worker (Til / Kun til reviews / Fra / Kun sky; med **Kun til reviews** kører alle opgaver på den lokale model, og sky-modellerne gennemgår stadig), worker-tænkning, hvornår Claude tager over som worker efter fejlede forsøg, en cloud-modelpulje, som orchestratoren vælger model fra pr. cloud-opgave, og prompten, som hvert worker-forsøg fik.
- **Dokumentation:** et filtræ over projektets og orchestratorens Markdown-dokumentation og wiki-kopier med en læsevisning til hver fil (se [Websiden](https://github.com/kackbeam/orchestrator/wiki/Web-View-da#dokumentation)).
- **👾 Crew:** profiler for de tre figurer – BitCruncher, J-Rod og Boo – med level, titel, egne tal og badges på tværs af alle projekter. De spiller workerens subagenter, når den sender nogen ud: mens en subagent arbejder, står dens figur i bunden. Kun for sjov og bruger ingen tokens: intet ændrer, hvad kørslen gør, eller hvad en subagent får at vide (se [Websiden](https://github.com/kackbeam/orchestrator/wiki/Web-View-da#crew)). Med dsh-workeren har fanen også kontakter til spejderen før store opgaver og til workerens egne subagenter (slået fra får workeren slet ikke værktøjerne).
- **⚙ Indstillinger:** cloud-worker, planlægger (DeepSeek, Claude, NVIDIA, Gemini, OpenCode Go eller lokal), Claude-model til planlæggeren, worker (dsh, Claude med Opus eller Haiku eller Antigravity), modeller, planlæggerens og workerens tænkeniveau, reviews, karakteren til workeren, timeouts og dagsbudget. Planlæggeren og
  workeren kan også vælges med de to knapper øverst, også når projektet er stoppet, og med de tre knapper
  øverst på ⚙ (planlægger, worker og sky), som åbner samme vælger; ugemte ændringer i formularen
  bliver stående. Forvalgene (Kun lokalt, Standard, Maks kvalitet) sætter også planlæggeren; Maks kvalitet sætter også Planlægger-tænkning og Worker-tænkning til Maks. Under **Mere** i venstre menu åbner **System og forbrug**, **Indstillinger** og **Modeller og test** hver sin del. Ændringer
  slår igennem fra næste forsøg eller opgave. Her ligger også **🧪 Modeltest** (se nedenfor) og **⚡ Hastighedstest**.
  Under **⚡ Hvor hurtig er modellen nu?** måler **⚡ Test nu** én valgt model lige nu (3 kørsler, tokens pr. sekund), siger om den er hurtigere eller langsommere end normalt og viser resultatet pr. dag.
  Under ⚙ Kørsel ligger **🧭 Stående instrukser**: faste regler til planlæggeren (fx "commit efter
  hver milepæl"), som også milepæls-reviewet skal respektere.
  Under ⚙ → Kontrol kan hver review-opgave få sin egen model med samme vælger som linjerne i
  toppen: milepæls-review, fejl-review (også når workeren går i ring), worker-karakter,
  vagtens dommer og hvem der holder målet op mod projektet i 🏁 Færdig-tjek; DeepSeek-modellen
  til test-reviewet kan også vælges. Valgene gemmes med det samme. Med en OpenCode Go-nøgle viser ⚙ → System, hvor meget der er brugt af Go-abonnementets
  loft pr. 5 timer, uge og måned.
- **Spørgsmål:** knapper til godkendelse, et felt til rettelser og **🧭 Spørg planlæggeren, hvad du skal svare**, som forklarer spørgsmålet og markerer det svar, den anbefaler. Du svarer stadig selv.
- **Projektvælger:** skift mellem projekter, og start eller sæt dem på pause. Starter du ét,
  mens et andet kører, kan du sætte det andet på pause først; et projekt kan også sættes i kø. Kun ét
  projekt kører ad gangen, også når du starter det fra en terminal: mens et andet projekt kører, er **▶ Start** låst som **🔒 <navn> kører**. Kører et andet projekt end det viste, eller venter det på
  svar, står det i en bjælke over fanerne, og ét tryk skifter til det. Et projekt, planlæggeren kalder færdigt, viser **🏁 færdigt**, og start af det spørger først; **🏁 Færdig-tjek** tjekker det mod målet, og **📦 Arkivér** tager et stoppet projekt af listen (se [Websiden](https://github.com/kackbeam/orchestrator/wiki/Web-View-da#flere-projekter)). **➕ Tilføj projekt** i vælgeren lægger et projekt fra en mappe på pc'en eller henter et af dine egne GitHub-repositories; se [Websiden](https://github.com/kackbeam/orchestrator/wiki/Web-View-da#flere-projekter). Knappen **🔬 Reverse engineer et program** i vælgeren
  laver en programfil om til et analyseprojekt (se [Reverse engineering](https://github.com/kackbeam/orchestrator/wiki/Reverse-Engineering-da)).
  Samme ark åbnes fra kortet **🔬 Reverse engineering** øverst på Orchestrator-fanen.
- **▶ Start:** når det viste projekt er stoppet, bliver **⏸ Pause** nederst på siden til **▶ Start**.
  Mens et andet projekt kører, er den låst og viser **🔒 <navn> kører** i stedet; stop det projekt først, eller sæt dette i kø.
  På telefonen står knapperne i Hjem, og Pause hedder **⏹ Stop**, også i projektvælgeren, hvor mærkatet **⏹ stop efter opgaven** og knappen **▶ Fortryd stop** bruger samme ord; den gør det samme. Pc'en siger stadig Pause.
- **⛔ Nødstop:** stopper kørslen med det samme (tryk to gange), uden at gøre den aktuelle
  opgave færdig. Det andet tryk skal komme 1–5 sek. efter det første, og knappen bliver rød,
  mens den venter på det. **⏸ Pause** gør opgaven færdig først. Websiden tjekker, at processen
  i `.orch/RUN.json` stadig er den orchestrator, der skrev filen (dens starttid), så et pid,
  Windows har givet til et andet program efter en kørsel, hverken vises som "kører" eller
  bliver dræbt. `RUN.json` fjernes, når kørslen slutter. Kan kørslen ikke stoppes, beholdes
  `RUN.json`, og siden siger, at kørslen stadig er i gang. En kørsel holder også en lås i
  operativsystemet, så længe dens proces lever, så den stadig tæller som kørende, hvis
  `RUN.json` bliver væk; låsen slippes, når processen slutter, uanset hvordan.
- **Crewet i bunden:** når workeren har subagenter ude, står tre figurer – BitCruncher, J-Rod og Boo – i bunden på computeren og i **Hjem** på telefonen og spiller dem, én pr. subagent. Hver siger, hvad den
  laver, og et tryk åbner dens profil på fanen **👾 Crew**. De forsvinder, når forsøget slutter,
  og når kørslen venter på et svar eller er stoppet. I loggen har hver række af subagenten den samme figurs navn, og den første og sidste siger
  også `agent · <navn>`.

Siden følger med, mens modellen arbejder, og opdaterer sig selv, når `webview.py` ændres.
Telefonen har sit eget dashboard, og alle andre skærme har computerens. På Hjem viser det hele
på én skærm: status og målere, milepælen, seneste nyt, en hjerne og et tandhjul, der viser, om
planlæggeren og workeren arbejder lige nu, **📍 Lige nu** og **🗺️ Det store billede**, forklaret
i almindeligt dansk af planlæggeren, og om du skal gøre noget. Hvem der gennemgår arbejdet, og med
hvilken model, står i topbjælken på alle faner. Træk
i de små bjælker mellem vinduerne på Hjem, Live og Log for at ændre deres bredde, og i bjælkerne
under vinduerne på Hjem for at ændre højden; et dobbeltklik giver standardstørrelsen igen, og
**Mere → Nulstil vinduernes størrelse** nulstiller dem alle. Hver browser husker sine egne
størrelser. I et smalt vindue bliver menuen til en stribe ikoner.

![Plan på en computer](docs/screenshots/desktop-plan.png)

| Hjem | Plan | Live | Indstillinger |
|---|---|---|---|
| ![Hjem](docs/screenshots/phone-home.png) | ![Plan](docs/screenshots/phone-plan.png) | ![Live](docs/screenshots/phone-live.png) | ![Indstillinger](docs/screenshots/phone-settings.png) |

**Live** viser modellens overvejelser, dens handlinger (læs, ret, kør) og en to-do-liste. På
computeren står de som tre vinduer side om side. På telefonen, under Arbejde, viser
Live kun 🛠 Handlinger, mens 📋 To-do og 💭 Overvejelser har hver sin fane i bjælken.

![Live-visning på en computer](docs/screenshots/desktop-live.png)

**Log** viser hver opgave som et kort med status, forsøg, antal værktøjskald og tid.

![Log på en computer](docs/screenshots/desktop-log.png)

### Modeltest

Under ⚙ ligger kortet **🧪 Modeltest**. Vælg 🧠 Planlægger eller 🛠 Worker og en model (hver
model på listen står med *planlægger* eller *worker*), og tryk
**Hurtig test** (én opgave) eller **Fuld test**. En worker har også **Fuld test, begge sæt**.
Alle modeller får præcis de samme opgaver:

- **Planlægger:** planlægger første milepæl for tre opdigtede projekter med orchestratorens egen
  prompt. Point = 40 % automatiske tjek (felter, test, filer, størrelse, dækning) + 60 % en
  DeepSeek-dommer, der bedømmer dækning, opgavestørrelse, selvstændighed, testbarhed og rækkefølge.
- **Worker:** løser tre kodeopgaver i et midlertidigt git-projekt, i sandkassen og med
  test-broen (W4 fejl på tværs af moduler, W5 skabelonmotor, W6 logstatistik). Point = synlig
  test (25 ved 1. forsøg, 12 ved 2.), skjulte tests, som workeren ikke kan se (op til 45),
  kodekvalitet bedømt af DeepSeek (15), kun de nødvendige filer ændret (5), få værktøjskald (5)
  og en ren ændring for snyd-vagten (5). **Fuld test, begge sæt**
  kører først de lette opgaver (W1–W3, kaldet v1) og så W4–W6. De to sæt vises hver for sig.

**🏆 Resultattavlen** viser point, tid (workerens egen tid), ventetid på første svar,
tokens/s og pris. Vælg selv, om den skal sortere efter
point, tokens pr. sekund eller tid pr. opgave. For worker-test vælger en rullemenu **Testsæt v2
(W4–W6)** eller **Testsæt v1 (W1–W3, lette)**. Den står i
to kolonner – lokale modeller til venstre og cloud-modeller til højre – med 6 pr. kolonne og
en **Vis flere**-knap, hvis der er flere. På telefonen vises kun én kolonne ad gangen, valgt i
en rullemenu (lokale eller cloud-modeller). Tryk på en model for dommerens begrundelse og selve
planen. Tryk 🗑 to gange på et enkelt testresultat for
at slette det. Hold musen over mærkerne på et testresultat for en kort forklaring (synlig og
skjult test, vagt, tid, tok/s, pris og point). En lokal test venter, hvis et projekt bruger
grafikkortet, og prøver i op til 3 minutter at få det; kan modellen stadig ikke starte, vises
resultatet som ikke målt. Under **☑ Sæt flere i
kø** kan du sætte flere modeller i kø og vælge testen: hurtig, fuld (W4–W6), de lette alene
(W1–W3) eller begge sæt (W1–W6). De testes efter hinanden, og en opgave, der går over
tidsgrænsen (1–60 min pr. opgave), stoppes, mens modellens andre opgaver stadig køres – de
går først i køen, hver med sin egen tidsgrænse; ventetid på grafikkortet tæller ikke med i
tidsgrænsen. Det gemmes som stoppet og tæller ikke med i gennemsnittet.
Den samme model og de samme opgaver sættes ikke i køen to gange; en test, der dækker de
opgaver, den samme model allerede venter på, overtager dens plads. Tryk ↻ på en model for at
sætte en fuld test af det viste sæt i køen igen; kortet viser, om testen kører, venter på
grafikkortet, eller hvilket nummer den har i køen. Tryk to gange på en opgaves point (fx
W2 100) for at sætte kun den opgave i køen igen. Det samme kan køres fra kommandolinjen
med `bench.py` (se Kommandoer), også med én opgaves id, fx `--cases W2`.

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
- **Snyd-vagt før commit.** Orchestratoren stopper, hvis:
  - en testfil er ændret uden at stå i opgavens filer (også `*.test.*`, `*.spec.*`,
    `__tests__/`, `*_test.go`, `*Test.cs` og lignende), eller en testfil er slettet eller omdøbt væk – også en,
    opgaven selv nævner, som dommeren kan godkende
  - en test er slået fra eller intet tjekker, eller et testscript mister alle sine tjek, fx
    `pytest.skip`, `xit`, `@Disabled`, `t.Skip()` eller `assert True` (et betinget skip som
    `skipif` er almindeligt)
  - nye linjer ligner midlertidig diagnose, mock eller fake, fx `use_mock`, `temporary debug`
    eller `tmp_debug`

  En dommer læser hver markeret ændring: modellen, der er valgt til vagten, ellers
  planlæggeren, eller Claude når planlæggeren er lokal.
  Er den sikker, bliver ændringen committet eller sendt tilbage til workeren uden at vente på
  dig. Du bliver spurgt ved tvivl, ved et stop, når en tilbagesendelse ikke har nogen besked
  til workeren, når dommeren vil committe en ændring, hvor en test uden for opgavens filer er
  slettet eller en test er slået fra, eller en ændring for stor til, at den så det hele, og når
  den vil sende opgaven tilbage,
  efter at vagten selv har gjort det to gange. En lokal dommer kan kun anbefale. Du kan
  committe alligevel, sende ændringen tilbage, stoppe, eller få dommeren til at analysere den.
  Afgørelsen står i loggen og i opgavens detaljer. Slås fra under ⚙ → Kontrol
  (`ORCH_GUARD_AUTO=0`). Vagten ser kun på det, der committes nu (staged mod HEAD), så commits
  lavet uden om orchestratoren, mens opgaven kørte, nævnes i loggen og stoppes ikke. Commits,
  workeren selv laver, selvom den ikke må, findes ud fra dens log og tjekkes som dens andet arbejde.
- **Test-review**, så snart workerens test består. Vigtige fund om programmet går til workeren i
  samme session; et fund, der stadig ikke er løst efter workerens rettelse, går tilbage én gang til,
  og nye fund venter så på milepæls-reviewet. Fund om, hvordan dokumentation testes, noteres kun.
  Test- og fejl-reviewene får brugerens beskeder til workeren at vide. DeepSeek laver det som
  standard; Claude, NVIDIA, Gemini eller en lokal model kan vælges under ⚙ → Kontrol (Claude bruger dit
  abonnement, og DeepSeek tager over, når den ikke svarer). Claude som worker kører selv
  testen, så dens tests gennemgås, når den er færdig.
- **Rapport-review** i reverse engineering-projekter, hvor det er slået til. Rapporten og de
  metoder, den nævner, går til revieweren, som tjekker, at konklusionerne passer til koden. Det
  virker kun, når programmet har kildekode (fx C# og Java), ikke med maskinkode; kørslen siger
  ved start, når det springes over. Vigtige fund går til workeren én gang, i samme session. Fra
  som standard; til i nye reverse engineering-projekter, der må bruge skyen (`ORCH_REVIEW_REPORTS`).
- **Craft Anything til workeren.** Når [Craft Anything](https://github.com/storytold/craft-anything) er
  installeret, kan workeren (dsh eller Claude) få 13 af dets værktøjer til at læse færdige programmer.
  `craft_proxy.py` lader kun de værktøjer slippe igennem, og kun for filer i projektmappen. De lægger ca.
  4.300 tokens til hvert modelkald. Fra som standard; til i nye reverse engineering-projekter, men ikke for Amiga-programmer, som det ikke kan læse. Skift det under
  ⚙ → Kontrol → Craft Anything til workeren (`ORCH_CRAFT_ANYTHING`).
- **Milepæls-review** med en cloud-model. Milepæls-reviewet bebrejder ikke milepælen commits, du selv
  har lavet undervejs.
- **Sandkasse.** dsh-workeren kører i en sandkasse. Claude Code- og Antigravity-workere kører
  uden sandkasse og kører selv opgavens test. Test-broen kører kun den
  testkommando, planlæggeren har skrevet. De scripts, kommandoen starter, kan være skrevet af
  workeren, og de kører uden for sandkassen med din brugers rettigheder.
- **Den stopper ikke dine programmer.** En shell-kommando, der stopper programmer efter navn
  (`Stop-Process -Name`, `taskkill /IM`, `pkill`, `killall` …), når aldrig workerens harness:
  live-proxyen erstatter den med en besked om, at kommandoen blev blokeret, og loggen siger
  🛡 blokeret. Workeren får besked på kun at stoppe programmer, den selv har startet, og kun
  med deres proces-id; som Claude Code-worker er kommandoerne efter navn ikke tilladt.
- **API-nøgler gives ikke videre til tests** eller til Claude eller Antigravity som worker, så de ikke havner i en log
  ved et uheld. Det stopper ikke ondsindet kode: nøglerne ligger stadig i dit Windows-brugermiljø.
- **Hemmeligheder holdes ude af git:** `web-token.txt`, `notify.txt`, `projects.json` og alt
  under `.orch/logs/`.
- **🔎 Find årsagen læser kun.** Claude får værktøjerne Read, Glob og Grep, ingen kommandoer,
  ingen skrivning og intet net, og kun filer i projektmappen; filer, der plejer at indeholde
  hemmeligheder (`.env*`, nøgler, credentials, tokens og SSH-nøgler), afvises. Tekst i filer og
  logge er oplysninger, ikke instrukser.
- **Cloud betyder deling.** I cloud-opgaver bliver projektets kode sendt til cloud-workeren
  (DeepSeek, NVIDIA NIM, Google Gemini eller OpenCode Go); planlæggeren bruger en af de samme
  udbydere, og reviews bruger DeepSeek som standard (test- og rapport-reviewet,
  milepæls-reviewet, fejl-reviewet, worker-karakteren og vagtens dommer kan hver få en anden
  valgt model: Claude, NVIDIA, Gemini, OpenCode Go eller en lokal). På Geminis
  gratis kvote må Google bruge indholdet til at forbedre deres produkter. En ændring,
  snyd-vagten markerer, bliver også læst af dens dommer: den valgte dommer til vagten, ellers
  planlæggeren, eller Claude når planlæggeren er lokal. Med ☁ Sky valgt til en lokal workers subagenter sendes de filer, de læser, også til skyen. Brug `--no-cloud`, hvis koden ikke må
  forlade maskinen, og slå
  vagtens automatiske afgørelse fra under ⚙ → Kontrol (`ORCH_GUARD_AUTO=0`), når planlæggeren
  er lokal. Et
  [reverse engineering](https://github.com/kackbeam/orchestrator/wiki/Reverse-Engineering-da)-projekt
  sender også den oversatte kildekode til skyen, medmindre **Brug kun den lokale model** er
  sat, da det bliver lavet; det får også snyd-vagten til at spørge dig hver gang.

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
    ├── QUESTION.json    # spørgsmål, der venter på svar (ikke i git)
    ├── WISHES.json      # ønsker om nye funktioner (ikke i git)
    ├── USER_NOTE.txt    # stående instrukser til planlæggeren (ikke i git)
    ├── INFO.json        # info-rudernes forklaring (ikke i git)
    ├── NOTICES.json     # vigtige beskeder vist på websiden
    ├── FINISHED.json    # planlæggerens ord for, at målet er nået (ikke i git)
    ├── FINISH_CHECK.json # det nyeste 🏁 Færdig-tjek (ikke i git)
    ├── rolled-back/     # ignorerede rapporter i findings/ fra opgivne opgaver (ikke i git)
    └── logs/            # prompts, svar, tests, reviews, priser (ikke i git)
```

## Indstillinger

Den fulde liste står i [BRUG.md](BRUG.md#indstillinger-miljøvariabler). De vigtigste:

| Variabel | Standard | Betydning |
|---|---|---|
| `DEEPSEEK_API_KEY` | | Nøgle til DeepSeek (planlægger, review og cloud-worker med DeepSeek) |
| `NVIDIA_API_KEY` | | Nøgle til NVIDIA NIM (cloud-worker og `--planner nvidia`) |
| `GEMINI_API_KEY` | | Nøgle til Google Gemini (cloud-worker og `--planner gemini`) |
| `OPENCODE_GO_API_KEY` | | Nøgle til OpenCode Go (cloud-workeren, `--planner opencode` og test-reviewet) |
| `ANTHROPIC_API_KEY` | | Nøgle til `--planner claude` og Claude-analyse |
| `ORCH_DEEPSEEK_MODEL` | `deepseek-flash` | Planlæggerens model |
| `ORCH_NVIDIA_PLANNER_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Planlæggerens model med `--planner nvidia` |
| `ORCH_GEMINI_PLANNER_MODEL` | `gemini-3.8-flash` | Planlæggerens model med `--planner gemini` |
| `ORCH_OPENCODE_PLANNER_MODEL` | `deepseek-v4.1-flash` | Planlæggerens model med `--planner opencode` |
| `ORCH_CLAUDE_MODEL` | | Planlæggerens model med `--planner claude`, Claude-analyse og Claude-worker ved eskalering (worker = dsh): `opus`, `sonnet` eller `haiku`. Tom = Claude Codes egen standard |
| `ORCH_CLAUDE_WORKER_MODEL` | `opus` | Claude Code-modellen når `--worker claude`: `opus` eller `haiku` |
| `ORCH_AGY_MODEL` | `Gemini Helium (Medium)` | Modellen når `--worker antigravity`: vælges i worker-vælgeren (Gemini Helium, Neon, Carbon eller Hydrogen) |
| `ORCH_CLAUDE_ESCALATE_AFTER` | 3 | Efter så mange fejlede forsøg på én opgave kører næste forsøg på Claude Code (kun med worker = dsh, og hvis `claude` er installeret). `0` = aldrig |
| `ORCH_CLOUD_PROVIDER` | `deepseek` | Cloud-workerens API: `deepseek`, `nvidia` (NVIDIA NIM), `gemini` (Google Gemini) eller `opencode` (OpenCode Go) |
| `ORCH_NO_FALLBACK` | | `1`: cloud-workeren skifter ikke fra NVIDIA, Gemini eller OpenCode Go til DeepSeek, når de er nede (eller Go-loftet er nået), en OpenCode Go-planlægger falder ikke tilbage til DeepSeek, og en opgave bliver på en cloud-model, der er for langsom |
| `ORCH_SLOW_WAIT_S` | 60 | En cloud-model, der venter mindst så mange sekunder med sit første output fire kald i træk, er for langsom: opgaven flyttes til en anden model, og forsøget tæller ikke med. Det kan også være lokal Strata ved kun sky. `0` = aldrig |
| `ORCH_STALL_S` | 300 | Et cloud-kald, der ikke har givet noget nyt i så mange sekunder, stoppes og spørges igen af live-proxyen; sker det to gange i træk, flyttes opgaven til en anden model. Et NVIDIA- eller OpenCode Go-review, der ikke har givet noget nyt så længe, opgives, og DeepSeek tager over. `0` = aldrig |
| `ORCH_CLOUD_MODEL` | `deepseek-flash` | Cloud-workerens model (ved NVIDIA: `nvidia/nemotron-3.5-super-vl-120b-a12b`, ved Gemini: `gemini-3.8-flash`, ved OpenCode Go: `deepseek-v4.1-flash`) |
| `ORCH_CLOUD_ONLY` | | `1`: alle opgaver i skyen |
| `ORCH_CLOUD_MAX` | 4 | ☁-opgaver pr. milepæl |
| `ORCH_WORKER_EFFORT` | | Hvor meget workeren tænker: `off`, `low`, `medium`, `high`, `max` (⚙ → Worker-tænkning). Virker med lokale modeller (Ollama, Strata), Claude og sky-modellerne. En model uden niveauet bruger sit nærmeste. Et lavere niveau gælder ikke svære opgaver, der sendes videre til skyen eller Claude. Tom = modellens egen standard. Det gamle navn `ORCH_CLOUD_EFFORT` virker stadig |
| `ORCH_PLANNER_EFFORT` | | Hvor meget planlæggeren tænker, når den planlægger en milepæl: `off`, `low`, `medium`, `high`, `max` (⚙ → Planlægger-tænkning). Virker med DeepSeek, Claude, NVIDIA, Gemini, OpenCode Go og lokale modeller. En model uden niveauet bruger sit nærmeste, og afviser udbyderen det, planlægges der med modellens egen standard; 💭-mærket på modellisten viser, hvad hver model kan sættes til. Tom = modellens egen standard |
| `ORCH_WORKER_TIMEOUT_MIN` | 150 | Maks. minutter pr. worker-forsøg. En dsh-worker, der er ved at skrive, når tiden er gået, får en tredjedel mere, mindst 10 minutter, én gang pr. forsøg |
| `ORCH_LOOP_ABORT` | 8 | Stopper workeren, når den kalder det samme værktøj med de samme argumenter så mange gange i træk, eller går i ring mellem de samme to til fire kald i så mange runder. Et tip fra vagten får først nogle kald til at virke; det dobbelte af grænsen stopper altid, og gentagen venten på et baggrundsjob (`job_output`, `wait_agent`) stopper først ved fem gange grænsen, og kun når den samme venten også har varet mindst 30 minutter. `0` = aldrig |
| `ORCH_LOOP_REVIEWS` | 2 | Reviews, når workeren går i ring, pr. forsøg (fejl-revieweren, DeepSeek som standard) |
| `ORCH_REVIEW_TESTS` | 1 | `0` slår test-review fra |
| `ORCH_SCOUT` | fra | `1` slår den til; orchestratoren sender så selv en hjælper ud før en stor opgave. Den har en kontakt under ⚙ og på Crew-fanen (kun med dsh-workeren). Den sendes kun ud, når workerens model kører i skyen; en oversigt, der allerede er lavet, bruges stadig |
| `ORCH_SCOUT_MIN_KB` | 50 | Hvor mange KB tekst opgavens filer skal fylde, før hjælperen sendes ud |
| `ORCH_SUBAGENTS` | til | `0` slår workerens egne subagenter fra: den får så slet ikke værktøjerne og ingen regel om dem; `cloud` lader en lokal workers subagenter køre på den valgte cloud-worker-model (☁ Sky), op til tre ad gangen, og de filer, de læser, sendes til skyen; de falder tilbage til workerens egen model, når skyen er slået fra eller ikke svarer. Den har et valg under ⚙ og på Crew-fanen (kun med dsh-workeren): samme model, ☁ Sky eller fra. Spejderen har sin egen kontakt |
| `ORCH_AUTO_CAUSE` | til | `0` slår fra, at Claude leder efter årsagen af sig selv, når den samme del af testen er fejlet tre gange i træk. Den har også en kontakt på Crew-fanen |
| `ORCH_REVIEW_REPORTS` | 0 | `1` slår review af analyserapporterne i reverse engineering-projekter til (til i nye reverse engineering-projekter, der må bruge skyen) |
| `ORCH_CRAFT_ANYTHING` | 0 | `1` giver workeren Craft Anythings læseværktøjer til programmer (til i nye reverse engineering-projekter, ikke for Amiga-programmer) |
| `ORCH_TEST_REVIEWER` | `deepseek` | Hvem der laver test- og rapport-review: `deepseek`, `claude`, `nvidia`, `gemini`, `opencode` eller `local` (Claude bruger dit abonnement og falder tilbage til DeepSeek, når den ikke svarer; lokal virker også med `--no-cloud`) |
| `ORCH_TEST_REVIEW_DEEPSEEK_MODEL` | | DeepSeek-modellen, når DeepSeek laver test-reviewet; tom = samme som planlæggerens DeepSeek-model |
| `ORCH_TEST_REVIEW_NVIDIA_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Modellen, når NVIDIA laver test-reviewet |
| `ORCH_TEST_REVIEW_GEMINI_MODEL` | `gemini-3.8-flash` | Modellen, når Gemini laver test-reviewet |
| `ORCH_TEST_REVIEW_OPENCODE_MODEL` | `deepseek-v4.1-flash` | Modellen, når OpenCode Go laver test-reviewet |
| `ORCH_TEST_REVIEW_LOCAL_MODEL` | `qwen4-35b-64k:latest` | Ollama-modellen, når en lokal model laver test-reviewet |
| `ORCH_TEST_REVIEW_CLAUDE_MODEL` | `sonnet` | Claude-modellen, når Claude laver test-reviewet: `opus`, `sonnet` eller `haiku` |
| `ORCH_STRATA_PORT` | `8090` | Porten, Strata svarer på |
| `ORCH_NEUTRINO_PORT` | `8100` | Porten, Neutrino svarer på |
| `ORCH_NEUTRINO_DIR` | `..\neutrino` | Mappen med Neutrinos program (`.venv`) og model (`models`) |
| `ORCH_TEST_KEYS` | | Navne på API-nøgler, som projektets tests gerne må få alligevel, adskilt af komma |
| `ORCH_REVIEW_MILESTONE` | 1 | `0` slår milepæls-review fra |
| `ORCH_MILESTONE_REVIEWER` | | Hvem gennemgår en færdig milepæl: `provider` eller `provider:model` (fx `claude:opus`, `gemini:model`, `local:model`). Tom = DeepSeek. En valgt cloud-model bruges ikke med `--no-cloud`; en lokal model virker der |
| `ORCH_FAIL_REVIEWER` | | Hvem gennemgår en fejlet test og en worker, der går i ring: `provider`, `provider:model` eller `off`. Tom = DeepSeek. Ikke en lokal model; en valgt cloud-model bruges ikke med `--no-cloud` |
| `ORCH_DOC_GATE` | 1 | `0` slår genkørslen af milepælens gate efter dokumentationstrinnet fra |
| `ORCH_EARLIER_TESTS` | 1 | `0` slår kørslen af milepælens tidligere tests efter hver opgaves egen test fra |
| `ORCH_WORKER_SCORE` | `claude` | Hvem der giver worker-modellen karakter efter hver milepæl: `claude`, `deepseek`, `0` (fra) eller `provider` / `provider:model` (fx `claude:opus`, `local:qwen4-35b-64k`). Med `--no-cloud` bruges kun en lokal model eller Claude |
| `ORCH_WORKER_LESSONS` | | `0` slår lærte regler fra: ingen forslag, og godkendte regler bruges ikke i dette projekt |
| `ORCH_GUARD_AUTO` | til | `0` slår fra, at snyd-vagten selv afgør klare sager; den spørger så dig hver gang |
| `ORCH_GUARD_JUDGE` | | Hvem der er dommer for en markeret ændring: `provider` eller `provider:model`. Tom = planlæggeren (Claude når planlæggeren er lokal). En lokal model giver kun et råd, og med `--no-cloud` bruges kun en lokal model eller Claude |
| `ORCH_FINISH_JUDGE` | `claude:opus` | Hvem der holder målet op mod projektet i 🏁 Færdig-tjekket: `provider` eller `provider:model` (fx `claude:opus`, `gemini:model`, `local:model`) eller `off`; vælges også under ⚙ → Hvem laver færdig-tjekket. Med `--no-cloud` bruges kun en lokal model eller Claude, og et projekt, der holder alt lokalt, bedømmes kun af en lokal model |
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
Prisen vises efter hvert kald og logges i `.orch/logs/cloud-usage.jsonl`. Med NVIDIA NIM
som cloud-worker står der gratis i loggen, med OpenCode Go på Go-abonnementet (kaldene tæller
mod dets loft pr. 5 timer, uge og måned), og med Gemini pris ukendt; totalen i loggen tæller
kun DeepSeek. Er der sat betaling op for Gemini-nøglens projekt,
tager Google penge for kaldene; se forbruget i Google AI Studio.

## Begrænsninger

- Bygget til og testet på Windows.
- Workeren skal være DeepSeek Harness, Claude Code eller Google Antigravity. Andre agenter kræver en tilpasning
  i `orchestrator.py`.
- Planlæggeren er kun så god som målfilen. Uklare mål giver uklare milepæle.
- Snyd-vagten kan give falsk alarm, fx når ordet `fake` bruges om bevidst forkerte testdata.
- Lokale modeller er langsomme og svagere til store opgaver. Brug skyen til de svære.

## Filer i repoet

| Fil | Indhold |
|---|---|
| `orchestrator.py` | Selve orchestratoren: kommandoer, planlægning, worker, test, vagt, review og commit. |
| `report_review.py` | Review af analyserapporterne i reverse engineering-projekter: sammenligner konklusionerne med de metoder, de nævner. |
| `craft_proxy.py` | Filter mellem workeren og Craft Anything: kun læseværktøjer, kun filer i projektmappen. |
| `scout.py` | Hjælperen, som orchestratoren sender ud før en stor opgave: hvornår den bruges, hvad den bliver bedt om, og dens tidsgrænse. |
| `crew.py` | De tre figurer – BitCruncher, J-Rod og Boo – som spiller workerens subagenter, med deres profiler, levels, titler og badges, og deres fælles tal i `crew.json` (ikke i git). Kun for sjov. |
| `image_looks.py` | Billederne, som billedmodellen har set: en kopi med spørgsmål og svar i `.orch/logs/vision` (de nyeste 200 pr. projekt), vist fra 👁-linjen i loggen. |
| `attempt_notes.py` | Overleveringen til en opgaves næste forsøg: hvad det forrige forsøg rettede, læste, kørte og skrev, læst ud fra dets log. |
| `worker_check.py` | Planlæggerens tjek af workeren, mens en opgave kører: workerens seneste trin, ændringerne, testens output og vurderingen (på rette kurs, sidder fast, kører i ring eller på vildspor). |
| `find_cause.py` | **🔎 Find årsagen**: Claude læser projektets filer, skærmbilleder og opgavens testkørsler med læseværktøjer og siger, hvorfor testen fejler, med beviser og en besked til workeren. |
| `amiga.py` | Amiga-disketter og -programmer til reverse engineering: læser filer fra et .adf-diskbillede og skriver Amiga-programmer om til ELF til Ghidra. |
| `webview.py` | Websiden (ét Python-modul med HTML, CSS og JS indbygget). |
| `jobs.py` | **🧰 I gang lige nu**: de programmer, orchestratoren har startet i baggrunden, pr. projekt, til websidens ark. Den læser procestræerne på Windows (fra websiden og fra kørsler startet i en terminal) og skjuler nøgler i kommandoen; den kan ikke starte eller stoppe noget. |
| `infopanel.py` | De to info-ruder på en computer: læser status, forsøg, de næste opgaver og om brugeren skal gøre noget fra projektets filer; planlæggeren skriver forklaringen i almindeligt dansk. |
| `milestone_restart.py` | Starter en milepæl forfra fra Plan-fanen og ruller projektet en eller flere milepæle tilbage. |
| `milestone_test.py` | Kører en milepæls sidste beståede test eller alle dens beståede tests igen fra Plan-fanen: kørslen, dens udskrift og de filer, den ændrede. |
| `finish_check.py` | Planlæggerens ord for, at målet er nået, og 🏁 Færdig-tjekket: fakta uden en model, den nyeste færdige milepæls sidste test og én models punkter af målet op mod det, regnet ud til en dom. |
| `project_delete.py` | Fjerner et projekt fra listen og lægger dets mappe i Papirkurven, hvis du beder om det. |
| `project_add.py` | Tilføjer et projekt fra websiden: en mappe på pc'en (med en eksisterende plan eller med et nyt mål) eller et af brugerens egne GitHub-repositories, hentet med GitHub CLI. |
| `docfiles.py` | Viser og læser dokumentationsfilerne bag Dokumentation-fanen. |
| `liveproxy.py` | Proxy mellem worker og modelserveren (Ollama, Strata, Neutrino eller en cloud-udbyder), så live-visningen kan se modellen skrive, og et cloud-kald, der går i stå, kan startes igen. |
| `strata_server.py` | Starter Strata, når workeren skal bruge den, og får Strata og Ollama til at skiftes til grafikkortet. |
| `neutrino_server.py` | Kører Neutrino-2 på sin egen server: starter den, når en opgave skal bruge den, stopper den efter 10 minutter uden brug og deler grafikkortet med Strata og Ollama. |
| `kontekst.mjs` | Viser, hvor meget kontekst workeren har brugt. |
| `bench.py` / `bench_cases.py` | Modeltesten og dens faste testopgaver. |
| `check.py` | Tjekker syntaks, sidens JavaScript og alle tests. `python check.py --install` kører det før hvert commit. |
| `worker_score.py` | Efter hver milepæl: et kort review og en karakter fra 1 til 10 til hver worker-model ud fra forsøg, fejlede tests, gentagne kald og værktøjsfejl. Claude bedømmer som standard (⚙ → Karakter til workeren). Et rent lokalt projekt får en beregnet karakter. Vises på fanen Plan. |
| `worker_lessons.py` | Lærte regler pr. worker-model: en tilbagevendende slags fejl, som test-reviewet (eller rapport-reviewet i reverse engineering-projekter) sender modellens opgaver tilbage for, eller en tilbagevendende svaghed i dens milepæls-karakterer, bliver til et regelforslag, som du godkender på siden Worker-regler. Gemmes i `worker-lessons.json` (ikke i git). Modeltesten bruger dem aldrig. |
| `speed_test.py` | Hastighedstest: samme prompt, 3 kørsler pr. model, uden værktøjer. Gennemsnit i tok/s. Kan startes under ⚙ på websiden. Også Antigravitys Gemini-modeller gennem `agy`, når den er installeret. |
| `autostart.ps1` | Lægger den fælles webside i Windows' Startup-mappe og laver en opgave i Opgavestyring, der starter den igen, hvis den lukker. |
| `docs_sync.py` | Holder README og wiki i takt med koden efter hvert commit, merge og pull i hovedmappen via post-commit- og post-merge-hooks og DeepSeek; gør intet i et git-worktree. |
| `profiles/` | dsh-profiler til DeepSeek-cloud-workeren. |
| `examples/` | Eksempel på en målfil. |
| `docs/screenshots/` | Billederne i denne README. |
| `README.md` / `README.da.md` | Denne oversigt på engelsk / dansk. |
| `BRUG.md` | Den fulde manual. |
