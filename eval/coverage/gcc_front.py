#!/usr/bin/env python3
"""A C compiler for projects whose CMake build accepts only GCC.

The coverage tool uses this program as CMAKE_C_COMPILER when a project refuses Clang. It is
GCC while CMake configures the project (COVERAGE_CC_CONFIGURE=1) and Clang while the project
is built, so the project's own checks stay as they are and nothing in its sources changes.

Three problems of such a build are handled here:

- `#include __FILE__`: with -fmacro-prefix-map=OLD=NEW, Clang includes the mapped path and
  GCC the real one. For a relative NEW, the front adds an include directory in which NEW
  leads to OLD.
- A file that Clang cannot compile is compiled with GCC, without coverage. Each one is
  recorded in COVERAGE_CC_DIR/gcc_files/, and the tool lists them in its results.
- A system header that is included inside a function body: Clang leaves its regions out of
  the coverage mapping but keeps its file number, and llvm-cov then rejects the whole
  executable ("truncated coverage data"). Such a file is compiled again with coverage of
  system headers. The tool ignores lines outside the program's source.

COVERAGE_CC_DIR is a directory of the build for the files that the front writes."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

GCC = "gcc"
CLANG = "clang"
COV = "llvm-cov-21"


def without_coverage(args: list) -> list:
    out, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg == "-mllvm":
            skip = True
        elif not arg.startswith(("-fprofile-instr-generate", "-fcoverage-mapping",
                                 "-fprofile-continuous")):
            out.append(arg)
    return out


def mapped_include_dirs(args: list, state: Path) -> list:
    """Options that make the relative targets of -fmacro-prefix-map includable."""
    out = []
    for arg in args:
        if not arg.startswith("-fmacro-prefix-map="):
            continue
        old, _, new = arg.split("=", 1)[1].partition("=")
        parts = [p for p in new.split("/") if p]
        ups = 0
        while ups < len(parts) and parts[ups] == "..":
            ups += 1
        if new.startswith("/") or not ups or not parts[ups:] or not os.path.isdir(old):
            continue
        # <root>/d/d/../../src is <root>/src, a link to OLD.
        root = state / "prefix-map" / hashlib.sha256(arg.encode()).hexdigest()[:16]
        include = root.joinpath(*["d"] * ups)
        include.mkdir(parents=True, exist_ok=True)
        link = root.joinpath(*parts[ups:])
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            link.symlink_to(os.path.abspath(old))
        except FileExistsError:
            pass
        out += ["-idirafter", str(include)]
    return out


def broken_mapping(args: list) -> bool:
    """Whether llvm-cov cannot read the coverage mapping of the object that was compiled."""
    if "-fcoverage-mapping" not in args or "-o" not in args:
        return False
    run = subprocess.run([COV, "export", "-format=lcov", "-skip-functions", "-empty-profile",
                          args[args.index("-o") + 1]],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return run.returncode != 0 and b"truncated coverage data" in run.stderr


def main() -> int:
    args = sys.argv[1:]
    if os.environ.get("COVERAGE_CC_CONFIGURE") == "1":
        os.execvp(GCC, [GCC] + without_coverage(args))
    state = Path(os.environ["COVERAGE_CC_DIR"])
    sources = [a for a in args if a.endswith(".c")]
    if "-c" not in args or len(sources) != 1:
        os.execvp(CLANG, [CLANG] + args)
    command = [CLANG] + args + mapped_include_dirs(args, state)
    clang = subprocess.run(command, stderr=subprocess.PIPE)
    if clang.returncode == 0 and broken_mapping(args):
        clang = subprocess.run(command + ["-mllvm", "-system-headers-coverage"],
                               stderr=subprocess.PIPE)
    source = os.path.realpath(sources[0])
    record = state / "gcc_files" / (hashlib.sha256(source.encode()).hexdigest()[:16] + ".json")
    if clang.returncode == 0:
        sys.stderr.buffer.write(clang.stderr)
        record.unlink(missing_ok=True)
        return 0
    gcc = subprocess.run([GCC] + without_coverage(args), stderr=subprocess.PIPE)
    if gcc.returncode != 0:
        sys.stderr.buffer.write(clang.stderr + gcc.stderr)
        return clang.returncode
    errors = [line[line.index("error:"):]
              for line in clang.stderr.decode(errors="replace").splitlines() if "error:" in line]
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"source": source, "clang_error": errors[0] if errors else ""}))
    sys.stderr.write("gcc_front: %s: Clang failed; compiled with GCC, without coverage\n" % source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
