"""Walks over decoded values (gdb_extract.py): lists hold the elements and fields, other items are
numbers, None, or dicts (floats, strings, pointers). gdb_extract.py also imports this module, so it must
not import gdb or other tab2rust modules."""


def items(value):
    """The items of value that are not lists, in memory order."""
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, list):
            stack.extend(reversed(v))
        else:
            yield v


def pointers(value):
    """The pointer items of value: dicts with id (a record), sym (an ELF symbol) or addr."""
    return [v for v in items(value) if isinstance(v, dict) and ('id' in v or 'sym' in v or 'addr' in v)]


def pointer_ids(value):
    """The ids of the records that the pointers in value point into (or to the end of), in order, without
    repeats."""
    return list(dict.fromkeys(i for v in items(value) if isinstance(v, dict) for i in (v.get('id'), v.get('end_of'))
                              if i))
