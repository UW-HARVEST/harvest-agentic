"""A pointer at the end of variable X that is also the start of Y, a variable or a string literal
('end_of', gdb_extract.decode). C allows a pointer to the end of an array, so the address does not
show which one the C code means. The text of the initializer decides, or the pointer is ambiguous."""
import re

from . import lexer, values

DESIGNATOR_RE = re.compile(r'(\.\s*[A-Za-z_]\w*|\[[^\]]*\])\s*=')
CAST = r'(?:\([^()]*\)\s*)*'
SIZEOF_RE = re.compile(r'\bsizeof\s*\([^()]*\)')


def named(name):
    return rf'(?<![\w.]){re.escape(name)}(?!\w)'


def leaf_values(d, v, chars_one):
    """The scalar values of value v of type d, in memory order. chars_one: a char array is one value."""
    if d['kind'] == 'array':
        if chars_one and d['of']['kind'] == 'int' and d['of']['size'] == 1:
            return [v]
        return [y for x in v for y in leaf_values(d['of'], x, chars_one)]
    if d['kind'] == 'struct':
        return [y for f, x in zip(d['fields'], v) for y in leaf_values(f['type'], x, chars_one)]
    return [v]


def element_texts(src, c, rec):
    """{id(leaf value): its item text} for the leaves of rec, from the items of its initializer c. None
    if the text cannot give each value its item: no text, body files, preprocessor lines, a macro
    that gives several items, designators, or other counts (for example zero fill). A char array can
    be one item."""
    if not c or c['bodies'] or c['facts']['pp_kinds'] or set(c['facts']['idents']) & src.macros.multi:
        return None
    text = src.init_text(c)
    items = lexer.scan_items(text, text.index('{'))[1] if text.lstrip().startswith('{') else None
    if not items or any(DESIGNATOR_RE.match(t) for t in items):
        return None
    for chars_one in (False, True):
        leaves = leaf_values(rec['desc'], rec['value'], chars_one)
        if len(leaves) == len(items):
            return {id(v): t for v, t in zip(leaves, items)}
    return None


def by_item(src, text, xt, y):
    """The item text of the pointer decides, with the macros that it uses: 'end' if it adds to X (X + N
    or X[N], N the length of X or not a number) and does not name Y (or has no string literal),
    'start' if it names Y and does not add to X, else None."""
    text += ''.join('\n' + b for m in src.macros.reach(re.findall(r'[A-Za-z_]\w*', text)) for b in src.macros.bodies[m])
    ops = re.findall(rf'(?<![\w.]){re.escape(xt["name"])}\s*(?:\+|\[)\s*([^\]),;}}]*)', text)
    to_end = any(not o.strip().isdigit() or int(o) == xt['desc'].get('len') for o in ops)
    to_y = bool(re.search(named(y), text)) if y else '"' in text
    return None if to_end == to_y else 'end' if to_end else 'start'


def start_by_all_items(src, c, x, y):
    """True if all items of the initializer together show that the pointer is to the start of Y. This
    rule is for an initializer whose values do not match its items one to one (#if lines, zero fill).
    An address in X needs an item that names X. Thus the pointer is not to the end of X if each item
    that names X is the name alone (a cast in front is allowed): such an item is the start of X. A
    sizeof(X) is a number, so it does not count. The pointer is then to Y if an item is the name Y
    alone. The rule does not apply if a macro of the initializer names X or joins tokens (##, it can
    build the name X), or if the initializer has body files."""
    text = src.init_text(c)
    if c['bodies'] or not text.lstrip().startswith('{'):
        return False
    bodies = [b for m in src.macros.reach(c['facts']['idents']) for b in src.macros.bodies[m]]
    if any('##' in b or re.search(named(x), b) for b in bodies):
        return False
    items = [DESIGNATOR_RE.sub('', t, 1) for t in lexer.scan_items(text, text.index('{'))[1]]
    alone = lambda t, name: re.fullmatch(CAST + re.escape(name), t)  # noqa: E731
    with_x = [t for t in items if re.search(named(x), SIZEOF_RE.sub(' ', t))]
    return all(alone(t, x) for t in with_x) and any(alone(t, y) for t in items)


def resolve(src, c, rec):
    """Decide each 'end_of' pointer of record rec with the text of its initializer c: the text of its
    own item (by_item), or all items if the item of the value is not known (start_by_all_items). A
    pointer that the text does not decide gets 'ambiguous'."""
    marked = [v for v in values.items(rec.get('value')) if isinstance(v, dict) and 'end_of' in v]
    texts = element_texts(src, c, rec) if marked else None
    for v in marked:
        x = v.pop('end_of')
        xt = rec['targets'][x]
        y = rec['targets'][v['id']]['name'] if 'id' in v else v.get('sym')
        text = (texts or {}).get(id(v))
        which = by_item(src, text, xt, y) if text is not None else None
        if which is None and text is None and c and y and start_by_all_items(src, c, xt['name'], y):
            which = 'start'
        if which == 'end':
            v.clear()
            v.update(id=x, off=xt['desc']['size'])
        elif which is None:
            v['ambiguous'] = f'the end of {xt["name"]} or the start of {y or "a string literal"}'
