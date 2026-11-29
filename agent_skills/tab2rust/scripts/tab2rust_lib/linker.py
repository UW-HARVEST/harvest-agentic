"""Link object files into a shared library that gdb can read. stackcopy.py and probe.py use it.

The objects come from files of a build, but the other files of the build are not in the library. A
symbol of such a file stays undefined, and a shared library can have undefined symbols. But the
linker refuses some of them, for example a symbol with hidden visibility. Such a symbol gets a stub:
an empty data object. A pointer to a stub has no debug record, so it never gives a value.
"""
import os
import re
import subprocess

UNDEFINED_RE = re.compile(r"undefined (?:hidden symbol|reference to) [`']([^'`]+)'")


def link_shared(objs, lib):
    """Link objs into lib. An object with a link error that a stub does not fix is removed.
    Returns (lib or None, {object: reason}). The response and stub files go next to lib."""
    stubs, dropped = set(), {}
    rsp, stub_s = lib + '.rsp', lib + '.stubs.s'
    while True:
        keep = [o for o in objs if o not in dropped]
        if not keep:
            return None, dropped
        with open(rsp, 'w') as f:
            f.write('\n'.join(keep) + '\n')
        with open(stub_s, 'w') as f:
            f.write(''.join(f'.data\n.globl {s}\n.type {s}, @object\n.size {s}, 8\n{s}:\n.zero 8\n' for s in sorted(stubs)))
        p = subprocess.run(['gcc', '-shared', '-Wl,--allow-multiple-definition', '-o', lib, '@' + rsp, stub_s],
                           capture_output=True, text=True, env=dict(os.environ, LC_ALL='C'))
        if p.returncode == 0:
            return lib, dropped
        undefined = set(UNDEFINED_RE.findall(p.stderr)) - stubs
        if undefined:
            stubs |= undefined
            continue
        lines = p.stderr.strip().split('\n')
        bad = {o: next(l for l in lines if o in l) for o in keep if o in p.stderr}
        for o in bad if bad else keep:
            msg = re.sub(r'^\S*ld\S*: ', '', bad.get(o) or lines[-1])
            dropped[o] = 'does not link: ' + re.sub(r'\S*/', '', msg)[:100]
