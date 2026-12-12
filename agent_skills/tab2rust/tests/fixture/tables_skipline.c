/* A #line directive in an #if branch that the build does not compile has no effect: the debug
   information has the real lines of this file. */
#if 0
#line 500 "tables_skipline.c"
#endif
static const short skip_line_tab[32] = {
  700, 701, 702, 703, 704, 705, 706, 707, 708, 709, 710, 711, 712, 713, 714, 715, 716, 717, 718, 719, 720, 721, 722, 723, 724, 725, 726, 727, 728, 729, 730, 731
};
int fx_skip_line(int i) { return skip_line_tab[i & 31]; }
