# Mål: Vejrstation – temperaturlogger med webside

Et lille Python-program, der hvert minut læser temperatur og luftfugtighed fra en sensor
(eller en simulator), gemmer målingerne lokalt og viser dem på en webside med en graf.

## Faste rammer
- Python 3.12, kun standardbiblioteket. Ingen downloads uden brugerens ja.
- Data gemmes i `data/` som JSON-linjer og kommer aldrig i git.
- Al tekst på websiden er på dansk.
- Hver opgave skal have en automatisk test, der kan køre uden rigtig hardware.

## Mappestruktur
- `logger/` – indsamling og lagring
- `web/` – websiden
- `tests/` – tests, kørt med `python tests\test_<navn>.py`
- `tools/` – simulator og hjælpescripts

## Fase 1 – Dataformat og simulator
Beskriv dataformatet i `docs/DATAFORMAT.md`, og lav en simulator, der sender realistiske målinger.

## Fase 2 – Logger
Modtag målinger, valider dem, og gem dem pr. døgn. Klarer afbrudt forbindelse.

## Fase 3 – Webside
Viser seneste måling og en graf for det sidste døgn. Virker på telefonen.

## Test-miljø og begrænsninger
- Ingen rigtig sensor i testene: brug simulatoren.
- Midlertidige filer i `.tmp\`, ikke i `%TEMP%`.

## Brugerens regler
- Dokumentér beslutninger i `analyse.md`.
- Pause efter hver milepæl, så brugeren kan godkende.
- Commit efter hvert trin.
