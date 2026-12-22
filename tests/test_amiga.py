"""Amiga disks and programs (amiga.py), with small ones made here."""
import struct, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import amiga

RTS = b"\x4e\x75"
long = lambda *n: struct.pack(f">{len(n)}I", *n)


def program(extra=0, start=b"\x20\x7c\0\0", short=False):
    """Code that loads the address of hunk 1 + 4 and returns; then a routine that only a pointer in hunk 1 leads to."""
    code = start + long(4)[2:] + RTS + b"\x70\x01" + RTS + b"\x4e\x71" + bytes(extra)       # movea.l #$4,a0; rts; moveq #1,d0; rts; nop
    code += bytes(-len(code) % 4)
    relocs = struct.pack(">HHHH", 1, 1, 2, 0) if short else long(1, 1, 2, 0)
    return (long(0x3F3, 0, 3, 0, 2, len(code) // 4, 2, 0x40000003) + long(0x3E9, len(code) // 4) + code + long(0x3FC if short else 0x3EC) + relocs
            + long(0x3F0, 1) + b"main" + long(0, 0) + long(0x3F2)
            + long(0x3EA, 2, 8, 0x12345678) + long(0x3EC, 1, 0, 0, 0) + long(0x3F2) + long(0x3EB, 3) + long(0x3F2))


def disk(files, fast=False):
    """An 880 kB disk with these files; folders are made from the names. All entries share one hash slot."""
    image, free = bytearray(901120), iter(range(2, 880))
    image[:4] = b"DOS" + bytes([fast])

    def put(block, at, value):
        struct.pack_into(">I", image, block * 512 + at, value & 0xFFFFFFFF)

    def add(parent, name, kind):
        block = next(free)
        put(block, 0, 2), put(block, 508, kind)
        image[block * 512 + 432:block * 512 + 433 + len(name)] = bytes([len(name)]) + name.encode("latin-1")
        put(block, 496, struct.unpack_from(">I", image, parent * 512 + 24)[0]), put(parent, 24, block)
        return block

    folders = {"": 880}
    put(880, 0, 2), put(880, 508, 1)
    for path, data in files.items():
        parent, _, name = path.rpartition("/")
        if parent not in folders:
            folders[parent] = add(880, parent, 2)
        head = block = add(folders[parent], name, -3)
        put(head, 324, len(data))
        step = 512 if fast else 488
        for n, i in enumerate(range(0, len(data), step)):
            if n and n % 72 == 0:
                more = next(free)
                put(block, 504, more)
                block = more
            b, part = next(free), data[i:i + step]
            put(block, 308 - 4 * (n % 72), b), put(block, 8, n % 72 + 1)
            if fast:
                image[b * 512:b * 512 + len(part)] = part
            else:
                put(b, 0, 8), put(b, 12, len(part))
                image[b * 512 + 24:b * 512 + 24 + len(part)] = part
    return bytes(image)


class DiskTest(unittest.TestCase):
    def test_files_and_folders(self):
        files = {"game": bytes(range(256)) * 200, "s/startup-sequence": b"game\n", "empty": b""}        # more than 72 blocks
        for fast in (False, True):
            self.assertEqual(amiga.read_disk(disk(files, fast)), files)

    def test_names_are_safe_on_windows(self):
        names = set(amiga.read_disk(disk({"..": b"1", "a\\b": b"2", "CON": b"3", "aux.x": b"4", "A": b"5", "a": b"6", "b?.": b"7"})))
        self.assertEqual({n.lower() for n in names}, {"_", "a_b", "_con", "_aux.x", "a", "a-2", "b_"})
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "x.adf").write_bytes(disk({"..": b"1", "s/a": b"2"}))
            amiga.unpack_disk(Path(d) / "x.adf", Path(d) / "out")
            self.assertEqual(sorted(p.name for p in Path(d).rglob("*") if p.is_file()), ["_", "a", "x.adf"])

    def test_bad_disks(self):
        loop = bytearray(disk({"a": b"1", "b": b"2"}))
        first = struct.unpack_from(">I", loop, 880 * 512 + 24)[0]
        struct.pack_into(">I", loop, first * 512 + 496, first)
        far = bytearray(disk({"a": b"1"}))
        struct.pack_into(">I", far, 880 * 512 + 28, 99999)
        short = bytearray(disk({"a": b"1"}))
        struct.pack_into(">I", short, 2 * 512 + 324, 5000)
        for image in (loop, far, short, bytes(901120), b"DOS\0"):
            self.assertRaises(amiga.BadFile, amiga.read_disk, bytes(image))


