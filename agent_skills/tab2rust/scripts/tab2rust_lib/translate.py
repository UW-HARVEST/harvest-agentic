"""translate: write a Rust file for named variables, with values from the debug binaries."""
import json
import os
import re
import sys
import tempfile

from . import VERSION, die, findings, gdbrun, keys, records, values
from .emit import Emitter, TranslateError, default_name, upper_snake
from .rustcheck import check_rust

SHOW = 20  # lines of each kind in the command output. The details file has all lines.


def classified(a, src):
    """(records to translate, refused [(key, message)]). The class comes from the same rules as detect.
    With --with-targets, the variables that the pointers point into (also indirectly) come too."""
    dumped = records.dump(a.binary, [gdbrun.parse_key(k) for k in a.symbol], a.with_targets)
    first, cand = records.prepare(src, a.binary, dumped)
    if a.with_targets:  # a pointer at the end of one variable may point to the next one: keep the real targets
        keep, todo = set(), [r['id'] for r in dumped if 'id' in r and not r.get('followed')]
        while todo:
            i = todo.pop()
            if i not in keep and i in first:
                keep.add(i)
                todo += [v['id'] for v in values.pointers(first[i].get('value')) if 'id' in v]
        dumped = [r for r in dumped if 'error' in r or r['id'] in keep]
    named = keys.by_name(list(first.values()))
    ok, refused = [], []
    for r in dumped:
        if 'error' in r:
            choices = f'. Choices: {", ".join(r["choices"])}' if r.get('choices') else ''
            dead = ' (not in the binaries: DEAD, or a wrong key)' if not r.get('choices') else ''
            refused.append((r['key'], r['error'] + dead + choices))
            continue
        if first[r['id']] is not r:
            continue  # a second key of the same variable
        c = cand.get(id(r))
        f = findings.finding(src, c, r, named, None)  # the row of detect
        r.update(cls=f['cls'], reasons=f['reasons'], notes=f['notes'], facts=c['facts'] if c else None)
        if r['cls'] == 'TAINTED':
            refused.append((r['key'], 'TAINTED: ' + '; '.join(x['text'] for x in r['reasons'])))
        elif r.get('read_error'):
            refused.append((r['key'], f'the values cannot be read ({r["read_error"]})'))
        else:
            ok.append(r)
    return ok, refused


def unique_names(recs):
    """Variables of one command with the same default Rust name get the name of their C file in front,
    or the name of their compilation unit in front (the first .c file that compiles them: for the
    copies of a header table with other values in each unit), or their line at the end, or the file
    name and the line, or a number at the end: the first form that makes all names of the command
    different. A name from the spec or --name stays. Returns the changed names."""
    stem = lambda path: upper_snake(os.path.splitext(os.path.basename(path or ''))[0])  # noqa: E731
    forms = (lambda r: f'{stem(r["file"])}_{r["rust_name"]}',
             lambda r: f'{stem(r["units"][0])}_{r["rust_name"]}' if r['units'] else '',
             lambda r: f'{r["rust_name"]}_L{r["line"]}', lambda r: f'{stem(r["file"])}_{r["rust_name"]}_L{r["line"]}')
    groups = {}
    for r in recs:
        groups.setdefault(r['rust_name'], []).append(r)
    taken = set(groups)
    changed = []
    for name, group in groups.items():
        movable = [r for r in group if not r['opts']['name']]
        if len(group) < 2 or not movable:
            continue
        free = lambda ns: all(ns) and len(set(ns)) == len(ns) and not set(ns) & taken  # noqa: E731
        names = next((ns for f in forms for ns in [[f(r) for r in movable]] if free(ns)), None)
        if names is None:  # a number at the end
            names, n = [], 1
            for _ in movable:
                while f'{name}_{n}' in taken:
                    n += 1
                names.append(f'{name}_{n}')
                taken.add(names[-1])
        if not any(r['opts']['name'] for r in group):
            taken.discard(name)
        taken |= set(names)
        for r, n in zip(movable, names):
            r['rust_name'] = n
        changed += names
    return changed


def load_spec(path):
    if not path:
        return {}
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        die(f'cannot read spec {path}: {e}')


def show(groups, more=()):
    """Print at most SHOW entries of each group {title: [entries]}. If a group has more, or more (the
    lines for the details file only) is not empty, write all lines to a new file in the temporary
    directory, and print its path."""
    for title, entries in groups.items():
        for e in entries[:SHOW]:
            print(e)
        if len(entries) > SHOW:
            print(f'  ...     {len(entries) - SHOW} more {title} lines: see the details file')
    if more or any(len(v) > SHOW for v in groups.values()):
        fd, details = tempfile.mkstemp(prefix='tab2rust-translate-', suffix='.txt')
        with os.fdopen(fd, 'w') as f:
            f.write('\n'.join([e for v in groups.values() for e in v] + list(more)) + '\n')
        print(f'details: {details}')


