#!/usr/bin/env python3
"""Build and run the tests of one test file, without building the test binary.

Usage:

  test_file.py TEST_FILE [GoogleTest flags]

It compiles the file with the compiler, flags, defines and include paths of the test files in the
shared unit-test build of build.sh (its compile_commands.json). Then it links the object alone
with the link command of the test binary in that build, without the objects of the other test
files: the test framework provides main(), the harness helpers are headers, and the C reference
and the frameworks are the libraries of that link command. So a C function that does not exist
fails here as an undefined symbol. The link command comes from the build files that CMake
generated: `ninja -t commands` for a Ninja build, `link.txt` of the test target for a Makefile
build. Both only read the build.

The program goes to scratch/tests/ of the checkout. Then run_tests.sh runs it, with its memory
and time limits, and the GoogleTest flags; for example, --gtest_filter selects tests and
--gtest_list_tests only lists them. RUST_LIB_PATH names the Rust library; without it, the script
takes the one Rust library in target/release/ of this checkout or of the main checkout, when there
is one.

With COVERAGE_DATA set, it uses the build of build_coverage.sh instead, and run_tests.sh writes
the coverage data of the run into the directory COVERAGE_DATA (see README.md). Coverage runs with
the same C executable wait for each other.

It takes no lock and writes nothing into the build. It needs a built unit-test build (the
libraries of the link command exist only after a build). A compile or link error prints the
compiler or linker messages; then the exit status is non-zero and no test runs. Otherwise the
exit status is that of run_tests.sh.
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import glob

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = 'verification_tests'
COVERAGE = bool(os.environ.get('COVERAGE_DATA'))
NOT_BUILT = f"The main agent builds it with verify_env/{'build_coverage.sh' if COVERAGE else 'build.sh'}."


def main_verify_env():
    """The verify_env/ of the main checkout of the workspace (see shared_build.sh)."""
    common = subprocess.run(['git', '-C', HERE, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                            capture_output=True, text=True)
    main = os.path.join(os.path.dirname(common.stdout.strip()), 'verify_env')
    if common.returncode == 0 and os.path.isfile(os.path.join(main, 'CMakeLists.txt')):
        return main
    return HERE


def compile_command(db, test, obj):
    """The compile command of verification_tests.cc (all test files share it), for TEST into OBJ,
    without its dependency files, and with this verify_env/ as the include path of the tests."""
    entry = next((e for e in json.load(open(db)) if os.path.basename(e['file']) == TARGET + '.cc'), None)
    if entry is None:
        sys.exit(f'{db} has no compile command of {TARGET}.cc')
    args = entry.get('arguments') or shlex.split(entry['command'])
    test_dir = os.path.dirname(entry['file'])
    cmd, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in ('-o', '-MF', '-MT', '-MQ'):
            skip = True
        elif arg in ('-c', '-MD', '-MMD', entry['file']):
            pass
        elif arg == '-I' + test_dir:
            cmd.append('-I' + HERE)
        else:
            cmd.append(arg)
    if os.path.basename(cmd[0]) == 'ccache':
        cmd.pop(0)
    return cmd + ['-c', test, '-o', obj], entry['directory']


def link_line(build):
    """The command that links the test binary, as a list of arguments (run in BUILD)."""
    if os.path.isfile(os.path.join(build, 'build.ninja')):
        ninja = 'ninja'
        cache = os.path.join(build, 'CMakeCache.txt')
        for line in open(cache) if os.path.isfile(cache) else []:
            if line.startswith('CMAKE_MAKE_PROGRAM:'):
                ninja = line.split('=', 1)[1].strip()
        out = subprocess.run([ninja, '-C', build, '-t', 'commands', TARGET], capture_output=True, text=True)
        if out.returncode != 0 or not out.stdout.strip():
            sys.exit(f'Cannot read the link command of {TARGET} from {build}:\n{out.stderr}')
        text = out.stdout.strip().splitlines()[-1]
    else:
        path = os.path.join(build, 'CMakeFiles', TARGET + '.dir', 'link.txt')
        if not os.path.isfile(path):
            sys.exit(f'The unit-test build has no link command of {TARGET}: {path} does not exist.\n'
                     + NOT_BUILT)
        text = open(path).read().strip().splitlines()[0]
    # The link is the part of the command that writes the test binary; CMake joins the steps
    # before and after it (pre-link, post-build) with "&&".
    for part in text.split(' && '):
        args = shlex.split(part)
        if '-o' in args and os.path.basename(args[args.index('-o') + 1]) == TARGET:
            return args
    sys.exit(f'No link of {TARGET} in: {text}')


def rust_library():
    """RUST_LIB_PATH, or the one Rust library in target/release/ of this checkout or of the main
    checkout, or None."""
    if os.environ.get('RUST_LIB_PATH'):
        return os.environ['RUST_LIB_PATH']
    for checkout in (os.path.dirname(HERE), os.path.dirname(main_verify_env())):
        found = glob.glob(os.path.join(checkout, 'target', 'release', 'lib*.so'))
        if len(found) == 1:
            return found[0]
    return None


def main():
    if len(sys.argv) < 2 or not os.path.isfile(sys.argv[1]):
        sys.exit(f'Usage: {sys.argv[0]} TEST_FILE [GoogleTest flags]')
    test = os.path.realpath(sys.argv[1])
    build = os.path.join(main_verify_env(), 'build-coverage-shared' if COVERAGE else 'build-test-shared')
    db = os.path.join(build, 'compile_commands.json')
    if not os.path.isfile(db):
        sys.exit(f'The unit-test build is not configured: {db} does not exist.\n' + NOT_BUILT)
    link = link_line(build)
    missing = [arg for arg in link if arg.endswith(('.a', '.so')) and not arg.startswith('-')
               and not os.path.exists(os.path.join(build, arg))]
    if missing:
        sys.exit(f'The unit-test build is not built: {len(missing)} libraries of the link command, for '
                 f'example {missing[0]}, do not exist in {build}.\n' + NOT_BUILT)
    rust = rust_library()
    out_dir = os.path.join(os.path.dirname(HERE), 'scratch', 'tests')
    os.makedirs(out_dir, exist_ok=True)
    program = os.path.join(out_dir, os.path.splitext(os.path.basename(test))[0])
    objects = os.path.join('CMakeFiles', TARGET + '.dir') + os.sep
    with tempfile.TemporaryDirectory(prefix='test_file.') as tmp:
        obj = os.path.join(tmp, 'test.o')
        cmd, cwd = compile_command(db, test, obj)
        result = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode != 0:
            sys.stderr.write(result.stdout)
            sys.exit(result.returncode)
        # The link command of the test binary, with this object in place of the objects of the
        # test files, and the program in scratch/tests/.
        args, out = [], link.index('-o') + 1
        for i, arg in enumerate(link):
            if i == out:
                args.append(program)
            elif '--dependency-file' in arg:
                # The linker would write its dependency file into the build: leave it out.
                if args and args[-1] == '-Xlinker':
                    args.pop()
            elif arg.endswith('.o') and arg.startswith(objects):
                if obj not in args:
                    args.append(obj)
            else:
                args.append(arg)
        if obj not in args:
            args.insert(args.index(program) - 1, obj)
        result = subprocess.run(args, cwd=build, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode != 0:
            sys.stderr.write(result.stdout)
            sys.exit(result.returncode)
    env = dict(os.environ, TEST_BINARY=program)
    if rust:
        env['RUST_LIB_PATH'] = os.path.abspath(rust)
    sys.exit(subprocess.run([os.path.join(HERE, 'run_tests.sh')] + sys.argv[2:], env=env).returncode)

if __name__ == '__main__':
    main()
