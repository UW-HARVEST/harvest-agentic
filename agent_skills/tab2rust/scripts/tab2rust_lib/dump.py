"""dump: compiled values of variables, as JSON or one value per line."""
import json
import sys

from . import findings, gdbrun, records


def flatten(d, v, targets, out):
    """Scalar values in memory order. Floats as bit patterns, strings as JSON text, pointers as the key
    of their target and the byte offset."""
    k = d['kind']
    if k == 'array':
        for x in v:
            flatten(d['of'], x, targets, out)
    elif k == 'struct':
        for f, x in zip(d['fields'], v):
            flatten(f['type'], x, targets, out)
    elif k == 'float':
        out.append(f'float:{v["bits"]:#x}')
    elif k in ('str', 'ptr', 'fnptr'):
        if v is None:
            out.append('null')
        elif 's' in v:
            out.append('str:' + json.dumps(bytes.fromhex(v['s']).decode('latin-1'))
                       + (f' (length not known: {v["unsure"]})' if v.get('unsure') else ''))
        elif v.get('ambiguous') or v.get('end_of'):
            out.append(f'ptr:? ({v.get("ambiguous") or "the end of one variable or the start of the next"})')
        elif 'id' in v:
            out.append(f'ptr:{targets[v["id"]]["key"]}+{v["off"]}')
        else:
            out.append(f'ptr:{v.get("sym", hex(v.get("addr", 0)))}+{v.get("off", 0)}')
    else:
        out.append(str(int(v)))


def run(a):
    dumped = records.dump(a.binary, [gdbrun.parse_key(k) for k in a.symbol])
    if a.src:
        records.prepare(findings.Source(a.src), a.binary, dumped)
    parts, strings = [], False
    for r in dumped:
        if 'error' in r:
            choices = f'. Choices: {", ".join(r["choices"])}' if r.get('choices') else ''
            print(f'ERROR {r["key"]}: {r["error"]}{choices}', file=sys.stderr)
        elif 'value' not in r:
            why = (f'on the stack: {r["copy_error"]}' if r['storage'] == 'stack' else r.get('read_error')
                   or 'unsupported type: ' + ', '.join(r['unsupported']))
            print(f'ERROR {r["key"]}: no values ({why})', file=sys.stderr)
        else:
            lines = []
            flatten(r['desc'], r['value'], r['targets'], lines)
            strings = strings or any(x.startswith('str:') for x in lines)
            if a.flat:
                parts.append('\n'.join(lines))
            else:
                parts.append(json.dumps({k: r[k] for k in ('key', 'id', 'name', 'func', 'file', 'line', 'ctype',
                                                           'leaves', 'desc', 'value', 'targets')}))
    if strings and not a.src:
        print('NOTE: without --src, each string ends at its first NUL. Give --src: the string literals of the'
              ' initializer give the length of a string with a NUL inside.', file=sys.stderr)
    text = '\n'.join(parts) + '\n'
    if a.out:
        with open(a.out, 'w') as f:
            f.write(text)
        print(f'wrote {a.out}')
    else:
        sys.stdout.write(text)
