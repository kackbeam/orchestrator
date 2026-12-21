Værktøjer (virker i workerens sandkasse; Ghidra har allerede analyseret programmet):
- python tools\ghidra.py functions [tekst]: funktioner med adresse, størrelse og Windows-kald
- python tools\ghidra.py strings [tekst]: tekster, og hvilke funktioner der bruger dem
- python tools\ghidra.py search <tekst>: rå søgning i filen; finder også tekster, som "strings" overser
- python tools\ghidra.py info <adresse>: kald, kaldere, tekster og konstanter for én funktion
- python tools\ghidra.py decompile <adresse> [flere]: C-lignende kode (tager op til et minut)
- work\rea-overview.txt: REA's overblik over programmet, hvis filen findes. REA selv kan ikke køre i sandkassen.

JSON-format for rapporter:
{"claims": [{"function": "0x...", "summary": "hvad funktionen gør", "confidence": "high|medium|low",
 "evidence": [{"kind": "constant|string|import|calls", "value": "..."}]}], "open_questions": ["..."]}
Beviserne skal være værdier, som "info" viser for netop den funktion. Alle adresser skal også stå i .md-filen.
