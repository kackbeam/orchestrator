Værktøjer (virker i workerens sandkasse; Ghidra har allerede analyseret programmet):
- python tools\ghidra.py functions [tekst]: funktioner med adresse, størrelse og Windows-kald
- python tools\ghidra.py strings [tekst]: tekster, og hvilke funktioner der bruger dem
- python tools\ghidra.py search <tekst>: rå søgning i filen; finder også tekster, som "strings" overser
- python tools\ghidra.py info <adresse>: kald, kaldere, tekster og konstanter for én funktion
- python tools\ghidra.py decompile <adresse> [flere]: C-lignende kode
- work\code\<program>\0x<adresse>.c: den samme kode for hver funktion, med kaldere, kald, tekster og konstanter øverst.
  _functions.txt og _strings.txt i samme mappe er listerne over funktioner og tekster. Søg her med grep, når du leder på
  tværs af funktioner. En hjælper (subagent) kan ikke køre ghidra.py, men kan søge og læse i mappen: nævn stien i dens "prompt".
- work\rea-overview.txt: REA's overblik over programmet, hvis filen findes. REA selv kan ikke køre i sandkassen.

JSON-format for rapporter:
{"claims": [{"function": "0x...", "summary": "hvad funktionen gør", "confidence": "high|medium|low",
 "evidence": [{"kind": "constant|string|import|calls", "value": "..."}]}], "open_questions": ["..."]}
Beviserne skal være værdier, som "info" viser for netop den funktion. Alle adresser skal også stå i .md-filen.
