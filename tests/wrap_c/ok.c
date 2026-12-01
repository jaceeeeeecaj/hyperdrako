/* test_wrap_c.py: a stand-in C replacement of the button engine's timer start (0x23000C60, wrapped by click-core's ck_tstart). Link test only. */
volatile unsigned long wc_hits;
__attribute__((used)) void wc_tstart(void) { wc_hits++; }
