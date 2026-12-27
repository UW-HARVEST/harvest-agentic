"""Compares what a C program exports with what its Rust translation exports. See README.md."""
from __future__ import annotations

from objects import Object, Value


class NotCompared(Exception):
    """The tool cannot read a signature."""


def compare(c: Object, rust: Object) -> dict:
    """The part of the result that depends on the two files: counts, exceptions, signatures_not_compared."""
    exceptions, not_compared = [], []
    counts = dict.fromkeys(("exported_symbols", "missing_symbols", "functions", "signatures_compared",
                            "different_signatures", "signatures_not_compared", "functions_without_debug_information",
                            "variables", "different_variable_sizes", "writable_variables", "read_only_variables"), 0)

    def different(count: str, prop: str, name: str, what: str) -> None:
        counts[count] += 1
        exceptions.append({"property": prop, "name": name, "difference": what})

    for name, e in sorted(c.exports.items()):
        r = rust.exports.get(name)
        counts["exported_symbols"] += 1
        counts["functions" if e.function else "variables"] += 1
        counts["writable_variables"] += e.writable and not e.function
        if not r:
            different("missing_symbols", "missing symbol", name, "not exported by the translation")
        elif e.function:
            counts["functions_without_debug_information"] += not (c.function(name) and rust.function(name))
            try:
                found = compare_signatures(c, rust, name)
            except NotCompared as why:
                counts["signatures_not_compared"] += 1
                not_compared.append({"name": name, "why": str(why)})
                continue
            counts["signatures_compared"] += 1
            if found:
                different("different_signatures", "signature", name, "; ".join(found))
        else:
            if r.size != e.size:
                different("different_variable_sizes", "variable size", name, f"C {e.size} bytes, Rust {r.size} bytes")
            if e.writable and not r.writable:
                different("read_only_variables", "read-only variable", name, "writable in C, read-only in Rust")
    return {"counts": counts, "exceptions": sorted(exceptions, key=lambda x: (x["property"], x["name"])),
            "signatures_not_compared": not_compared}


def compare_signatures(c: Object, rust: Object, name: str) -> list:
    """The differences between the C and the Rust signature of an exported function."""
    if not c.function(name):
        raise NotCompared("no debug information in C")
    cs, die = c.signature(c.function(name)), rust.function(name)
    fixed, calls = rust.variadic_entry(rust.exports[name]) if cs.variadic else (None, set())
    in_assembly = die is None
    if in_assembly and fixed is not None and len(calls) == 1:
        # The assembly makes a va_list and calls a Rust function with the fixed parameters and this va_list.
        die = next(iter(rust.code.get(calls.pop(), [])), None)
    if die is None:
        raise NotCompared("no debug information in Rust")
    rs, found = rust.signature(die), []
    parameters = rs.parameters
    if cs.variadic:
        integers = sum(c.value(t).kind in ("int", "pointer") for t in cs.parameters)
        if fixed is None:
            found.append("variadic in C, not variadic in Rust")
        elif fixed != integers:
            found.append(f"before the variable arguments: C {integers} integer parameters, Rust {fixed}")
        if rs.va_list or in_assembly:
            parameters = parameters[:-1]
    if len(cs.parameters) == len(parameters):
        for i, (a, b) in enumerate(zip(cs.parameters, parameters), 1):
            found += compare_values(c, rust, f"parameter {i}", a, b)
    elif not found:
        found.append(f"C {len(cs.parameters)} parameters, Rust {len(parameters)}")
    # A C function that never returns can be `-> !` in Rust, which has no result type.
    if not (cs.noreturn and rs.result is None):
        found += compare_values(c, rust, "result", cs.result, rs.result)
    return found


def compare_values(c: Object, rust: Object, place: str, ct, rt) -> list:
    a, b = c.value(ct), rust.value(rt)
    if a.size != b.size or "struct" not in (a.kind, b.kind):
        return [] if same_value(a, b) else [f"{place}: C {a}, Rust {b}"]
    cf, rf = c.fields(ct), rust.fields(rt)
    if float_registers(cf, a.size) != float_registers(rf, a.size):
        return [f"{place}: a structure in other registers"]
    wrong = different_fields(cf, rf)
    return [f"{place}: a structure with other fields at the offsets {wrong}"] if wrong else []


def same_value(c: Value, rust: Value) -> bool:
    """The C caller and the Rust function use the same register or stack slot in the same way."""
    if c.size != rust.size:
        return False
    if {c.kind, rust.kind} == {"int", "pointer"}:
        return True
    if c.kind != rust.kind:
        return False
    if c.kind != "int" or c.size >= 4 or c.sign == rust.sign:
        return True
    return c.sign == "bool" or {c.sign, rust.sign} == {"bool", "unsigned"}  # a C bool is 0 or 1


def float_registers(fields: set, size: int) -> list:
    """For each 8 bytes of a structure that is passed by value: whether they are in a floating-point register.
    They are in one if they contain only floating-point fields. A structure of more than 16 bytes is in memory."""
    if size > 16:
        return []
    return [all(f.kind == "float" for f in fields if f.offset < start + 8 and start < f.offset + f.size)
            for start in range(0, size, 8)]


def different_fields(c: set, rust: set) -> list:
    """The offsets of the C fields that Rust does not have at the same place, in structures of the same size.
    Rust can keep a C field as raw storage (bytes, a union), and it can have other fields for a C union or for
    bit-fields."""
    wrong = []
    for f in c - rust:
        end = f.offset + f.size
        inside = [r for r in rust if r.offset < end and f.offset < r.offset + r.size]
        raw = [min(end, r.offset + r.size) - max(f.offset, r.offset) for r in inside
               if r.kind == "union" or r.kind == "int" and r.size == 1]
        if f.kind not in ("union", "bits") and (len(raw) < len(inside) or sum(raw) != f.size):
            wrong.append(f.offset)
    return sorted(wrong)
