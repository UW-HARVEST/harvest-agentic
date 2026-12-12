#!/usr/bin/env python3
"""Check that Rust tables hold the compiled C values. For maintainers and test runs.

    verify_values.py --src SRC --binary BIN [--binary ...] --rs FILE.rs --pair C_KEY=RUST_NAME [--pair ...]

FILE.rs must compile on its own (no crate:: paths). The script builds a small Rust program
that prints each table with {:?}. It compares the printed scalars, in order, with the values
that gdb reads from the C binary. A pointer item is compared with the values that it can reach:
the elements from its target element to the end of that array (a Rust slice prints them all), or
the whole target if it does not point into an array. Thus a pointer to another table with other
values fails. A table whose Rust print fails or does not end (pointers in a cycle) is not checked.
A pointer at the end of one variable and the start of the next one is decided as in translate
(ptrends.resolve): this check does not decide it on its own.
The length of a string is not in the binary. The check takes it from the string literals of the
initializer (--src): a string must be one of them, and a string cut at a NUL inside fails.
This does not use the text of FILE.rs, so it also checks tables that a const fn computes.
Exit code 0 if all pairs are equal.
"""
import argparse
import os
import re
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the skill directory (it is embedded and copied to agents)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
from tab2rust_lib import findings, gdbrun, ptrends, records  # noqa: E402
from tab2rust_lib.ptrpath import element_at  # noqa: E402
from tab2rust_lib.rustcheck import rustc  # noqa: E402

SHOW = 50  # FAIL lines to print
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|(?<![\w.])-?(?:inf|NaN|\d+(?:\.\d+)?(?:e-?\d+)?)(?![\w.])'
                   r'|\btrue\b|\bfalse\b|\bNone\b')


def unescape(s):
    """Bytes of a Rust Debug string ("a\\x80\\n")."""
    out, i = bytearray(), 0
    simple = {'n': 10, 'r': 13, 't': 9, '0': 0, '\\': 92, "'": 39, '"': 34}
    while i < len(s):
        if s[i] == '\\':
            if s[i + 1] == 'x':
                out.append(int(s[i + 2:i + 4], 16)); i += 4
            elif s[i + 1] == 'u':
                j = s.index('}', i)
                out += chr(int(s[i + 3:j], 16)).encode(); i = j + 1
            else:
                out.append(simple[s[i + 1]]); i += 2
        else:
            out += s[i].encode(); i += 1
    return bytes(out)


def rust_scalars(text):
    """Scalars of one Debug print, in order. Field names and type names are not tokens."""
    res = []
    for t in TOKEN.findall(text):
        if t.startswith('"'):
            res.append(('str', unescape(t[1:-1])))
        elif t in ('true', 'false'):
            res.append(('num', int(t == 'true')))
        elif t == 'None':
            res.append(('null', None))
        else:
            res.append(('num', t))
    return res


def expected_string(head, literals):
    """The bytes of a C string: head (to the first NUL) and the literals of its initializer (None: no
    text). A literal that starts with head and has a NUL inside gives the length. None if two do, or
    if the literal head is also there."""
    fit = {x for x in literals or [] if x.split(b'\0', 1)[0] == head and b'\0' in x}
    if not fit:
        return head
    return fit.pop() if len(fit) == 1 and head not in literals else None


def c_scalars(d, v, recs, lits, out):
    """Scalars of a C value, in memory order, with the type needed to compare each one. recs: {id:
    record} of the pointer targets. lits: the string literals of the initializer of the value."""
    k = d['kind']
    if k == 'array':
        for x in v:
            c_scalars(d['of'], x, recs, lits, out)
    elif k == 'struct':
        for f, x in zip(d['fields'], v):
            c_scalars(f['type'], x, recs, lits, out)
    elif v is None:
        out.append(('null', None, d))
    elif k == 'str' and 's' in v:
        s = expected_string(bytes.fromhex(v['s']), lits)
        if s is None:
            raise ValueError(f'two string literals fit the string {bytes.fromhex(v["s"])!r}')
        out.append(('str', s, d))
    elif k in ('ptr', 'str'):
        if v.get('ambiguous') or v.get('id') not in recs:
            raise ValueError(f'pointer {v}: ' + (v.get('ambiguous') or 'the target has no values'))
        t = recs[v['id']]
        at = element_at(t['desc'], v['off'], d['to'])
        if at is None or isinstance(at, str):
            raise ValueError(f'pointer {v} does not point at an element' + (f': {at}' if at else ''))
        steps, levels, i = at[:3]
        td, tv = t['desc'], t['value']
        for kind, x, _ in steps:  # struct fields and array elements
            k = [f['name'] for f in td['fields']].index(x) if kind == 'field' else x
            td, tv = (td['fields'][k]['type'] if kind == 'field' else td['of']), tv[k]
        for _ in range(levels - 1):  # an array of arrays as one flat array
            td, tv = dict(td['of'], len=td['len'] * td['of']['len']), [y for x in tv for y in x]
        if levels:  # into an array: the elements to the end of the array
            td, tv = dict(td, len=td['len'] - i), tv[i:]
        c_scalars(td, tv, recs, t['literals'], out)
    else:
        out.append(('num', v, d))