class ProgramTest(unittest.TestCase):
    def sections(self, elf):
        """{name: (address, contents, size)}"""
        at, _, _, _, _, _, count, names = struct.unpack_from(">IIHHHHHH", elf, 32)
        rows = [struct.unpack_from(">10I", elf, at + 40 * i) for i in range(count)]
        text = lambda n: elf[rows[names][4] + n:].split(b"\0")[0].decode()
        return {text(r[0]): (r[3], b"" if r[1] == 8 else elf[r[4]:r[4] + r[5]], r[5]) for r in rows}

    def test_elf_has_fixed_addresses(self):
        for short in (False, True):
            elf = amiga.to_elf(program(short=short))
            s = self.sections(elf)
            code, data, bss = (s[f"hunk{i}_{k}"] for i, k in enumerate(("code", "data", "bss")))
            self.assertEqual((code[0], data[0], bss[0], bss[2]), (0x400000, 0x400100, 0x400200, 12))
            self.assertEqual(code[1][:8], b"\x20\x7c\x00\x40\x01\x04" + RTS)
            self.assertEqual(data[1], long(0x400008, 0x12345678))
            self.assertEqual(s[amiga.POINTED][1], long(0x400008))      # only the routine in the code, not the data
            self.assertEqual(struct.unpack_from(">HHII", elf, 16), (2, 4, 1, 0x400000))
            self.assertIn(b"main\0", s[".strtab"][1])
            size, start = 16, s[".symtab"][1]
            symbols = {s[".strtab"][1][n:].split(b"\0")[0]: v for n, v in (struct.unpack_from(">II", start, i) for i in range(0, len(start), size))}
            for name, address in ((b"DMACON", 0xDFF096), (b"BLTSIZE", 0xDFF058), (b"COLOR31", 0xDFF1BE), (b"AUD3VOL", 0xDFF0D8), (b"BPLCON0", 0xDFF100),
                                  (b"INTREQ", 0xDFF09C), (b"BLTDMOD", 0xDFF066), (b"DSKSYNC", 0xDFF07E), (b"CIAA_PRA", 0xBFE001), (b"CIAB_CRB", 0xBFDF00),
                                  (b"POTGO", 0xDFF034), (b"DSKLEN", 0xDFF024), (b"COP1LC", 0xDFF080), (b"SPR7DATB", 0xDFF17E), (b"main", 0x400000)):
                self.assertEqual(symbols[name], address, name)

    def test_what_counts_as_a_program(self):
        self.assertTrue(amiga.is_program(program()))
        for data in (program(start=b"FORM"), program(start=bytes(4)), program()[:60], b"hello", b"", amiga.HUNK_MAGIC):
            self.assertFalse(amiga.is_program(data))

    def test_damaged_programs(self):
        good = program()
        for cut in range(4, len(good) - 4, 4):      # never another error than BadFile
            try:
                amiga.to_elf(good[:cut])
            except amiga.BadFile:
                pass
        bad = good.replace(long(0x3EC, 1, 1, 2, 0), long(0x3EC, 1, 9, 2, 0))
        self.assertNotEqual(bad, good)
        self.assertRaises(amiga.BadFile, amiga.to_elf, bad)
        self.assertRaises(amiga.BadFile, amiga.to_elf, good.replace(long(0x3EC, 1, 1, 2, 0), long(0x3EC, 1, 1, 0x7FFFFFFF, 0)))


if __name__ == "__main__":
    unittest.main()
