"""Text form of the detect report."""
import os

CLASSES = ('PURE', 'TAINTED', 'DEAD')
DEAD_GROUP = 10  # more DEAD arrays than this in one file with one reason print as one row
LEGEND = '''classes: PURE = translate with the tool. TAINTED = in the build, but the tool cannot give the values.
  Translate it by hand. Your translation must have it. DEAD = no binary has it, do not translate.
notes (they do not change the class):
  #if          preprocessor lines inside the initializer. The values are for this build only.
  defines      #define lines inside the initializer. The Rust table does not have these macros.
  body in F    the initializer body is in the included file F.
  macro items  macros expand to several items (the text has fewer items than the binary).
  zero fill    the text has fewer items than the binary. The other values are 0.
  no braces    string or macro concatenation. The text count is a line count.
  not in text  the binary has the array, but the text scan did not find it.
  string length  each string ends at its first NUL: without initializer text, a NUL inside is not found.
  writable     the array is in a writable section. The C program can change it at run time.
               "pointers can change": the elements or their fields have pointers.
  stack copy   the array is on the stack in C. The values come from a static copy that "build" or "stack" made.
  targets      the array has pointers to variables that are not in this report.
TAINTED reasons: stack (no static copy, and why), type (unsupported C type),
  count (text and binary counts differ, and no note explains it), key (no key selects only this array).
DEAD reasons: whole file under #if (no unit has the file, and these #if branches have all its code),
  file not in the binary (no unit has the file: it is not compiled, or it compiles to nothing),
  dead branch (no code of this #if branch is in the binary),
  function not emitted (for example an unused static inline function), cause not found.
REPETITIVE regions are hints only. See references/repetitive-structures.md.'''


def units_column(file, units):
    """' | in FILES': the .c files of the compilation units, if the file of the array is not one of them."""
    if file in units:
        return ''
    more = f' (+{len(units) - 3} more)' if len(units) > 3 else ''
    return ' | in ' + (', '.join(units[:3]) + more if units else '?')


def texts(items):
    return '; '.join(x['text'] for x in items)


def binaries_column(found, all_binaries):
    """' | only in BINARIES': the binaries that have the variable, if the first binary does not."""
    if all_binaries[0] in found:
        return ''
    return ' | only in ' + ', '.join(os.path.basename(b) for b in found)


def row(f, all_binaries):
    """key | file:lines | items text/binary | C type | storage [| in UNITS] [| only in BINARIES] [| why: REASONS]
    [| notes: NOTES]"""
    text = '-' if f['text_items'] is None else f['text_items']
    storage = f['storage'] if f['storage'] in ('global', 'file') else f'function {f["func"]}'
    line = (f'{f["key"]} | {f["file"]}:{f["lines"][0]}-{f["lines"][1]} | {text}/{f["binary_items"]}'
            f' | {f["ctype"][:70]} | {storage}{units_column(f["file"], f["units"])}'
            f'{binaries_column(f["binaries"], all_binaries)}')
    if f['reasons']:
        line += ' | why: ' + texts(f['reasons'])
    return line + (' | notes: ' + texts(f['notes']) if f['notes'] else '')


def dead_row(f):
    """name | file:lines | text items | reason [| notes: NOTES]"""
    line = f'{f["name"]} | {f["file"]}:{f["lines"][0]}-{f["lines"][1]} | {f["text_items"]} | {texts(f["reasons"])}'
    return line + (' | notes: ' + texts(f['notes']) if f['notes'] else '')


def dead_rows(found):
    """The DEAD rows. The arrays of one file with one reason print as one row if they are more than
    DEAD_GROUP: count (first names) | file:first line-last line | largest text items | reason."""
    groups = {}
    for f in found:
        groups.setdefault((f['file'], texts(f['reasons'])), []).append(f)
    rows = []
    for (file, reason), fs in groups.items():
        if len(fs) <= DEAD_GROUP:
            rows += [dead_row(f) for f in fs]
        else:
            rows.append(f'{len(fs)} arrays ({", ".join(f["name"] for f in fs[:3])}, ...) | {file}:'
                        f'{min(f["lines"][0] for f in fs)}-{max(f["lines"][1] for f in fs)}'
                        f' | largest {max(f["text_items"] for f in fs)} | {reason}')
    return rows


def print_rows(rows, show, cls):
    for line in rows[:show]:
        print(line)
    if show < len(rows):
        print(f'... {len(rows) - show} more {cls} (smaller). Use --json FILE to see all, or --show N.')


def print_report(rep, show, rep_show):
    by = {k: [f for f in rep['findings'] if f['cls'] == k] for k in CLASSES}
    plain = sum(1 for f in by['PURE'] if not f['notes'])
    bins = rep['binaries']
    print(f'tab2rust detect {rep["version"]}  src={rep["src"]}')
    print(f'binaries={", ".join(bins)}  min_text_items={rep["min_items"]}  code_lines={rep["code_lines"]}')
    print(f'summary: PURE={len(by["PURE"])} ({plain} without notes), TAINTED={len(by["TAINTED"])},'
          f' DEAD={len(by["DEAD"])}, REPETITIVE={len(rep["repetitive"])}')
    print('\n== PURE ==  (translate with the tool. KEY is the --symbol value)')
    print('key | file:lines | items text/binary | C type | storage [| in: compiled files] [| only in: binaries] [| notes]')
    print_rows([row(f, bins) for f in by['PURE']], show, 'PURE')
    print('\n== TAINTED ==  (in the build: translate by hand. "why" gives all reasons)')
    print('key | file:lines | items text/binary | C type | storage [| in: compiled files] [| only in: binaries] | why'
          ' [| notes]')
    print_rows([row(f, bins) for f in by['TAINTED']], show, 'TAINTED')
    print('\n== DEAD ==  (not in any binary. Do not translate)')
    print(f'name | file:lines | text items | reason [| notes]  (more than {DEAD_GROUP} arrays of one file with one'
          ' reason: one row. --json has each array)')
    print_rows(dead_rows(by['DEAD']), show, 'DEAD')
    print(f'\n== REPETITIVE ==  (loose. redundancy = share of repeated 8-token patterns.'
          f' >= {rep["rep_threshold"]} reported, >= 0.85 strong)')
    print('redundancy  file:lines (n lines) | most common first token of a line: lines that start with it (share)'
          ' | first line / middle line')
    for s in rep['repetitive'][:rep_show]:
        print(f'{s["redundancy"]:.2f}  {s["file"]}:{s["l0"]}-{s["l1"]} ({s["lines"]} lines)'
              f' | {s["line_head"]}: {s["line_head_lines"]} lines ({s["line_head_share"]:.0%})')
        for smp in s['sample']:
            print(f'        {smp}')
    if 0 < rep_show < len(rep['repetitive']):
        print(f'... {len(rep["repetitive"]) - rep_show} more regions (smaller). Use --json to see all, or --rep-show N.')
    print('\n' + LEGEND)
