# A project without CMake. tests/run_tests.py builds it with make, and writes the compile database
# of this build by hand.
OUT ?= build
CFLAGS = -g -O0 -DMK_SCALE=3

$(OUT)/mkprog: mk_main.c mk_tables.c mk_tables.h
	mkdir -p $(OUT)
	$(CC) $(CFLAGS) -o $@ mk_main.c mk_tables.c
