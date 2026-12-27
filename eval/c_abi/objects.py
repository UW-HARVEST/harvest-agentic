"""What an ELF file exports, and the types of it: the symbol tables and the DWARF debug information."""
from __future__ import annotations

import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from elftools.elf.elffile import ELFFile

# The rule for exported symbols is that of harvest-bench (runner/src/exports.rs).
RUNTIME_SYMBOLS = {
    "_start", "main", "_init", "_fini", "__bss_start", "_edata", "_end", "__data_start", "data_start",
    "_IO_stdin_used", "__libc_csu_init", "__libc_csu_fini"}
QUALIFIERS = {"DW_TAG_typedef", "DW_TAG_const_type", "DW_TAG_volatile_type", "DW_TAG_restrict_type",
              "DW_TAG_atomic_type"}
FLOATS = {3, 4}  # DW_ATE_complex_float, DW_ATE_float
AGGREGATES = {"DW_TAG_structure_type", "DW_TAG_union_type"}


@dataclass(frozen=True)
class Export:
    name: str
    function: bool
    indirect: bool  # an ifunc: the address is that of the function that selects the implementation
    address: int
    size: int
    writable: bool


@dataclass(frozen=True)
class Field:
    """A field of a structure. The fields of nested structures and arrays are fields of the outer structure."""
    offset: int
    kind: str  # int (also a pointer), float, union, bits (the bytes of a bit-field)
    size: int


@dataclass(frozen=True)
class Value:
    """A parameter or a result."""
    kind: str  # int, float, pointer, struct, void
    size: int
    sign: str = ""  # int: signed, unsigned, bool

    def __str__(self) -> str:
        return "void" if self.kind == "void" else f"{self.sign} {self.kind}".strip() + f" of {self.size} bytes"


@dataclass
class Signature:
    parameters: list
    result: object
    variadic: bool  # C: "..."
    va_list: bool   # Rust: the last parameter is a VaList, which "..." also gives
    noreturn: bool


def attr(die, name: str):
    a = die.attributes.get("DW_AT_" + name)
    if a is None:
        return None
    return a.value.decode(errors="replace") if isinstance(a.value, bytes) else a.value


def children(die, tag: str) -> list:
    return [c for c in die.iter_children() if c.tag == "DW_TAG_" + tag]


