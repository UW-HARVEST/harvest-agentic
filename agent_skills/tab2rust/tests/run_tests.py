#!/usr/bin/env python3
"""Regression test of tab2rust on tests/fixture/tables.c. For maintainers.

    python3 tests/run_tests.py

Builds the fixture with "tab2rust.py build" (tests/fixture/CMakeLists.txt), then checks: the detect
classes, reasons, notes and report columns, the static copies of stack arrays (also when a copy does
not link), the --min rule (text items), detect --only and --exclude, the stop on a path mismatch, the
translate output (it compiles and verify_values.py finds the same values as the C binary) and its
summary, the float literals, struct renames (also of anonymous structs), the refusals, the keys of
header copies, several binaries, pointer targets by address and as slices (into each copy of a header
table, to the end of an array, into an array of arrays), --with-targets, strings with a NUL inside
(the length only from the literals of the initializer), export_name with slices, unique default names,
a declaration before the definition, arguments of any size and the cut output, the rustc toolchain of
a pinned crate, and probe (JSON, --rust, skip messages, --span FILE --match, --used-outside, a string with
a NUL inside). Also: a #line directive in a branch that is not compiled, variables whose debug information
has no size (a zero size, an array declared first without a length, a flexible array member), the copies
of a header pointer table with other targets in each unit, a struct that is only a pointer target, a
pointer to the first field of a struct, the notes "defines" and "targets", one DEAD row for many arrays
of a file, array pointers as element references, and a project without CMake (tests/fixture_make:
detect, translate, probe with a compile database from elsewhere, and "stack").
The verify_values.py checks include files with a wrong pointer target, a cut string and a longer string:
they must fail. A table whose pointers form a cycle is reported as not checked.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # no __pycache__ in the skill directory (it is embedded and copied to agents)
HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, '..', 'scripts', 'tab2rust.py')
FIXTURE = os.path.join(HERE, 'fixture')
sys.path.insert(0, os.path.join(HERE, '..', 'scripts'))  # tab2rust_lib, for the unit checks

# CMakeLists.txt compiles tables.c, tables_unit2.c, tables_more.c and tables_link.c into the library, and
# tables_prog.c into a program. tables_unused.c, tables_feature.c, tables_guard.h are not compiled.
def twin_keys():
    """FILE:LINE:NAME keys of the two arrays with one name in one function (tables_more.c)."""
    with open(os.path.join(FIXTURE, 'tables_more.c')) as f:
        return tuple(f'tables_more.c:{k}:twin' for k, line in enumerate(f, 1) if 'uint8_t twin[30]' in line)


TWIN_KEYS = twin_keys()
COPY_KEYS = ('tables_copy.h:copy_tab@tables.c', 'tables_copy.h:copy_tab@tables_unit2.c')
PURE = {  # key -> note tags
    'perm_tab': (), 'gear_tab': (), 'rows_tab': (), 'grid_tab': (), 'dbl_tab': (), 'xform_tab': (), 'span_tab': (),
    'name_tab': ('writable',), 'ptr_tab': ('writable',), 'link_tab': ('writable',), 'local_tab': (),
    'nested_tab': (), 'hdr_tab': (),
    'anon_a_tab': (), 'anon_b_tab': (), 'anon_c_tab': (), 'anon_d_tab': (), 'struct_tab': (), 'fn_struct_tab': (),
    'live_stack': ('stack copy',), 'copy_rows': ('stack copy',), 'str_stack': ('stack copy',),
    'gptr_tab': ('exported', 'targets'), 'bptr_tab': ('exported', 'targets'), 'mixed_tab': ('exported', 'targets'),
    'addr_tab': ('exported',),
    'line_tab': (), 'zero_tab': ('zero fill',), 'cond_tab': ('#if',), 'macro_tab': ('macro items',),
    'incl_tab': ('body',), 'writable_tab': ('writable',), 'macro_init_tab': ('not in text',),
    'kv_a_tab': (), 'kv_b_tab': (), 'kv_c_tab': ('targets',), 'kw_tab': (), 'ucast_tab': ('targets',),
    'scast_tab': ('targets',),
    COPY_KEYS[0]: (), COPY_KEYS[1]: (),
    'big_one': (), 'ok_stack': ('stack copy',), 'hs': (), **{k: () for k in TWIN_KEYS},
    'skip_line_tab': (), 'def_tab': ('#if', 'defines'),
}
# pointer tables whose targets are not findings (fewer than 30 text items): the note "targets"
HIDDEN_TARGETS = {'gptr_tab': '1 of its 1 pointer targets', 'bptr_tab': '1 of its 1 pointer targets'}
PC_KEYS = ('tables_ptrcopy.h:pc_list@tables.c', 'tables_ptrcopy.h:pc_list@tables_unit2.c')
SMALL = ('text_tab', 'short_tab')  # fewer than 30 text items (more binary values): not findings, but PURE
# the "writable" note says "pointers can change" only for these
POINTER_WRITABLE = {'name_tab': True, 'ptr_tab': True, 'link_tab': True, 'writable_tab': False}
TAINTED = {  # key -> reason tags
    'union_tab': ('type',), 'fn_tab': ('type',), 'excess_tab': ('count',), 'stack_fn': ('type',),
    'param_stack': ('stack',), 'extern_stack': ('stack',), 'hdr_stack': ('stack',),
    'rec_tab': ('type',), 'hid_stack': ('stack',), 'tls_stack': ('stack',),
}
# why a stack array has no static copy
STACK_TEXT = {'param_stack': 'initializer element is not constant', 'extern_stack': 'stack (pointers into other files)',
              'hdr_stack': 'stack (not in a compiled .c file)', 'hid_stack': 'stack (pointers into other files)',
              'tls_stack': 'stack (the copy does not link: '}
# translate refuses these PURE arrays (the emitter cannot write them): key -> message part
EMIT_REFUSED = {'mixed_tab': 'string literals and pointers into arrays', 'addr_tab': 'a number holds an address',
                'scast_tab': 'the pointer is to u8, the element of FX_SBYTES is i8 (a cast in C)'}
# arrays of one struct type share one definition: kv_c_tab (pointers into an array) cannot share it with
# kv_a_tab (string literals). kv_b_tab (a NULL name) makes the shared field an Option.
SHARED_MIXED = ('kv_a_tab', 'kv_c_tab')
# values of the stack copies and of pointers, as Rust {:?} prints them (from the C text)
STACK_VALUES = {'c::FX_STACK_LIVE_STACK[31]': '32', 'c::FX_LOCAL_COPY_ROWS[0].b': '225', 'c::FX_LOCAL_COPY_ROWS[2].b': '7',
                'c::FX_LOCAL_COPY_ROWS[15].b': '2', 'c::FX_LOCAL_STR_STACK[30]': 'Some("s30")',
                'c::FX_LOCAL_STR_STACK[31]': 'None', 'c::GPTR_TAB[3][0]': '14', 'c::GPTR_TAB[31][0]': '18',
                'std::ptr::eq(&c::GPTR_TAB[9][0], &c::FX_GDATA[1])': 'true', 'c::GPTR_TAB[9].len()': '7',
                'c::BPTR_TAB[3][0]': '3', 'std::ptr::eq(&c::BPTR_TAB[5][0], &c::FX_BYTES[5])': 'true'}
DEAD = {  # name -> (reason tag, note tags)
    'dead_tab': ('branch', ()), 'dead_stack': ('branch', ()), 'unemitted_tab': ('function', ()),
    'long_head_tab': ('function', ()),
    'dead_host': ('branch', ('body',)), 'unused_file_tab': ('file', ()), 'feature_tab': ('file', ()),
    'guard_tab': ('file', ()), 'big_dead': ('branch', ()), 'prog_tab': ('file', ()),
    **{f'many_dead_{k:02d}': ('file', ()) for k in range(12)},
}
DEAD_TEXT = {'unused_file_tab': 'file not in the binary (not compiled, or compiles to nothing)',
             'long_head_tab': 'function not emitted: fx_unused_long',
             'feature_tab': 'whole file under #ifdef FX_FEATURE (line 2) and #if FX_LEVEL > 1 (line 3)',
             'guard_tab': 'whole file under #if FX_LEVEL > 2 (line 4)'}
RUST_NAMES = {'local_tab': 'FX_LOOKUP_LOCAL_TAB', 'nested_tab': 'FX_LOOKUP_NESTED_TAB',
              'anon_c_tab': 'FX_ANON_ANON_C_TAB', 'anon_d_tab': 'FX_ANON_ANON_D_TAB',
              'fn_struct_tab': 'FX_STACK_FN_STRUCT_TAB', 'live_stack': 'FX_STACK_LIVE_STACK',
              'copy_rows': 'FX_LOCAL_COPY_ROWS', 'str_stack': 'FX_LOCAL_STR_STACK',
              COPY_KEYS[0]: 'COPY_TAB_1', COPY_KEYS[1]: 'COPY_TAB_2', 'ok_stack': 'FX_MORE_STACK_OK_STACK',
              **{k: f'FX_TWINS_TWIN_L{k.split(":")[1]}' for k in TWIN_KEYS}}


# probe --rust: name -> (Rust type with the default options, value as Rust {:?} prints it)
PROBE = {'FX_STR_Q': ("&'static core::ffi::CStr", '[113, 34, 98, 92, 115, 133, 10, 9, 1]'),
         'FX_U': ('u32', '4000000000'), 'FX_L': ('i64', '-5'), 'FX_BYTE': ('u8', '133'),
         'FX_F': ('f32', '1.5'), 'FX_D': ('f64', '0.1'), 'MODE_NEG': ('i32', '-2'), 'FX_CODE_39': ('i32', '118')}
PROBE_SKIPPED = {'FX_DEAD_STR': 'not defined in this configuration', 'FX_FN': 'function-like macro',
                 'FX_NONCONST': 'not a constant expression', 'FX_CHARS_NAME': 'an address, not a constant value',
                 'FX_HDR_VERSION': 'not a constant expression', 'FX_HDR_DECL': 'not a constant expression'}
ROW_SPEC = {'structs': {'row_t2r': {'rust': 'Row', 'define': True,
                                    'fields': {'a': 'alpha', 'f': 'ratio', 'm': 'type', 'b': 'count', 'nope': 'x'}}}}
XFORM_FIELDS = {'nName': 'n_name', 'zName': 'z_name', 'rLimit': 'r_limit', 'rXform': 'r_xform'}
# float_literal: (value, size) -> literal. The shortest digits, plain form unless much longer.
FLOATS = {(60.0, 4): '60.0', (3600.0, 8): '3600.0', (5373485.0, 4): '5373485.0', (4.6427e14, 8): '4.6427e14',
          (4.6427e14, 4): '4.6427e14', (1e-300, 8): '1.0e-300', (0.001, 4): '0.001', (1e-5, 8): '0.00001',
          (-0.0, 8): '-0.0', (0.30000000000000004, 8): '0.30000000000000004', (1e16, 8): '1.0e16',
          (-7.75, 4): '-7.75', (31536000.0, 4): '31536000.0', (3.4028235e38, 4): '3.4028235e38'}


def run(*args, ok=True):
    """Run a Python script. If the output names a details file (cut output), stdout gets its lines too."""
    p = subprocess.run([sys.executable, *args], capture_output=True, text=True)
    if ok and p.returncode:
        raise AssertionError(f'{" ".join(args)} failed:\n{p.stdout}\n{p.stderr}')
    m = re.search(r'^details: (.+)$', p.stdout, re.M)
    if m:
        with open(m.group(1)) as f:
            p.stdout += f.read()
        os.remove(m.group(1))
    return p


def rust_values(td, rs, exprs):
    """Compile a program that uses module rs and prints each expression with {:?}. One line each."""
    main = os.path.join(td, 'show.rs')
    with open(main, 'w') as f:
        f.write(f'#[path = "{rs}"]\nmod c;\nfn main() {{\n'
                + ''.join(f'    println!("{{:?}}", {e});\n' for e in exprs) + '}\n')
    exe = os.path.join(td, 'show')
    from tab2rust_lib.rustcheck import rustc
    p = rustc(['--edition', '2021', '-o', exe, main], __file__)  # the toolchain of this repository
    if p.returncode:
        raise AssertionError('rustc failed:\n' + p.stderr[-2000:])
    return subprocess.run([exe], capture_output=True, text=True, check=True).stdout.split('\n')[:len(exprs)]


def check_probe(td, check):
    """probe: JSON values, the skip messages, and --rust with the default and other types."""
    tables = os.path.join(FIXTURE, 'tables.c')
    base = [TOOL, 'probe', '--build', td, '--tu', tables]
    p = run(*base, '--span', tables + ':5-44', 'MODE_NEG', 'NOT_A_NAME')
    vals = json.loads(p.stdout)
    check(vals.get('FX_CODE_39') == 118 and vals.get('MODE_NEG') == -2 and 'NOT_A_NAME' not in vals,
          f'probe: wrong values {dict(list(vals.items())[:3])}')
    rs = os.path.join(td, 'consts.rs')
    p = run(*base, '--rust', rs, *PROBE, *PROBE_SKIPPED)
    for name, why in PROBE_SKIPPED.items():
        check(any(l.startswith(f'skipped, {why}:') and name in l for l in p.stderr.split('\n')),
              f'probe: {name} not reported as "{why}":\n{p.stderr}')
    check('CHECK   rustc: the file compiles' in p.stdout, 'probe --rust: rustc check failed:\n' + p.stdout)
    with open(rs) as f:
        text = f.read()
    for name, (rt, _) in PROBE.items():
        check(f'pub const {name}: {rt} = ' in text, f'probe --rust: {name} is not of type {rt}')
    exprs = [f'c::{n}.to_bytes()' if n == 'FX_STR_Q' else f'c::{n}' for n in PROBE]
    for name, want, got in zip(PROBE, [v for _, v in PROBE.values()], rust_values(td, rs, exprs)):
        check(got == want, f'probe --rust: {name} is {got}, expected {want}')
    run(*base, '--rust', rs, '--int-type', 'i64', '--str-type', 'bytes', 'FX_STR_Q', 'FX_BYTE')
    got = rust_values(td, rs, ['c::FX_STR_Q', 'c::FX_BYTE as i64 + i64::MIN'])
    check(got == [PROBE['FX_STR_Q'][1], str(133 - 2 ** 63)], f'probe --rust bytes/i64: {got}')
    run(*base, '--rust', rs, '--str-type', 'str', 'FX_STR_U8')  # &str: UTF-8 only
    got = rust_values(td, rs, ['c::FX_STR_U8'])
    check(got == ['"h\u00e9\\"q\\n\\u{1}"'], f'probe --rust str: {got}')
    p = run(*base, '--rust', rs, '--str-type', 'str', 'FX_STR_Q', ok=False)
    check(p.returncode != 0 and 'is not UTF-8' in p.stderr, 'probe --rust str: FX_STR_Q (not UTF-8) not refused')
    p = run(*base, '--rust', rs, '--int-type', 'u8', 'FX_U', ok=False)
    check(p.returncode != 0 and 'do not fit u8' in p.stderr, 'probe --rust: FX_U fits u8')
    vals = json.loads(run(*base, '--span', tables, '--match', '^FX_CODE_').stdout)
    check(len(vals) == 40 and vals.get('FX_CODE_39') == 118, f'probe --span FILE --match: {len(vals)} values')
    p = run(*base, '--span', tables, ok=False)
    check(p.returncode != 0 and '--match' in p.stderr, 'probe --span FILE without --match: no error')
    p = run(*base, '--span', tables + ':5-44', '--match', '^FX_CODE_0')
    check('--match selected 10 of 40 names. Not selected: FX_CODE_10' in p.stderr, f'probe --match: {p.stderr}')
    more = [TOOL, 'probe', '--build', td, '--tu', os.path.join(FIXTURE, 'tables_more.c')]  # uses a hidden symbol
    vals = json.loads(run(*more, 'FX_NUL_STR', 'FX_SHORT').stdout)
    check(vals == {'FX_NUL_STR': {'str': 'x\0y'}, 'FX_SHORT': {'str': 'q\0r'}}, f'probe NUL inside: {vals}')
    run(*more, '--rust', rs, '--str-type', 'bytes_nul', 'FX_NUL_STR')
    got = rust_values(td, rs, ['c::FX_NUL_STR'])
    check(got == ['[120, 0, 121, 0]'], f'probe --rust NUL inside: {got}')
    edge = os.path.join(FIXTURE, 'tables_edge.c')  # the macros of a span that other code of the file uses
    with open(edge) as f:
        lines = f.read().split('\n')
    first = next(k for k, l in enumerate(lines, 1) if 'def_tab[32] = {' in l)
    last = next(k for k, l in enumerate(lines, 1) if k > first and l.startswith('};'))
    p = run(TOOL, 'probe', '--build', td, '--tu', edge, '--span', f'{edge}:{first}-{last}', '--used-outside')
    check(json.loads(p.stdout) == {'FX_DEF_SECOND': 16} and '--used-outside selected 1 of 2 names' in p.stderr,
          f'probe --used-outside: {p.stdout} {p.stderr}')
    p = run(*base, '--span', 'no_such_dir/x.h:1-9', ok=False)
    check(p.returncode != 0 and 'no file no_such_dir/x.h' in p.stderr, f'probe --span missing file: {p.stderr}')


def check_filters(td, lib):
    """detect --only and --exclude match the file of an array and the .c files that compile it:
    --only tables.c keeps the header table hdr_tab (tables.c compiles it) but not the copy of copy_tab
    in tables_unit2.c. --exclude hdr removes hdr_tab."""
    for opt, hdr in ((['--only', r'^tables\.c$'], True), (['--exclude', 'hdr'], False)):
        rep = os.path.join(td, 'filtered.json')
        run(TOOL, 'detect', FIXTURE, '--binary', lib, '--json', rep, *opt)
        with open(rep) as f:
            keys = [x['key'] for x in json.load(f)['findings']]
        if 'perm_tab' not in keys or ('hdr_tab' in keys) != hdr or (opt[0] == '--only' and COPY_KEYS[1] in keys):
            return f'detect {" ".join(opt)}: keys {keys}'
    return None


def check_detect(td, lib, check):
    """Classes, reasons, notes, and the report columns."""
    rep = os.path.join(td, 'report.json')
    run(TOOL, 'detect', FIXTURE, '--binary', lib, '--json', rep)
    with open(rep) as f:
        found = json.load(f)['findings']
    tags = lambda items: tuple(x['tag'] for x in items)
    got = {x['key']: x for x in found if x['key']}
    for k, notes in PURE.items():
        x = got.get(k, {})
        check((x.get('cls'), tags(x.get('notes', []))) == ('PURE', notes),
              f'detect {k}: expected PURE {notes}, got {x.get("cls")} {tags(x.get("notes", []))}')
    for k, reasons in TAINTED.items():
        x = got.get(k, {})
        check((x.get('cls'), tags(x.get('reasons', []))) == ('TAINTED', reasons),
              f'detect {k}: expected TAINTED {reasons}, got {x.get("cls")} {tags(x.get("reasons", []))}')
    dead = {x['name']: x for x in found if x['cls'] == 'DEAD'}
    for k, (reason, notes) in DEAD.items():
        x = dead.get(k, {'reasons': [], 'notes': []})
        check((tags(x['reasons']), tags(x['notes'])) == ((reason,), notes),
              f'detect {k}: expected DEAD {reason} {notes}, got {x.get("cls")} {x["reasons"]} {x["notes"]}')
    for k, text in DEAD_TEXT.items():
        check([x['text'] for x in dead.get(k, {'reasons': []})['reasons']] == [text],
              f'detect {k}: expected the reason "{text}", got {dead.get(k)}')
    for k, ptr in POINTER_WRITABLE.items():
        text = [x['text'] for x in got.get(k, {}).get('notes', []) if x['tag'] == 'writable']
        check(len(text) == 1 and ('pointers can change' in text[0]) == ptr, f'detect {k}: writable note {text}')
    extra = {x['key'] or x['name'] for x in found} - set(PURE) - set(TAINTED) - set(DEAD)
    check(not extra, f'detect: unexpected findings {extra}')
    run(TOOL, 'detect', FIXTURE, '--binary', lib, '--json', rep, '--min', '1')
    with open(rep) as f:
        small = {x['key']: x for x in json.load(f)['findings'] if x['key'] in SMALL}
    check(sorted(small) == sorted(SMALL) and all(x['cls'] == 'PURE' for x in small.values()),
          f'detect --min 1: {SMALL} not PURE findings: {small}')
    check(got.get('hdr_tab', {}).get('units') == ['tables.c'], f'detect: hdr_tab units {got.get("hdr_tab")}')
    check(got.get('fn_struct_tab', {}).get('storage') == 'function', 'detect: fn_struct_tab not function storage')
    check(got.get('struct_tab', {}).get('storage') == 'file', 'detect: struct_tab not file storage')
    p = run(TOOL, 'detect', FIXTURE, '--binary', lib)
    check(any(l.startswith('hdr_tab |') and l.endswith('| in tables.c') for l in p.stdout.split('\n')),
          'detect: no "in tables.c" column for hdr_tab')
    check(any(l.startswith('stack_fn |') and l.endswith('why: type (function pointer) | notes: stack copy')
              for l in p.stdout.split('\n')), 'detect: stack_fn line without its reason and note')
    for k, text in STACK_TEXT.items():
        got_text = [x['text'] for x in got.get(k, {}).get('reasons', [])]
        check(any(text in t for t in got_text), f'detect {k}: expected "{text}", got {got_text}')
    for k, text in HIDDEN_TARGETS.items():
        got_text = [x['text'] for x in got.get(k, {}).get('notes', []) if x['tag'] == 'targets']
        check(len(got_text) == 1 and text in got_text[0], f'detect {k}: targets note {got_text}')
    text = [x['text'] for x in got.get('def_tab', {}).get('notes', []) if x['tag'] == 'defines']
    check(len(text) == 1 and '2 #define lines inside, the file uses 1 of the names outside its PURE arrays: get their'
          ' values with probe --used-outside' in text[0], f'detect def_tab: defines note {text}')
    rows = [l for l in p.stdout.split('\n') if 'tables_dead_many.c' in l]
    check(len(rows) == 1 and rows[0].startswith('12 arrays (many_dead_00, many_dead_01, many_dead_02, ...) | '
                                                'tables_dead_many.c:3-14 | largest 30 | file not in the binary'),
          f'detect: the DEAD arrays of tables_dead_many.c are not one row: {rows}')


def check_plain(td, check):
    """A binary that "tab2rust.py build" did not make has no static copies."""
    plain = os.path.join(td, 'plain', 'libplain.so')
    os.makedirs(os.path.dirname(plain))
    subprocess.run(['gcc', '-g', '-O0', '-shared', '-fPIC', '-w', '-o', plain,
                    *[os.path.join(FIXTURE, u) for u in ('tables.c', 'tables_unit2.c')]], check=True)
    rep = os.path.join(td, 'plain.json')
    run(TOOL, 'detect', FIXTURE, '--binary', plain, '--json', rep)
    with open(rep) as f:
        x = next((x for x in json.load(f)['findings'] if x['key'] == 'live_stack'), {})
    check(x.get('cls') == 'TAINTED' and 'no static copies for this binary' in x['reasons'][0]['text'],
          f'detect live_stack in a plain binary: {x.get("cls")} {x.get("reasons")}')


def check_mismatch(td, lib, check):
    """detect stops if the binary was built from another copy of the source."""
    other = os.path.join(td, 'other_copy')
    shutil.copytree(FIXTURE, other)
    p = run(TOOL, 'detect', other, '--binary', lib, ok=False)
    check(p.returncode != 0 and 'built from other files' in p.stderr, 'detect: no stop on a path mismatch')


def check_translate(td, lib, check):
    """translate output, values, struct rename, refusals, header copies."""
    keys = ([k for k in PURE if k not in COPY_KEYS and k not in EMIT_REFUSED and k != 'kv_c_tab'] + list(SMALL)
            + ['fx_gdata', 'fx_bytes'])
    out = os.path.join(td, 'tables.rs')
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    p = run(*base, *sum((['--symbol', k] for k in keys), []), '--out', out)
    check('perm_tab -> PERM_TAB: [u8; 64] (' in p.stdout and '= [63, 9, 6, ..., 8]' in p.stdout,
          'translate: no Rust type or preview in the summary:\n' + p.stdout)
    check('notes: macro items (FX_TWO)' in p.stdout, 'translate: no notes for macro_tab:\n' + p.stdout)
    for (e, want), got in zip(STACK_VALUES.items(), rust_values(td, out, list(STACK_VALUES))):
        check(got == want, f'translate stack copy: {e} is {got}, expected {want}')
    with open(out) as f:
        text = f.read()
    for lit in ('1.0e-300, 0.30000000000000004, -0.0, 1.0,', '60.0, 3600.0, 5373485.0, 4.6427e14,',
                'r_limit: 4.6427e14, r_xform: 1.0 }', 'pub struct span_tab_row_r_row {',
                "pub struct fx_kv {\n    pub name: Option<&'static core::ffi::CStr>,",
                'pub struct r#match {\n    pub self_: i32,\n    pub r#priv: i32,', 'r#match { self_: 0, r#priv: -1 }'):
        check(lit in text, f'translate: "{lit}" not in the output')
    pairs = sum((['--pair', f'{k}={RUST_NAMES.get(k, k.upper())}'] for k in keys), [])
    p = run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, '--binary', lib, '--rs', out, *pairs, ok=False)
    check(p.returncode == 0, 'verify_values:\n' + p.stdout)

    check_shared_struct(td, base, lib, check)

    copies = os.path.join(td, 'copies.rs')
    names = sum((['--symbol', k, '--name', f'{k}={RUST_NAMES[k]}'] for k in COPY_KEYS), [])
    run(*base, *names, '--out', copies)
    pairs = sum((['--pair', f'{k}={RUST_NAMES[k]}'] for k in COPY_KEYS), [])
    p = run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, '--binary', lib, '--rs', copies, *pairs, ok=False)
    check(p.returncode == 0, 'verify_values (header copies):\n' + p.stdout)
    p = run(*base, '--symbol', 'copy_tab', '--out', os.path.join(td, 'x.rs'), ok=False)
    check(p.returncode != 0 and COPY_KEYS[1] in p.stdout, 'translate copy_tab: no choices with @UNIT:\n' + p.stdout)

    spec, rows = os.path.join(td, 'spec.json'), os.path.join(td, 'rows.rs')
    with open(spec, 'w') as f:
        json.dump(ROW_SPEC, f)
    p = run(*base, '--symbol', 'rows_tab', '--spec', spec, '--out', rows)
    check('NOTE    spec "fields" of struct Row: "nope" is not a field' in p.stdout, 'translate: no NOTE for field "nope"')
    with open(rows) as f:
        text = f.read()
    check('pub struct Row {' in text and 'pub r#type: i32,' in text, 'translate: struct Row not defined')
    p = run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, '--binary', lib, '--rs', rows, '--pair', 'rows_tab=ROWS_TAB', ok=False)
    check(p.returncode == 0, 'verify_values (struct rename):\n' + p.stdout)

    check_anon_spec(td, base, lib, check)

    with open(spec, 'w') as f:  # &str strings: UTF-8 only, else a clear refusal
        json.dump({'strings': 'str'}, f)
    run(*base, '--symbol', 'link_tab', '--spec', spec, '--out', rows)
    got = rust_values(td, rows, ['c::LINK_TAB[3].name', 'c::LINK_TAB[15].name'])
    check(got == ['Some("l3")', 'None'], f'translate strings str: {got}')
    p = run(*base, '--symbol', 'name_tab', '--spec', spec, '--out', rows, ok=False)
    check(p.returncode != 0 and 'is not UTF-8' in p.stdout, 'translate strings str: name_tab (not UTF-8) not refused:\n' + p.stdout)

    for k, reasons in TAINTED.items():
        p = run(*base, '--symbol', k, '--out', os.path.join(td, 'x.rs'), ok=False)
        check(p.returncode != 0 and f'REFUSED {k}: TAINTED: ' in p.stdout
              and all(r in p.stdout for r in reasons), f'translate {k}: not refused with {reasons}:\n{p.stdout}')
    for k, msg in EMIT_REFUSED.items():
        p = run(*base, '--symbol', k, '--out', os.path.join(td, 'x.rs'), ok=False)
        check(p.returncode != 0 and f'REFUSED {k}: ' in p.stdout and msg in p.stdout, f'translate {k}: not refused:\n{p.stdout}')
    p = run(*base, '--symbol', 'dead_tab', '--out', os.path.join(td, 'x.rs'), ok=False)
    check(p.returncode != 0 and 'REFUSED dead_tab: matched 0' in p.stdout, 'translate dead_tab: not refused')
    dup = os.path.join(td, 'dup.rs')  # one C name in two files: the file name goes in front of each Rust name
    p = run(*base, '--symbol', 'tables.c:dup_tab', '--symbol', 'tables_unit2.c:dup_tab', '--out', dup)
    check('the file name, the unit name or the line is added: TABLES_DUP_TAB, TABLES_UNIT2_DUP_TAB' in p.stdout,
          'translate: equal default names not prefixed:\n' + p.stdout)
    p = run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, '--binary', lib, '--rs', dup, '--pair',
            'tables.c:dup_tab=TABLES_DUP_TAB', '--pair', 'tables_unit2.c:dup_tab=TABLES_UNIT2_DUP_TAB', ok=False)
    check(p.returncode == 0, 'verify_values (prefixed names):\n' + p.stdout)


def check_shared_struct(td, base, lib, check):
    """Arrays of one struct type whose char pointer fields cannot share one type: both are refused, no
    file that does not compile. kv_c_tab alone translates (kv_a_tab is in the main batch)."""
    rs = os.path.join(td, 'kv.rs')
    p = run(*base, *sum((['--symbol', k] for k in SHARED_MIXED), []), '--out', rs, ok=False)
    check(p.returncode != 0 and all(f'REFUSED {k}: ' in p.stdout for k in SHARED_MIXED)
          and 'string literals and pointers into arrays' in p.stdout,
          'translate kv_a_tab + kv_c_tab: not both refused:\n' + p.stdout)
    run(*base, '--symbol', 'kv_c_tab', '--symbol', 'fx_chars', '--out', rs)
    p = run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, '--binary', lib, '--rs', rs, '--pair', 'kv_c_tab=KV_C_TAB', ok=False)
    check(p.returncode == 0, 'verify_values (kv_c_tab alone):\n' + p.stdout)


def check_anon_spec(td, base, lib, check):
    """An anonymous struct: rename it by "KEY[]" and by its default Rust name. A spec key that
    matches no struct gives a NOTE."""
    for key in ('xform_tab[]', 'xform_tab_row'):
        spec, rs = os.path.join(td, 'xspec.json'), os.path.join(td, 'xform.rs')
        with open(spec, 'w') as f:
            json.dump({'structs': {key: {'rust': 'XformType', 'define': True, 'fields': XFORM_FIELDS},
                                   'nope[]': {'rust': 'Nope'}}}, f)
        p = run(*base, '--symbol', 'xform_tab', '--spec', spec, '--out', rs)
        with open(rs) as f:
            text = f.read()
        check('pub struct XformType {' in text and 'pub z_name: [u8; 7],' in text
              and 'XformType { n_name: 6, z_name: *b"second\\x00", r_limit: 4.6427e14, r_xform: 1.0 }' in text,
              f'translate xform_tab with "{key}": no struct XformType:\n{text[:800]}')
        check('NOTE    spec "structs" key "nope[]": no variable of this command has this struct' in p.stdout,
              'translate: no NOTE for "nope[]"')
        p = run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, '--binary', lib, '--rs', rs, '--pair', 'xform_tab=XFORM_TAB',
                ok=False)
        check(p.returncode == 0, f'verify_values (xform_tab, "{key}"):\n' + p.stdout)


def verify(lib, rs, pairs, binaries=()):
    """verify_values.py on pairs {C key: Rust name}. Returns the process."""
    bins = sum((['--binary', b] for b in [lib, *binaries]), [])
    return run(os.path.join(HERE, 'verify_values.py'), '--src', FIXTURE, *bins, '--rs', rs,
               *sum((['--pair', f'{k}={n}'] for k, n in pairs.items()), []), ok=False)


def check_binaries(td, lib, prog, check):
    """Several binaries: a table of the program is PURE (not DEAD), with the binary that has it."""
    rep = os.path.join(td, 'multi.json')
    p = run(TOOL, 'detect', FIXTURE, '--binary', lib, '--binary', prog, '--json', rep)
    with open(rep) as f:
        x = next((x for x in json.load(f)['findings'] if x['name'] == 'prog_tab'), {})
    check(x.get('cls') == 'PURE' and any(l.startswith('prog_tab |') and l.endswith('| only in fxprog')
                                         for l in p.stdout.split('\n')), f'detect with a program: prog_tab {x}')
    rs = os.path.join(td, 'prog.rs')
    run(TOOL, 'translate', '--src', FIXTURE, '--binary', lib, '--binary', prog, '--symbol', 'prog_tab', '--out', rs)
    p = verify(lib, rs, {'prog_tab': 'PROG_TAB'}, [prog])
    check(p.returncode == 0, 'verify_values (prog_tab):\n' + p.stdout + p.stderr)


def check_pointers(td, lib, check):
    """Pointer targets by address (names that gdb prints wrong, one C name in two files), slices into
    arrays, --with-targets, and the cut output with a details file."""
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    rs = os.path.join(td, 'ptrs.rs')
    tables = ('sel_tab', 'rule_tab', 'node_tab', 'series_tab', 'series_one', 'bucket_tab')
    p = subprocess.run([sys.executable, *base, *sum((['--symbol', k] for k in tables), []), '--out', rs],
                       capture_output=True, text=True)
    details = re.search(r'^details: (.+)$', p.stdout, re.M)
    with open(details.group(1) if details else os.devnull) as f:
        listed = f.read()
    check('32 pointer targets are not in this command' in p.stdout and p.stdout.count('\n') < 50
          and 'MISSING' not in p.stdout and 'MISSING bk_24 -> BK_24' in listed,
          'translate without targets: no short NOTE:\n' + p.stdout)
    p = run(*base, *sum((['--symbol', k] for k in tables), []), '--with-targets', '--out', rs)
    check('MISSING' not in p.stdout and 'OK      bk_24 -> BK_24' in p.stdout, 'translate --with-targets:\n' + p.stdout)
    pairs = {k: k.upper() for k in tables}
    v = verify(lib, rs, pairs)
    check(v.returncode == 0, 'verify_values (pointers):\n' + v.stdout + v.stderr)
    want = {'c::SEL_TAB[0]': '[1, 2, 3, 4]', 'c::SEL_TAB[1]': '[10, 11, 12]', 'c::SEL_TAB[3]': '[5, 6, 7, 8]',
            'std::ptr::eq(c::NODE_TAB[0].next.unwrap(), &c::NODE_TAB[1..])': 'true',
            'c::SERIES_ONE.c.unwrap().len()': '10', 'c::SERIES_TAB[1].c.unwrap()': '[5.0, 6.0, 7.0, 8.0, 9.0, 10.0]',
            'c::SERIES_TAB[2].c.unwrap()': '[2.5]', 'c::BUCKET_TAB[24]': '[124, -124]'}
    for (e, w), got in zip(want.items(), rust_values(td, rs, list(want))):
        check(got == w, f'translate pointers: {e} is {got}, expected {w}')
    with open(rs) as f:
        text = f.read()
    bad = os.path.join(td, 'bad.rs')  # a pointer to another table: verify_values must fail
    with open(bad, 'w') as f:
        f.write(text.replace('    FX_SEL_ONE.as_slice(),', '    FX_SEL.as_slice(),', 1))
    v = verify(lib, bad, {'sel_tab': 'SEL_TAB'})
    check(v.returncode != 0 and 'FAIL sel_tab' in v.stdout, 'verify_values: a wrong pointer target passes:\n' + v.stdout)
    p = run(*base, '--symbol', 'rule_tab', '--symbol', 'tables_more.c:pts', '--symbol', 'tables_unit2.c:pts', '--out', rs)
    with open(rs) as f:
        text = f.read()
    check('x: TABLES_MORE_PTS.as_slice().split_at(2).1 }' in text, 'translate rule_tab: wrong pts:\n' + text)
    v = verify(lib, rs, {'rule_tab': 'RULE_TAB', 'tables_more.c:pts': 'TABLES_MORE_PTS',
                         'tables_unit2.c:pts': 'TABLES_UNIT2_PTS'})
    check(v.returncode == 0, 'verify_values (pts):\n' + v.stdout + v.stderr)


def check_strings(td, lib, check):
    """String literals with a NUL inside: refused as &CStr, exact as bytes, an ambiguous length refused."""
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    rs, spec = os.path.join(td, 'nul.rs'), os.path.join(td, 'nul.json')
    with open(spec, 'w') as f:
        json.dump({'strings': 'bytes_nul'}, f)
    run(*base, '--symbol', 'plain_tab', '--spec', spec, '--out', rs)  # no literal of its initializer has a NUL inside
    got = rust_values(td, rs, ['c::PLAIN_TAB'])
    check(got == ['[[97, 98, 0], [99, 100, 0], [0], [0], [101, 0]]'], f'translate plain_tab: {got}')
    with open(rs) as f:
        text = f.read()
    for wrong in (r'b"ab\x00cd\0"', r'b"\x00\0"'):  # bytes of the next literals: verify_values must fail
        with open(rs, 'w') as f:
            f.write(text.replace(r'b"ab\0"' if 'ab' in wrong else r'b"\0"', wrong, 1))
        v = verify(lib, rs, {'plain_tab': 'PLAIN_TAB'})
        check(v.returncode != 0 and 'FAIL plain_tab' in v.stdout, f'verify_values: {wrong} passes:\n' + v.stdout)
    p = run(*base, '--symbol', 'nul_tab', '--symbol', 'unsure_tab', '--out', rs, ok=False)
    check(p.returncode != 0 and 'REFUSED nul_tab: the string' in p.stdout and 'has a NUL inside' in p.stdout
          and 'REFUSED unsure_tab: the length of a string is not known' in p.stdout, 'translate nul_tab:\n' + p.stdout)
    for strings in ('bytes_nul', 'bytes'):
        with open(spec, 'w') as f:
            json.dump({'strings': strings}, f)
        run(*base, '--symbol', 'nul_tab', '--spec', spec, '--out', rs)
        v = verify(lib, rs, {'nul_tab': 'NUL_TAB'})
        check(v.returncode == 0, f'verify_values (nul_tab, {strings}):\n' + v.stdout + v.stderr)
    got = rust_values(td, rs, ['c::NUL_TAB'])
    check(got == ['[[97, 98, 0, 99, 100], [101, 0, 102], [103, 0, 104], [112, 108, 97, 105, 110]]'],
          f'translate nul_tab bytes: {got}')
    with open(rs) as f:
        text = f.read()
    with open(rs, 'w') as f:  # a cut string: verify_values must fail
        f.write(text.replace(r'b"ab\x00cd"', 'b"ab"'))
    v = verify(lib, rs, {'nul_tab': 'NUL_TAB'})
    check(v.returncode != 0 and 'FAIL nul_tab' in v.stdout, 'verify_values: a cut string passes:\n' + v.stdout)


def check_targets(td, lib, check):
    """Pointers into each copy of a header table, to the end of an array, into an array of arrays, a
    cycle, a declaration before the definition, export_name with slices, and unique default names."""
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    rs = os.path.join(td, 'targets.rs')
    tables = ('hs_more', 'hs_link', 'range_tab', 'starts_tab', 'lone_tab', 'flat_tab', 'field_tab', 'fx_vertices')
    p = run(*base, *sum((['--symbol', k] for k in tables), []), '--symbol', 'amb_tab', '--with-targets', '--out', rs,
            ok=False)
    check('REFUSED amb_tab: a pointer is to the end of end_a or the start of end_b' in p.stdout,
          'translate amb_tab: not refused as ambiguous:\n' + p.stdout)
    p = run(*base, '--symbol', 'cond_end_tab', '--symbol', 'field_end_tab', '--out', rs, ok=False)
    check('REFUSED cond_end_tab: a pointer is to the end of end_a or the start of end_b' in p.stdout
          and 'REFUSED field_end_tab: a pointer to FX_HOLD is to the end of field arr or the start of field after'
          in p.stdout, 'translate cond_end_tab, field_end_tab: not refused as ambiguous:\n' + p.stdout)
    want = {'c::HS_MORE[0][0]': '2', 'c::HS_LINK[0][0]': '3', 'std::ptr::eq(c::HS_MORE[1], c::HS_LINK[1])': 'true',
            'c::RANGE_TAB[1]': '[]', 'std::ptr::eq(c::RANGE_TAB[0], &c::END_A)': 'true', 'c::STARTS_TAB[1]': '[5, 6, 7, 8]',
            'c::LONE_TAB': '[[], [5, 6, 7, 8]]', 'c::FIELD_TAB[0]': '[2, 3, 4, 5, 6, 7, 8, 9]',
            'std::ptr::eq(c::FIELD_TAB[1], &c::FX_HOLD.arr)': 'true',
            'c::FLAT_TAB[0].len()': '12', 'c::FLAT_TAB[1]': '[5, 6, 7, 8, 9, 10, 11, 12]',
            'c::FX_VERTICES[0].e.len()': '2'}
    for (e, w), got in zip(want.items(), rust_values(td, rs, list(want))):
        check(got == w, f'translate targets: {e} is {got}, expected {w}')
    v = verify(lib, rs, {k: k.upper() for k in tables})
    check('NOT CHECKED fx_vertices -> FX_VERTICES: the Rust print fails or does not end' in v.stdout
          and f'{len(tables) - 1} of {len(tables)} pairs OK' in v.stdout, 'verify_values (targets):\n' + v.stdout)
    rep = os.path.join(td, 'min1.json')
    run(TOOL, 'detect', FIXTURE, '--binary', lib, '--min', '1', '--json', rep)
    with open(rep) as f:
        rows = [(x['cls'], x['notes']) for x in json.load(f)['findings'] if x['name'] == 'fx_edges']
    check(len(rows) == 1 and rows[0][0] == 'PURE' and not rows[0][1], f'detect fx_edges (declared before): {rows}')
    spec = os.path.join(td, 'export.json')
    with open(spec, 'w') as f:
        json.dump({'symbols': {k: {'export_name': k} for k in ('gptr_tab', 'perm_tab')}}, f)
    p = run(*base, '--symbol', 'gptr_tab', '--symbol', 'perm_tab', '--spec', spec, '--out', rs, ok=False)
    check('REFUSED gptr_tab: export_name needs the C layout' in p.stdout and 'OK      perm_tab' in p.stdout,
          'translate export_name with slices:\n' + p.stdout)
    p = run(*base, '--symbol', 'tables.c:dup_tab', '--symbol', 'tables_unit2.c:dup_tab', '--symbol', 'tables_dup_tab',
            '--out', rs)
    check('CHECK   rustc: the file compiles' in p.stdout, 'translate: default names clash:\n' + p.stdout)


def check_debug_info(td, lib, check):
    """A #line directive in a branch that is not compiled, a variable of size 0, an array and a flexible
    array member without a length in the debug information, a struct that is only a pointer target, and
    a pointer to the first field of a struct."""
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    rs = os.path.join(td, 'edge.rs')
    tables = ('skip_line_tab', 'fwd_doc', 'fx_flex_one', 'opaque_tab', 'fx_first', 'fx_list')
    p = run(*base, *sum((['--symbol', k] for k in tables), []), '--out', rs)
    check('fwd_doc -> FWD_DOC: [u8; 30] (' in p.stdout and 'STRUCT  fx_opaque (opaque in the output file' in p.stdout
          and 'CHECK   rustc: the file compiles' in p.stdout, 'translate (debug information cases):\n' + p.stdout)
    want = {'c::FX_FLEX_ONE.data': '[7, 8, 9]', 'c::FWD_DOC.len()': '30', 'c::OPAQUE_TAB[1].r#impl.is_none()': 'true',
            'std::ptr::eq(c::FX_FIRST[0], &c::FX_LIST.n)': 'true', 'c::SKIP_LINE_TAB[31]': '731'}
    for (e, w), got in zip(want.items(), rust_values(td, rs, list(want))):
        check(got == w, f'translate (debug information cases): {e} is {got}, expected {w}')
    v = verify(lib, rs, {k: k.upper() for k in ('skip_line_tab', 'fwd_doc', 'fx_flex_one')})
    check(v.returncode == 0, 'verify_values (debug information cases):\n' + v.stdout + v.stderr)


def check_copies(td, lib, check):
    """The copies of a header table of pointers: one record for each unit if the targets have other
    values (the bytes of the pointers are the same), one record if the targets are equal. The Rust
    names of the copies get the unit name."""
    rep = os.path.join(td, 'copies.json')
    run(TOOL, 'detect', FIXTURE, '--binary', lib, '--min', '1', '--json', rep)
    with open(rep) as f:
        found = [x for x in json.load(f)['findings'] if x['name'] in ('pc_list', 'pc_same')]
    got = sorted((x['key'], len(x['units'])) for x in found)
    check(got == sorted([(PC_KEYS[0], 1), (PC_KEYS[1], 1), ('pc_same', 2)]), f'detect: header pointer tables {got}')
    rs = os.path.join(td, 'pc.rs')
    p = run(TOOL, 'translate', '--src', FIXTURE, '--binary', lib, '--symbol', PC_KEYS[0], '--symbol', PC_KEYS[1],
            '--symbol', 'pc_same', '--with-targets', '--out', rs)
    check('-> TABLES_PC_LIST: ' in p.stdout and '-> TABLES_UNIT2_PC_LIST: ' in p.stdout,
          'translate: the copies do not have the unit name:\n' + p.stdout)
    want = {'c::TABLES_PC_LIST[0]': '[1, 7, 8]', 'c::TABLES_UNIT2_PC_LIST[0]': '[2, 7, 8]', 'c::PC_SAME[0]': '[4, 5, 6]'}
    for (e, w), got in zip(want.items(), rust_values(td, rs, list(want))):
        check(got == w, f'translate header pointer tables: {e} is {got}, expected {w}')
    v = verify(lib, rs, {PC_KEYS[0]: 'TABLES_PC_LIST', PC_KEYS[1]: 'TABLES_UNIT2_PC_LIST', 'pc_same': 'PC_SAME'})
    check(v.returncode == 0, 'verify_values (header pointer tables):\n' + v.stdout + v.stderr)


def check_all_items(td, lib, check):
    """A pointer at the end of one array and the start of the next, with an item that is not known (#if
    lines, zero fill): all items of the initializer decide, or the table is refused."""
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    rs = os.path.join(td, 'allitems.rs')
    run(*base, '--symbol', 'all_start_tab', '--symbol', 'bin_tab', '--with-targets', '--out', rs)
    want = {'c::ALL_START_TAB[1]': 'Some([5, 6, 7, 8])', 'c::ALL_START_TAB[2]': 'None',
            'c::BIN_TAB[1].data': 'Some([5, 6, 7, 8])', 'c::BIN_TAB[0].size': '16'}
    for (e, w), got in zip(want.items(), rust_values(td, rs, list(want))):
        check(got == w, f'translate (all items decide): {e} is {got}, expected {w}')
    p = run(*base, '--symbol', 'macro_end_tab', '--out', rs, ok=False)
    check('REFUSED macro_end_tab: a pointer is to the end of end_a or the start of end_b' in p.stdout,
          'translate macro_end_tab: not refused as ambiguous:\n' + p.stdout)


def check_element_pointers(td, lib, check):
    """spec "array_pointers": "element": a pointer into an array is a reference to the element (one word,
    the C layout), so export_name accepts the table. A pointer to the end of an array is refused."""
    base = [TOOL, 'translate', '--src', FIXTURE, '--binary', lib]
    rs, spec = os.path.join(td, 'thin.rs'), os.path.join(td, 'thin.json')
    with open(spec, 'w') as f:
        json.dump({'array_pointers': 'element', 'symbols': {'gptr_tab': {'export_name': 'gptr_tab'}}}, f)
    p = run(*base, '--symbol', 'gptr_tab', '--symbol', 'flat_tab', '--with-targets', '--spec', spec, '--out', rs)
    check("gptr_tab -> GPTR_TAB: [&'static u16; 32]" in p.stdout, 'translate array_pointers element:\n' + p.stdout)
    want = {'std::mem::size_of_val(&c::GPTR_TAB)': '256', 'std::ptr::eq(c::GPTR_TAB[9], &c::FX_GDATA[1])': 'true',
            'std::ptr::eq(c::FLAT_TAB[1], &c::FX_GRID2[1][0])': 'true', '*c::FLAT_TAB[1]': '5'}
    for (e, w), got in zip(want.items(), rust_values(td, rs, list(want))):
        check(got == w, f'translate array_pointers element: {e} is {got}, expected {w}')
    p = run(*base, '--symbol', 'range_tab', '--with-targets', '--spec', spec, '--out', rs, ok=False)
    check('REFUSED range_tab: a pointer is to the end of END_A: it cannot be a reference to an element' in p.stdout,
          'translate array_pointers element, end pointer:\n' + p.stdout)


def check_make(td, check):
    """A project without CMake (tests/fixture_make): "build" tells what to do, the binary of the project's
    own build works for detect and translate, probe takes a compile database from elsewhere (a directory
    or the file), and "stack" makes the static copies."""
    src = os.path.join(HERE, 'fixture_make')
    out = os.path.join(td, 'mk')
    p = run(TOOL, 'build', src, ok=False)
    check(p.returncode != 0 and 'Build the C code yourself' in p.stderr and 'compile database' in p.stderr,
          'build without CMakeLists.txt: ' + p.stderr)
    subprocess.run(['make', '-C', src, 'OUT=' + out], check=True, capture_output=True)
    prog = os.path.join(out, 'mkprog')
    tu = os.path.join(src, 'mk_tables.c')
    p = run(TOOL, 'probe', '--build', out, '--tu', tu, 'MK_LIMIT', ok=False)
    check(p.returncode != 0 and 'bear -- make' in p.stderr, 'probe without a compile database: ' + p.stderr)
    db = os.path.join(out, 'compile_commands.json')
    with open(db, 'w') as f:
        json.dump([{'directory': src, 'file': c, 'arguments': ['cc', '-g', '-O0', '-DMK_SCALE=3', '-c', c]}
                   for c in ('mk_main.c', 'mk_tables.c')], f)
    for build in (out, db):
        vals = json.loads(run(TOOL, 'probe', '--build', build, '--tu', tu, 'MK_LIMIT', 'MK_NAME').stdout)
        check(vals == {'MK_LIMIT': 30, 'MK_NAME': {'str': 'mk'}}, f'probe --build {build}: {vals}')
    rep = os.path.join(td, 'mk.json')

    def classes():
        run(TOOL, 'detect', src, '--binary', prog, '--json', rep)
        with open(rep) as f:
            return {x['key']: (x['cls'], [n['tag'] for n in x['notes']]) for x in json.load(f)['findings']}
    got = classes()
    check(got == {'mk_tab': ('PURE', []), 'mk_stack': ('TAINTED', [])}, f'detect fixture_make: {got}')
    p = run(TOOL, 'stack', src, '--build', out, '--binary', prog)
    check('arrays on the stack: 1 with a static copy' in p.stdout, 'stack: ' + p.stdout)
    got = classes()
    check(got.get('mk_stack') == ('PURE', ['stack copy']), f'detect fixture_make after stack: {got}')
    rs = os.path.join(td, 'mk.rs')
    run(TOOL, 'translate', '--src', src, '--binary', prog, '--symbol', 'mk_tab', '--symbol', 'mk_stack', '--out', rs)
    got = rust_values(td, rs, ['c::MK_TAB[31]', 'c::MK_LOOKUP_MK_STACK[29]'])
    check(got == ['93', '529'], f'translate fixture_make: {got}')
    other = os.path.join(td, 'elsewhere')
    shutil.copy(prog, other)
    p = run(TOOL, 'stack', src, '--build', out, '--binary', other, ok=False)
    check(p.returncode != 0 and 'is not under' in p.stderr, 'stack with a binary outside the directory: ' + p.stderr)


def check_limits(td, lib, check):
    """Arguments of any size (an @FILE of long keys) and a cut output: no crash, short output, all
    lines in the details file."""
    keys = os.path.join(td, 'keys.txt')
    with open(keys, 'w') as f:
        f.write(''.join(f'--symbol\nno_such_file_with_a_long_name_{i:05d}.c:no_such_table_{i:05d}\n' for i in range(3000)))
    p = subprocess.run([sys.executable, TOOL, 'translate', '--src', FIXTURE, '--binary', lib, '--symbol', 'perm_tab',
                        '@' + keys, '--out', os.path.join(td, 'many.rs')], capture_output=True, text=True)
    details = re.search(r'^details: (.+)$', p.stdout, re.M)
    with open(details.group(1) if details else os.devnull) as f:
        lines = f.read().count('REFUSED no_such_file')
    check(p.returncode == 1 and 'Traceback' not in p.stderr and p.stdout.count('\n') < 40 and lines == 3000,
          f'translate with 3000 keys: exit {p.returncode}, {p.stdout.count(chr(10))} lines, {lines} in details\n'
          + p.stderr[-2000:])


def check_toolchain(td, check):
    """rustc runs in the directory of the Rust file, so the toolchain file of its crate applies. The
    test pins an installed toolchain that is not the default one (skipped without such a toolchain)."""
    from tab2rust_lib.rustcheck import rustc
    p = subprocess.run(['rustup', 'toolchain', 'list'], capture_output=True, text=True)
    other = [l.split()[0] for l in p.stdout.split('\n') if l.strip() and 'default' not in l and l[0].isdigit()]
    if p.returncode or not other:
        return
    crate = os.path.join(td, 'pinned')
    os.makedirs(crate)
    with open(os.path.join(crate, 'rust-toolchain.toml'), 'w') as f:
        f.write(f'[toolchain]\nchannel = "{other[0].rsplit("-", 4)[0]}"\n')
    got = rustc(['--version'], os.path.join(crate, 'tables.rs')).stdout
    check(got.startswith('rustc ' + other[0].split('-')[0]), f'rustc of {other[0]} in a pinned crate: {got}')


def check_compdb(check):
    """compdb.flags keeps the flags that change the preprocessor and the types, and drops the others."""
    from tab2rust_lib import compdb
    argv = ['gcc', '-Ia', '-I', 'b', '-iquote', 'q', '-idirafter', 'd', '-isystem', 's', '-include', 'i.h',
            '-imacros', 'm.h', '-DX=1', '-U', 'Y', '-std=c99', '-fno-common', '-m32', '-O2', '-Wall', '-g',
            '-o', 'x.o', '-c', 'x.c']
    got = compdb.flags({'arguments': argv})
    want = ['-Ia', '-I', 'b', '-iquote', 'q', '-idirafter', 'd', '-isystem', 's', '-include', 'i.h', '-imacros',
            'm.h', '-DX=1', '-U', 'Y', '-std=c99', '-fno-common', '-m32']
    check(got == want, f'compdb.flags: {got}')


def check_floats(check):
    """float_literal gives the expected text and the same bits."""
    from tab2rust_lib.emit import float_bits, float_literal
    for (v, size), want in FLOATS.items():
        got = float_literal(float_bits(repr(v), size), size)
        check(got == want, f'float_literal({v}, {size}): {got}, expected {want}')


def main():
    failures = []
    check = lambda cond, msg: cond or failures.append(msg)
    with tempfile.TemporaryDirectory() as td:
        build = os.path.join(td, 'build')
        run(TOOL, 'build', FIXTURE, '--out', build, '-DFX_OPTION=1')  # -D: a CMake option (unused here)
        lib = os.path.join(build, 'libfixture.so')
        check_detect(td, lib, check)
        check_plain(td, check)
        rep = os.path.join(td, 'report.json')
        with open(rep) as f:
            regions = json.load(f)['repetitive']
        check(any(r['l0'] <= 10 <= r['l1'] and r['line_head'] == '#define' and r['line_head_share'] > 0.9
                  and r['line_head_lines'] >= 40  # FX_CODE_00 .. FX_CODE_39
                  for r in regions), 'detect: #define run not REPETITIVE with first token #define')
        err = check_filters(td, lib)
        check(err is None, err)
        check_mismatch(td, lib, check)
        check_translate(td, lib, check)
        check_binaries(td, lib, os.path.join(build, 'fxprog'), check)
        check_pointers(td, lib, check)
        check_strings(td, lib, check)
        check_targets(td, lib, check)
        check_debug_info(td, lib, check)
        check_copies(td, lib, check)
        check_all_items(td, lib, check)
        check_element_pointers(td, lib, check)
        check_make(td, check)
        check_limits(td, lib, check)
        check_toolchain(td, check)
        check_floats(check)
        check_compdb(check)
        check_probe(build, check)
    for f in failures:
        print('FAIL', f)
    print('all tests passed' if not failures else f'{len(failures)} failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
