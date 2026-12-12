/* tab2rust regression fixture, second unit: one case of each class of tool error that it must handle.
   tables_unit2.c defines the variables of other files (fx_hidden_val, fx_tls_val, pts). */
#include <stddef.h>
#include <stdint.h>

/* a type that contains itself through a pointer, inside a struct inside a union */
typedef union fx_block {
  struct { union { union fx_block *next; struct { unsigned char m1, m2; } s; } u; long req; } d;
  double align;
} fx_block;
static fx_block rec_tab[15] = { {{{0}, 0}}, {{{0}, 1}}, {{{0}, 2}}, {{{0}, 3}}, {{{0}, 4}}, {{{0}, 5}}, {{{0}, 6}}, {{{0}, 7}}, {{{0}, 8}}, {{{0}, 9}}, {{{0}, 10}}, {{{0}, 11}}, {{{0}, 12}}, {{{0}, 13}}, {{{0}, 14}} };
/* a struct that points into its own array */
static const struct fx_node { const struct fx_node *next; int v; } node_tab[4] = {
  { &node_tab[1], 10 }, { &node_tab[2], 11 }, { &node_tab[3], 12 }, { NULL, 13 }
};

/* a debugger can print a name in another form: a pointer target comes from its address, not a name */
static const int16_t fx_sel_one[4] = { 1, 2, 3, 4 };
static const int16_t fx_sel[4] = { 5, 6, 7, 8 };
const int16_t fx_sel_two[4] = { 9, 10, 11, 12 };
const int16_t fx_sel_three[4] = { 13, 14, 15, 16 };
static const int16_t *const sel_tab[4] = { fx_sel_one, &fx_sel_two[1], fx_sel_three, fx_sel };

/* the same name in two files (tables_unit2.c has another pts): a pointer goes to the one in this file */
static const double pts[3] = { 0.25, 0.5, 0.75 };
static const struct fx_rule { int n; const double *x; } rule_tab[2] = { { 3, pts }, { 1, &pts[2] } };

/* the same name twice in one function: the key needs the line */
int fx_twins(int i)
{
  static const uint8_t twin[30] = { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30 };
  if (i > 0) {
    static const uint8_t twin[30] = { 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127, 128, 129, 130 };
    return twin[i % 30];
  }
  return twin[-i % 30];
}

/* string literals with a NUL inside. Only the literals of its own initializer give the length of a
   string: the literals of plain_tab are next to each other in memory, and other code has literals with
   the same bytes. Two literals of unsure_tab fit its first string. */
static const char *const nul_tab[4] = { "ab\0cd", "e\x00" "f", "g\0" "h", "plain" };
static const char *const plain_tab[5] = { "ab", "cd", "", "", "e" };
static const char *const unsure_tab[2] = { "q\0r\0s", "q\0r" };
int fx_has_nul(const char *p) { return p[1] == "ab\0cd"[1] && p[2] == "\0"[0]; }
#define FX_SHORT "q\0r"
#define FX_NUL_STR "x\0y"

/* a single struct with many values (a finding), and one in a dead branch */
static const struct fx_big { int a[20]; double b[12]; } big_one = { { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20 }, { 0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 9.5, 10.5, 11.5 } };
#if 0
static const struct fx_big big_dead = { { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20 }, { 0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 9.5, 10.5, 11.5 } };
#endif

/* pointers to a whole array, into an array, and to a single object: slices in Rust */
static const double fx_coef[10] = { 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0 };
static const double fx_single = 2.5;
struct fx_series { const double *c; int order; };
static const struct fx_series series_one = { fx_coef, 9 };
static const struct fx_series series_tab[4] = { { fx_coef, 9 }, { &fx_coef[4], 5 }, { &fx_single, 0 }, { NULL, 0 } };

/* a header table with the same bytes in two units (tables_link.c points into its other copy) */
#include "tables_shared.h"
static const int *const hs_more[2] = { hs + 1, hs };

/* pointers to the end of an array: end_b starts where end_a ends. The text of each item decides. */
static const int end_a[4] = { 1, 2, 3, 4 };
static const int end_b[4] = { 5, 6, 7, 8 };
static const int *const range_tab[2] = { end_a, end_a + 4 };
static const int *const starts_tab[2] = { end_a, end_b };
#define FX_B_FIRST end_b
static const int *const lone_tab[2] = { end_a + 4, FX_B_FIRST };
/* the items of this initializer do not match its values one to one: the end pointers are ambiguous */
static const int *const amb_tab[2] = {
#if 1
  end_a + 4, end_b
#else
  end_b, end_a, end_b
#endif
};