class Object:
    def __init__(self, path: Path):
        self.path = path
        self.file = open(path, "rb")
        self.elf = ELFFile(self.file)
        if self.elf["e_machine"] != "EM_X86_64":
            raise ValueError(f"{path}: only x86-64 is supported")
        if not self.elf.has_dwarf_info():
            raise ValueError(f"{path}: no debug information")
        self.dwarf = self.elf.get_dwarf_info()
        self.exports = {e.name: e for e in self._read_exports()}
        self.code = defaultdict(list)  # address: the functions there, also those that are not exported
        self._indirect = {}
        self._read_functions()

    # Symbols

    def _read_exports(self):
        nm = subprocess.run(["nm", "-D", "--defined-only", "--with-symbol-versions", str(self.path)],
                            check=True, stdout=subprocess.PIPE, text=True).stdout
        names = set()
        for _, kind, symbol in (line.split() for line in nm.splitlines()):
            name, _, version = symbol.partition("@")
            if kind != "A" and not version.lstrip("@").startswith("GLIBC_") and name not in RUNTIME_SYMBOLS:
                names.add(name)
        sections = list(self.elf.iter_sections())
        relro = [(s["p_vaddr"], s["p_vaddr"] + s["p_memsz"]) for s in self.elf.iter_segments()
                 if s["p_type"] == "PT_GNU_RELRO"]  # read-only after the start of the program
        for s in self.elf.get_section_by_name(".dynsym").iter_symbols():
            if s.name not in names or s["st_shndx"] in ("SHN_UNDEF", "SHN_ABS"):
                continue
            section, address = sections[s["st_shndx"]], s["st_value"]
            writable = bool(section["sh_flags"] & 1) and not any(a <= address < b for a, b in relro)
            yield Export(s.name, bool(section["sh_flags"] & 4), s["st_info"]["type"] == "STT_LOOS", address,
                         s["st_size"], writable)

    def _read_functions(self) -> None:
        indirect = {e.name for e in self.exports.values() if e.indirect}
        stack = [cu.get_top_DIE() for cu in self.dwarf.iter_CUs()]
        while stack:
            for die in stack.pop().iter_children():
                if die.tag == "DW_TAG_namespace":
                    stack.append(die)
                elif die.tag == "DW_TAG_subprogram":
                    if "DW_AT_low_pc" in die.attributes:
                        self.code[attr(die, "low_pc")].append(die)
                    if self.linkage_name(die) in indirect and children(die, "formal_parameter"):
                        self._indirect[self.linkage_name(die)] = die

    def function(self, name: str):
        """The debug information of an exported function, or None."""
        e = self.exports[name]
        if e.indirect:  # The code at this address is another function. A declaration has the parameters.
            return self._indirect.get(name)
        found = self.code.get(e.address, [])
        return next((d for d in found if self.linkage_name(d) == name), found[0] if found else None)

    def origin(self, die):
        for a in ("DW_AT_specification", "DW_AT_abstract_origin"):
            if a in die.attributes:
                return die.get_DIE_from_attribute(a)
        return die

    def linkage_name(self, die) -> str | None:
        for d in (die, self.origin(die)):
            name = attr(d, "linkage_name") or attr(d, "name")
            if name:
                return name
        return None

    # Types

    def target(self, die):
        """The type of a parameter, a variable, a member, a pointer, an array, ..."""
        return die.get_DIE_from_attribute("DW_AT_type") if "DW_AT_type" in die.attributes else None

    def plain(self, t):
        """The type without typedefs and qualifiers."""
        while t is not None and t.tag in QUALIFIERS:
            t = self.target(t)
        return t

    def size(self, t) -> int:
        t = self.plain(t)
        if t is None:
            return 0
        if t.tag == "DW_TAG_array_type":
            return self.items(t) * self.size(self.target(t))
        return attr(t, "byte_size") or (8 if t.tag == "DW_TAG_pointer_type" else 0)

    def items(self, array) -> int:
        n = 1
        for c in children(array, "subrange_type"):
            count, last = attr(c, "count"), attr(c, "upper_bound")
            if isinstance(count, int):
                n *= count
            else:
                n *= last + 1 if isinstance(last, int) and last < 2**40 else 0
        return n

    def members(self, t) -> list:
        """[(offset, name, type)] of a structure, a union or a Rust enum, without bit-fields."""
        found = children(t, "member")
        for part in children(t, "variant_part"):  # Option<...>: the fields of the payload
            found += [m for v in children(part, "variant") for m in children(v, "member")]
        return [(attr(m, "data_member_location") or 0, attr(m, "name"), self.target(m)) for m in found
                if "DW_AT_bit_size" not in m.attributes]

    def fields(self, t) -> set:
        t = self.plain(t)
        size = self.size(t)
        if not size:
            return set()
        if t.tag == "DW_TAG_array_type":
            item = self.size(self.target(t))
            return {Field(start + f.offset, f.kind, f.size)
                    for start in range(0, size, item) for f in self.fields(self.target(t))}
        if t.tag == "DW_TAG_union_type":
            inner = self.maybe_uninit(t)
            return self.fields(inner) if inner is not None else {Field(0, "union", size)}
        if t.tag == "DW_TAG_structure_type":
            bits = [(attr(m, "data_bit_offset") or 0, attr(m, "bit_size")) for m in children(t, "member")
                    if "DW_AT_bit_size" in m.attributes]
            return {Field(first // 8, "bits", (first % 8 + n + 7) // 8) for first, n in bits} | {
                Field(offset + f.offset, f.kind, f.size) for offset, _, m in self.members(t) for f in self.fields(m)}
        is_float = t.tag == "DW_TAG_base_type" and attr(t, "encoding") in FLOATS
        return {Field(0, "float" if is_float else "int", size)}

    def maybe_uninit(self, t):
        """MaybeUninit<T> of Rust is a union of () and T: the type T."""
        if t.tag == "DW_TAG_union_type" and (attr(t, "name") or "").startswith("MaybeUninit<"):
            return next((m for _, name, m in self.members(t) if name == "value"), None)
        return None

    def unwrap(self, t):
        """The type inside a structure that has only this one field, for example Option<NonNull<T>>, Cell<T>,
        a newtype, and MaybeUninit<T>."""
        t = self.plain(t)
        while t is not None and t.tag in AGGREGATES:
            inner = self.maybe_uninit(t)
            if inner is None:
                inside = [m for _, _, m in self.members(t) if self.fields(m)]
                if t.tag == "DW_TAG_union_type" or len(inside) != 1 or self.size(inside[0]) != self.size(t):
                    return t
                inner = inside[0]
            t = self.plain(inner)
        return t

    # Functions

    def is_va_list(self, plain) -> bool:
        return plain is not None and (attr(plain, "name") or "").startswith("VaList")

    def value(self, t) -> Value:
        t = self.unwrap(t)
        size = self.size(t)
        if t is None or not size:
            return Value("void", 0)
        if t.tag == "DW_TAG_pointer_type":
            return Value("pointer", size)
        if self.is_va_list(t):  # C passes a va_list, which is an array, as a pointer. Rust does the same.
            return Value("pointer", 8)
        if t.tag == "DW_TAG_base_type":
            encoding = attr(t, "encoding")
            if encoding in FLOATS:
                return Value("float", size)
            return Value("int", size, {2: "bool", 7: "unsigned", 8: "unsigned", 16: "unsigned"}.get(encoding, "signed"))
        if t.tag == "DW_TAG_enumeration_type":
            base = self.target(t)
            return Value("int", size, self.value(base).sign if base is not None else "unsigned")
        return Value("struct", size)

    def signature(self, function) -> Signature:
        origin = self.origin(function)
        source = function if children(function, "formal_parameter") else origin
        parameters = []
        for p in children(source, "formal_parameter"):
            parameters.append(self.target(p) if self.target(p) is not None else self.target(self.origin(p)))
        result = self.target(function)
        return Signature(parameters, result if result is not None else self.target(origin),
                         bool(children(source, "unspecified_parameters")),
                         bool(parameters) and self.is_va_list(self.plain(parameters[-1])),
                         "DW_AT_noreturn" in function.attributes or "DW_AT_noreturn" in origin.attributes)

    def variadic_entry(self, export: Export) -> tuple[int | None, set]:
        """(number of fixed integer and pointer parameters, addresses of the functions that it calls) from the
        machine code of a function; the number is None if the function is not variadic.

        A variadic function makes a va_list. Its first two members are 8 * (number of fixed integer and
        pointer parameters) and 48 + 16 * (number of fixed floating-point parameters), two adjacent 4-byte
        constants. The debug information cannot answer this: Rust describes the parameter of `f(...)` and of
        `f(ap: VaList)` in the same way, and functions written in assembly have no debug information."""
        code = subprocess.run(
            ["objdump", "-d", "--no-show-raw-insn", "-M", "intel", f"--start-address={export.address}",
             f"--stop-address={export.address + export.size}", str(self.path)],
            check=True, stdout=subprocess.PIPE, text=True).stdout
        stored = defaultdict(set)
        for m in re.finditer(r"mov +DWORD PTR \[(\w+)(?:([+-])(0x[0-9a-f]+))?\],(0x[0-9a-f]+)", code):
            stored[m[1], int((m[2] or "+") + (m[3] or "0"), 16)].add(int(m[4], 16))
        pairs = {(a, b) for (base, offset), values in stored.items() for a in values
                 for b in stored.get((base, offset + 4), ())}
        pairs |= {(int(m[1], 16) % 2**32, int(m[1], 16) >> 32)
                  for m in re.finditer(r"movabs \w+,(0x[0-9a-f]+)", code)}
        fixed = {a // 8 for a, b in pairs if a % 8 == 0 and a <= 48 and b % 16 == 0 and 48 <= b <= 176}
        calls = set()
        for m in re.finditer(r"\scall +([0-9a-f]+) <([^>+]+)", code):
            called = self.exports.get(m[2].removesuffix("@plt"))  # a library calls its own exports through the PLT
            calls.add(called.address if called and m[2].endswith("@plt") else int(m[1], 16))
        return (fixed.pop() if len(fixed) == 1 else None), calls
