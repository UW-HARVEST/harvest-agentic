#include "planted.h"

#include <stdlib.h>

int bad_count(int a, int b) { return a + b; }
int bad_narrow(long n) { return (int)n; }
double bad_float_size(double d) { return d; }
int bad_float_kind(double d) { return (int)d; }
void bad_bool_parameter(bool b) { (void)b; }
bool bad_bool_result(void) { return true; }
void bad_sign(int16_t v) { (void)v; }
void *bad_no_result(void) { return 0; }
int bad_fixed(int n, ...) { return n; }
int bad_va_list(int n, ...) { return n; }
int bad_assembly_type(short n, ...) { return n; }
int bad_struct_size(Small s) { return s.x; }
long bad_struct_order(Order s) { return s.b; }
Pair bad_struct_result(void) { return (Pair){1, 2}; }
double bad_struct_kind(Pair s) { return s.x; }
float bad_struct_register(Floats s) { return s.x; }
void *bad_struct_union(Union s) { return s.u.p; }
int bad_missing(void) { return 0; }
int bad_table_size[4], bad_read_only[4] = {1, 2, 3, 4};

_Noreturn int same_never_returns(void) { abort(); }
bool same_bool_signed(void) { return true; }
uintptr_t same_pointer_as_integer(void *p) { return (uintptr_t)p; }
int same_variadic(const char *format, int n, ...) { return format[0] + n; }
int same_assembly(void *a, int b, ...) { return a ? b : 0; }
int assembly_not_variadic(int a) { return a; }
int same_va_list(const char *format, va_list ap) { return format[0] + va_arg(ap, int); }
int same_callback(int (*compare)(const void *, const void *), size_t n) { return compare(0, 0) + (int)n; }
static int indirect_default(int a, int b) { return a - b; }
static void *select_indirect(void) { return (void *)indirect_default; }
int same_indirect(int a, int b) __attribute__((ifunc("select_indirect")));
double same_struct(Pair a, Order b, Bits c, Text d) { return a.x + b.b + c.c + d.n; }
Order same_struct_bytes(Order s) { return s; }
Union same_struct_union(Union a, Newtype b) { return b.n ? a : (Union){{0}}; }
float same_struct_register(Mixed s) { return s.x; }
int same_optional_pointer(Node *node) { return node ? node->value : 0; }
int same_table[4] = {1};
const int same_constant[2] = {1, 2};
Node *same_list;
