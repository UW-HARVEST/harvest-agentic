#!/usr/bin/env python3
"""Print which lines of the C code a coverage run executed.

Usage:

  coverage_report.py DATA_DIR [SOURCE_FILE]

DATA_DIR is the COVERAGE_DATA directory of a coverage run (see README.md). Without SOURCE_FILE,
the table has one row per C source file: the executed lines, the instrumented lines and the
percent. With SOURCE_FILE (the path as the table prints it, or its end), the table has one row
per function of that file.

The instrumented lines come from the notes files (.gcno) of each CMake build that wrote data in
DATA_DIR: all notes files of the build, so a source file that the run never executed has a row
with 0%. When more than one build compiles a source file (for example the C reference in the
test binary and the C executable), a line counts as executed when one of the builds executed
it. The table has only the source files inside the C source directory of a build, by their path
relative to it. The gcov tool comes from the C compiler of the build: llvm-cov gcov for clang,
gcov for gcc.
"""
import os
import re
import subprocess
import sys
import tempfile

COUNT_LINE = re.compile(r'\s*([^:\s]+):\s*(\d+):')


def cmake_cache(root):
    values = {}
    for line in open(os.path.join(root, 'CMakeCache.txt'), errors='replace'):
        name, sep, value = line.partition('=')
        if sep and not line.startswith(('#', '//')):
            values[name.split(':')[0]] = value.strip()
    return values


def build_root(directory):
    """The nearest directory at or above DIRECTORY that has a CMakeCache.txt."""
    path = directory
    while not os.path.isfile(os.path.join(path, 'CMakeCache.txt')):
        if path == os.path.dirname(path):
            sys.exit(f'No CMake build contains {directory}')
        path = os.path.dirname(path)
    return path


def gcov_tool(compiler):
    def program(name):
        return subprocess.run([compiler, '-print-prog-name=' + name], capture_output=True,
                              text=True).stdout.strip()
    version = subprocess.run([compiler, '--version'], capture_output=True, text=True).stdout
    return [program('llvm-cov'), 'gcov'] if 'clang' in version else [program('gcov')]


def read_build(root, data, files):
    """Adds the lines and functions of the build in ROOT, with the data in DATA, to FILES:
    {path: (lines {line: executed}, functions {name: lines})}."""
    cache = cmake_cache(root)
    source_dir = os.path.realpath(cache.get('HARVEST_C_SRC') or cache['CMAKE_HOME_DIRECTORY'])
    with tempfile.TemporaryDirectory(prefix='coverage_report.') as tmp:
        names = []
        for directory, _, entries in os.walk(root):
            for entry in entries:
                if not entry.endswith('.gcno'):
                    continue
                name = str(len(names))
                os.symlink(os.path.join(directory, entry), os.path.join(tmp, name + '.gcno'))
                gcda = data + os.path.join(directory, entry[:-len('.gcno')] + '.gcda')
                if os.path.exists(gcda):
                    os.symlink(gcda, os.path.join(tmp, name + '.gcda'))
                names.append(name + '.gcno')
        if not names:
            return
        out = subprocess.run(gcov_tool(cache['CMAKE_C_COMPILER']) + ['-t', '-b', '-o', tmp] + names,
                             cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    lines = functions = None
    group, new_group = [], True
    for text in out.stdout.splitlines():
        if text.startswith('function '):
            if new_group:
                group, new_group = [], False
            group.append(text.split()[1])
            continue
        match = COUNT_LINE.match(text)
        if not match:
            continue
        count, number = match.group(1), int(match.group(2))
        if number == 0:
            if text.split(':', 2)[2].startswith('Source:'):
                path = os.path.realpath(os.path.join(root, text.split(':', 3)[3]))
                lines, functions = {}, {}  # files outside the C source directory: left out
                if path.startswith(source_dir + os.sep):
                    lines, functions = files.setdefault(os.path.relpath(path, source_dir), ({}, {}))
                group, new_group = [], True
            continue
        new_group = True
        if count == '-':
            continue
        lines[number] = lines.get(number, False) or (count[0].isdigit() and count.rstrip('*') != '0')
        for name in group:
            functions.setdefault(name, set()).add(number)


def row(executed, total, name):
    percent = 100.0 * executed / total if total else 0.0
    return f'{executed:>9,} {total:>9,} {percent:>7.1f}%  {name}'


def main():
    if len(sys.argv) not in (2, 3) or not os.path.isdir(sys.argv[1]):
        sys.exit(f'Usage: {sys.argv[0]} DATA_DIR [SOURCE_FILE]')
    data = os.path.realpath(sys.argv[1])
    roots = set()
    for directory, _, entries in os.walk(data):
        if any(entry.endswith('.gcda') for entry in entries):
            roots.add(build_root(directory[len(data):]))
    if not roots:
        sys.exit(f'{data} holds no coverage data. Run the tests with COVERAGE_DATA={sys.argv[1]}.')
    files = {}
    for root in sorted(roots):
        read_build(root, data, files)
    source = None
    if len(sys.argv) == 3:
        wanted = sys.argv[2]
        found = [p for p in files if p == wanted or p.endswith('/' + wanted) or wanted.endswith('/' + p)]
        if len(found) != 1:
            sys.exit(f'{len(found)} source files match {wanted}: {" ".join(sorted(found))}')
        source = found[0]
    print(f'Coverage data: {data}')
    print(f'Builds: {", ".join(sorted(roots))}')
    print(f'{"executed":>9} {"lines":>9} {"percent":>8}  ' + ('function' if source else 'file'))
    if source:
        lines, functions = files[source]
        for name, numbers in sorted(functions.items(), key=lambda item: (min(item[1]), item[0])):
            print(row(sum(lines[n] for n in numbers), len(numbers), f'{name} (line {min(numbers)})'))
        return
    executed = total = 0
    for path, (lines, _) in sorted(files.items()):
        if lines:
            print(row(sum(lines.values()), len(lines), path))
            executed, total = executed + sum(lines.values()), total + len(lines)
    print(row(executed, total, 'total'))

if __name__ == '__main__':
    main()
