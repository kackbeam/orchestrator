"""Amiga disks and programs, for reverse.py: reads files from an .adf disk image, and rewrites an Amiga
program (a "hunk" file) as an ELF file, which Ghidra can read as it is. Nothing is ever run.

An Amiga program has no fixed address, so the hunks are placed one after the other from BASE. The hardware
registers get their usual names (DMACON, BLTSIZE ...), so decompiled code says what it does to the machine.
"""
import re, struct
from pathlib import Path

DISK_SIZES = (901120, 1802240)      # 880 kB and 1.76 MB
HUNK_MAGIC = b"\0\0\3\xf3"
BASE = 0x400000                     # clear of small numbers and of the hardware
HARDWARE = ".amiga_hw"              # start of the section names; Query.java marks them volatile
POINTED = ".amiga_pointed"          # section with the addresses of what may be functions; see pointed_at() and Query.java
CODE, DATA, BSS = 0x3E9, 0x3EA, 0x3EB


class BadFile(Exception):
    """The disk or program cannot be read. The text is for the user."""


# ---------------------------------------------------------------- disks
def safe_name(raw, taken):
    """A disk name as a Windows file name that is not used yet in the same folder."""
    name = re.sub(r'[\x00-\x1f\x7f-\x9f<>:"/\\|?*]', "_", raw.decode("latin-1")).rstrip(". ") or "_"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = "_" + name
    safe, n = name, 1
    while safe.lower() in taken:
        n += 1
        safe = f"{name}-{n}"
    taken.add(safe.lower())
    return safe


