"""The C code lines of a source tree, line by line, as cloc counts them.

cloc decides what is counted. It reports the counted files and their code lines, and with
--strip-comments it writes the code lines of each file. This module only finds the line numbers of
these code lines: it repeats cloc's comment removal with positions, and compares the result with
cloc's text. A difference is an error, so the line numbers always agree with cloc's count.
"""
from __future__ import annotations

import bisect
import hashlib
import itertools
import json
import re
import subprocess
from pathlib import Path

# The selection of harvest-bench for "c_code_lines" in manifest.json. The time limit only prevents
# that cloc drops a file on a busy machine.
CLOC = ["cloc", "--quiet", "--json", "--by-file", "--include-lang=C,C/C++ Header", "--exclude-dir=doc",
        "--timeout=600"]
STRIPPED = "cloc-code"  # the extension of the files that --strip-comments writes
SPACE = " \t\n\r\f\v"
# A comment as cloc removes it. cloc does not look at string literals here.
COMMENT = re.compile(r"//[^\n]*\n|/\*.*?\*/", re.S)


class CodeLinesError(Exception):
    pass


class CodeLines:
    """lines(file): the numbers of the code lines of one file, given relative to the source tree."""

    def __init__(self, tree: Path):
        """tree: a private copy of the source tree. cloc writes files into it."""
        self.tree = tree
        cmd = CLOC + ["--strip-comments=" + STRIPPED, "--original-dir", str(tree)]
        p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            raise CodeLinesError(f"cloc failed on {tree}:\n{p.stdout[-2000:]}{p.stderr[-2000:]}")
        report = json.loads(p.stdout)
        self.version = "cloc " + report.pop("header")["cloc_version"]
        self.total = report.pop("SUM")["code"]
        self.by_file = {str(Path(f).relative_to(tree)): r["code"] for f, r in report.items()}
        # cloc counts one of several files with equal content. The others have the same code lines.
        self._counted = {_digest(tree / f): f for f in self.by_file}
        self._lines: dict[str, frozenset] = {}

    def counted_file(self, file: str) -> str | None:
        """The file that cloc counts for this file: itself, a file with equal content, or None."""
        if file in self.by_file:
            return file
        path = self.tree / file
        return self._counted.get(_digest(path)) if path.is_file() else None

    def lines(self, file: str) -> frozenset:
        """file: a file that cloc counts (see counted_file)."""
        if file not in self._lines:
            raw = _read(self.tree / file)
            found = code_lines(raw)
            expected = _read(self.tree / f"{file}.{STRIPPED}").removesuffix("\n").split("\n")
            if [t for _, t in found] != (expected if self.by_file[file] else []):
                raise CodeLinesError(f"{file}: the code lines are not those of cloc")
            numbers = frozenset(n for n, _ in found)
            if len(numbers) != self.by_file[file]:
                raise CodeLinesError(f"{file}: {len(numbers)} code lines, cloc counts {self.by_file[file]}")
            self._lines[file] = numbers
        return self._lines[file]


def code_lines(raw: str) -> list[tuple[int, str]]:
    """(line number, text without comments) of each line that cloc counts as code. A comment over
    several lines joins the code before and after it to one line, as in cloc. An empty line after a
    line that ends with a backslash is code, also as in cloc."""
    source = _without_blank(list(enumerate(raw.split("\n"), 1)))
    # cloc puts an empty line after each line that does not end with a backslash
    source = [(n, t + ("\n" if t.endswith("\\") else "\n\n")) for n, t in source]
    joined = "".join(t for _, t in source)
    starts = list(itertools.accumulate((len(t) for _, t in source), initial=0))

    def number(position: int) -> int:
        return source[min(bisect.bisect_right(starts, position), len(source)) - 1][0]

    # the text between the comments, cut into lines: [position of the first visible character, text]
    out = [[None, 0, ""]]
    done = 0
    for begin, end in [m.span() for m in COMMENT.finditer(joined)] + [(len(joined), len(joined))]:
        for k, part in enumerate(joined[done:begin].split("\n")):
            if k:
                out.append([None, done, ""])
            line = out[-1]
            if line[0] is None and part.strip(SPACE):
                line[0] = done + len(part) - len(part.lstrip(SPACE))
            line[2] += part
            done += len(part) + 1
        done = end
    while out and not out[-1][2]:
        out.pop()
    return _without_blank([(number(first if first is not None else at), text) for first, at, text in out])


def _without_blank(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return [(n, t) for k, (n, t) in enumerate(lines)
            if t.strip(SPACE) or (k and lines[k - 1][1].endswith("\\"))]


def _read(path: Path) -> str:
    # no newline translation: cloc keeps a carriage return
    with open(path, encoding="latin-1", newline="") as f:
        return f.read()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
