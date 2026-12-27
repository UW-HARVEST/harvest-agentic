"""The tables that tab2rust wrote into a Rust translation, found by their source comments.

tab2rust writes one comment line before each table:

    // BIG5_CAN_BE_TRAIL_TABLE: C `const char [256]` at big5.c:220, 256 values.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

COMMENT = re.compile(r"^[ \t]*// (\S.*?): C `(.*)` at (\S+?):(\d+), (\d+) values\.[ \t]*$", re.M)
# The same start, but not the complete form. A person or an agent wrote or changed it.
SIMILAR = re.compile(r"^[ \t]*//[/!]?[ \t]*(\S+): C `[^`]*` at \S+?:\d+.*$", re.M)
# The Rust item after the comment: attributes and other comments, then "pub static NAME: TYPE =".
ITEM = re.compile(r"(?:[ \t]*(?://.*|#!?\[.*\])?\n)*[ \t]*(?:pub(?:\([^)]*\))?\s+)?(?:static|const)\s+(?:mut\s+)?"
                  r"\w[\w#]*\s*:\s*([^=]+?)\s*=\s*")
NUMBERS = re.compile(r"\[+(?:core::ffi::)?(?:[iu](?:8|16|32|64|128|size)|f32|f64|c_\w+)((?:;\s*\d+\s*\])+)")
NUMBER_LIST = re.compile(r"\[[^;\"]*\]\s*;")  # no byte strings


def read(run: Path) -> tuple[list[dict], list[dict]]:
    """(tables, similar) of the translation in the program directory run.

    tables: one entry for each comment of tab2rust. "compiled" tells if the file is part of the
    translation (.harvest/source_files.tsv). "item" compares the Rust item with the comment:
    equal, different (the number of elements), not checked (not a plain array of numbers), or
    missing (no static or const follows the comment).
    similar: the comments that name a C position in almost the same form."""
    listed = (run / ".harvest" / "source_files.tsv").read_text().splitlines()[1:]
    compiled = {line.split("\t")[0] for line in listed}
    files = compiled | {str(p.relative_to(run)) for p in (run / "src").rglob("*.rs")}
    tables, similar = [], []
    for file in sorted(files):
        text = (run / file).read_text(errors="replace")
        starts = set()
        for m in COMMENT.finditer(text):
            starts.add(m.start())
            tables.append(dict(rust_file=file, rust_line=text.count("\n", 0, m.start()) + 1, key=m[1], c_type=m[2],
                               c_file=m[3], c_line=int(m[4]), values=int(m[5]), compiled=file in compiled,
                               item=_item(text, m.end() + 1, int(m[5]))))
        similar += [dict(rust_file=file, rust_line=text.count("\n", 0, m.start()) + 1, text=m[0].strip())
                    for m in SIMILAR.finditer(text) if m.start() not in starts]
    return tables, similar


def _item(text: str, position: int, values: int) -> str:
    m = ITEM.match(text, position)
    if not m:
        return "missing"
    numbers = NUMBERS.fullmatch(m[1])
    body = NUMBER_LIST.match(text, m.end())
    if not numbers or not body:
        return "not checked"
    declared = math.prod(int(n) for n in re.findall(r"\d+", numbers[1]))
    written = len(re.findall(r"[^\s,\[\];]+", re.sub(r"//.*", "", body[0])))
    return "equal" if declared == written == values else "different"
