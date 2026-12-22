Programmet er allerede oversat tilbage til læsbar kildekode i work\source\ (ikke i git, må ikke ændres).
Kommentarer og enkelte lokale navne mangler, og nogle klassenavne kan være sløret.

Værktøjer: brug almindelig søgning og læsning i work\source\. Filerne kan være lange, så søg først, og læs udsnit.
- work\overview.txt: alle kildefiler med antal linjer
- work\rea-overview.txt: REA's overblik, hvis filen findes. REA selv kan ikke køre i sandkassen.

JSON-format for rapporter:
{"claims": [{"file": "sti under work/source", "symbol": "Klasse.Metode", "summary": "hvad koden gør", "confidence": "high|medium|low",
 "evidence": [{"kind": "code", "value": "en linje kopieret ordret fra filen"}]}], "open_questions": ["..."]}
Et citat skal stå i den metode, som "symbol" nævner (variabler må citeres frit). Handler noget om flere metoder, så lav en
claim til hver. Tjek også betingelserne rundt om koden: gælder den altid, eller kun i én gren?
Alle filnavne skal også stå i .md-filen. Citér kun korte linjer; kopiér ikke hele metoder ind i rapporterne.
