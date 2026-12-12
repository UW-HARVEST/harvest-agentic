/* Header tables of pointers. pc_range has other values in each unit (FX_UNIT), so each unit has its
   own pc_list. The bytes of a pointer in the file do not show its target. pc_fixed is the same in
   each unit, so pc_same is one table. */
static const int pc_range[3] = { FX_UNIT, 7, 8 };
static const int *const pc_list[1] = { pc_range };
static const int pc_fixed[3] = { 4, 5, 6 };
static const int *const pc_same[1] = { pc_fixed };
