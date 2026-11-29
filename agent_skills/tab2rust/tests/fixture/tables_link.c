/* The static copy of this file cannot link (it uses a thread-local variable of another file). Only
   its own stack array loses its copy. */
extern __attribute__((visibility("hidden"))) __thread int fx_tls_val;
int fx_link_stack(int i)
{
  const unsigned char tls_stack[30] = { 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69 };
  return tls_stack[i % 30] + fx_tls_val;
}

/* a pointer into this unit's copy of a header table (tables_more.c has the other copy) */
#include "tables_shared.h"
static const int *const hs_link[2] = { hs + 2, hs };
int fx_link_hs(int i) { return *hs_link[i & 1]; }
