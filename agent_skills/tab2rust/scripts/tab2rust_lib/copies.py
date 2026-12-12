"""Copies of one variable in several compilation units: a table in a header has one copy in each unit
that includes the header. Copies that are equal become one record. gdb_extract.py imports this module,
so it must not import gdb or other tab2rust modules.

Two copies are equal if they have the same id (file, line, function, name and bytes) and each pointer
of one copy has the same target as the pointer of the other copy at the same offset. The bytes do not
show the target: the loader fills a pointer, so its bytes in the file are not its value. Thus a table
of pointers to the static tables of its own unit has one record for each unit whose tables differ.
"""
import hashlib


def merge(recs, pointers):
    """The records of recs with the equal copies joined (units and addresses), in the same order.
    pointers(r) gives (offset, target, text) for each pointer of record r: the record that it points
    into (or None), and a text that names the place in the target or another target.

    The copies with one id start as one block. A block is split while its members have pointers to
    other blocks at the same offset. The members of a split block get a new id: the old id with a
    digest of their pointer targets. The id of a variable without copies, or with equal copies, does
    not change."""
    groups = {}
    for r in recs:
        groups.setdefault(r['id'], []).append(r)
    copies = [r for g in groups.values() if len(g) > 1 for r in g]
    block = {id(r): r['id'] for r in copies}
    targets = {id(r): pointers(r) for r in copies}
    while True:
        key = {id(r): (block[id(r)],) + tuple((off, block.get(id(t), t['id']) if t else None, text)
                                             for off, t, text in targets[id(r)]) for r in copies}
        keys_of = {}
        for i, k in key.items():
            keys_of.setdefault(block[i], set()).add(k)
        split = {b for b, ks in keys_of.items() if len(ks) > 1}
        if not split:
            break
        for i, k in key.items():
            if block[i] in split:
                block[i] = '%s#%s' % (block[i].rsplit('#', 1)[0], hashlib.sha1(repr(k).encode()).hexdigest()[:12])
    out, first = [], {}
    for r in recs:
        r['id'] = block.get(id(r), r['id'])
        old = first.get(r['id'])
        if old:
            old['units'] = sorted(set(old['units'] + r['units']))
            old['addrs'] = sorted(set(old.get('addrs', []) + r.get('addrs', [])))
        else:
            first[r['id']] = r
            out.append(r)
    return out
