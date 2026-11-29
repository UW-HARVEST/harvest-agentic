"""ELF facts of a binary from one readelf run: the file type, the sections, the symbols, and the words
that the dynamic loader fills. An address identifies a variable. A name from the file is only a label.
gdb_extract.py also imports this module, so it must not import gdb or other tab2rust modules."""
import bisect
import re
import subprocess

# [Nr] Name Type Address Off Size ES Flg Lk Inf Al
SECTION_RE = re.compile(r'^\s*\[\s*\d+\]\s+(\S+)\s+(\w+)\s+([0-9a-f]+)\s+[0-9a-f]+\s+([0-9a-f]+)\s+[0-9a-f]+\s+([A-Za-z]*)\s+\d',
                        re.M)
# the segment that the loader makes read-only after the relocations (.data.rel.ro and similar)
RELRO_RE = re.compile(r'^\s*GNU_RELRO\s+0x[0-9a-f]+\s+0x([0-9a-f]+)\s+0x[0-9a-f]+\s+0x[0-9a-f]+\s+0x([0-9a-f]+)', re.M)
# Offset Info Type Symbol-value Symbol-name + Addend: a word that gets the address of a symbol
RELOC_RE = re.compile(r'^\s*([0-9a-f]+)\s+[0-9a-f]+\s+R_\w+\s+([0-9a-f]+)\s+([^\s@]+)\S*\s*([+-])\s*([0-9a-f]+)', re.M)
# Offset Info Type Addend: a word that gets an address in this file (load address + addend)
RELATIVE_RE = re.compile(r'^\s*([0-9a-f]+)\s+[0-9a-f]+\s+R_\w+_RELATIVE\s+([0-9a-f]+)\s*$', re.M)
# Num: Value Size Type Bind Vis Ndx Name: a data object or function that this file defines
SYMBOL_RE = re.compile(r'^\s*\d+:\s+([0-9a-f]+)\s+(0x[0-9a-f]+|\d+)\s+(OBJECT|FUNC)\s+(\w+)\s+(\w+)\s+\d+\s+([^\s@]+)',
                       re.M)


def file_type(path):
    """The ELF file type from the header (REL, EXEC, DYN), or None if path is not an ELF file."""
    try:
        with open(path, 'rb') as f:
            head = f.read(18)
    except OSError:
        return None
    if head[:4] != b'\x7fELF':
        return None
    return {1: 'REL', 2: 'EXEC', 3: 'DYN'}.get(int.from_bytes(head[16:18], 'little'))


def read(path):
    """{type, sections, loader, symbols, exports}. type is the ELF file type (DYN, EXEC, REL), or None
    if path is not an ELF file.
    sections: {name: {addr, size, nobits, writable}}. writable: the program can change the section at
    run time (the W flag, and not in the GNU_RELRO segment).
    loader: the words that the dynamic loader writes, {address: (None, target) or (symbol, addend)}.
    Each word holds an address. (None, target): the address target in this file. (symbol, addend):
    an address in a symbol that this file does not define. The file does not always hold the value
    of such a word.
    symbols: sorted [(start, end, name)] of the data objects and functions that this file defines.
    exports: the addresses of the data objects in the dynamic symbol table (other programs link to them)."""
    kind = file_type(path)
    if kind is None:
        return {'type': None, 'sections': {}, 'loader': {}, 'symbols': [], 'exports': set()}
    out = subprocess.run(['readelf', '-lSrsW', path], capture_output=True, text=True).stdout
    relro = [(int(a, 16), int(a, 16) + int(n, 16)) for a, n in RELRO_RE.findall(out)]
    sections = {name: {'addr': int(a, 16), 'size': int(n, 16), 'nobits': kind == 'NOBITS',
                       'writable': 'W' in flags and not any(lo <= int(a, 16) < hi for lo, hi in relro)}
                for name, kind, a, n, flags in SECTION_RE.findall(out)}
    loader = {int(off, 16): (None, int(add, 16)) for off, add in RELATIVE_RE.findall(out)}
    for off, value, sym, sign, add in RELOC_RE.findall(out):
        add = int(add, 16) * (1 if sign == '+' else -1)
        loader[int(off, 16)] = (None, int(value, 16) + add) if int(value, 16) else (sym, add)
    symbols, exports = set(), set()
    dynsym_end = out.find("Symbol table '.symtab'")
    for m in SYMBOL_RE.finditer(out):
        start, size = int(m.group(1), 16), int(m.group(2), 0)
        if start and size:
            symbols.add((start, start + size, m.group(6)))
            if (m.group(3) == 'OBJECT' and m.group(4) in ('GLOBAL', 'WEAK') and m.group(5) in ('DEFAULT', 'PROTECTED')
                    and (dynsym_end < 0 or m.start() < dynsym_end)):
                exports.add(start)
    return {'type': kind, 'sections': sections, 'loader': loader, 'symbols': sorted(symbols), 'exports': exports}


def containing(starts, spans, addr):
    """(item, offset) of the span (start, end, item) that has addr, or None. spans do not overlap and
    are sorted by start. starts is the list of their starts."""
    k = bisect.bisect_right(starts, addr) - 1
    if k >= 0 and addr < spans[k][1]:
        return spans[k][2], addr - spans[k][0]
    return None
