/* The public header. Names that start with bad_ or Bad are different in src/lib.rs. */
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Different signatures */
int bad_count(int a, int b);
int bad_narrow(long n);
double bad_float_size(double d);
int bad_float_kind(double d);
void bad_bool_parameter(bool b);
bool bad_bool_result(void);
void bad_sign(int16_t v);
void *bad_no_result(void);
int bad_fixed(int n, ...);
int bad_va_list(int n, ...);
int bad_assembly_type(short n, ...);

/* Different structures that are passed by value */
typedef struct { short x, y; } Small;
typedef struct { char a; long b; } Order;
typedef struct { double x, y; } Pair;
typedef struct { float x, y; } Floats;
typedef struct { union { long n; void *p; } u; } Union;
int bad_struct_size(Small s);
long bad_struct_order(Order s);
Pair bad_struct_result(void);
double bad_struct_kind(Pair s);
float bad_struct_register(Floats s); /* the fields are at the same place, but in an integer register */
void *bad_struct_union(Union s);

/* Different variables */
extern int bad_table_size[4];
extern int bad_read_only[4];

/* All the rest is the same. */
_Noreturn int same_never_returns(void);
bool same_bool_signed(void);
uintptr_t same_pointer_as_integer(void *p);
int same_variadic(const char *format, int n, ...);
int same_assembly(void *a, int b, ...);
int assembly_not_variadic(int a); /* the tool cannot compare it */
int same_va_list(const char *format, va_list ap);
int same_callback(int (*compare)(const void *, const void *), size_t n);
int same_indirect(int a, int b);
int call_indirect(void);

typedef struct { unsigned a : 3, b : 5; int c; } Bits;
typedef struct { int n; char text[12]; } Text;
typedef struct { long n; } Newtype;
typedef struct { int n; float x; } Mixed; /* an integer register for both fields */
typedef struct Node { struct Node *next; int value; } Node;
double same_struct(Pair a, Order b, Bits c, Text d);
Order same_struct_bytes(Order s);
Union same_struct_union(Union a, Newtype b);
float same_struct_register(Mixed s);
int same_optional_pointer(Node *node);

extern int same_table[4];
extern const int same_constant[2];
extern Node *same_list;