def read_disk(image):
    """{path on the disk: contents} for a disk with the normal AmigaDOS file system (old or fast)."""
    if len(image) not in DISK_SIZES or image[:3] != b"DOS":
        raise BadFile("Disketten har ikke et almindeligt Amiga-filsystem (nogle spil bruger deres eget), så filerne kan ikke læses.")
    count, fast = len(image) // 512, image[3] & 1
    long = lambda block, at: struct.unpack_from(">I", image, block * 512 + at)[0]
    seen, files = set(), {}

    def visit(block):       # each block has one owner; a loop or a bad pointer means a damaged disk
        if not 0 < block < count or block in seen:
            raise BadFile("Diskettens filsystem er beskadiget.")
        seen.add(block)
        return block

    def contents(head):
        size, parts, block = long(head, 324), [], head
        while True:
            for i in range(min(long(block, 8), 72)):
                data = visit(long(block, 308 - 4 * i))
                start = data * 512
                parts.append(image[start:start + 512] if fast else image[start + 24:start + 24 + min(long(data, 12), 488)])
            block = long(block, 504)
            if not block:
                break
            visit(block)
        whole = b"".join(parts)
        if len(whole) < size:
            raise BadFile("Diskettens filsystem er beskadiget.")
        return whole[:size]

    def folder(block, path, depth):
        taken = set()
        for slot in range(72):
            entry = long(block, 24 + 4 * slot)
            while entry:
                visit(entry)
                at = entry * 512 + 432
                name = safe_name(image[at + 1:at + 1 + min(image[at], 30)], taken)
                kind = struct.unpack_from(">i", image, entry * 512 + 508)[0]
                if kind == 2 and depth < 20:
                    folder(entry, path + (name,), depth + 1)
                elif kind == -3:
                    files["/".join(path + (name,))] = contents(entry)
                entry = long(entry, 496)        # the next one with the same hash

    folder(visit(count // 2), (), 0)
    return files


def unpack_disk(path, dest):
    for name, data in read_disk(Path(path).read_bytes()).items():
        out = Path(dest) / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    Path(dest).mkdir(parents=True, exist_ok=True)       # an empty disk


# ---------------------------------------------------------------- programs
def read_program(data):
    """The hunks of a program: [{"kind", "data", "size", "relocs": [(hunk, offset)], "symbols": [(name, offset)]}]"""
    pos = 4

    def long():
        nonlocal pos
        pos += 4
        return struct.unpack_from(">I", data, pos - 4)[0]

    def word():
        nonlocal pos
        pos += 2
        return struct.unpack_from(">H", data, pos - 2)[0]

    def take(size):
        nonlocal pos
        if pos + size > len(data):
            raise BadFile("Amiga-programmet er afkortet.")
        pos += size
        return data[pos - size:pos]

    if data[:4] != HUNK_MAGIC:
        raise BadFile("Filen er ikke et Amiga-program.")
    try:
        while n := long():      # names of resident libraries, hardly ever used
            take(4 * n)
        long()
        first, last = long(), long()
        if last < first or last - first > 5000:
            raise BadFile("Amiga-programmet har en ugyldig header.")
        sizes = []
        for _ in range(last - first + 1):
            size = long()
            if size >> 30 == 3:     # the memory type is in its own long word
                long()
            sizes.append((size & 0x3FFFFFFF) * 4)
        if sum(sizes) > 0x700000:
            raise BadFile("Amiga-programmet er for stort.")
        hunks = []
        while pos + 4 <= len(data):
            kind = long() & 0x3FFFFFFF
            if kind in (CODE, DATA, BSS):
                if len(hunks) == len(sizes):
                    raise BadFile("Amiga-programmet har flere dele, end det selv angiver.")
                size = (long() & 0x3FFFFFFF) * 4
                body = b"" if kind == BSS else take(size)
                hunks.append({"kind": kind, "data": bytearray(body), "size": max(size, sizes[len(hunks)]), "relocs": [], "symbols": []})
            elif kind == 0x3EC:                             # RELOC32
                while n := long():
                    target = long()
                    hunks[-1]["relocs"] += [(target, long()) for _ in range(n)]
            elif kind in (0x3F7, 0x3FC):                    # RELOC32SHORT
                start = pos
                while n := word():
                    target = word()
                    hunks[-1]["relocs"] += [(target, word()) for _ in range(n)]
                pos += (start - pos) % 4
            elif kind == 0x3F0:                             # SYMBOL
                while n := long() & 0xFFFFFF:
                    name = take(4 * n).rstrip(b"\0").decode("latin-1")
                    hunks[-1]["symbols"].append((name, long()))
            elif kind in (0x3F1, 0x3E8):                    # DEBUG, NAME
                take(4 * long())
            elif kind == 0x3F5:                             # overlays: only the part that is always loaded
                break
            elif kind != 0x3F2:                             # END
                raise BadFile(f"Amiga-programmet bruger en del, som ikke er understøttet (0x{kind:x}).")
    except (struct.error, IndexError):
        raise BadFile("Amiga-programmet er afkortet eller beskadiget.")
    if not hunks:
        raise BadFile("Amiga-programmet er tomt.")
    return hunks


def starts_with_code(head):
    """Does this start of a file look like a program? Games also store sound and graphics as hunk files, to get them
    loaded by the system. The first few kB are enough, except for a program with a huge list of hunks."""
    if head[:4] != HUNK_MAGIC:
        return False
    try:
        pos, long = 4, lambda at: struct.unpack_from(">I", head, at)[0]
        while long(pos):                                    # names of resident libraries
            pos += 4 + 4 * long(pos)
        count, pos = long(pos + 12) - long(pos + 8) + 1, pos + 16
        for _ in range(count):
            pos += 8 if long(pos) >> 30 == 3 else 4
        start = head[pos + 8:pos + 12]
        return long(pos) & 0x3FFFFFFF == CODE and len(start) == 4 and start != b"FORM" and start[:2] != b"\0\0"
    except struct.error:
        return False


def is_program(data):
    """A whole program that can be read."""
    try:
        return starts_with_code(data) and bool(read_program(data))
    except BadFile:
        return False


def pointed_at(hunks):
    """{hunk: offsets} in code that other parts of the program point to. Games call most of their code that way (a
    table with the behaviour of each monster), and Ghidra does not follow such pointers by itself."""
    found = {i: set() for i in range(len(hunks))}
    for h in hunks:
        for target, at in h["relocs"]:
            if target < len(hunks) and at + 4 <= len(h["data"]) and hunks[target]["kind"] == CODE:
                found[target].add(struct.unpack_from(">I", h["data"], at)[0])
    def code_like(data, v):         # not a pointer, zeros or text; Ghidra makes the real check
        start = data[v:v + 6]
        return v % 2 == 0 and len(start) == 6 and start[:2] != b"\0\0" and not all(32 <= b < 127 for b in start)

    for i, offsets in found.items():
        data, pointers = hunks[i]["data"], {at for _, at in hunks[i]["relocs"]}
        found[i] = sorted(v for v in offsets if v not in pointers and code_like(data, v))
    return found


def hardware():
    """[(section, address, size, {name: offset})]"""
    regs = {}
    for start, names in ((0x000, "BLTDDAT DMACONR VPOSR VHPOSR DSKDATR JOY0DAT JOY1DAT CLXDAT ADKCONR POT0DAT POT1DAT POTGOR SERDATR DSKBYTR INTENAR INTREQR"),
                         (0x020, "DSKPT - DSKLEN DSKDAT REFPTR VPOSW VHPOSW COPCON SERDAT SERPER POTGO JOYTEST STREQU STRVBL STRHOR STRLONG"),
                         (0x040, "BLTCON0 BLTCON1 BLTAFWM BLTALWM BLTCPT - BLTBPT - BLTAPT - BLTDPT - BLTSIZE BLTCON0L BLTSIZV BLTSIZH"),
                         (0x060, "BLTCMOD BLTBMOD BLTAMOD BLTDMOD - - - - BLTCDAT BLTBDAT BLTADAT - - - - DSKSYNC"),
                         (0x080, "COP1LC - COP2LC - COPJMP1 COPJMP2 COPINS DIWSTRT DIWSTOP DDFSTRT DDFSTOP DMACON CLXCON INTENA INTREQ ADKCON"),
                         (0x100, "BPLCON0 BPLCON1 BPLCON2 BPLCON3 BPL1MOD BPL2MOD")):
        regs.update({name: start + 2 * i for i, name in enumerate(names.split()) if name != "-"})
    for i in range(4):
        regs.update({f"AUD{i}{name}": 0xA0 + 16 * i + at for name, at in (("LC", 0), ("LEN", 4), ("PER", 6), ("VOL", 8), ("DAT", 10))})
    for i in range(8):
        regs[f"BPL{i + 1}PT"], regs[f"BPL{i + 1}DAT"], regs[f"SPR{i}PT"] = 0xE0 + 4 * i, 0x110 + 2 * i, 0x120 + 4 * i
        regs.update({f"SPR{i}{name}": 0x140 + 8 * i + at for name, at in (("POS", 0), ("CTL", 2), ("DATA", 4), ("DATB", 6))})
    regs.update({f"COLOR{i:02}": 0x180 + 2 * i for i in range(32)})
    cia = dict(zip("PRA PRB DDRA DDRB TALO TAHI TBLO TBHI TODLO TODMID TODHI - SDR ICR CRA CRB".split(), range(0, 0x1000, 0x100)))
    cia.pop("-")
    return [(HARDWARE + "_exec", 4, 4, {"ExecBase": 0}), (HARDWARE + "_ciab", 0xBFD000, 0xF02, {"CIAB_" + k: v for k, v in cia.items()}),
            (HARDWARE + "_ciaa", 0xBFE001, 0xF02, {"CIAA_" + k: v for k, v in cia.items()}), (HARDWARE + "_custom", 0xDFF000, 0x200, regs)]


def to_elf(data):
    """The program as a 68000 ELF file, with every hunk at a fixed address."""
    hunks, address = read_program(data), BASE
    pointed = pointed_at(hunks)
    for h in hunks:
        h["address"] = address
        address = (address + h["size"] + 0xFF) & ~0xFF
    for h in hunks:
        for target, at in h["relocs"]:
            if target >= len(hunks) or at + 4 > len(h["data"]):
                raise BadFile("Amiga-programmet er beskadiget (en henvisning peger uden for programmet).")
            value = struct.unpack_from(">I", h["data"], at)[0] + hunks[target]["address"]
            struct.pack_into(">I", h["data"], at, value & 0xFFFFFFFF)

    names, symbol_names = bytearray(b"\0"), bytearray(b"\0")

    def text(table, name):
        table.extend(name.encode("latin-1") + b"\0")
        return len(table) - len(name) - 1

    symbols, sections = [bytes(16)], [bytes(40)]     # both tables start with an empty entry
    segments, body = [], bytearray()
    offset = 52 + 32 * len(hunks)                    # the ELF header and the segments come first
    add_section = lambda name, *fields: sections.append(struct.pack(">10I", text(names, name), *fields))
    add_symbol = lambda name, value, kind: symbols.append(
        struct.pack(">IIIBBH", text(symbol_names, name), value, 0, 0x10 | kind, 0, len(sections) - 1))
    for i, h in enumerate(hunks):
        flags = {CODE: 7, DATA: 6, BSS: 6}[h["kind"]]           # code may change itself
        at = offset + len(body)
        segments.append(struct.pack(">8I", 1, at, h["address"], h["address"], len(h["data"]), h["size"], flags, 4))
        add_section(f"hunk{i}_{ {CODE: 'code', DATA: 'data', BSS: 'bss'}[h['kind']]}", 1 if h["data"] else 8, 3 | (4 if h["kind"] == CODE else 0),
                    h["address"], at, len(h["data"]) or h["size"], 0, 0, 4, 0)
        for name, value in h["symbols"]:
            add_symbol(name, h["address"] + value, 0)
        body += h["data"]
    for name, start, size, regs in hardware():
        add_section(name, 8, 3, start, 0, size, 0, 0, 1, 0)
        for reg, at in regs.items():
            add_symbol(reg, start + at, 1)
    addresses = b"".join(struct.pack(">I", h["address"] + v) for i, h in enumerate(hunks) for v in pointed[i])
    if addresses:
        add_section(POINTED, 1, 0, 0, offset + len(body), len(addresses), 0, 0, 4, 0)
        body += addresses
    table = b"".join(symbols)
    for name, kind, content, link, info, entry in ((".symtab", 2, table, len(sections) + 1, 1, 16), (".strtab", 3, bytes(symbol_names), 0, 0, 0)):
        body += bytes(-(offset + len(body)) % 4)
        add_section(name, kind, 0, 0, offset + len(body), len(content), link, info, 4, entry)
        body += content
    at, name = offset + len(body), text(names, ".shstrtab")
    sections.append(struct.pack(">10I", name, 3, 0, 0, at, len(names), 0, 0, 1, 0))
    body += names
    body += bytes(-(offset + len(body)) % 4)
    header = b"\x7fELF\1\2\1" + bytes(9) + struct.pack(">HHIIIIIHHHHHH", 2, 4, 1, hunks[0]["address"], 52, offset + len(body), 0,
                                                    52, 32, len(segments), 40, len(sections), len(sections) - 1)
    return header + b"".join(segments) + bytes(body) + b"".join(sections)
