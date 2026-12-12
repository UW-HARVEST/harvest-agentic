/* Second unit of the fixture: its copy of copy_tab has other bytes. */
#define FX_UNIT 2
#include "tables_copy.h"
#include "tables_ptrcopy.h"
int fx_copy2(int i) { return copy_tab[i & 31] + *pc_list[0] + *pc_same[0]; }
const char fx_unit2_name[] = "unit2";
static const int dup_tab[4] = { 5, 6, 7, 8 };
int fx_dup2(int i) { return dup_tab[i & 3]; }
__attribute__((visibility("hidden"))) int fx_hidden_val = 5;
__attribute__((visibility("hidden"))) __thread int fx_tls_val = 3;
static const double pts[5] = { -1.0, -2.0, -3.0, -4.0, -5.0 };
double fx_pts2(int i) { return pts[i % 5]; }
