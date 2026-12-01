/* test_wrap_c.py: the same, called by its C name from another function: around the wrapper, so the build must refuse it. */
volatile unsigned long wc_hits;
__attribute__((used, noinline)) void wc_tstart(void) { wc_hits++; }
__attribute__((used)) void wc_caller(void) { wc_tstart(); wc_hits += 2; }