/* pointers into an array of arrays: Rust gets the whole array as one flat slice */
static const int fx_grid2[3][4] = { { 1, 2, 3, 4 }, { 5, 6, 7, 8 }, { 9, 10, 11, 12 } };
static const int *const flat_tab[2] = { &fx_grid2[0][0], fx_grid2[1] };

/* a dead #if branch with one item and zero fill: the counts agree, but the items do not match the values */
static const int *const cond_end_tab[3] = { end_a,
#if 0
  end_a + 4,
#endif
  end_b };

/* The values do not match the items one to one (#if lines, zero fill), but all items decide: each item
   that names end_a is the name alone (its start), and an item is the name end_b alone. A sizeof is a
   number. */
static const int *const all_start_tab[3] = { end_a,
#ifdef FX_NEVER
  0,
#endif
  end_b };
static const struct fx_bin { const char *name; const int *data; unsigned long size; } bin_tab[3] = {
  { "a", end_a, sizeof(end_a) }, { "b", end_b, sizeof(end_b) }, { NULL, } };
/* A macro of the initializer names end_a: all items do not decide, and the item is not known (zero fill). */
#define FX_END_A (end_a + 4)
static const int *const macro_end_tab[4] = { end_a, FX_END_A, end_b };

/* pointers into an array in a struct, and to the end of a field array (the start of the next field) */
static const struct fx_holder { int pad; int arr[10]; int after; } fx_hold = { 7, { 0, 1, 2, 3, 4, 5, 6, 7, 8, 9 }, 10 };
static const int *const field_tab[2] = { &fx_hold.arr[2], fx_hold.arr };
static const int *const field_end_tab[1] = { fx_hold.arr + 10 };

/* pointers that form a cycle, and a declaration before the definition */
struct fx_vertex;
struct fx_edge { const struct fx_vertex *to; int w; };
struct fx_vertex { const struct fx_edge *e; int v; };
static const struct fx_edge fx_edges[2];
static const struct fx_vertex fx_vertices[2] = { { &fx_edges[0], 1 }, { &fx_edges[1], 2 } };
static const struct fx_edge fx_edges[2] = { { &fx_vertices[1], 5 }, { &fx_vertices[0], 6 } };

/* its default Rust name is also the name that a file name in front gives to dup_tab of tables.c */
static const int tables_dup_tab[2] = { 9, 10 };

/* a table of pointers to many small tables (made by a macro, so not in the text) */
#define BK(n) static const int bk_##n[2] = { 1##n, -1##n };
BK(00)
BK(01)
BK(02)
BK(03)
BK(04)
BK(05)
BK(06)
BK(07)
BK(08)
BK(09)
BK(10)
BK(11)
BK(12)
BK(13)
BK(14)
BK(15)
BK(16)
BK(17)
BK(18)
BK(19)
BK(20)
BK(21)
BK(22)
BK(23)
BK(24)
static const int *const bucket_tab[25] = { bk_00, bk_01, bk_02, bk_03, bk_04, bk_05, bk_06, bk_07, bk_08, bk_09, bk_10, bk_11, bk_12, bk_13, bk_14, bk_15, bk_16, bk_17, bk_18, bk_19, bk_20, bk_21, bk_22, bk_23, bk_24 };

/* stack arrays in a file whose copy uses a hidden variable of another file */
extern __attribute__((visibility("hidden"))) int fx_hidden_val;
int fx_more_stack(int i)
{
  const uint8_t ok_stack[30] = { 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39 };
  const int *hid_stack[30] = { &fx_hidden_val, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL };
  return ok_stack[i % 30] + *hid_stack[0] + fx_hidden_val;
}

long fx_more_use(int i)
{
  i &= 1;
  return rec_tab[i].d.req + node_tab[i].v + *sel_tab[i] + (long)rule_tab[i].x[0] + nul_tab[i][0] + unsure_tab[i][0]
       + big_one.a[i] + (long)series_one.c[i] + (long)series_tab[i].c[0] + *bucket_tab[i] + fx_twins(i)
       + plain_tab[i][0] + *hs_more[i] + *range_tab[0] + *starts_tab[i] + *amb_tab[1] + *lone_tab[1] + *field_tab[i] + *field_end_tab[0] + *cond_end_tab[i] + *flat_tab[i]
       + fx_vertices[i].v + fx_edges[i].w + tables_dup_tab[i] + *all_start_tab[i] + *bin_tab[i].data + *macro_end_tab[i];
}