def run(a):
    spec = load_spec(a.spec)
    names = dict(n.split('=', 1) for n in a.name or [])
    notes = []
    ok, refused = classified(a, findings.Source(a.src))
    try:
        em = Emitter(spec, notes, {i: t for r in ok for i, t in (r.get('targets') or {}).items()})
    except TranslateError as e:
        die(str(e))
    for r in ok:
        opts = dict(spec.get('defaults', {}))
        for k in (r['name'], r['key']):
            opts.update(spec.get('symbols', {}).get(k, {}))
        opts['name'] = names.get(r['key'], names.get(r['name'], opts.get('name')))
        r['rust_name'] = opts['name'] or default_name(r)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', r['rust_name']):
            die(f'bad Rust name "{r["rust_name"]}" for {r["key"]}')
        r['opts'] = opts
    prefixed = unique_names(ok)
    if prefixed:
        notes.append('equal default Rust names: the file name, the unit name or the line is added: '
                     + ', '.join(prefixed[:10])
                     + (f' ... ({len(prefixed)} names)' if len(prefixed) > 10 else ''))
    for r in ok:
        em.batch[r['id']] = (r['rust_name'], r['desc'])
    for r in ok:
        em.scan(r, r['rust_name'])
    items = []
    for r in ok:
        radix = r['opts'].get('radix', 'auto')
        if radix == 'auto':
            radix = 'hex' if r['facts'] and r['facts']['hex'] > r['facts']['dec'] else 'dec'
        try:
            r['rust_type'], text = em.item(r, r['rust_name'], r['opts'], radix)
            r['preview'] = em.preview(r, r['rust_name'], radix)
        except TranslateError as e:
            refused.append((r['key'], str(e)))
            continue
        except Exception as e:  # noqa: BLE001  one variable fails, not the command
            refused.append((r['key'], f'tool error ({type(e).__name__}: {e})'))
            continue
        head = f'// {r["key"]}: C `{r["ctype"]}` at {os.path.basename(r["file"] or "?")}:{r["line"]}, {r["leaves"]} values.\n'
        head += ''.join(f'// NOTE: {x["text"]}\n' for x in r['notes'])
        items.append((r, head + text))
    notes += [f'spec "structs" key "{k}": no variable of this command has this struct. This is not an error if '
              'the spec file is also for other commands.' for k in em.unused_structs()]
    if any(msg.startswith('TAINTED') for _, msg in refused):
        notes.append('A TAINTED variable is in the build. Translate it by hand. Your translation must have it.')
    if em.missing:
        first = ', '.join(f'{k} -> {p}' for k, p in list(em.missing.items())[:5])
        n = len(em.missing)
        notes.append(f'{n} pointer target{"s are" if n > 1 else " is"} not in this command and not in spec "pointers".'
                     f' The file uses the default Rust name{"s" if n > 1 else ""} ({first}{" ..." if n > 5 else ""}).'
                     ' Make sure that they exist: add --with-targets, or give them with --symbol, or map them in'
                     ' spec "pointers".')
    opaque = [f'  STRUCT  {n} (opaque in the output file: the tables only have pointers to it. To use your struct,'
              f' give spec "structs": {{"{n}": {{"rust": PATH}}}})' for n in em.opaque_structs()]
    groups = {'OK': [], 'STRUCT': [f'  STRUCT  {n} (defined in the output file)' for n, d in em.defs.items() if d] + opaque,
              'REFUSED': [f'  REFUSED {k}: {msg}' for k, msg in refused],
              'NOTE': [f'  NOTE    {n}' for n in dict.fromkeys(notes)]}
    missing = [f'  MISSING {k} -> {p}' for k, p in em.missing.items()] if len(em.missing) > 5 else []
    for r, _ in items:
        e = (f'  OK      {r["key"]} -> {r["rust_name"]}: {r["rust_type"]} ({r["leaves"]} values, C {r["ctype"]})'
             f'{" (pointer target)" if r.get("followed") else ""}\n          = {r["preview"]}')
        groups['OK'].append(e + ('\n          notes: ' + '; '.join(x['text'] for x in r['notes']) if r['notes'] else ''))
    if not items:
        show({k: groups[k] for k in ('REFUSED', 'NOTE')})
        die('nothing translated')
    cmd = ' '.join(f'--symbol {k}' for k in a.symbol) + (' --with-targets' if a.with_targets else '')
    text = (f'// Generated by tab2rust {VERSION} from the debug binaries {", ".join(map(os.path.basename, a.binary))}.'
            ' Do not edit by hand.\n// Values are the compiled C values for this build configuration.\n'
            f'// Regenerate: tab2rust.py translate --src <src> --binary <bin> {cmd}\n\n'
            + em.definitions() + '\n'.join(t for _, t in items))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, 'w') as f:
        f.write(text)
    print(f'wrote {a.out} ({len(text)} bytes): {len(items)} translated, {len(refused)} refused')
    show(groups, missing)
    good = a.no_check or check_rust(a.out)
    if refused or not good:
        sys.exit(1)
