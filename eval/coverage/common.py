"""Shared types for the coverage evaluation tool."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class Artifacts:
    # The libraries are those for in-process tests (CBuild.test_lib): when the manifest
    # declares only an executable, the library of the same build that it links.
    c_lib: Optional[Path]      # instrumented C shared library
    c_bin: Optional[Path]      # instrumented C executable (Rust-named exe mapping below)
    plain_lib: Optional[Path]  # plain C shared library (stands in for the Rust library)
    plain_bin: Optional[Path]  # plain C executable (stands in for the Rust executable)
    lib_name: Optional[str]    # e.g. "lz4" (Rust cdylib is lib<lib_name>.so)
    bin_name: Optional[str]    # manifest program.bin.name, e.g. "lz4"
    env: dict                  # base environment for test processes (TZ, LC_ALL, ...)
    gcc_front: bool = False    # the C project refuses Clang (see gcc_front.py)


@dataclass
class TestResult:
    name: str
    status: str                # "pass" | "fail" | "skip" | "timeout" | "crash" | "build-error"
    seconds: float
    note: str = ""             # e.g. audit findings: Rust artifacts loaded, missing files
    kind: str = "plain"        # "plain" | "fuzz" (a FUZZ_TEST)


@dataclass
class Options:
    """How to run the tests of one test set."""
    fuzz_iterations: int
    timeout: int               # safety cap in seconds for one test process
    jobs: int
    filter: Optional[str]      # GoogleTest filter pattern, for a trial with a few tests


def matches(name: str, pattern: Optional[str]) -> bool:
    """Whether a GoogleTest filter pattern ('A*:B.*-C*') selects the name."""
    if not pattern:
        return True
    positive, _, negative = pattern.partition("-")

    def any_of(patterns: str) -> bool:
        return any(fnmatch.fnmatchcase(name, p.replace("[", "[[]"))
                   for p in patterns.split(":") if p)
    return any_of(positive or "*") and not any_of(negative)