def same(c, r):
    kind, cv, d = c
    if kind != r[0]:
        return False
    if kind == 'null':
        return True
    if kind == 'str':
        return cv == r[1]
    if d['kind'] == 'float':
        fmt, ifmt = ('<f', '<I') if d['size'] == 4 else ('<d', '<Q')
        txt = r[1].replace('inf', 'Infinity')
        return struct.unpack(ifmt, struct.pack(fmt, float(txt)))[0] == cv['bits'] or (txt.lstrip('-') == 'NaN')
    bits = 8 * d['size']
    return (int(r[1]) - int(cv)) % (1 << bits) == 0


def expand_bytes(c, r):
    """C scalars with each string as its bytes, if the Rust strings are byte slices (they print as
    numbers): "bytes", or "bytes_nul" with a final 0. Else c."""
    strs = [x for x in c if x[0] == 'str']
    base = len(c) - len(strs) + sum(len(x[1]) for x in strs)
    if not strs or len(r) not in (base, base + len(strs)) or not any(x[0] == 'num' for x in r):
        return c
    nul = b'\0' if len(r) == base + len(strs) else b''
    u8 = {'kind': 'int', 'size': 1, 'signed': False}
    return [y for x in c for y in ([('num', b, u8) for b in x[1] + nul] if x[0] == 'str' else [x])]


def compare(c, r):
    """None if equal, else a short description of the first difference."""
    if len(c) != len(r):
        return f'{len(c)} C values, {len(r)} Rust values'
    for i, (a, b) in enumerate(zip(c, r)):
        if not same(a, b):
            return f'item {i}: C {a[1]!r} Rust {b[1]!r}'
    return None


def rust_prints(rs, names):
    """{name: (the {:?} print of the Rust item, None) or (None, the first error line) if the print fails or
    does not end}. Each item prints in its own process: the print of pointers in a cycle does not end."""
    with tempfile.TemporaryDirectory() as td:
        main = os.path.join(td, 'main.rs')
        with open(main, 'w') as f:
            f.write(f'#[path = "{os.path.abspath(rs)}"]\n#[allow(warnings)]\nmod gen;\nfn main() {{\n'
                    '    match std::env::args().nth(1).unwrap().as_str() {\n'
                    + ''.join(f'        "{n}" => println!("{{:?}}", &gen::{n}),\n' for n in names)
                    + '        _ => {}\n    }\n}\n')
        exe = os.path.join(td, 'main')
        p = rustc(['--edition', '2021', '-o', exe, main], rs)
        if p.returncode:
            raise SystemExit('rustc failed:\n' + p.stderr[-2000:])
        out = {}
        for n in names:
            try:
                q = subprocess.run([exe, n], capture_output=True, text=True, timeout=60)
                out[n] = (q.stdout, None) if q.returncode == 0 else (None, (q.stderr.strip().split('\n') or [''])[0]
                                                                     or f'exit code {q.returncode}')
            except subprocess.TimeoutExpired:
                out[n] = (None, 'the print did not end in 60 s')
        return out


def check(r, text, recs):
    """None if the Rust print text has the C values of record r, else the difference."""
    c = []
    try:
        c_scalars(r['desc'], r['value'], recs, r['literals'], c)
    except ValueError as e:
        return str(e)
    rv = rust_scalars(text)
    if len(rv) == 1 and rv[0][0] == 'str' and all(x[0] == 'num' for x in c):
        rv = [('num', str(b)) for b in rv[0][1]]  # a byte string *b"..." prints as one string
    return compare(expand_bytes(c, rv), rv)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 fromfile_prefix_chars='@')
    ap.add_argument('--src', required=True)
    ap.add_argument('--binary', action='append', required=True)
    ap.add_argument('--rs', required=True)
    ap.add_argument('--pair', action='append', required=True, help='C_KEY=RUST_NAME')
    a = ap.parse_args()
    pairs = [p.split('=', 1) for p in a.pair]
    dumped = records.dump(a.binary, [gdbrun.parse_key(k) for k, _ in pairs], True)
    src = findings.Source(a.src)
    recs = {r['id']: r for r in dumped if 'error' not in r}
    src.attach(list(recs.values()))
    for c in src.cands:
        for r in c['recs']:
            r['literals'] = src.literals(c)
            ptrends.resolve(src, c, r)
    for r in recs.values():
        r.setdefault('literals', None)
    bad, todo = [], []
    for (key, name), r in zip(pairs, dumped):
        if 'error' in r or 'value' not in r:
            why = r.get('error') or r.get('read_error') or r.get('copy_error') or ', '.join(r['unsupported'])
            bad.append(f'FAIL {key} -> {name}: no C values: {why}')
        else:
            todo.append((key, name, r))
    prints = rust_prints(a.rs, [n for _, n, _ in todo])
    for key, name, r in todo:
        text, err = prints[name]
        if text is None:
            bad.append(f'NOT CHECKED {key} -> {name}: the Rust print fails or does not end (for example pointers'
                       f' in a cycle): {err}')
            continue
        diff = check(r, text, recs)
        if diff:
            bad.append(f'FAIL {key} -> {name}: {diff}')
    for line in bad[:SHOW]:
        print(line)
    if len(bad) > SHOW:
        print(f'... {len(bad) - SHOW} more FAIL lines')
    print(f'{len(pairs) - len(bad)} of {len(pairs)} pairs OK')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
