/* A program of the fixture build. Its table is only in the program, not in the library. */
static const unsigned short prog_tab[30] = { 300, 301, 302, 303, 304, 305, 306, 307, 308, 309, 310, 311, 312, 313, 314, 315, 316, 317, 318, 319, 320, 321, 322, 323, 324, 325, 326, 327, 328, 329 };
int main(int argc, char **argv)
{
  (void)argv;
  return prog_tab[argc % 30];
}
