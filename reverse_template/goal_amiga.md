Om Amiga-programmerne:
- De er lavet om fra Amigaens eget format til ELF (.elf), så Ghidra kan læse dem. Koden er den samme (Motorola 68000). Hver del ligger på en fast adresse fra 0x400000, mens Amigaen selv vælger adressen.
- Hardware-registre har deres normale navne: COLOR00, BLTSIZE, DMACON, AUD0VOL osv. samt CIAA_ og CIAB_. Som bevis i en rapport skal en konstant stå, som "info" viser den.
- Kald til styresystemet (exec, dos, graphics) går gennem A6 med et negativt tal og har ikke navne. Listen med Windows-kald er derfor tom. ExecBase ligger på adresse 4.
- Funktioner, der kun kaldes gennem en tabel eller en pointer, har ofte ingen kaldere i "info".
- Diskettens andre filer (grafik, lyd, tekst) ligger i work\, i mapper der hedder unpacked...-amiga\disk.
