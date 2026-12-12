"""Facts of a type description (gdb_extract.describe): its parts, its scalar values, the values that are
not zero, its pointers. gdb_extract.py imports this module, so it must not import gdb or other tab2rust
modules."""


def subtypes(d):
    return [d['of']] if d['kind'] == 'array' else [f['type'] for f in d.get('fields') or []]


def unsupported(d):
    """All unsupported parts of a type, without repeats."""
    if d['kind'] in ('unsupported', 'fnptr'):
        return [d.get('why', 'function pointer')]
    return list(dict.fromkeys(w for sub in subtypes(d) for w in unsupported(sub)))


def has_pointer(d, kinds=('str', 'ptr', 'fnptr')):
    """True if the type has a pointer of these kinds: the element, or a field at any depth."""
    if d['kind'] in kinds or ('ptr' in kinds and d.get('why') == 'void pointer'):
        return True
    return any(has_pointer(sub, kinds) for sub in subtypes(d))


def leaves(d, chararr_as_one=False):
    """Scalar values in a type. With chararr_as_one, a char array counts as one value (a string)."""
    if d['kind'] == 'array':
        o = d['of']
        if chararr_as_one and o['kind'] == 'int' and o['size'] == 1:
            return 1
        return d['len'] * leaves(o, chararr_as_one)
    if d['kind'] == 'struct':
        return sum(leaves(f['type'], chararr_as_one) for f in d['fields'] or [])
    return d.get('n', 1)


def nonzero(d, buf, off, chararr_as_one=False):
    """Scalar values in a type that are not zero. With chararr_as_one, as in leaves."""
    k = d['kind']
    if k == 'array':
        o, es = d['of'], d['of']['size']
        if chararr_as_one and o['kind'] == 'int' and es == 1:
            return int(any(buf[off:off + d['len']]))
        if o['kind'] in ('array', 'struct'):
            return sum(nonzero(o, buf, off + i * es, chararr_as_one) for i in range(d['len']))
        zero = bytes(es)
        return sum(leaves(o) for i in range(d['len']) if buf[off + i * es:off + (i + 1) * es] != zero)
    if k == 'struct':
        return sum(nonzero(f['type'], buf, off + f['offset'], chararr_as_one) for f in d['fields'] or [])
    return leaves(d) if any(buf[off:off + d['size']]) else 0


def open_array(d):
    """The array without a length at the end of type d: d itself, or the last field of a struct at any
    depth (a flexible array member). None if d has no such array."""
    while d['kind'] == 'struct' and d['fields']:
        d = d['fields'][-1]['type']
    return d if d['kind'] == 'array' and d.get('open') else None
