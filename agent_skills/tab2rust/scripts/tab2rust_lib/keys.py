"""Keys of variable records: the --symbol value of translate and dump.
gdb_extract.py also imports this module, so it must not import gdb or other tab2rust modules."""
import os


def parse(key):
    """{key, name, file, func, line, unit} from NAME, FILE:NAME, FILE:FUNCTION:NAME or FILE:LINE:NAME,
    with an optional @UNIT at the end (the .c file of one compilation unit). FILE and UNIT can have
    directories in front. None if the key is malformed."""
    body, _, unit = key.partition('@')
    parts = body.split(':')
    if not 1 <= len(parts) <= 3 or not all(parts):
        return None
    mid = parts[1] if len(parts) == 3 else None
    return dict(key=key, name=parts[-1], file=parts[0] if len(parts) > 1 else None,
                func=None if mid is None or mid.isdigit() else mid,
                line=int(mid) if mid and mid.isdigit() else None, unit=unit or None)


def _ends(path, tail):
    return path == tail or path.endswith('/' + tail)


def matches(r, want):
    """want: a parsed key. It can also have path (the real path of the file) and id."""
    return (r['name'] == want['name']
            and (want.get('id') is None or r['id'] == want['id'])
            and (want.get('func') is None or r['func'] == want['func'])
            and (want.get('line') is None or r['line'] == want['line'])
            and (want.get('path') is None or os.path.realpath(r['file']) == want['path'])
            and (want.get('file') is None or _ends(r['file'], want['file']))
            and (want.get('unit') is None or any(_ends(u, want['unit']) for u in r['units'])))


def select(recs, want):
    return [r for r in recs if matches(r, want)]


def by_name(recs):
    """{name: [records]}: the records that a key of that name can select."""
    out = {}
    for r in recs:
        out.setdefault(r['name'], []).append(r)
    return out


def tails(path):
    """The path endings from the file name to the full path: 'c.c', 'b/c.c', 'a/b/c.c'."""
    parts = path.split('/')
    return ['/'.join(parts[-k:]) for k in range(1, len(parts) + 1)]


def key_of(r, same):
    """(key, unique): the shortest key that selects only r among same (the records with its name).
    The forms are NAME, then FILE:NAME (file scope) or FILE:FUNCTION:NAME (function scope), then
    FILE:LINE:NAME, with a longer FILE if necessary, then these forms with @UNIT. The last forms have
    the full paths, so only records with the same file, line, name and units share them."""
    n, line, files = r['name'], r['line'], tails(r['file'])
    scope = lambda f: f'{f}:{r["func"]}:{n}' if r['func'] else f'{f}:{n}'  # noqa: E731
    lined = lambda f: f'{f}:{line}:{n}'  # noqa: E731
    units = sorted({u for unit in r['units'] for u in tails(unit)}, key=lambda u: (u.count('/'), u))
    forms = [n] + [scope(f) for f in files] + [lined(f) for f in files]
    forms += [g(f) + '@' + u for u in units for g in (scope, lined) for f in files]
    for k in forms:
        sel = select(same, parse(k))
        if len(sel) == 1 and sel[0] is r:
            return k, True
    return forms[1], False
