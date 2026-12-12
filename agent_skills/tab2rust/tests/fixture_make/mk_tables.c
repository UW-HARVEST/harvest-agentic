#include "mk_tables.h"

static const int mk_tab[32] = { MK_SCALE * 0, MK_SCALE * 1, MK_SCALE * 2, MK_SCALE * 3, MK_SCALE * 4, MK_SCALE * 5, MK_SCALE * 6, MK_SCALE * 7, MK_SCALE * 8, MK_SCALE * 9, MK_SCALE * 10, MK_SCALE * 11, MK_SCALE * 12, MK_SCALE * 13, MK_SCALE * 14, MK_SCALE * 15, MK_SCALE * 16, MK_SCALE * 17, MK_SCALE * 18, MK_SCALE * 19, MK_SCALE * 20, MK_SCALE * 21, MK_SCALE * 22, MK_SCALE * 23, MK_SCALE * 24, MK_SCALE * 25, MK_SCALE * 26, MK_SCALE * 27, MK_SCALE * 28, MK_SCALE * 29, MK_SCALE * 30, MK_SCALE * 31 };

int mk_lookup(int i)
{
  const short mk_stack[30] = { 500, 501, 502, 503, 504, 505, 506, 507, 508, 509, 510, 511, 512, 513, 514, 515, 516, 517, 518, 519, 520, 521, 522, 523, 524, 525, 526, 527, 528, 529 };
  return mk_tab[i & 31] + mk_stack[i % 30] + MK_LIMIT;
}
