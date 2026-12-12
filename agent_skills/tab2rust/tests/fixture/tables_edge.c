/* Variables whose debug information is not complete, and other edge cases. */
#include <stddef.h>

/* a variable of size 0: it has no bytes to read */
struct fx_empty {};
static struct fx_empty fx_nothing;

/* An array with an earlier declaration without a length: the debug information has no length. The ELF
   symbol has the size. */
static const char fwd_doc[];
const char *fx_fwd(void) { return fwd_doc; }
static const char fwd_doc[] = "declared first, defined later";

/* a flexible array member with an initializer: the debug information has no length for it */
struct fx_flex { int n; unsigned char data[]; };
static const struct fx_flex fx_flex_one = { 3, { 7, 8, 9 } };

/* a struct that is only the type of a pointer target: the output has no fields for it */
struct fx_opaque;
static const struct fx_op_row { const char *name; const struct fx_opaque *impl; } opaque_tab[2] = { { "a", NULL }, { "b", NULL } };

/* A pointer to the first field of a struct. The field has the size of the struct, but it is not the struct. */
struct fx_node { struct fx_node *next; };
struct fx_head { struct fx_node n; };
static struct fx_head fx_list = { { NULL } };
static struct fx_node *const fx_first[1] = { &fx_list.n };

/* #define lines inside an initializer: code after the table uses one of the macros */
static const unsigned char def_tab[32] = {
#define FX_DEF_FIRST 0
  1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
#define FX_DEF_SECOND 16
  17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32
};

int fx_edge(int i)
{
  return (int)sizeof(fx_nothing) + fx_fwd()[0] + fx_flex_one.data[i % 3] + (opaque_tab[i & 1].impl != NULL)
       + (fx_first[0]->next != NULL) + def_tab[FX_DEF_SECOND + (i & 15)];
}
