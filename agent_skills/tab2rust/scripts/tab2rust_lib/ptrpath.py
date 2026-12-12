"""The path to a pointer target: the struct fields and the array elements from a variable to the
object that a pointer of a given type and byte offset points to. emit.py and tests/verify_values.py
use it."""


def same_shape(a, b):
    """True if a pointer to type b can point to an object of type a: the same kind, size and length.
    Two structs with names must also share a name (a typedef chain gives several names). Thus a
    pointer to the first field of a struct is not a pointer to that struct, also if the field has the
    size of the struct."""
    if a['kind'] == 'struct' == b['kind'] and a['names'] and b['names'] and not set(a['names']) & set(b['names']):
        return False
    return a['kind'] == b['kind'] and a['size'] == b['size'] and a.get('len') == b.get('len')


def flat_at(td, off, to):
    """(levels, index, element, parent) of a pointer of type `to` at byte off of an object of type td.
    levels: the arrays from td down to the element type. index: the element number in td as one flat
    array. It can be the element count (a pointer to the end). parent: the innermost array. A pointer
    to the whole object has levels 0. None if off is not at an element of td."""
    levels, d, parent = 0, td, None
    while not same_shape(d, to):
        if d['kind'] != 'array' or not d['of']['size']:
            return None
        levels, d, parent = levels + 1, d['of'], d
    if levels == 0:
        return (0, 0, d, None) if off == 0 else None
    i, rem = divmod(off, d['size'])
    return None if rem or i > td['size'] // d['size'] else (levels, i, d, parent)


def element_at(td, off, to):
    """(steps, levels, index, element, parent): the struct fields and array elements from td to the
    object that the pointer points into (steps: ('field', name, struct type) or ('index', i, None)),
    then flat_at() in that object. None if off is not at an element. A text (the two choices) if off is
    the end of an array field and the start of the next field."""
    steps, d = [], td
    while True:
        at = flat_at(d, off, to)
        if at:
            return (steps,) + at
        if d['kind'] == 'struct' and d['fields']:
            f = next((f for f in d['fields'] if f['offset'] <= off < f['offset'] + f['type']['size']), None)
            end = next((e for e in d['fields'] if e['offset'] < off == e['offset'] + e['type']['size']
                        and flat_at(e['type'], e['type']['size'], to)), None)
            if end and f:
                return f'the end of field {end["name"]} or the start of field {f["name"]}'
            if end:
                f = end
            if f is None:
                return None
            steps.append(('field', f['name'], d))
            off, d = off - f['offset'], f['type']
        elif d['kind'] == 'array' and d['of']['size'] and off < d['size']:
            i, off = divmod(off, d['of']['size'])
            steps.append(('index', i, None))
            d = d['of']
        else:
            return None


def element_index(td, steps, levels, i):
    """'[a][b]': the indexes of flat element i in the arrays (levels deep) of the object that steps
    lead to in td (see element_at). None if i is the element count (the end of the array)."""
    for kind, x, _ in steps:
        td = next(f['type'] for f in td['fields'] if f['name'] == x) if kind == 'field' else td['of']
    dims = []
    for _ in range(levels):
        dims.append(td['len'])
        td = td['of']
    out = []
    for n in reversed(dims):
        i, r = divmod(i, n)
        out.append(r)
    return None if i else ''.join(f'[{r}]' for r in reversed(out))
