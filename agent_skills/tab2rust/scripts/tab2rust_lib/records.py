"""Variable records of one or more debug binaries (gdb_extract.py), with the values of the aggregates
on the stack from their static copies (stackcopy.py). detect, translate, dump and verify_values.py
use it. A record that is in several binaries with the same bytes is one record (the same id)."""
import os

from . import gdbrun, ptrends, stackcopy

NO_BUILD = 'no static copies for this binary: make them with "tab2rust.py build" or "tab2rust.py stack"'


def inventory(binaries):
    """{records, live, sources} of all binaries. Each record has "binaries": the binaries that have it."""
    recs, by_id, live, sources = [], {}, {}, set()
    for b in binaries:
        inv = gdbrun.inventory(b)
        fill(inv['records'], b)
        for r in inv['records']:
            old = by_id.get(r['id'])
            if old:
                old['binaries'].append(b)
                old['units'] = sorted(set(old['units'] + r['units']))
                old['exported'] |= r['exported']
                old['writable'] |= r['writable']
            else:
                by_id[r['id']] = dict(r, binaries=[b])
                recs.append(by_id[r['id']])
        for f, ls in inv['live'].items():
            live.setdefault(f, set()).update(ls)
        sources.update(inv['sources'])
    return {'records': recs, 'live': {f: sorted(ls) for f, ls in live.items()}, 'sources': sorted(sources)}


def dump(binaries, targets, follow=False):
    """One result for each target (see gdb_extract.py). A target that selects records with other ids in
    two binaries is an error with the choices. With follow, the records that the pointers point into,
    also indirectly, come after them, with "followed": true."""
    out = _dump(binaries, targets)
    seen = {r['id'] for r in out if 'id' in r}
    while follow:
        miss = {i: t for r in out for i, t in (r.get('targets') or {}).items() if i not in seen}
        if not miss:
            break
        seen |= set(miss)
        out += [dict(r, followed=True) for r in _dump(binaries, [dict(key=None, name=t['name'], id=i)
                                                                for i, t in miss.items()]) if 'error' not in r]
    return out


def prepare(src, binaries, dumped):
    """({id: record}, {id(record): candidate}) of the dumped records, one record for each variable (two
    keys can select one). A table whose initializer has a string literal with a NUL inside is read
    again with its literals: they give the length of its strings. Pointers at the end of one variable
    and the start of another are resolved (ptrends.resolve)."""
    first = {}
    for r in dumped:
        if 'error' not in r:
            first.setdefault(r['id'], r)
    recs = list(first.values())
    if recs:
        src.check_paths([f for r in recs for f in [r['file']] + r['units']], ', '.join(binaries))
    src.attach(recs)
    cand = {id(r): c for c in src.cands for r in c['recs']}
    lits = {r['id']: src.literals(cand[id(r)]) for r in recs if r['pointers'] and id(r) in cand}
    lits = {i: x for i, x in lits.items() if any(b'\0' in b for b in x)}
    if lits:
        reread(binaries, [r for r in recs if r['id'] in lits], lits)
    for r in recs:
        ptrends.resolve(src, cand.get(id(r)), r)
    return first, cand


def reread(binaries, recs, literals):
    """Read the values of recs again with the string literals {id: [bytes]} of their initializers."""
    new = _dump(binaries, [dict(key=r['key'], name=r['name'], id=r['id'], literals=[x.hex() for x in literals[r['id']]])
                           for r in recs])
    for r, n in zip(recs, new):
        for k in ('value', 'targets', 'read_error'):
            if k in n:
                r[k] = n[k]


def _dump(binaries, targets):
    """dump() of each binary, without followed records. A target without a key (None) gets the
    shortest key of its record."""
    per = []
    for b in binaries:
        res = gdbrun.dump(b, targets)
        fill([r for r in res if 'error' not in r], b)
        per.append((b, res))
    out = []
    for i, w in enumerate(targets):
        found = {}
        for b, res in per:
            if 'error' not in res[i]:
                found.setdefault(res[i]['id'], dict(res[i], binaries=[]))['binaries'].append(b)
        if len(found) == 1:
            out.append(next(iter(found.values())))
            continue
        choices = [c for _, res in per for c in res[i].get('choices', [])] + [r['key'] for r in found.values()]
        n = len(found) + sum(len(res[i].get('choices', [])) for _, res in per)
        out.append({'key': w['key'], 'error': f'matched {n} variables', 'choices': list(dict.fromkeys(choices))})
    return out


def fill(recs, binary):
    """Each stack record gets copy=True and the values of its static copy, or copy_error (the reason)."""
    stack = [r for r in recs if r['storage'] == 'stack']
    if not stack:
        return
    m = stackcopy.load(binary)
    if m is None:
        for r in stack:
            r['copy_error'] = NO_BUILD
        return
    targets = [dict(key=str(i), name=r['name'], func=r['func'], path=os.path.realpath(r['file']), line=r['line'],
                    literals=r.get('literals')) for i, r in enumerate(stack)]
    try:
        twins = gdbrun.dump(m['library'], targets) if m['library'] else [{'error': 'no library'}] * len(stack)
    except gdbrun.GdbFailed as e:
        twins = [{'error': str(e).split('\n')[0]}] * len(stack)
    for r, t in zip(stack, twins):
        r['copy_error'] = stackcopy.why_not(m, r, t)
        if r['copy_error'] is None:
            r['copy'] = True
            r.update({k: t[k] for k in ('nonzero', 'nonzero_chararr1', 'value', 'targets', 'read_error') if k in t})
