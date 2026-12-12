"""Runs inside gdb (gdb -batch -x gdb_extract.py BINARY). Do not import it from normal Python.

Reads the debug information of BINARY without running it. Environment:
  T2R_ARGS  path of a JSON file: {"mode": "inventory"}, or {"mode": "dump", "targets": [{key, name,
            file, func, id, literals, ...}]}
  T2R_OUT   path of the JSON result

The inventory result is {"records": [...], "live": {file: [lines]}, "sources": [files]}. "live" has
the lines of each file that have code or a variable in the binary. "sources" is the file list of
"info sources". Each variable record has: id, name, func (None at file scope), storage (global,
file, function, or stack), file, line, addr, section, ctype, size, kind, aggregate, leaves,
leaves_chararr1, nonzero, nonzero_chararr1, unsupported (a list), pointers (the type has a
pointer), strings (the type has a char pointer), units (the .c files of its compilation units), digest, addrs (all addresses: the
equal copies of a header table in several units are one record, see copies.py), points_to (inventory
only: the ids of the other records that its pointers point into).
id is unique in the binary, and equal for the same variable with the same bytes in other binaries.
A stack record has no address and no values.

The dump result has one item for each target: the record with desc, value and targets (the
records that its pointers point into, by id), or {key, error, choices}. "literals" of a target are
the string literals of its initializer: they give the length of a string with a NUL inside.
Values are decoded from the raw bytes in the file, so the result is exact. The address of a
pointer gives its target, never a name.
"""
import bisect
import functools
import hashlib
import json
import os
import re
import sys

import gdb

sys.dont_write_bytecode = True  # no __pycache__ in the skill directory (it is embedded and copied to agents)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tab2rust_lib import copies, elfinfo, keys, typedesc, values  # noqa: E402

with open(os.environ['T2R_ARGS']) as _f:
    ARGS = json.load(_f)
INFERIOR = gdb.selected_inferior()
ELF = elfinfo.read(gdb.current_progspace().filename)
NO_SECTION = {'nobits': False, 'writable': False}
SECTIONS = sorted((s['addr'], s['addr'] + s['size'], name) for name, s in ELF['sections'].items() if s['addr'])
SYMBOLS = ELF['symbols']
LOADED = sorted(ELF['loader'])
WORD = 8  # a loader word: a pointer of x86-64


def starts(spans):
    return [s[0] for s in spans]


SECTION_STARTS, SYMBOL_STARTS = starts(SECTIONS), starts(SYMBOLS)
REC_SPANS, REC_STARTS, REC_ENDS = [], [], {}  # the records by address: main() sets them for a dump


def section_of(addr):
    hit = elfinfo.containing(SECTION_STARTS, SECTIONS, addr)
    return hit[0] if hit else None


def type_names(t):
    """Typedef chain names, outermost first: ['U16', 'uint16_t', '__uint16_t', 'unsigned short']."""
    names = []
    while True:
        if t.name or t.tag:
            names.append(t.name or t.tag)
        if t.code != gdb.TYPE_CODE_TYPEDEF:
            return names
        t = t.target()


