"""The compile database (compile_commands.json) of a build: the files of the build and their compiler
flags. "tab2rust.py build" writes it for a CMake project. Other tools write the same format for other
build systems."""
import json
import os
import shlex

from . import die

KEEP = ('-I', '-D', '-U', '-isystem', '-iquote', '-idirafter', '-include', '-imacros')  # flags with a separate value
KEEP_PREFIX = KEEP + ('-std', '-f', '-m')


def entries(build):
    """{real path of the source file: entry}. build is a directory with compile_commands.json, or the
    file itself."""
    path = build if os.path.isfile(build) else os.path.join(build, 'compile_commands.json')
    if not os.path.exists(path):
        die(f'{path} not found. --build needs a compile database: a directory with compile_commands.json, or'
            ' that file. "tab2rust.py build" writes it for a CMake project. For another build system, make it with'
            ' a tool such as "bear -- make", or write it by hand: a JSON list with one object'
            ' {"directory": DIR, "file": FILE.c, "arguments": ["gcc", "-I...", "-D...", ...]} for each C file.')
    try:
        with open(path) as f:
            return {os.path.realpath(os.path.join(e['directory'], e['file'])): e for e in json.load(f)}
    except (ValueError, KeyError, TypeError) as e:
        die(f'{path} is not a compile database ({type(e).__name__}: {e})')


def flags(entry):
    """The include, macro, -std, -f and -m flags of one entry. Run gcc in entry['directory'],
    so that relative paths stay correct."""
    argv = entry.get('arguments') or shlex.split(entry['command'])
    out, args = [], iter(argv[1:])
    for x in args:
        if x in KEEP:
            out += [x, next(args, '')]
        elif x.startswith(KEEP_PREFIX):
            out.append(x)
    return out


def entry_for(build, tu):
    """The entry of the .c file tu."""
    e = entries(build).get(os.path.realpath(tu))
    if e is None:
        die(f'{tu} is not a compiled file of {build}. --tu must be a .c file of the build that includes the names.')
    return e
