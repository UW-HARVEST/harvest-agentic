"""The FuzzTest source with a configurable number of iterations.

FuzzTest has the number of iterations of its unit-test mode (10,000) in the source. The tool
gets the version that a run's verify_env/CMakeLists.txt names and applies
fuzztest-iterations.patch to it, so that the environment variable COVERAGE_FUZZ_ITERATIONS
gives the number. CMake then uses this source in place of a download
(FETCHCONTENT_SOURCE_DIR_FUZZTEST); no file of the run changes.

There is no silent way back to 10,000: a patch that does not apply, a test binary without
the patched code, and a missing variable are errors."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from cbuild import fresh_dir, run_logged

ITERATIONS = "COVERAGE_FUZZ_ITERATIONS"
PATCH = Path(__file__).resolve().parent / "fuzztest-iterations.patch"


def version(cmake_lists: Path) -> tuple:
    """(Git URL, tag) of the FuzzTest that the CMake project fetches."""
    text = re.sub(r"#.*", "", cmake_lists.read_text())
    declared = re.search(r"FetchContent_Declare\s*\(\s*fuzztest\s([^)]*)\)", text, re.I)
    fields = dict(re.findall(r"(GIT_REPOSITORY|GIT_TAG)\s+(\S+)", declared.group(1))) \
        if declared else {}
    if len(fields) != 2:
        raise RuntimeError("%s does not name a FuzzTest Git repository and tag" % cmake_lists)
    return fields["GIT_REPOSITORY"], fields["GIT_TAG"]


def patched(cmake_lists: Path, cache: Path) -> Path:
    """The directory of the patched source for the version that the CMake project names."""
    url, tag = version(cmake_lists)
    source = cache / re.sub(r"[^\w.-]", "_", tag)
    key = hashlib.sha256(url.encode() + tag.encode() + PATCH.read_bytes()).hexdigest()
    fresh_dir(source, key)
    done = source / ".coverage_patched"
    if not done.exists():
        log = cache / "fuzztest.log"
        git = ["git", "-C", source]
        run_logged(["git", "init", "-q", source], log)
        run_logged(git + ["fetch", "--depth", "1", url, tag], log)
        run_logged(git + ["checkout", "-q", "--force", "FETCH_HEAD"], log)
        run_logged(git + ["apply", PATCH], log)
        done.touch()
    return source


def check_binary(binary: Path) -> None:
    if ITERATIONS.encode() not in binary.read_bytes():
        raise RuntimeError("%s was not built with the patched FuzzTest" % binary)