def describe(t, shallow=False):
    """JSON description of a C type. shallow: do not expand struct and union members.
    A C type can contain itself only through a pointer. A pointer target is always shallow, and every
    part of a shallow type is shallow, so the description of a recursive type ends.
    No cache: str(t) is not a unique key (each anonymous struct prints as "struct {...}", and two
    files can use one name for different types), and gdb.Type is not hashable."""
    sub = lambda u: describe(u, shallow)  # noqa: E731
    s = t.strip_typedefs().unqualified()
    c = s.code
    d = {'names': type_names(t), 'size': s.sizeof}
    if c == gdb.TYPE_CODE_ARRAY:
        lo, hi = s.range()
        d.update(kind='array', len=hi - lo + 1, of=sub(s.target()))
        if s.sizeof == 0 and d['len'] > 0 and d['of']['size']:
            d.update(len=0, open=True)  # no length in the debug information: sized() gets it from the ELF symbol
    elif c == gdb.TYPE_CODE_STRUCT:
        fields = [] if shallow else s.fields()
        bits = [f.name for f in fields if f.bitsize]
        if bits:  # n: the items of an initializer row, so that the text count can be compared
            d.update(kind='unsupported', why="bit-field '%s'" % bits[0],
                     n=sum(1 if f.bitsize else typedesc.leaves(sub(f.type)) for f in fields))
        else:
            d.update(kind='struct', fields=None if shallow else
                     [{'name': f.name, 'offset': f.bitpos // 8, 'type': sub(f.type)} for f in fields])
    elif c == gdb.TYPE_CODE_UNION:  # an initializer sets the first member
        first = s.fields()[0].type if s.fields() and not shallow else None
        d.update(kind='unsupported', why='union', n=typedesc.leaves(sub(first)) if first is not None else 1)
    elif c == gdb.TYPE_CODE_ENUM:
        d.update(kind='enum', signed=any(f.enumval < 0 for f in s.fields()),
                 members={f.name: f.enumval for f in s.fields()})
    elif c == gdb.TYPE_CODE_BOOL:
        d.update(kind='bool')
    elif c in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR):
        d.update(kind='int', signed=bool(s.is_signed))
    elif c == gdb.TYPE_CODE_FLT and s.sizeof in (4, 8):
        d.update(kind='float')
    elif c == gdb.TYPE_CODE_PTR:
        tc = s.target().strip_typedefs()
        if tc.code == gdb.TYPE_CODE_FUNC:
            d.update(kind='fnptr')
        elif tc.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR) and tc.sizeof == 1:
            d.update(kind='str', to=describe(s.target(), True))  # a string, or a pointer into a named array
        elif tc.code == gdb.TYPE_CODE_VOID:
            d.update(kind='unsupported', why='void pointer')
        else:
            d.update(kind='ptr', to=describe(s.target(), True))
    elif c == gdb.TYPE_CODE_FLT:
        d.update(kind='unsupported', why='long double')
    else:
        d.update(kind='unsupported', why='type code %d' % c)
    return d


def read_string(addr, literals):
    """The bytes of the string literal at addr. The bytes before the first NUL are always part of it.
    literals (None or a list of bytes): the literals of the initializer of the variable. If one of them
    has a NUL inside, the length comes from the literals that start with these bytes and that the
    file has at addr. If no literal or two literals fit, the value gets 'unsure'."""
    head, step = bytearray(), 256
    while True:
        try:
            chunk = bytes(INFERIOR.read_memory(addr + len(head), step))
        except gdb.error:
            if step == 1:
                raise
            step = 1
            continue
        z = chunk.find(b'\0')
        if z >= 0:
            head = bytes(head + chunk[:z])
            break
        head += chunk
    if not literals or not any(b'\0' in x for x in literals):
        return {'s': head.hex()}
    fits = set()
    for lit in literals:
        if lit.split(b'\0', 1)[0] == head:
            try:
                if bytes(INFERIOR.read_memory(addr, len(lit) + 1)) == lit + b'\0':
                    fits.add(lit)
            except gdb.error:
                pass
    if len(fits) == 1:
        return {'s': fits.pop().hex()}
    why = 'literals of %s bytes fit' % ', '.join(sorted(str(len(x)) for x in fits)) if fits else 'no literal fits'
    return {'s': head.hex(), 'unsure': why}


def sized(d, sym, addr):
    """The size of the variable sym at addr, with the length of its open array. The debug information
    does not have this length for an array that an earlier declaration gives without a length
    (static const char doc[]; ... doc[] = "text";) and for a flexible array member with an initializer.
    The ELF symbol of the variable has its real size: the size of the type and the bytes of the open
    array. Without such a symbol, the type becomes unsupported."""
    arr = typedesc.open_array(d)
    if arr is None:
        return sym.type.sizeof
    k, extra = bisect.bisect_left(SYMBOL_STARTS, addr), -1
    while k < len(SYMBOLS) and SYMBOLS[k][0] == addr and extra < 0:  # several symbols can start at one address
        if SYMBOLS[k][2] == sym.name:
            extra = SYMBOLS[k][1] - addr - sym.type.sizeof
        k += 1
    if extra < 0 or extra % arr['of']['size']:
        d.clear()
        d.update(kind='unsupported', why='array without a length', names=[], size=0)
        return sym.type.sizeof
    arr.update(len=extra // arr['of']['size'], size=extra)
    d['size'] = sym.type.sizeof + extra
    return d['size']


def loader_words(r):
    """The addresses of the words of record r that the loader fills: its pointers."""
    if not r.get('addr'):
        return []
    return LOADED[bisect.bisect_left(LOADED, r['addr']):bisect.bisect_left(LOADED, r['addr'] + r['size'])]


def read_bytes(r):
    """The bytes of a variable. A section without file contents (.bss, .tbss) is all zero. A word that
    the loader fills does not always have its value in the file: it gets a fixed mark that is not 0.
    decode() takes its value from ELF['loader']."""
    if r['size'] == 0:  # gdb does not read 0 bytes (ValueError)
        return b''
    try:
        buf = bytearray(INFERIOR.read_memory(r['addr'], r['size']))
    except gdb.error:
        if ELF['sections'].get(r['section'], NO_SECTION)['nobits']:
            return bytes(r['size'])
        raise
    lo, hi = r['addr'], r['addr'] + r['size']
    for a in loader_words(r):
        buf[a - lo:min(a - lo + WORD, hi - lo)] = b'\1' + bytes(WORD - 1)
    return bytes(buf)


def target_at(addr):
    """The pointer value of an address: in a record ({id, off}), in a symbol of the ELF file without
    a record ({sym, off}), or None."""
    hit = elfinfo.containing(REC_STARTS, REC_SPANS, addr)
    if hit:
        return {'id': hit[0]['id'], 'off': hit[1]}
    hit = elfinfo.containing(SYMBOL_STARTS, SYMBOLS, addr)
    return {'sym': hit[0], 'off': hit[1]} if hit else None


def decode(d, buf, off, base, literals):
    """The value of type d at byte off of buf. base is the address of buf[0]. literals: see read_string."""
    k = d['kind']
    if k == 'array':
        es = d['of']['size']
        return [decode(d['of'], buf, off + i * es, base, literals) for i in range(d['len'])]
    if k == 'struct':
        return [decode(f['type'], buf, off + f['offset'], base, literals) for f in d['fields']]
    raw = buf[off:off + d['size']]
    reloc = ELF['loader'].get(base + off)  # the loader writes an address here: it is never a number
    if reloc is None:
        if k in ('int', 'enum'):
            return int.from_bytes(raw, 'little', signed=d['signed'])
        if k == 'bool':
            return bool(raw[0])
        if k == 'float':
            return {'bits': int.from_bytes(raw, 'little')}
    elif reloc[0]:  # a symbol that this file does not define
        return {'sym': reloc[0], 'off': reloc[1]}
    addr = reloc[1] if reloc else int.from_bytes(raw, 'little')  # a pointer, or an address in a number
    if addr == 0:
        return None
    # C allows a pointer to the end of an array. The end of record X can also be the start of another
    # variable or of a string literal: the value then gets 'end_of' X, and the initializer text decides
    # (ptrends.resolve).
    hit, end = target_at(addr), REC_ENDS.get(addr)
    if hit is None and end is not None and k != 'str':
        return {'id': end['id'], 'off': end['size']}
    if hit is None:
        hit = read_string(addr, literals) if k == 'str' else {'addr': addr}  # a string literal has no symbol
    if end is not None and hit.get('off', 0) == 0 and 'addr' not in hit:
        hit['end_of'] = end['id']
    return hit


def listed_names(cmd):
    """The identifiers in the output of 'info variables -n' or 'info functions -n'."""
    return set(re.findall(r'[A-Za-z_]\w*', gdb.execute(cmd, to_string=True)))


def symbols_named(name):
    """The global symbol and the file-scope static symbols of this name that this binary defines (an
    extern declaration is not a definition)."""
    g = gdb.lookup_global_symbol(name)
    return [s for s in ([g] if g else []) + gdb.lookup_static_symbols(name)
            if s.addr_class != gdb.SYMBOL_LOC_UNRESOLVED and s.symtab]


_unit_cache = {}


def unit_files(sym):
    """The .c files of the compilation unit of sym. gdb has no Python object for a compilation unit,
    but each unit has its own global and static block. The result is the .c files of their symbols:
    the compiled file, and also the .c files that it includes."""
    sb = sym.symtab.static_block()
    if sb not in _unit_cache:
        files = {s.symtab.fullname() for b in (sb, sb.global_block) for s in b if s.symtab}
        _unit_cache[sb] = sorted({os.path.realpath(f) for f in files if f.endswith('.c') and os.path.exists(f)})
    return _unit_cache[sb]


AGGREGATES = (gdb.TYPE_CODE_ARRAY, gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION)


def record(sym, func, storage):
    """The record of one variable, or None (no source file, or no address). A stack variable has no
    address and no values. A type that the tool cannot read makes the record unsupported, so that
    only this variable is affected."""
    st = sym.symtab
    if st is None:
        return None
    try:
        d = describe(sym.type)
    except Exception as e:  # noqa: BLE001
        d = {'kind': 'unsupported', 'why': 'type not readable (%s)' % type(e).__name__, 'names': [], 'size': 0}
    real = os.path.realpath(st.fullname())
    addr = None
    if storage != 'stack':
        addr = sym.value().address
        if addr is None:
            return None
        addr = int(addr)
    r = {'name': sym.name, 'func': func, 'storage': storage, 'file': st.fullname(),
         'line': sym.line, 'addr': None, 'section': None, 'writable': False, 'nobits': False, 'exported': False,
         'ctype': str(sym.type), 'size': sym.type.sizeof if addr is None else sized(d, sym, addr), 'desc': d,
         'kind': d['kind'],
         'aggregate': sym.type.strip_typedefs().code in AGGREGATES,
         'leaves': typedesc.leaves(d), 'leaves_chararr1': typedesc.leaves(d, True), 'nonzero': None, 'nonzero_chararr1': None,
         'unsupported': typedesc.unsupported(d), 'pointers': typedesc.has_pointer(d), 'strings': typedesc.has_pointer(d, ('str',)), 'units': unit_files(sym), 'digest': 'stack'}
    if storage != 'stack':
        r['addr'] = addr
        r['addrs'] = [r['addr']]
        r['section'] = section_of(r['addr'])
        r['writable'] = ELF['sections'].get(r['section'], NO_SECTION)['writable']
        r['nobits'] = ELF['sections'].get(r['section'], NO_SECTION)['nobits']
        r['exported'] = storage == 'global' and r['addr'] in ELF['exports']
        try:
            buf = read_bytes(r)
            r['digest'] = hashlib.sha1(buf).hexdigest()[:12]
            r['nonzero'], r['nonzero_chararr1'] = typedesc.nonzero(d, buf, 0), typedesc.nonzero(d, buf, 0, True)
        except gdb.error:
            r['digest'] = 'unread%x' % r['addr']
    r['id'] = '%s:%d:%s:%s#%s' % (real, r['line'], func or '', r['name'], r['digest'])
    return r


def is_stack_aggregate(sym):
    return (sym.is_variable and not sym.is_argument and sym.addr_class != gdb.SYMBOL_LOC_STATIC
            and sym.type.strip_typedefs().code in AGGREGATES)


def source_files():
    """The files of "info sources": the compiled files and the files that they include."""
    out = gdb.execute('info sources', to_string=True)
    return sorted({os.path.realpath(f.strip()) for ln in out.split('\n') if ln and not ln.endswith(':')
                   and not ln.startswith('(') for f in ln.split(', ') if f.strip()})


def inventory():
    """(records, live lines): all variables with static storage (file scope, and every block of
    every function), and the aggregates on the stack. live: {file: set of lines} with code or variables."""
    recs, live = [], {}
    real = functools.lru_cache(maxsize=None)(os.path.realpath)  # one call per line-table entry: cache it

    def mark(path, line):
        live.setdefault(real(path), set()).add(line)

    def add(sym, func, storage):
        """One record for each variable of each unit (copies.merge joins the equal copies of a header
        table). The compiler's own variables (DW_AT_artificial, for example __PRETTY_FUNCTION__) are
        not records."""
        if sym.is_artificial:
            return
        try:
            r = record(sym, func, storage)
        except gdb.error:
            return
        if not r:
            return
        mark(r['file'], r['line'])
        recs.append(r)

    # The compilation units: gdb has no list of them, but each defined symbol gives its unit. The
    # names come from the gdb lists of variables and functions. The symtab of each function has the
    # line table. A header has one symtab per compilation unit: keep them all.
    units, symtabs = set(), {}
    for name in listed_names('info variables -n') | listed_names('info functions -n'):
        for s in symbols_named(name):
            units.add(s.symtab.static_block())
            if s.is_function:
                mark(s.symtab.fullname(), s.line)
                symtabs[(s.symtab.fullname(), s.symtab.static_block().start)] = s.symtab
    for sb in units:  # file scope: the global and the static block of each unit
        for b in (sb.global_block, sb):
            for s in b:
                if s.is_variable and s.addr_class == gdb.SYMBOL_LOC_STATIC:
                    add(s, None, 'global' if b.is_global else 'file')
    # Function scope. Nested blocks have no direct list, so visit the block of every line-table entry.
    blocks = {}
    for st in symtabs.values():
        for e in st.linetable() or []:
            if not e.pc:
                continue
            mark(st.fullname(), e.line)
            b = gdb.block_for_pc(e.pc)
            while b is not None and not (b.is_static or b.is_global) and (b.start, b.end) not in blocks:
                blocks[(b.start, b.end)] = b
                b = b.superblock
    for b in blocks.values():
        fb = b
        while fb is not None and fb.function is None:
            fb = fb.superblock
        func = fb.function.name if fb is not None else None
        for s in b:
            if s.is_variable and s.addr_class == gdb.SYMBOL_LOC_STATIC:
                add(s, func, 'function')
            elif is_stack_aggregate(s):
                add(s, func, 'stack')
    spans = by_address(recs)
    return copies.merge(recs, lambda r: pointer_targets(r, spans, True)), live


def by_address(recs):
    """(spans, starts) of the records by address, for elfinfo.containing."""
    spans = sorted(((a, a + max(r['size'], 1), r) for r in recs for a in r.get('addrs', [])), key=lambda s: s[:2])
    return spans, starts(spans)


def pointer_targets(r, spans, other):
    """(offset in r, target record, text) for each pointer of record r (a word that the loader fills).
    The text is the offset in the target record. With other, a pointer that is not into a record has
    the target None and a text: the symbol and the offset, or the bytes of the string literal."""
    out = []
    for a in loader_words(r):
        sym, t = ELF['loader'][a]
        hit = None if sym else elfinfo.containing(spans[1], spans[0], t)
        if hit:
            out.append((a - r['addr'], hit[0], str(hit[1])))
        elif other:
            hit = (sym, t) if sym else elfinfo.containing(SYMBOL_STARTS, SYMBOLS, t)
            try:
                text = '%s+%d' % hit if hit else read_string(t, None)['s']
            except gdb.error:
                text = 'unread'
            out.append((a - r['addr'], None, text))
    return out


def dump(recs, targets):
    """One result for each target: the record with its values, or {key, error, choices}. A target with
    an id selects that record. A target without a key gets the shortest key of its record. A stack
    record or a record with an unsupported type has no value. An error in the values of one record is
    its read_error."""
    by_id = {r['id']: r for r in recs}
    named = keys.by_name(recs)
    key = lambda r: keys.key_of(r, named[r['name']])[0]  # noqa: E731
    out = []
    for w in targets:
        sel = keys.select(named.get(w['name'], []), w)
        if len(sel) != 1:
            out.append({'key': w['key'], 'error': 'matched %d variables' % len(sel), 'choices': [key(r) for r in sel]})
            continue
        r = dict(sel[0], key=w['key'] or key(sel[0]), literals=w.get('literals'))
        if r['storage'] != 'stack' and not r['unsupported']:
            lits = [bytes.fromhex(x) for x in w.get('literals') or []]
            try:
                r['value'] = decode(r['desc'], read_bytes(r), 0, r['addr'], lits)
            except Exception as e:  # noqa: BLE001
                r['read_error'] = '%s: %s' % (type(e).__name__, e)
        r['targets'] = {i: dict({k: by_id[i][k] for k in ('name', 'func', 'file', 'line', 'desc')}, key=key(by_id[i]))
                        for i in values.pointer_ids(r.get('value')) if i in by_id}
        out.append(r)
    return out


def main():
    global REC_STARTS, REC_SPANS
    recs, live = inventory()
    REC_SPANS, REC_STARTS = by_address(recs)
    if ARGS['mode'] == 'inventory':
        for r in recs:
            del r['desc']
            if r['aggregate'] and r['pointers']:
                r['points_to'] = sorted({t['id'] for _, t, _ in pointer_targets(r, (REC_SPANS, REC_STARTS), False)}
                                        - {r['id']})
        result = {'records': recs, 'live': {f: sorted(ls) for f, ls in live.items()}, 'sources': source_files()}
    else:
        REC_ENDS.update((a + r['size'], r) for r in recs for a in r.get('addrs', []) if r['size'])
        result = dump(recs, ARGS['targets'])
    with open(os.environ['T2R_OUT'], 'w') as f:
        json.dump(result, f)


main()
