"""Shared types for the coverage evaluation tool."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class Artifacts:
    c_lib: Optional[Path]      # instrumented C shared library
    c_bin: Optional[Path]      # instrumented C executable (Rust-named exe mapping below)
    plain_lib: Optional[Path]  # plain C shared library (stands in for the Rust library)
    plain_bin: Optional[Path]  # plain C executable (stands in for the Rust executable)
    lib_name: Optional[str]    # e.g. "lz4" (Rust cdylib is lib<lib_name>.so)
    bin_name: Optional[str]    # manifest program.bin.name, e.g. "lz4"
    env: dict                  # base environment for test processes (TZ, LC_ALL, ...)


@dataclass
class TestResult:
    name: str
    status: str                # "pass" | "fail" | "skip" | "timeout" | "crash" | "build-error"
    seconds: float
    note: str = ""             # e.g. audit findings: Rust artifacts loaded, missing files
