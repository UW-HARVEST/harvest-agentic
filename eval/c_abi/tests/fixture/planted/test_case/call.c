#include "planted.h"

/* GCC describes the parameters of an ifunc only where another file calls it. */
int call_indirect(void) { return same_indirect(2, 1); }
