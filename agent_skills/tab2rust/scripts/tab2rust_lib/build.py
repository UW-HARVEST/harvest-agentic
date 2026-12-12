"""build: debug build (-g -O0) of a CMake project, and the list of binaries with debug info.
stack: the static copies of the stack arrays for a debug build that "build" did not make."""
import hashlib
import os
import subprocess

from . import die, elfinfo, stackcopy

FLAGS = '-g -O0'
SHOW = 30  # binaries to print


def is_debug_binary(path):
    """A linked ELF file (shared library or program) with debug information."""
    return elfinfo.file_type(path) in ('DYN', 'EXEC') and '.debug_info' in elfinfo.read(path)['sections']


def is_archive(path):
    with open(path, 'rb') as f:
        return f.read(8) == b'!<arch>\n'


def run(a):
    src = os.path.abspath(a.src)
    if not os.path.exists(os.path.join(src, 'CMakeLists.txt')):
        die(f'no CMakeLists.txt in {src}. "build" is for CMake projects. Build the C code yourself with "{FLAGS}"'
            ' and give the linked binary to --binary of detect and translate. Give the source directory of that'
            ' build (for a build inside the source tree: the tree itself). probe and "tab2rust.py stack" need the'
            ' compile database of that build (compile_commands.json, for example from "bear -- make").')
    # default: a directory in the working directory, unique for each source directory
    out = os.path.abspath(a.out or f'tab2rust-build-{os.path.basename(src)}-{hashlib.sha1(src.encode()).hexdigest()[:6]}')
    configure = ['cmake', '-S', src, '-B', out, '-DCMAKE_BUILD_TYPE=Debug', f'-DCMAKE_C_FLAGS_DEBUG={FLAGS}',
                 f'-DCMAKE_C_FLAGS={FLAGS}', '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON',
                 '-DCMAKE_POSITION_INDEPENDENT_CODE=ON', '-DBUILD_SHARED_LIBS=ON'] + ['-D' + d for d in a.define or []]
    for cmd in (configure, ['cmake', '--build', out, '-j', str(a.jobs)]):
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            die(f'command failed: {" ".join(cmd)}\n' + (p.stdout + p.stderr)[-3000:])
    bins = []
    for dp, dn, fn in os.walk(out):
        dn[:] = [d for d in dn if d not in ('CMakeFiles', stackcopy.DIR)]
        for f in fn:
            p = os.path.join(dp, f)
            if is_archive(p):
                # gdb cannot read an archive: link it into a shared library
                so = p + '.tab2rust.so'
                if subprocess.run(['gcc', '-shared', '-o', so, '-Wl,--whole-archive', p, '-Wl,--no-whole-archive'],
                                  capture_output=True).returncode == 0:
                    bins.append(so)
            elif is_debug_binary(p):
                bins.append(p)
    print(f'build dir: {out}')
    if not bins:
        die('no ELF binary with debug info found after the build')
    bins = sorted(set(bins), key=lambda x: ('.so' not in x, x))
    print(f'binaries with debug info ({len(bins)}). Give each one that the translation covers to --binary:')
    for b in bins[:SHOW]:
        print(f'  {b}')
    if len(bins) > SHOW:
        print(f'  ... {len(bins) - SHOW} more (all files with debug info under {out})')
    copied, failed = stackcopy.make(src, out, bins, a.jobs)
    print(f'arrays on the stack: {copied} with a static copy (values for detect and translate), {failed} without')


def run_stack(a):
    """The static copies for the binaries of a build with a compile database in the directory a.build.
    The copies go to a.build/tab2rust-stack. detect and translate find them from the path of a
    binary, so each binary must be in a.build or below."""
    out = os.path.abspath(a.build)
    for b in a.binary:
        if not is_debug_binary(b):
            die(f'{b} is not a linked ELF file with debug information')
        if not os.path.realpath(b).startswith(os.path.realpath(out) + os.sep):
            die(f'{b} is not under {out}. The static copies go to {out}/{stackcopy.DIR}, and detect and translate'
                ' look for them in the directories above the binary.')
    copied, failed = stackcopy.make(os.path.abspath(a.src), out, a.binary, a.jobs)
    print(f'arrays on the stack: {copied} with a static copy (values for detect and translate), {failed} without')
    print(f'static copies: {os.path.join(out, stackcopy.DIR)}')
