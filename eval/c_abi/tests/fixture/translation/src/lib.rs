//! A translation of planted.c with known differences. The items with the name bad_... are different.
#![allow(non_upper_case_globals, dead_code, non_snake_case, static_mut_refs, improper_ctypes_definitions)]
use std::cell::Cell;
use std::ffi::{c_char, c_int, c_long, c_void, VaList};
use std::ptr::NonNull;

#[no_mangle] pub extern "C" fn bad_count(a: c_int) -> c_int { a }
#[no_mangle] pub extern "C" fn bad_narrow(n: c_int) -> c_int { n }
#[no_mangle] pub extern "C" fn bad_float_size(d: f32) -> f64 { d as f64 }
#[no_mangle] pub extern "C" fn bad_float_kind(d: c_long) -> c_int { d as c_int }
#[no_mangle] pub extern "C" fn bad_bool_parameter(b: c_int) { let _ = b; }
#[no_mangle] pub extern "C" fn bad_bool_result() -> c_int { 1 }
#[no_mangle] pub extern "C" fn bad_sign(v: u16) { let _ = v; }
#[no_mangle] pub extern "C" fn bad_no_result() {}
#[no_mangle] pub extern "C" fn bad_fixed(n: c_int, m: c_int) -> c_int { n + m }
#[no_mangle] pub unsafe extern "C" fn bad_va_list(n: c_int, mut ap: VaList<'_>) -> c_int { n + ap.next_arg::<c_int>() }

#[repr(C)] pub struct SmallRs { x: i16, y: c_int }
#[repr(C)] pub struct OrderRs { b: c_long, a: c_char }
#[repr(C)] pub struct PairRs { x: f64, y: i64 }
#[repr(C, align(4))] pub struct FloatsRs { x: [u8; 4], y: [u8; 4] }
#[no_mangle] pub extern "C" fn bad_struct_size(s: SmallRs) -> c_int { s.y }
#[no_mangle] pub extern "C" fn bad_struct_order(s: OrderRs) -> c_long { s.b }
#[no_mangle] pub extern "C" fn bad_struct_result() -> PairRs { PairRs { x: 1.0, y: 2 } }
#[no_mangle] pub extern "C" fn bad_struct_kind(s: PairRs) -> f64 { s.x }
#[no_mangle] pub extern "C" fn bad_struct_register(s: FloatsRs) -> f32 { f32::from_ne_bytes(s.x) }
#[no_mangle] pub extern "C" fn bad_struct_union(s: f64) -> *mut c_void { s as usize as *mut c_void }

#[no_mangle] pub static mut bad_table_size: [c_int; 2] = [0; 2];
#[no_mangle] pub static bad_read_only: [c_int; 4] = [1, 2, 3, 4];

#[no_mangle] pub extern "C" fn same_never_returns() -> ! { std::process::abort() }
#[no_mangle] pub extern "C" fn same_bool_signed() -> i8 { 1 }
#[no_mangle] pub extern "C" fn same_pointer_as_integer(p: usize) -> *mut c_void { p as *mut c_void }
#[no_mangle] pub unsafe extern "C" fn same_variadic(format: *const c_char, n: c_int, mut args: ...) -> c_int {
    *format as c_int + n + args.next_arg::<c_int>()
}
#[no_mangle] pub unsafe extern "C" fn same_va_list(format: *const c_char, mut ap: VaList<'_>) -> c_int {
    *format as c_int + ap.next_arg::<c_int>()
}
#[no_mangle] pub extern "C" fn same_callback(
    compare: Option<extern "C" fn(*const c_void, *const c_void) -> c_int>, n: usize,
) -> c_int { compare.is_some() as c_int + n as c_int }
#[no_mangle] pub extern "C" fn same_indirect(a: c_int, b: c_int) -> c_int { a - b }
#[no_mangle] pub extern "C" fn call_indirect() -> c_int { same_indirect(2, 1) }

/// A variadic function in assembly: it saves the registers, makes a va_list, and calls `$target`.
macro_rules! variadic {
    ($name:ident($($p:ident: $t:ty),*), $register:literal, $fixed:literal, $target:path) => {
        #[unsafe(naked)]
        #[no_mangle]
        pub unsafe extern "C" fn $name($(_: $t),*) -> c_int {
            core::arch::naked_asm!(
                "sub rsp, 216", "mov [rsp], rdi", "mov [rsp + 8], rsi", "mov [rsp + 16], rdx",
                "mov [rsp + 24], rcx", "mov [rsp + 32], r8", "mov [rsp + 40], r9",
                concat!("mov dword ptr [rsp + 176], 8*", $fixed), "mov dword ptr [rsp + 180], 48",
                "lea rax, [rsp + 224]", "mov [rsp + 184], rax", "mov [rsp + 192], rsp",
                concat!("lea ", $register, ", [rsp + 176]"), "call {f}", "add rsp, 216", "ret",
                f = sym $target)
        }
    };
}
#[unsafe(naked)] #[no_mangle] pub unsafe extern "C" fn assembly_not_variadic(_: c_int) -> c_int {
    core::arch::naked_asm!("mov eax, edi", "ret")
}
unsafe extern "C" fn assembly_target(a: *mut c_void, b: c_int, _ap: *mut c_void) -> c_int { if a.is_null() { 0 } else { b } }
unsafe extern "C" fn bad_assembly_target(n: c_int, _ap: *mut c_void) -> c_int { n }
variadic!(same_assembly(a: *mut c_void, b: c_int), "rdx", "2", assembly_target);
variadic!(bad_assembly_type(n: i16), "rsi", "1", bad_assembly_target);

#[repr(C)] pub struct Pair { x: Cell<f64>, y: f64 }
#[repr(C)] pub struct Order { a: c_char, b: *mut c_void }
#[repr(C)] pub struct Bits { bits: u32, c: c_int }
#[repr(C)] pub struct Text { n: c_int, text: [u8; 12] }
#[repr(C, align(8))] pub struct Bytes([u8; 16]);
#[repr(C)] pub struct Node { next: Option<NonNull<Node>>, value: Cell<c_int> }
#[no_mangle] pub extern "C" fn same_struct(a: Pair, b: Order, c: Bits, d: Text) -> f64 {
    a.y + b.a as f64 + c.c as f64 + d.n as f64
}
#[no_mangle] pub extern "C" fn same_struct_bytes(s: Bytes) -> Bytes { s }
#[no_mangle] pub extern "C" fn same_struct_union(a: u64, b: c_long) -> u64 { if b != 0 { a } else { 0 } }
#[repr(C)] pub struct Mixed { n: c_int, x: [u8; 4] }
#[no_mangle] pub extern "C" fn same_struct_register(s: Mixed) -> f32 { f32::from_ne_bytes(s.x) + s.n as f32 }
#[no_mangle] pub extern "C" fn same_optional_pointer(node: Option<&mut Node>) -> c_int {
    node.map_or(0, |n| n.value.get())
}

#[no_mangle] pub static mut same_table: [c_int; 4] = [1, 0, 0, 0];
#[no_mangle] pub static same_constant: [c_int; 2] = [1, 2];
#[repr(transparent)] pub struct List(Cell<*mut Node>);
unsafe impl Sync for List {}
#[no_mangle] pub static same_list: List = List(Cell::new(std::ptr::null_mut()));
