/* The tables of the test. tests/run_tests.py has the expected number of C lines of each table. */
#include "tables.h"

/* 6 code lines: the comment and the empty line do not count */
const unsigned char numbers[32] = {
    1, 2, 3, 4, 5, 6, 7, 8,
    // a comment

    9, 10, 11, 12, 13, 14, 15, 16, /* the second comment
    ends here */
    17, 18, 19, 20, 21, 22, 23, 24,
    25, 26, 27, 28, 29, 30, 31, 32,
};

/* below the limit of 30 items: 1 code line */
const int small[4] = {1, 2, 3, 4};

/* 7 code lines here, and 4 in body.h. The build does not read body_other.h. */
const int included[32] = {
#ifdef DEMO_OTHER
#include "body_other.h"
#else
#include "body.h"
#endif
};

/* 4 code lines */
const short untouched[30] = {
    1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610,
    1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610,
};

/* tab2rust cannot translate function pointers: 5 code lines */
static int zero(void) { return 0; }
int (*const functions[30])(void) = {
    zero, zero, zero, zero, zero, zero, zero, zero, zero, zero,
    zero, zero, zero, zero, zero, zero, zero, zero, zero, zero,
    zero, zero, zero, zero, zero, zero, zero, zero, zero, zero,
};

/* not in the build: 3 code lines */
#ifdef DEMO_OTHER
const int dead[30] = {
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30,
};
#endif

#include "extra.inc"
