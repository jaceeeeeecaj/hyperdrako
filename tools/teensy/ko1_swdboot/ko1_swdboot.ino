// ko1_swdboot.ino -- Teensy 4.1: SWD to the KO-ONE mouse's nRF54H20 (radio core = AP1).
//
// Wiring (mouse powered from USB, all grounds common):
//   pin 2  -> 9.8k -> SWCLK (TP7);  SWCLK -> 9.8k -> 9.8k -> GND      (clock high ~1.5 V)
//   pin 3  -> 1k   -> SWDIO (TP5)   drive: only LOW or released, never high
//   pin 15 (A1) -> 1k -> SWDIO (TP5) read: ADC, threshold 0.9 V
//   pin 17 (A3) -> 1k -> TP1 (reset) only read here
//   GND    -> TP6.   TP4 (VDD) not connected.
//
// Commands (any line ending):
//   info          read-only: retained RAM 0x2FC0FFF0..FFC (secure), radio core VTOR / DHCSR / AIRCR
//   probe         read-only: program starts in MRAM 0x0E000000..0x0E0A0000
//   dump A N      read-only: N words (hex) from address A (hex), e.g.  dump E048000 2C00
//   bootsel       read-only: dump the boot selector 0x0E048000..0x0E053000
//   bloader       read-only: dump the bootloader 0x0E053000..0x0E067000
//   dbg           halting test: does the radio core accept halting debug; PC samples
//   why2          after the next reboot on TP1: catch a CPU fault, print registers
//   dfu2          after the next reboot on TP1: halt in the boot selector and send it to the bootloader
//   bloop N D..   N radio-core resets (AIRCR), a snapshot D ms after each (IRQ levels, timers, DPPI): work/swd_snap_diff.py
//   bpower N D    the same for N power-cycles you do by hand (synchronised on TP1)
//   bl yes        magic word + the radio core runs the bootloader's reset routine itself (honoured: a software reset)
//   runapp        from the bootloader: start the app under the debugger, halt on its first fault with the fault registers
//   boot yes      write 0xA55AA55A to 0x2FC0FFFC and reset the radio core (as the 0xB0 command)
//   slow / fast   10 kHz / 50 kHz SWD clock (default 10 kHz; dbg / why2 / dfu2 use 50 kHz)
//   rel           release all pins
//   probe2 A B S  read-only: program starts from A to B (hex) in steps of S (hex), e.g.  probe2 E030000 E200000 800
//   pcs N         no halt: N program-counter samples of the running radio core (DWT PCSR; DEMCR.TRCENA set and restored)
//   watch A N [MS] X..  halt on the next write to A (DWT watchpoint), print registers and the words at X.., resume; N hits (0: until input)
//   half N        SWD half clock period N us (2..200)
//   tog P S       pin P high / low once a second for S seconds (finding a pin with a meter or an LED), then an input; SWD pins refused
//   pull d|u|n    pin 14's internal pull for adc / ledraw / led (d: a phototransistor 3.3 V -> pin 14 gets its load)
//   wake K GAP    K motion starts after >= GAP ms quiet: the time from MOTION falling to the next reads (NCS), us
//   ncsl MS       NCS / MOTION falls only for MS ms (a whole init sequence; no light samples)
//   frxe N        as frx, but NCS / MOTION falls by interrupt with 600 MHz cycle stamps (light still ~5.6 us a sample)
//   frx N         N samples of pin 14 (light), pin 16 (the sensor's MOTION) and pin 18 (its NCS) together: frame flashes vs reads (work/frx.py)
//   adc [S] [pin] pin 14 (A0) ten times a second for S s (0: until any input): mean / min / max volts (the light probe's check)
//   led MS        the sensor's illumination at A0 (pin 14, a phototransistor): a level survey, then rising edges for MS ms (period stats, raw DT in 1/600 us)
//   poke A V      WRITES: one 32-bit word V to the radio core's address A (both hex), read back (e.g. an NVIC priority; RAM only, not MRAM)
//   gpulse US     WRITES: the radio core's P2.08 (the sensor supply / reset line) low for US us (hex), timed; then high again
//   rxbl yes      the RECEIVER: magic word + its bootloader's reset routine (0x0E09FB10): its bootloader (USB 373E:B06B), plan/48
//
// The receiver (plan/48; the same chip, the same pads' roles): its selector 0x0E092800, bootloader 0x0E09D000, app 0x0E0B1000. On the
// receiver use only info / probe / probe2 / dump / pcs / v / t1 / rxbl yes: bootsel, bloader, dfu2, 'bl yes', 'boot yes', runapp, catchboot,
// reboot and bloop use the mouse's addresses ('bl yes' and 'rxbl yes' check the reset routine's bytes first and refuse on the wrong device).
//   v / t1        SWDIO / TP1 voltage
//
// Never written: MRAM (flash), UICR; the CTRL-AP only by 'debugwait yes' / bmclear (BOOTMODE 0x4 or 0, RESET; plan/61 s12); MRAM only by 'mramtest' (one erased scratch line, restored; FFFFFFFF over an erased PERIPHCONF tail line) and pcadd / pcdel (the one rehearsal line after the vendor's PERIPHCONF entries), app core held. Writes only: debug-port registers, the AP's CSW (secure transfers),
// core debug registers (DHCSR, DEMCR, DCRSR/DCRDR, FPB, DWT COMP0 / FUNCTION0), and with 'boot yes' one retained-RAM word and AIRCR.

const int CLK = 2, DIO_OUT = 3, DIO_A = 15, RST = 17;
const int DIO_THRESH = 279;                        // 279/1023 * 3.3 V = 0.9 V
int HALF = 50;                                     // half clock period, us
bool want_secure = true;
String buf;

#define DHCSR 0xE000EDF0u
#define DCRSR 0xE000EDF4u
#define DCRDR 0xE000EDF8u
#define DEMCR 0xE000EDFCu
#define FP_CTRL 0xE0002000u
#define FP_COMP0 0xE0002008u
#define DWT_PCSR 0xE000101Cu
#define DWT_COMP0 0xE0001020u
#define DWT_FUNC0 0xE0001028u
#define SEL_LO 0x0E048000u
#define SEL_HI 0x0E053000u
#define SEL_TO_BOOTLOADER 0x0E048982u              // the selector's own: ldr r0, =0x0E053000; bl boot

// ---------------------------------------------------------------- SWD bit level
static void dio_rel() { pinMode(DIO_OUT, INPUT); }
static void dio_low() { digitalWrite(DIO_OUT, LOW); pinMode(DIO_OUT, OUTPUT); }
static void dio_set(int b) { if (b) dio_rel(); else dio_low(); }
int PULL14 = INPUT;                                 // (2026-12-10: pin 14's mode for adc / ledraw / led: INPUT, INPUT_PULLDOWN (~100 k: the load for a phototransistor wired
                                                   //  3.3 V -> collector, emitter -> pin 14), INPUT_PULLUP; set by `pull d|u|n`)
int DMODE = 0;                                      // (2026-12-10: SWDIO read: 0 the ADC at 0.9 V (proven), 1 a digital read of the same pin (fast; 1.8 V is below the
                                                   //  Teensy's guaranteed VIH: `speed` checks it), set by `dmode`)
static int dio_in() { return DMODE ? digitalReadFast(DIO_A) : analogRead(DIO_A) > DIO_THRESH; }
static void hold() { delayMicroseconds(HALF); }
static void wbit(int b) { dio_set(b); digitalWrite(CLK, LOW); hold(); digitalWrite(CLK, HIGH); hold(); }
static int rbit() { digitalWrite(CLK, LOW); hold(); int b = dio_in(); digitalWrite(CLK, HIGH); hold(); return b; }
static void trn() { dio_rel(); digitalWrite(CLK, LOW); hold(); digitalWrite(CLK, HIGH); hold(); }
static void wbits(uint32_t v, int n) { for (int i = 0; i < n; i++) wbit((v >> i) & 1); }
static void ones(int n) { for (int i = 0; i < n; i++) wbit(1); }
static const uint8_t ALERT[16] = { 0x92, 0xF3, 0x09, 0x62, 0x95, 0x2D, 0x85, 0x86, 0xE9, 0xAF, 0xDD, 0xE3, 0xA2, 0x0E, 0xBC, 0x19 };

static int xfer1(int ap, int rnw, int a, uint32_t *v) {
  int a2 = (a >> 2) & 1, a3 = (a >> 3) & 1, par = (ap + rnw + a2 + a3) & 1;
  wbits(1 | ap << 1 | rnw << 2 | a2 << 3 | a3 << 4 | par << 5 | 0 << 6 | 1 << 7, 8);
  trn();
  int b0 = rbit(); int b1 = rbit(); int b2 = rbit();
  int ack = b0 | b1 << 1 | b2 << 2;
  if (ack != 1) { trn(); wbits(0, 2); return ack; }
  if (rnw) {
    uint32_t d = 0; int p = 0;
    for (int i = 0; i < 32; i++) { int b = rbit(); d |= (uint32_t)b << i; p ^= b; }
    int pb = rbit(); trn(); wbits(0, 2);
    *v = d;
    if (pb != p) return 8;
  } else {
    trn(); uint32_t d = *v; int p = 0;
    for (int i = 0; i < 32; i++) { int b = (d >> i) & 1; wbit(b); p ^= b; }
    wbit(p); wbits(0, 2);
  }
  return 1;
}
static int xfer(int ap, int rnw, int a, uint32_t *v) { int ack = 0; for (int k = 0; k < 50; k++) { ack = xfer1(ap, rnw, a, v); if (ack != 2) break; } return ack; }
static const char *ackname(int a) { return a == 1 ? "OK" : a == 2 ? "WAIT" : a == 4 ? "FAULT" : a == 8 ? "PARITY" : a == 7 ? "none" : "garbled"; }
static int dp_read(int a, uint32_t *v) { return xfer(0, 1, a, v); }
static int dp_write(int a, uint32_t v) { return xfer(0, 0, a, &v); }
static void clear_errors() { dp_write(0x0, 0x1E); }

// ---------------------------------------------------------------- AP / memory access
static int ap_rd(int ap, int a, uint32_t *v) {
  int k = dp_write(0x8, (uint32_t)ap << 24); if (k != 1) return k;
  uint32_t dummy; k = xfer(1, 1, a, &dummy); if (k != 1) return k;
  return dp_read(0xC, v);
}
static int ap_reg_rd(int ap, int reg, uint32_t *v) {    // (2026-12-13, plan/63: an AP's own register, any bank -- IDR at 0xFC -- not memory behind it)
  int k = dp_write(0x8, ((uint32_t)ap << 24) | (uint32_t)(reg & 0xF0)); if (k != 1) return k;
  uint32_t dummy; k = xfer(1, 1, reg & 0xC, &dummy); if (k != 1) return k;
  k = dp_read(0xC, v);
  dp_write(0x8, (uint32_t)ap << 24);                        // (bank 0 again: mem_read's TAR / DRW)
  return k;
}
static int ap_reg_wr(int ap, int reg, uint32_t v) {     // (plan/61 s12: an AP's own register, any bank; used only by 'debugwait yes' on the CTRL-AP)
  int k = dp_write(0x8, ((uint32_t)ap << 24) | (uint32_t)(reg & 0xF0)); if (k != 1) return k;
  k = xfer(1, 0, reg & 0xC, &v);
  dp_write(0x8, (uint32_t)ap << 24);
  return k;
}
static int ap_wr(int ap, int a, uint32_t v) {
  int k = dp_write(0x8, (uint32_t)ap << 24); if (k != 1) return k;
  return xfer(1, 0, a, &v);
}
static int csw_apply(int ap) {
  uint32_t csw = 0; int k = ap_rd(ap, 0x0, &csw); if (k != 1) return k;
  uint32_t nw = want_secure ? (csw & ~0x40000000u) : (csw | 0x40000000u);
  if (nw != csw) { k = ap_wr(ap, 0x0, nw); if (k != 1) return k; }
  return 1;
}

static bool connect_q(bool loud) {
  pinMode(CLK, OUTPUT); digitalWrite(CLK, HIGH); dio_rel();
  uint32_t id = 0;
  ones(56); wbits(0xE79E, 16); ones(56); wbits(0, 4);
  if (dp_read(0x0, &id) != 1) {
    ones(56); wbits(0x33BBBBBA, 31);
    ones(8); for (int i = 0; i < 128; i++) wbit((ALERT[i / 8] >> (i % 8)) & 1);
    wbits(0, 4); wbits(0x1A, 8); ones(56); wbits(0, 4);
    if (dp_read(0x0, &id) != 1) { if (loud) Serial.print("no answer from the debug port\r\n"); return false; }
  }
  clear_errors();
  dp_write(0x4, 0x50000000);
  uint32_t cs = 0;
  for (int k = 0; k < 100; k++) { if (dp_read(0x4, &cs) == 1 && (cs & 0xA0000000) == 0xA0000000) break; delay(1); }
  if (loud) Serial.printf("connected: DPIDR 0x%08lX, CTRL/STAT 0x%08lX\r\n", (unsigned long)id, (unsigned long)cs);
  if ((cs & 0xA0000000) != 0xA0000000) return false;
  csw_apply(0); csw_apply(1);
  return true;
}

// memory word access that survives the chip's own resets: reconnect (and re-apply secure) and retry
static int mem_read(int ap, uint32_t addr, uint32_t *v) {
  int k = 7;
  for (int tries = 0; tries < 8; tries++) {
    k = ap_wr(ap, 0x4, addr);
    if (k == 1) { uint32_t dummy; k = xfer(1, 1, 0xC, &dummy); }
    if (k == 1) k = dp_read(0xC, v);
    if (k == 1) return 1;
    clear_errors();
    if (!connect_q(false)) delay(5);
  }
  return k;
}
static int mem_read_q(int ap, uint32_t addr, uint32_t *v) {   // (one attempt, no reconnect wait: dump's, where a fault is an answer, not a glitch)
  int k = ap_wr(ap, 0x4, addr);
  if (k == 1) { uint32_t dummy; k = xfer(1, 1, 0xC, &dummy); }
  if (k == 1) k = dp_read(0xC, v);
  if (k != 1) { clear_errors(); if (k != 4) { connect_q(false); if (ap_wr(ap, 0x4, addr) == 1) { uint32_t d2; if (xfer(1, 1, 0xC, &d2) == 1 && dp_read(0xC, v) == 1) return 1; } clear_errors(); } }
  return k;
}
static int mem_write(int ap, uint32_t addr, uint32_t v) {
  int k = 7;
  for (int tries = 0; tries < 8; tries++) {
    k = ap_wr(ap, 0x4, addr);
    if (k == 1) k = xfer(1, 0, 0xC, &v);
    if (k == 1) { uint32_t cs = 0; k = dp_read(0x4, &cs); if (k == 1 && (cs & 0x20)) k = 4; }
    if (k == 1) return 1;
    clear_errors();
    if (!connect_q(false)) delay(5);
  }
  return k;
}
static int mem_write_once(int ap, uint32_t addr, uint32_t v) {     // (no retry: e.g. a reset request)
  int k = ap_wr(ap, 0x4, addr); if (k != 1) return k;
  return xfer(1, 0, 0xC, &v);
}

// ---------------------------------------------------------------- core debug (radio core, AP1)
static bool wait_halt(unsigned long ms) {
  unsigned long t0 = millis(); uint32_t d = 0;
  while (millis() - t0 < ms) { if (mem_read(1, DHCSR, &d) == 1 && (d & (1u << 17))) return true; }
  return false;
}
static int reg_read(int n, uint32_t *v) {
  if (mem_write(1, DCRSR, (uint32_t)n) != 1) return 0;
  for (int k = 0; k < 50; k++) { uint32_t d = 0; if (mem_read(1, DHCSR, &d) == 1 && (d & (1u << 16))) return mem_read(1, DCRDR, v) == 1; }
  return 0;
}
static int reg_write(int n, uint32_t v) {
  if (mem_write(1, DCRDR, v) != 1) return 0;
  if (mem_write(1, DCRSR, (1u << 16) | (uint32_t)n) != 1) return 0;
  for (int k = 0; k < 50; k++) { uint32_t d = 0; if (mem_read(1, DHCSR, &d) == 1 && (d & (1u << 16))) return 1; }
  return 0;
}
static void resume_clean() {
  mem_write(1, FP_COMP0, 0); mem_write(1, FP_CTRL, 0x2);
  mem_write(1, DEMCR, 0);
  mem_write(1, DHCSR, 0xA05F0001);               // run
  delay(5);
  mem_write(1, DHCSR, 0xA05F0000);               // halting debug off
}
static float rst_v() { return analogRead(RST) * 3.3f / 1023.0f; }
static float dio_v() { return analogRead(DIO_A) * 3.3f / 1023.0f; }
static bool wait_reboot(unsigned long ms) {      // TP1 low (reset) ... high (released)
  unsigned long t0 = millis();
  while (rst_v() > 0.9f) if (millis() - t0 > ms) return false;
  while (rst_v() < 0.9f) if (millis() - t0 > ms) return false;
  return true;
}
static void print_regs() {
  const char *nm[] = { "r0","r1","r2","r3","r4","r5","r6","r7","r8","r9","r10","r11","r12","sp","lr","pc","xpsr","msp","psp" };
  uint32_t r[19] = { 0 };
  for (int n = 0; n < 19; n++) reg_read(n, &r[n]);
  for (int n = 0; n < 19; n++) Serial.printf("  %-4s 0x%08lX%s", nm[n], (unsigned long)r[n], n % 4 == 3 ? "\r\n" : "");
  uint32_t cfsr = 0, hfsr = 0, mmfar = 0, bfar = 0, sfsr = 0, sfar = 0;
  mem_read(1, 0xE000ED28, &cfsr); mem_read(1, 0xE000ED2C, &hfsr); mem_read(1, 0xE000ED34, &mmfar); mem_read(1, 0xE000ED38, &bfar);
  mem_read(1, 0xE000EDE4, &sfsr); mem_read(1, 0xE000EDE8, &sfar);
  Serial.printf("\r\n  CFSR 0x%08lX HFSR 0x%08lX MMFAR 0x%08lX BFAR 0x%08lX SFSR 0x%08lX SFAR 0x%08lX\r\n",
                (unsigned long)cfsr, (unsigned long)hfsr, (unsigned long)mmfar, (unsigned long)bfar, (unsigned long)sfsr, (unsigned long)sfar);
  Serial.printf("  stacked frame at 0x%08lX (r0 r1 r2 r3 r12 lr pc xpsr):", (unsigned long)r[13]);
  for (int k = 0; k < 8; k++) { uint32_t v = 0; mem_read(1, r[13] + 4 * k, &v); Serial.printf(" %08lX", (unsigned long)v); }
  Serial.print("\r\n");
}

// ---------------------------------------------------------------- commands
static void show(int ap, const char *name, uint32_t addr) {
  uint32_t v = 0; int k = mem_read(ap, addr, &v);
  if (k == 1) Serial.printf("  AP%d %-26s @0x%08lX = 0x%08lX\r\n", ap, name, (unsigned long)addr, (unsigned long)v);
  else Serial.printf("  AP%d %-26s @0x%08lX : %s\r\n", ap, name, (unsigned long)addr, ackname(k));
}

static void info() {
  want_secure = true;
  if (!connect_q(true)) return;
  Serial.print("retained RAM (AP1, secure):\r\n");
  show(1, "+FF0 (sleep word)", 0x2FC0FFF0);
  show(1, "+FF4 (boot mode word)", 0x2FC0FFF4);
  show(1, "+FF8", 0x2FC0FFF8);
  show(1, "+FFC (bootloader magic)", 0x2FC0FFFC);
  Serial.print("radio core (AP1):\r\n");
  show(1, "VTOR", 0xE000ED08);
  show(1, "DHCSR", DHCSR);
  show(1, "AIRCR", 0xE000ED0C);
  show(1, "reset reason 0x5301E4A4", 0x5301E4A4);
  Serial.print("done (read only)\r\n");
}

static void probe() {
  want_secure = true;
  if (!connect_q(true)) return;
  for (uint32_t a = 0x0E000000; a < 0x0E0A0000; a += 0x1000) {
    uint32_t sp = 0, rv = 0;
    if (mem_read(1, a, &sp) != 1 || mem_read(1, a + 4, &rv) != 1) continue;
    bool spok = (sp & 0xF0000000) == 0x20000000;
    bool rvok = (rv & 1) && rv > a && rv < 0x0E200000;
    if (spok && rvok) Serial.printf("  0x%08lX: SP 0x%08lX  reset 0x%08lX   <-- program start\r\n", (unsigned long)a, (unsigned long)sp, (unsigned long)rv);
  }
  Serial.print("probe done (read only)\r\n");
}

static void dump(uint32_t start, uint32_t n, int ap = 1) {
  want_secure = true;
  if (!connect_q(true)) return;
  Serial.printf("DUMP 0x%08lX %lu words\r\n", (unsigned long)start, (unsigned long)n);
  for (uint32_t i = 0; i < n; i += 4) {
    uint32_t a = start + 4 * i, w[4] = { 0, 0, 0, 0 }; int bad = 0;
    for (int j = 0; j < 4 && i + j < n; j++) { int k = mem_read_q(ap, a + 4 * j, &w[j]); if (k != 1) bad = k; }
    if (bad) Serial.printf("%08lX: ERR %s\r\n", (unsigned long)a, ackname(bad));
    else Serial.printf("%08lX: %08lX %08lX %08lX %08lX\r\n", (unsigned long)a, (unsigned long)w[0], (unsigned long)w[1], (unsigned long)w[2], (unsigned long)w[3]);
    if (Serial.available()) { while (Serial.available()) Serial.read(); Serial.print("dump stopped\r\n"); return; }
  }
  Serial.print("DUMP END\r\n");
}

static void dbgtest() {
  int saved = HALF; HALF = 10; want_secure = true;
  if (!connect_q(true)) { HALF = saved; return; }
  uint32_t d = 0;
  mem_write(1, DHCSR, 0xA05F0001); mem_read(1, DHCSR, &d);
  Serial.printf("DHCSR after C_DEBUGEN: 0x%08lX (debug enable %s)\r\n", (unsigned long)d, (d & 1) ? "TAKEN" : "IGNORED: halting not allowed");
  mem_write(1, DHCSR, 0xA05F0003); delay(2); mem_read(1, DHCSR, &d);
  Serial.printf("DHCSR after C_HALT: 0x%08lX (%s)\r\n", (unsigned long)d, (d & (1u << 17)) ? "HALTED" : "not halted");
  if (d & (1u << 17)) { print_regs(); resume_clean(); Serial.print("resumed\r\n"); }
  mem_write(1, DEMCR, 1u << 24);                 // TRCENA: the DWT PC sampler (read-only)
  Serial.print("PC samples (running):");
  for (int k = 0; k < 24; k++) { uint32_t p = 0; mem_read(1, DWT_PCSR, &p); Serial.printf(" %08lX", (unsigned long)p); }
  Serial.print("\r\n");
  mem_write(1, DEMCR, 0);
  HALF = saved;
}

static void why2() {
  int saved = HALF; HALF = 10; want_secure = true;
  Serial.print("waiting for the next reboot on TP1, then arming the fault catch ...\r\n");
  if (!wait_reboot(5000)) { Serial.print("no reboot seen on TP1 (pin 17 -> 1k -> TP1 connected?)\r\n"); HALF = saved; return; }
  if (!connect_q(false)) { Serial.print("no connection after the reboot\r\n"); HALF = saved; return; }
  mem_write(1, DHCSR, 0xA05F0001);
  mem_write(1, DEMCR, (1u << 10) | (1u << 9) | (1u << 8) | (1u << 7) | (1u << 6) | (1u << 5) | (1u << 4));
  uint32_t d = 0, e = 0; mem_read(1, DEMCR, &d); mem_read(1, DHCSR, &e);
  Serial.printf("armed: DEMCR 0x%08lX DHCSR 0x%08lX; waiting up to 1.5 s for a fault\r\n", (unsigned long)d, (unsigned long)e);
  if (!wait_halt(1500)) { Serial.print("no fault-halt in this boot: the reset is not a CPU fault (watchdog / reboot call / external)\r\n"); resume_clean(); HALF = saved; return; }
  Serial.print("HALTED in the fault:\r\n");
  print_regs();
  resume_clean(); HALF = saved;
  Serial.print("resumed. Paste all of this.\r\n");
}

static void dfu2() {
  int saved = HALF; HALF = 10; want_secure = true;
  Serial.print("waiting for the next reboot on TP1 ...\r\n");
  for (int attempt = 1; attempt <= 6; attempt++) {
    if (!wait_reboot(5000)) { Serial.print("no reboot seen on TP1 (pin 17 -> 1k -> TP1 connected?)\r\n"); break; }
    if (!connect_q(false)) { Serial.printf("attempt %d: no connection\r\n", attempt); continue; }
    mem_write(1, DHCSR, 0xA05F0003);             // halt now: the selector is in its 50 ms button wait
    if (!wait_halt(100)) { Serial.printf("attempt %d: no halt\r\n", attempt); continue; }
    uint32_t pc = 0; reg_read(15, &pc);
    Serial.printf("attempt %d: halted at 0x%08lX\r\n", attempt, (unsigned long)pc);
    if (pc >= SEL_LO && pc < SEL_HI) {
      reg_write(15, SEL_TO_BOOTLOADER);
      uint32_t chk = 0; reg_read(15, &chk);
      Serial.printf("  in the boot selector: PC -> 0x%08lX (its own 'start the bootloader at 0x0E053000')\r\n", (unsigned long)chk);
      resume_clean();
      Serial.print("resumed. Now on the PC: lsusb | grep -i 373e   (bootloader = b06a)\r\n");
      HALF = saved; return;
    }
    resume_clean();                              // (not in the selector: try the next reboot)
  }
  Serial.print("dfu2 gave up: nothing changed\r\n");
  HALF = saved;
}

static void boot() {
  want_secure = true;
  if (!connect_q(true)) return;
  uint32_t vt = 0;
  if (mem_read(1, 0xE000ED08, &vt) != 1 || vt != 0x23000000) { Serial.printf("AP1 VTOR 0x%08lX: not the radio core as expected: stop\r\n", (unsigned long)vt); return; }
  int k = mem_write(1, 0x2FC0FFFC, 0xA55AA55A);
  uint32_t back = 0; int k2 = mem_read(1, 0x2FC0FFFC, &back);
  Serial.printf("wrote 0xA55AA55A to 0x2FC0FFFC: %s; read back 0x%08lX (%s)\r\n", ackname(k), (unsigned long)back, ackname(k2));
  if (k != 1 || k2 != 1 || back != 0xA55AA55A) { Serial.print("magic not in place: no reset\r\n"); return; }
  uint32_t air = 0;
  if (mem_read(1, 0xE000ED0C, &air) != 1) { Serial.print("cannot read AIRCR: no reset\r\n"); return; }
  uint32_t req = 0x05FA0004 | (air & 0x700);
  k = mem_write_once(1, 0xE000ED0C, req);
  Serial.printf("AIRCR was 0x%08lX, wrote 0x%08lX (%s)\r\n", (unsigned long)air, (unsigned long)req, ackname(k));
  Serial.print("now on the PC: lsusb | grep -i 373e   (bootloader = b06a)\r\n");
}


// ---------------------------------------------------------------- SWD-side boot snapshots (plan/32: no firmware change)
// One line per value: "S <boot> <ms after the boot> <name> <value>", parsed by work/swd_snap_diff.py.
static const uint16_t S_IRQS[] = { 37, 40, 44, 96, 105, 109, 134, 308, 386, 418, 420, 421, 434, 454 };
static const uint32_t S_TMR[] = { 0x53028000u, 0x53029000u, 0x5302A000u, 0x5F9A2000u, 0x5F9A3000u };
static const char *S_TMRN[] = { "TIMER020", "TIMER021", "TIMER022", "TIMER130", "TIMER131" };
static const uint16_t S_TREG[] = { 0x504, 0x508, 0x510, 0x200, 0x300, 0x540, 0x544, 0x548, 0x54C, 0x550, 0x554 };
static const char *S_TREGN[] = { "MODE", "BITMODE", "PRESCALER", "SHORTS", "INTEN", "CC0", "CC1", "CC2", "CC3", "CC4", "CC5" };
static const struct { uint32_t base; uint16_t sub, pub; const char *n; } S_LNK[] = {
  { 0x53028000u, 0x080, 0x180, "TIMER020" }, { 0x53029000u, 0x080, 0x180, "TIMER021" }, { 0x5F9A2000u, 0x080, 0x180, "TIMER130" },
  { 0x5302C000u, 0x100, 0x300, "RADIO" } };

static void snap(int boot, unsigned long t_ms, bool links) {
  for (unsigned q = 0; q < sizeof S_IRQS / sizeof S_IRQS[0]; q++) {
    int irq = S_IRQS[q]; uint32_t w = 0, e = 0;
    mem_read(1, 0xE000E400u + (irq & ~3), &w); mem_read(1, 0xE000E100u + 4 * (irq >> 5), &e);
    Serial.printf("S %d %lu irq%d.level %lu\r\nS %d %lu irq%d.enabled %lu\r\n", boot, t_ms, irq, (unsigned long)(((w >> (8 * (irq & 3))) & 0xFF) >> 5),
                  boot, t_ms, irq, (unsigned long)((e >> (irq & 31)) & 1));
  }
  for (int t = 0; t < 5; t++)
    for (int r = 0; r < 11; r++) { uint32_t v = 0; mem_read(1, S_TMR[t] + S_TREG[r], &v); Serial.printf("S %d %lu %s.%s 0x%08lX\r\n", boot, t_ms, S_TMRN[t], S_TREGN[r], (unsigned long)v); }
  uint32_t chen = 0; mem_read(1, 0x53022500u, &chen); Serial.printf("S %d %lu DPPIC020.CHEN 0x%08lX\r\n", boot, t_ms, (unsigned long)chen);
  if (links)
    for (unsigned p = 0; p < sizeof S_LNK / sizeof S_LNK[0]; p++)
      for (uint32_t o = 0; o < 0x80; o += 4) {
        uint32_t a = 0, b = 0; mem_read(1, S_LNK[p].base + S_LNK[p].sub + o, &a); mem_read(1, S_LNK[p].base + S_LNK[p].pub + o, &b);
        if (a) Serial.printf("S %d %lu %s.SUB+0x%03lX 0x%08lX\r\n", boot, t_ms, S_LNK[p].n, (unsigned long)(S_LNK[p].sub + o), (unsigned long)a);
        if (b) Serial.printf("S %d %lu %s.PUB+0x%03lX 0x%08lX\r\n", boot, t_ms, S_LNK[p].n, (unsigned long)(S_LNK[p].pub + o), (unsigned long)b);
      }
}

// bloop N D1 D2 ..: N boots, each started by a radio-core reset (AIRCR), a snapshot D ms after it (several delays allowed)
static void bloop(String args) {
  int saved = HALF; HALF = 10; want_secure = true;
  args.trim(); int sp = args.indexOf(' ');
  int n = (sp < 0 ? args : args.substring(0, sp)).toInt(); if (n <= 0) n = 10;
  unsigned long d[8]; int nd = 0; String rest = sp < 0 ? String("") : args.substring(sp + 1);
  while (rest.length() && nd < 8) { rest.trim(); int s2 = rest.indexOf(' '); d[nd++] = (s2 < 0 ? rest : rest.substring(0, s2)).toInt(); if (s2 < 0) break; rest = rest.substring(s2 + 1); }
  if (!nd) { d[0] = 3000; nd = 1; }
  Serial.printf("BLOOP %d boots, snapshots at", n); for (int k = 0; k < nd; k++) Serial.printf(" %lu", d[k]); Serial.print(" ms\r\n");
  for (int b = 0; b < n; b++) {
    if (!connect_q(false)) { Serial.printf("boot %d: no connection\r\n", b); delay(500); continue; }
    uint32_t air = 0; mem_read(1, 0xE000ED0C, &air);
    mem_write_once(1, 0xE000ED0C, 0x05FA0004 | (air & 0x700));
    unsigned long t0 = millis();
    for (int k = 0; k < nd; k++) {
      while (millis() - t0 < d[k]) {}
      if (!connect_q(false)) { Serial.printf("boot %d: no connection at %lu ms\r\n", b, d[k]); continue; }
      snap(b, d[k], k == nd - 1);
    }
    Serial.printf("boot %d done\r\n", b);
    if (Serial.available()) { while (Serial.available()) Serial.read(); Serial.print("stopped\r\n"); break; }
  }
  Serial.print("BLOOP END\r\n");
  HALF = saved;
}

// bpower N D: N boots that you start by power-cycling the mouse (synchronised on TP1), a snapshot D ms after each
static void bpower(String args) {
  int saved = HALF; HALF = 10; want_secure = true;
  args.trim(); int sp = args.indexOf(' ');
  int n = (sp < 0 ? args : args.substring(0, sp)).toInt(); if (n <= 0) n = 5;
  unsigned long d = sp < 0 ? 3000 : args.substring(sp + 1).toInt();
  Serial.printf("BPOWER %d boots, snapshot at %lu ms: unplug / replug the mouse for each\r\n", n, d);
  for (int b = 0; b < n; b++) {
    Serial.printf("boot %d: power-cycle the mouse now\r\n", b);
    if (!wait_reboot(60000)) { Serial.print("no reboot seen on TP1\r\n"); break; }
    unsigned long t0 = millis();
    while (millis() - t0 < d) {}
    if (!connect_q(false)) { Serial.printf("boot %d: no connection\r\n", b); continue; }
    snap(b, d, true);
    Serial.printf("boot %d done\r\n", b);
  }
  Serial.print("BPOWER END\r\n");
  HALF = saved;
}


// ---------------------------------------------------------------- bootloader entry by the core itself; the app run under the debugger
#define BL_SYSRESET 0x0E053D70u                    // the bootloader's NVIC_SystemReset (factory code, plan/33): dsb; AIRCR = 0x05FA0004 | PRIGROUP
#define RX_BL_SYSRESET 0x0E09FB10u                 // the receiver's: the same routine in its bootloader (0x0E09D000; plan/48), byte for byte
static const uint32_t SYSRESET_WORDS[6] = { 0x8F4FF3BF, 0x4B064905, 0xF40268CA, 0x431362E0, 0xF3BF60CB, 0xBF008F4F };
#define APP_BASE 0x0E067000u

static bool halt_now() {
  mem_write(1, DHCSR, 0xA05F0003);
  return wait_halt(200);
}

// 'bl yes': magic word, then the radio core runs a reset routine itself (a software reset: the selector honours the word)
static void bl_enter(uint32_t sysreset) {
  int saved = HALF; HALF = 10; want_secure = true;
  if (!connect_q(true)) { HALF = saved; return; }
  for (int i = 0; i < 6; i++) {                   // (the routine must be there, byte for byte: a mouse address on the receiver or the other way round stops here)
    uint32_t w = 0;
    if (mem_read(1, sysreset + 4 * i, &w) != 1 || w != SYSRESET_WORDS[i]) {
      Serial.printf("no reset routine at 0x%08lX (word %d = 0x%08lX): wrong device for this command, nothing done\r\n", (unsigned long)sysreset, i, (unsigned long)w);
      HALF = saved; return;
    }
  }
  if (!halt_now()) { Serial.print("could not halt the radio core\r\n"); HALF = saved; return; }
  int k = mem_write(1, 0x2FC0FFFC, 0xA55AA55A);
  uint32_t back = 0; mem_read(1, 0x2FC0FFFC, &back);
  Serial.printf("magic: %s, read back 0x%08lX\r\n", ackname(k), (unsigned long)back);
  if (back != 0xA55AA55A) { resume_clean(); Serial.print("magic not in place: resumed unchanged\r\n"); HALF = saved; return; }
  uint32_t xpsr = 0; reg_read(16, &xpsr);
  reg_write(16, xpsr | (1u << 24));               // (Thumb)
  reg_write(15, sysreset);
  mem_write(1, DEMCR, 0); mem_write(1, FP_CTRL, 0x2);
  mem_write_once(1, DHCSR, 0xA05F0001);           // run: the core resets itself
  delay(20);
  if (connect_q(false)) mem_write(1, DHCSR, 0xA05F0000);
  Serial.print("core ran its reset routine. Now: lsusb | grep -i 373e   (bootloader = b06a)\r\n");
  HALF = saved;
}

// 'runapp': from the bootloader, start the app at its reset vector under the debugger with halt-on-fault armed
static void runapp() {
  int saved = HALF; HALF = 10; want_secure = true;
  if (!connect_q(true)) { HALF = saved; return; }
  if (!halt_now()) { Serial.print("could not halt the radio core\r\n"); HALF = saved; return; }
  uint32_t pc = 0; reg_read(15, &pc);
  if (pc < 0x0E053000u || pc >= APP_BASE) { Serial.printf("halted at 0x%08lX: not in the bootloader (use 'bl yes' first): resumed\r\n", (unsigned long)pc); resume_clean(); HALF = saved; return; }
  for (int i = 0; i < 16; i++) { mem_write(1, 0xE000E180u + 4 * i, 0xFFFFFFFF); mem_write(1, 0xE000E280u + 4 * i, 0xFFFFFFFF); }   // NVIC: all off, none pending
  mem_write(1, 0xE000E010u, 0);                   // SysTick off
  uint32_t sp = 0, rv = 0; mem_read(1, APP_BASE, &sp); mem_read(1, APP_BASE + 4, &rv);
  mem_write(1, 0xE000ED08u, APP_BASE);            // VTOR
  mem_write(1, DEMCR, (1u << 10) | (1u << 9) | (1u << 8) | (1u << 7) | (1u << 6) | (1u << 5) | (1u << 4));
  reg_write(17, sp); reg_write(13, sp);           // MSP, SP
  reg_write(20, 0);                               // CONTROL, FAULTMASK, BASEPRI, PRIMASK = 0
  reg_write(16, 0x01000000);                      // xPSR: Thumb
  reg_write(15, rv & ~1u);
  uint32_t chk = 0; reg_read(15, &chk);
  Serial.printf("app: SP 0x%08lX, reset 0x%08lX; PC set to 0x%08lX; running with halt-on-fault ...\r\n", (unsigned long)sp, (unsigned long)rv, (unsigned long)chk);
  mem_write(1, DHCSR, 0xA05F0001);                // run
  unsigned long t0 = millis(); bool h = false;
  while (millis() - t0 < 4000) { uint32_t d = 0; if (mem_read(1, DHCSR, &d) == 1 && (d & (1u << 17))) { h = true; break; } }
  if (!h) { Serial.print("no fault-halt within 4 s: the app is running (or reset itself)\r\n"); mem_write(1, DEMCR, 0); mem_write(1, DHCSR, 0xA05F0000); HALF = saved; return; }
  Serial.printf("HALTED after %lu ms:\r\n", millis() - t0);
  print_regs();
  Serial.print("left halted (resume: 'rel' then power-cycle, or 'bl yes')\r\n");
  HALF = saved;
}


// 'catchboot': a normal software reset (no magic: selector -> app), halt-on-fault armed in the selector's 50 ms button wait,
// then the app's first fault stops the core with its fault registers and frame intact
static void catchboot() {
  int saved = HALF; HALF = 10; want_secure = true;
  if (!connect_q(true)) { HALF = saved; return; }
  if (!halt_now()) { Serial.print("could not halt the radio core\r\n"); HALF = saved; return; }
  uint32_t xpsr = 0; reg_read(16, &xpsr);
  reg_write(16, xpsr | (1u << 24));
  reg_write(15, BL_SYSRESET);
  mem_write(1, DEMCR, 0); mem_write(1, FP_CTRL, 0x2);
  mem_write_once(1, DHCSR, 0xA05F0001);           // the core resets itself (a software reset: the selector, then the app)
  unsigned long t0 = millis(); bool armed = false;
  while (millis() - t0 < 300) {
    if (!connect_q(false)) continue;
    if (mem_write(1, DHCSR, 0xA05F0001) == 1 &&
        mem_write(1, DEMCR, (1u << 10) | (1u << 9) | (1u << 8) | (1u << 7) | (1u << 6) | (1u << 5) | (1u << 4)) == 1) {
      uint32_t d = 0; mem_read(1, DEMCR, &d); uint32_t pc = 0;
      Serial.printf("armed %lu ms after the reset (DEMCR 0x%08lX)\r\n", millis() - t0, (unsigned long)d); armed = true; break;
    }
  }
  if (!armed) { Serial.print("could not arm after the reset\r\n"); HALF = saved; return; }
  unsigned long t1 = millis(); bool h = false;
  while (millis() - t1 < 4000) { uint32_t d = 0; if (mem_read(1, DHCSR, &d) == 1 && (d & (1u << 17))) { h = true; break; } }
  if (!h) { Serial.print("no fault-halt within 4 s\r\n"); mem_write(1, DEMCR, 0); mem_write(1, DHCSR, 0xA05F0000); HALF = saved; return; }
  Serial.printf("HALTED in a fault %lu ms after arming:\r\n", millis() - t1);
  print_regs();
  uint32_t psp = 0; reg_read(18, &psp);
  Serial.printf("  PSP frame at 0x%08lX:", (unsigned long)psp);
  for (int k = 0; k < 8; k++) { uint32_t v = 0; mem_read(1, psp + 4 * k, &v); Serial.printf(" %08lX", (unsigned long)v); }
  Serial.print("\r\nleft halted (then: 'bl yes')\r\n");
  HALF = saved;
}


// 'reboot': a normal software reset by the core itself (no magic: selector -> app); RAM survives (e.g. the link-mode request)
static void reboot_core() {
  int saved = HALF; HALF = 10; want_secure = true;
  if (!connect_q(true)) { HALF = saved; return; }
  if (!halt_now()) { Serial.print("could not halt the radio core\r\n"); HALF = saved; return; }
  uint32_t xpsr = 0; reg_read(16, &xpsr);
  reg_write(16, xpsr | (1u << 24));
  reg_write(15, BL_SYSRESET);
  mem_write(1, DEMCR, 0); mem_write(1, FP_CTRL, 0x2);
  mem_write_once(1, DHCSR, 0xA05F0001);
  delay(20);
  if (connect_q(false)) mem_write(1, DHCSR, 0xA05F0000);
  dio_rel(); pinMode(CLK, INPUT);
  Serial.print("rebooted\r\n");
  HALF = saved;
}

static uint32_t parse_hex(String s) { s.trim(); return (uint32_t)strtoul(s.c_str(), nullptr, 16); }

// 'probe2 A B S [ap]' (read only): program starts (SP in RAM, reset vector odd and inside A..B+2M) from A to B in steps of S (hex), AP 1 or 0
static void probe2(String args) {
  args.trim();
  int s1 = args.indexOf(' '), s2 = args.indexOf(' ', s1 + 1), s3 = args.indexOf(' ', s2 + 1);
  if (s1 < 0 || s2 < 0) { Serial.print("probe2 <hex from> <hex to> <hex step> [ap]\r\n"); return; }
  uint32_t a = parse_hex(args.substring(0, s1)), b = parse_hex(args.substring(s1 + 1, s2)), st = parse_hex(s3 < 0 ? args.substring(s2 + 1) : args.substring(s2 + 1, s3));
  int ap = s3 < 0 ? 1 : (int)parse_hex(args.substring(s3 + 1));
  if (!st) st = 0x800;
  want_secure = true;
  if (!connect_q(true)) return;
  for (; a < b; a += st) {
    uint32_t sp = 0, rv = 0;
    if (mem_read(ap, a, &sp) != 1 || mem_read(ap, a + 4, &rv) != 1) continue;
    bool spok = (sp & 0xF0000000) == 0x20000000;
    bool rvok = (rv & 1) && rv > a && rv < a + 0x200000;
    if (spok && rvok) Serial.printf("  0x%08lX: SP 0x%08lX  reset 0x%08lX   <-- program start\r\n", (unsigned long)a, (unsigned long)sp, (unsigned long)rv);
    if (Serial.available()) { while (Serial.available()) Serial.read(); Serial.print("probe2 stopped\r\n"); return; }
  }
  Serial.print("probe2 done (read only)\r\n");
}

// 'pcs N [ap]' (no halt): N program-counter samples of the running core from the DWT (DEMCR.TRCENA set for the duration, restored after),
// printed 8 per line as 'P xxxxxxxx ..'. A sample of 0xFFFFFFFF = the core asleep (WFI) or no sample.
static void pcs(String args) {
  args.trim();
  int sp = args.indexOf(' ');
  uint32_t n = (uint32_t)strtoul((sp < 0 ? args : args.substring(0, sp)).c_str(), nullptr, 10);
  int ap = sp < 0 ? 1 : (int)parse_hex(args.substring(sp + 1));
  if (!n) n = 1000;
  want_secure = true;
  if (!connect_q(true)) return;
  uint32_t dm = 0;
  if (mem_read(ap, DEMCR, &dm) != 1) { Serial.print("cannot read DEMCR: no samples\r\n"); return; }
  mem_write(ap, DEMCR, dm | (1u << 24));
  unsigned long t0 = millis(); uint32_t bad = 0;
  for (uint32_t k = 0; k < n; k++) {
    uint32_t p = 0;
    if (mem_read(ap, DWT_PCSR, &p) != 1) { bad++; p = 0; }
    if (k % 8 == 0) Serial.printf("P %lu", millis());                      // (the Teensy's ms at each line's first sample: line them up with host logs)
    Serial.printf(" %08lX", (unsigned long)p);
    if (k % 8 == 7) Serial.print("\r\n");
    if (Serial.available()) { while (Serial.available()) Serial.read(); Serial.print("\r\npcs stopped\r\n"); break; }
  }
  mem_write(ap, DEMCR, dm);
  Serial.printf("\r\npcs done: %lu samples in %lu ms, %lu failed reads; DEMCR restored to 0x%08lX\r\n", (unsigned long)n, millis() - t0, (unsigned long)bad, (unsigned long)dm);
}

// 'watch A N [MS] X1 X2 ...' (plan/61, 2026-12-11): halt the radio core on its next WRITE to A (DWT comparator 0, a data-address
// watchpoint, word), print the Teensy's millis, the core's registers and the words at X1.. while it is halted, resume, re-arm; N hits
// (0: until any input). MS: the halt poll's period (default 20 ms: the debug traffic while waiting is one DHCSR read per period).
// Writes only debug registers (DHCSR, DEMCR, DWT COMP0 / FUNCTION0); all of them put back at the end.
static void watch(String args) {
  args.trim();
  String tok[40]; int nt = 0;
  while (args.length() && nt < 40) { int sp = args.indexOf(' '); tok[nt++] = sp < 0 ? args : args.substring(0, sp); if (sp < 0) break; args = args.substring(sp + 1); args.trim(); }
  if (nt < 2) { Serial.print("watch A N [MS] X1 X2 ... (hex A, decimal N and MS)\r\n"); return; }
  uint32_t a = parse_hex(tok[0]), n = (uint32_t)strtoul(tok[1].c_str(), nullptr, 10), ms = 20; int first = 2;
  if (nt > 2 && tok[2].length() <= 4) { ms = (uint32_t)strtoul(tok[2].c_str(), nullptr, 10); first = 3; if (!ms) ms = 20; }
  want_secure = true;
  if (!connect_q(true)) return;
  uint32_t dm = 0;
  if (mem_read(1, DEMCR, &dm) != 1) { Serial.print("cannot read DEMCR: nothing armed\r\n"); return; }
  mem_write(1, DHCSR, 0xA05F0001);                 // halting debug on, the core running
  mem_write(1, DEMCR, dm | (1u << 24));            // TRCENA: the DWT
  mem_write(1, DWT_COMP0, a);
  mem_write(1, DWT_FUNC0, (2u << 10) | (1u << 4) | 0x5u);   // word, action: a debug event (halt), match: data address, write
  uint32_t fn = 0; mem_read(1, DWT_FUNC0, &fn);
  Serial.printf("armed: write to 0x%08lX, FUNCTION0 0x%08lX, poll %lu ms, %lu hits (0: until input)\r\n", (unsigned long)a, (unsigned long)fn, (unsigned long)ms, (unsigned long)n);
  uint32_t hits = 0, polls = 0;
  while (n == 0 || hits < n) {
    if (Serial.available()) { while (Serial.available()) Serial.read(); Serial.print("watch stopped\r\n"); break; }
    uint32_t d = 0;
    if (mem_read(1, DHCSR, &d) != 1 || !(d & (1u << 17))) { polls++; delay(ms); continue; }
    unsigned long t = millis();
    uint32_t pc = 0, lr = 0, xpsr = 0;                // (three registers only: a hit holds the core for as long as the reads take, 2026-12-11)
    reg_read(15, &pc); reg_read(14, &lr); reg_read(16, &xpsr);
    Serial.printf("HIT %lu at %lu ms (after %lu polls): pc %08lX lr %08lX xpsr %08lX\r\n", (unsigned long)++hits, t, (unsigned long)polls,
                  (unsigned long)pc, (unsigned long)lr, (unsigned long)xpsr);
    Serial.print("W");
    for (int k = first; k < nt; k++) { uint32_t x = parse_hex(tok[k]), v = 0; int ok = mem_read(1, x, &v); Serial.printf(ok == 1 ? " %08lX=%08lX" : " %08lX=ERR", (unsigned long)x, (unsigned long)v); }
    Serial.printf("\r\nheld %lu ms\r\n", millis() - t);
    mem_read(1, DWT_FUNC0, &fn);                    // (MATCHED clears on read)
    mem_write(1, DHCSR, 0xA05F0001);               // resume, halting debug stays on (re-armed)
    polls = 0;
  }
  mem_write(1, DWT_FUNC0, 0);
  mem_write(1, DEMCR, dm);
  uint32_t d = 0; mem_read(1, DHCSR, &d);
  if (d & (1u << 17)) mem_write(1, DHCSR, 0xA05F0001);
  mem_write(1, DHCSR, 0xA05F0000);                 // halting debug off
  Serial.printf("watch done: %lu hits; FUNCTION0 off, DEMCR 0x%08lX, halting debug off\r\n", (unsigned long)hits, (unsigned long)dm);
}

// wake's edge state (cycle stamps; micros for the quiet, which can be longer than the cycle counter's 7 s wrap)
static volatile uint32_t wk_ncs_last, wk_mot_us, wk_on_c, wk_before, wk_after[3], wk_gap_ms, wk_gap_set; static volatile int wk_state, wk_na;
static volatile uint32_t wk_read_last;                      // (a read's start: an NCS fall >= 100 us after the one before; the lock's P writes follow a read within ~60 us)
static volatile uint32_t wk_nany, wk_first_any, wk_nmot;
static void wk_ncs() { uint32_t c = ARM_DWT_CYCCNT; if (wk_state == 1) { if (!wk_nany++) wk_first_any = c - wk_on_c; } if (c - wk_ncs_last > 60000u) { if (wk_state == 1 && wk_na < 3) wk_after[wk_na++] = c - wk_on_c; wk_read_last = c; } wk_ncs_last = c; }
static void wk_mot() { uint32_t c = ARM_DWT_CYCCNT, u = micros(); if (wk_state == 0 && u - wk_mot_us > wk_gap_set * 1000u) { wk_on_c = c; wk_before = c - wk_read_last; wk_gap_ms = (u - wk_mot_us) / 1000u; wk_na = 0; wk_nany = 0; wk_nmot = 0; wk_state = 1; } else if (wk_state == 1) wk_nmot++; wk_mot_us = u; }

// frxe's edge log: cycle stamp with the tag in bit 0 (0 NCS falling, 1 MOTION falling)
#define FE_MAX 6000
static volatile uint32_t fe_t[FE_MAX]; static volatile int fe_n;
// 'rgap' (2026-12-11): the sensor's reads watched from outside (no firmware on the mouse involved): NCS falls (pin 18) grouped into reads (a fall
// more than RG_JOIN cycles after the last one starts a new read; the frame lock's P write is 3 more falls ~15 us after the burst), each read's
// interval binned, every interval over the threshold queued with its time and the falls in the read before it; MOTION falls (pin 16) counted
#define RG_JOIN 60000u                                       /* 100 us at 600 MHz */
#define RG_Q 64
static volatile uint32_t rg_last, rg_read, rg_n, rg_min, rg_h[34], rg_qt[RG_Q], rg_qg[RG_Q], rg_qf[RG_Q], rg_qn, rg_falls, rg_mot, rg_max;
static volatile uint32_t rg_fpr[8];
static void rg_ncs() {
  uint32_t c = ARM_DWT_CYCCNT;
  if (c - rg_last > RG_JOIN) {
    if (rg_n) {
      uint32_t g = c - rg_read, us = g / 600u;
      rg_h[us / 50u < 33u ? us / 50u : 33u]++;
      if (g > rg_max) rg_max = g;
      if (us >= rg_min) { uint32_t k = rg_qn; if (k < RG_Q) { rg_qt[k] = millis(); rg_qg[k] = g; rg_qf[k] = rg_falls; } rg_qn = k + 1; }
    }
    rg_fpr[rg_falls < 7 ? rg_falls : 7]++;
    rg_n++; rg_read = c; rg_falls = 0;
  }
  rg_falls++; rg_last = c;
}
static void rg_motf() { rg_mot++; }
static void fe_ncs() { uint32_t c = ARM_DWT_CYCCNT; int k = fe_n; if (k < FE_MAX) fe_t[k] = c & ~1u; fe_n = k + 1; }
static void fe_mot() { uint32_t c = ARM_DWT_CYCCNT; int k = fe_n; if (k < FE_MAX) fe_t[k] = c | 1u; fe_n = k + 1; }

// ---------------------------------------------------------------- DEBUGWAIT (plan/61 s12): the application core held halted from boot
// CTRL-AP (AP4, rev 2) offsets from Nordic's nrfutil-device 2.24.0; BOOTMODE format from sdk-nrf ug_nrf54h20_ironside_boot.rst:
// bits 3-1 OPCODE (ERASEALL = 1, DEBUGWAIT = 2). The ONLY value ever written to BOOTMODE here is 0x4 (DEBUGWAIT) or 0 (clear):
// 0x2 would be ERASEALL. BOOTMODE is retained across resets: every exit path below clears it.
#define CTRLAP_RESET 0x00
#define CTRLAP_BOOTMODE 0x20
#define CTRLAP_BOOTSTATUS 0x38
static const uint32_t BOOTMODE_DEBUGWAIT = 2u << 1;
static_assert(BOOTMODE_DEBUGWAIT == 0x4u, "DEBUGWAIT must be OPCODE 2 in bits 3-1; 0x2 would be ERASEALL");
#define APP_CPUWAIT 0x5201150Cu                    // application CPUCONF (secure) + 0x50C

static bool bm_clear() {
  for (int t = 0; t < 5; t++) {
    if (t) { connect_q(false); delay(20); }
    uint32_t v = 0xFFFFFFFFu;
    if (ap_reg_wr(4, CTRLAP_BOOTMODE, 0) == 1 && ap_reg_rd(4, CTRLAP_BOOTMODE, &v) == 1 && v == 0) { Serial.print("BOOTMODE cleared (reads 0)\r\n"); return true; }
  }
  Serial.print("!! BOOTMODE NOT confirmed clear: run 'bmclear' (it is retained across resets)\r\n");
  return false;
}

static void debugwait() {
  want_secure = true;
  if (!connect_q(true)) return;
  uint32_t bm = 0xFFFFFFFFu, bs = 0;
  int k1 = ap_reg_rd(4, CTRLAP_BOOTMODE, &bm), k2 = ap_reg_rd(4, CTRLAP_BOOTSTATUS, &bs);
  Serial.printf("before: BOOTMODE 0x%08lX (%s), BOOTSTATUS 0x%08lX (%s)\r\n", (unsigned long)bm, ackname(k1), (unsigned long)bs, ackname(k2));
  if (k1 != 1 || k2 != 1 || bm != 0 || ((bs >> 24) & 0xF) != 0xC) { Serial.print("refused: expected BOOTMODE 0 and BOOTSTAGE 0xC (IronSide SE >= 20)\r\n"); return; }
  int kw = ap_reg_wr(4, CTRLAP_BOOTMODE, BOOTMODE_DEBUGWAIT);
  uint32_t rb = 0; int kr = ap_reg_rd(4, CTRLAP_BOOTMODE, &rb);
  Serial.printf("BOOTMODE <- 0x%lX (%s), reads 0x%08lX (%s)\r\n", (unsigned long)BOOTMODE_DEBUGWAIT, ackname(kw), (unsigned long)rb, ackname(kr));
  if (kw != 1 || kr != 1 || rb != BOOTMODE_DEBUGWAIT) { Serial.print("refused: read-back differs; clearing\r\n"); bm_clear(); return; }
  int ka = ap_reg_wr(4, CTRLAP_RESET, 1); delay(5); int kb = ap_reg_wr(4, CTRLAP_RESET, 0);
  Serial.printf("CTRL-AP RESET 1 (%s), 0 (%s)\r\n", ackname(ka), ackname(kb));
  unsigned long t0 = millis(); uint32_t last = 0xFFFFFFFFu; bool done = false;
  while (millis() - t0 < 5000) {
    uint32_t s = 0; int k = ap_reg_rd(4, CTRLAP_BOOTSTATUS, &s);
    if (k != 1) { connect_q(false); delay(10); continue; }
    if (s != last) { Serial.printf("%5lu ms BOOTSTATUS 0x%08lX\r\n", millis() - t0, (unsigned long)s); last = s; }
    if (((s >> 24) & 0xF) == 0xC && ((s >> 12) & 7) != 0) {
      Serial.printf("command done: CMDOPCODE %lu, CMDERROR %lu, BOOTERROR 0x%02lX, SECONDARYMODE %lu\r\n", (unsigned long)((s >> 12) & 7),
                    (unsigned long)((s >> 9) & 7), (unsigned long)(s & 0xFF), (unsigned long)((s >> 8) & 1));
      done = true; break;
    }
    delay(10);
  }
  if (!done) Serial.print("no command status within 5 s\r\n");
  bm_clear();
  uint32_t ida = 0; int ki = ap_reg_rd(0, 0xFC, &ida);
  Serial.printf("AP0 IDR 0x%08lX (%s). Next: 'apread1 0 E000EDF0' (DHCSR), then 'appgo yes' to release the app core\r\n", (unsigned long)ida, ackname(ki));
}

// ---------------------------------------------------------------- 'mramtest yes' (plan/61 s12, plan/58 step 3): can AP0 write MRAM_11 at PERIPHCONF?
// Only with the app core held (CPUWAIT 1, after 'debugwait yes'). Writes, each one TAR + DRW + RDBUFF, no retry, aborted on WAIT / FAULT:
//   1. scratch line MT_SCRATCH (the erased gap between the store's end 0x0E1FD7FF and PERIPHCONF): must read all FFFFFFFF first;
//      pattern written, read back, then FFFFFFFF written back and read back.
//   2. MT_TAIL, a line in PERIPHCONF's erased tail (174 entries end at 0x0E1FE570): must read all FFFFFFFF; FFFFFFFF written over it
//      (no change in content), read back.
#define MT_SCRATCH 0x0E1FDFF0u
#define MT_TAIL    0x0E1FE800u
static int ap0_wr1(uint32_t addr, uint32_t v) {      // one AP0 word write; returns the first non-OK ack or 1
  int k = dp_write(0x8, 0); if (k != 1) return k;
  uint32_t a = addr; k = xfer1(1, 0, 0x4, &a); if (k != 1) return k;
  k = xfer1(1, 0, 0xC, &v); if (k != 1) return k;
  uint32_t r = 0; int n = 0; for (;;) { k = xfer1(0, 1, 0xC, &r); if (k != 2 || ++n >= 2000) break; }
  return k;
}
static int ap0_rd1(uint32_t addr, uint32_t *v) {
  int k = dp_write(0x8, 0); if (k != 1) return k;
  uint32_t a = addr; k = xfer1(1, 0, 0x4, &a); if (k != 1) return k;
  uint32_t d = 0; k = xfer1(1, 1, 0xC, &d); if (k != 1) return k;
  int n = 0; for (;;) { k = xfer1(0, 1, 0xC, v); if (k != 2 || ++n >= 2000) break; }
  return k;
}
static bool mt_line(uint32_t a, uint32_t w[4], const char *what) {   // read a 16-byte line
  for (int i = 0; i < 4; i++) { int k = ap0_rd1(a + 4 * i, &w[i]); if (k != 1) { Serial.printf("%s: read 0x%08lX %s\r\n", what, (unsigned long)(a + 4 * i), ackname(k)); dp_write(0x0, 0x1F); return false; } }
  Serial.printf("%s 0x%08lX: %08lX %08lX %08lX %08lX\r\n", what, (unsigned long)a, (unsigned long)w[0], (unsigned long)w[1], (unsigned long)w[2], (unsigned long)w[3]);
  return true;
}
static bool mt_write(uint32_t a, const uint32_t w[4], const char *what) {
  for (int i = 0; i < 4; i++) { int k = ap0_wr1(a + 4 * i, w[i]); if (k != 1) { Serial.printf("%s: write 0x%08lX %s\r\n", what, (unsigned long)(a + 4 * i), ackname(k)); dp_write(0x0, 0x1F); return false; } }
  uint32_t r[4]; if (!mt_line(a, r, what)) return false;
  for (int i = 0; i < 4; i++) if (r[i] != w[i]) { Serial.printf("%s: read-back differs at word %d\r\n", what, i); return false; }
  return true;
}
static void mramtest(int mode) {               // mode 0 the full test; 1 the pattern only (left in place); 2 the scratch line back to FFFFFFFF only
  want_secure = true;
  if (!connect_q(true)) return;
  if (csw_apply(0) != 1) { Serial.print("AP0 CSW not applied\r\n"); return; }
  uint32_t cw = 0; int k = ap0_rd1(APP_CPUWAIT, &cw);
  if (k != 1 || cw != 1) { Serial.printf("refused: CPUWAIT %lu (%s): hold the app core first ('debugwait yes')\r\n", (unsigned long)cw, ackname(k)); if (k != 1) dp_write(0x0, 0x1F); return; }
  const uint32_t FF[4] = {0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu};
  const uint32_t PAT[4] = {0xA5A50001u, 0x5A5A0002u, 0xA5A50003u, 0x5A5A0004u};
  uint32_t w[4];
  if (!mt_line(MT_SCRATCH, w, "scratch before")) return;
  if (mode == 2) {
    for (int i = 0; i < 4; i++) if (w[i] != 0xFFFFFFFFu && w[i] != PAT[i]) { Serial.print("refused: scratch line holds neither the pattern nor FFFFFFFF\r\n"); return; }
    Serial.printf("mramtest clr: %s\r\n", mt_write(MT_SCRATCH, FF, "scratch restored") ? "OK" : "FAILED (!!)"); return;
  }
  for (int i = 0; i < 4; i++) if (w[i] != 0xFFFFFFFFu) { Serial.print("refused: scratch line not erased\r\n"); return; }
  if (mode == 1) { Serial.printf("mramtest set: %s\r\n", mt_write(MT_SCRATCH, PAT, "scratch pattern") ? "OK" : "FAILED"); return; }
  if (!mt_line(MT_TAIL, w, "tail before")) return;
  for (int i = 0; i < 4; i++) if (w[i] != 0xFFFFFFFFu) { Serial.print("refused: tail line not erased\r\n"); return; }
  bool ok1 = mt_write(MT_SCRATCH, PAT, "scratch pattern");
  bool ok2 = mt_write(MT_SCRATCH, FF, "scratch restored");
  if (!ok2) { delay(5); ok2 = mt_write(MT_SCRATCH, FF, "scratch restored (retry)"); }
  bool ok3 = ok1 ? mt_write(MT_TAIL, FF, "tail rewritten") : false;
  Serial.printf("mramtest: scratch pattern %s, scratch restored %s, table tail %s\r\n", ok1 ? "OK" : "FAILED", ok2 ? "OK" : "FAILED (!!)", ok1 ? (ok3 ? "OK" : "FAILED") : "not tried");
}

// ---------------------------------------------------------------- PERIPHCONF rehearsal (plan/58 step 4): one entry IronSide should refuse
// The vendor's 174 entries end at 0x0E1FE570 (last pair 5F9C0518 00030130 at 0x0E1FE568). The rehearsal entry goes in the next line:
// {TIMER130.PRESCALER (0x5F9A2510), 4 (its reset value), FFFFFFFF, FFFFFFFF}: not an SPU / PPIB / CTRLSEL / map register, so refused
// (expected); if IronSide accepted it anyway it writes the prescaler's reset value before the radio core (which sets TIMER130 itself) runs.
// pcadd / pcdel only with the app core held (CPUWAIT 1), through AP0; pcdel only clears that line (rehearsal entry or already erased).
#define PC_PREV 0x0E1FE568u
#define PC_SLOT 0x0E1FE570u
static const uint32_t PC_ENTRY[4] = {0x5F9A2510u, 0x00000004u, 0xFFFFFFFFu, 0xFFFFFFFFu};
// The real one (plan/58): SPU133 FEATURE.DPPIC.CH[0] = 0x00030100 (DPPIC133 channel 0 to the radio core, owner 3), the vendor's own value
// for SPU132 / SPU134 channels 0, 2, 3 (entries 145-147, 167-169).
static const uint32_t PC_DPPI[4] = {0x5F9A0680u, 0x00030100u, 0xFFFFFFFFu, 0xFFFFFFFFu};
static bool ap0_held() {
  want_secure = true;
  if (!connect_q(true)) return false;
  if (csw_apply(0) != 1) { Serial.print("AP0 CSW not applied\r\n"); return false; }
  uint32_t cw = 0; int k = ap0_rd1(APP_CPUWAIT, &cw);
  if (k != 1 || cw != 1) { Serial.printf("refused: CPUWAIT %lu (%s): the app core is not held\r\n", (unsigned long)cw, ackname(k)); if (k != 1) dp_write(0x0, 0x1F); return false; }
  return true;
}
static void pcedit(bool add, const uint32_t *E = PC_ENTRY) {
  if (!ap0_held()) return;
  uint32_t p[2], w[4];
  for (int i = 0; i < 2; i++) { int k = ap0_rd1(PC_PREV + 4 * i, &p[i]); if (k != 1) { Serial.printf("read %s\r\n", ackname(k)); dp_write(0x0, 0x1F); return; } }
  if (p[0] != 0x5F9C0518u || p[1] != 0x00030130u) { Serial.printf("refused: last vendor entry reads %08lX %08lX, expected 5F9C0518 00030130\r\n", (unsigned long)p[0], (unsigned long)p[1]); return; }
  if (!mt_line(PC_SLOT, w, "slot before")) return;
  bool ff = true, ent = true, ent2 = true;
  for (int i = 0; i < 4; i++) { if (w[i] != 0xFFFFFFFFu) ff = false; if (w[i] != PC_ENTRY[i]) ent = false; if (w[i] != PC_DPPI[i]) ent2 = false; }
  if (add) {
    if (!ff) { Serial.print("refused: slot line not erased\r\n"); return; }
    Serial.printf("pcadd: %s\r\n", mt_write(PC_SLOT, E, "slot written") ? "OK" : "FAILED");
  } else {
    if (!ff && !ent && !ent2) { Serial.print("refused: slot holds something other than the rehearsal or the DPPI entry\r\n"); return; }
    const uint32_t FF[4] = {0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu, 0xFFFFFFFFu};
    Serial.printf("pcdel: %s\r\n", mt_write(PC_SLOT, FF, "slot erased") ? "OK" : "FAILED (!!)");
  }
}
static void bootrep() {                            // BOOTSTATUS (CTRL-AP) and, if the app core is held, the app's boot report (RAM20 0x2F88FD00)
  want_secure = true;
  if (!connect_q(true)) return;
  uint32_t s = 0; int k = ap_reg_rd(4, CTRLAP_BOOTSTATUS, &s);
  Serial.printf("BOOTSTATUS 0x%08lX (%s): stage 0x%lX seq %lu cmd %lu cmderr %lu secondary %lu BOOTERROR 0x%02lX\r\n", (unsigned long)s, ackname(k),
                (unsigned long)((s >> 24) & 0xF), (unsigned long)((s >> 15) & 0x7F), (unsigned long)((s >> 12) & 7), (unsigned long)((s >> 9) & 7),
                (unsigned long)((s >> 8) & 1), (unsigned long)(s & 0xFF));
  if (csw_apply(0) != 1) return;
  uint32_t cw = 0; k = ap0_rd1(APP_CPUWAIT, &cw);
  if (k != 1) { dp_write(0x0, 0x1F); Serial.print("app core not reachable (not held?): report skipped\r\n"); return; }
  Serial.printf("app CPUWAIT %lu\r\n", (unsigned long)cw);
  if (cw != 1) { Serial.print("app core running: report skipped (AP0 on a running app core can hang the port)\r\n"); return; }
  for (int i = 0; i < 16; i++) {
    uint32_t v = 0; k = ap0_rd1(0x2F88FD00u + 4 * i, &v);
    if (k != 1) { Serial.printf("report +0x%02X %s\r\n", 4 * i, ackname(k)); dp_write(0x0, 0x1F); return; }
    Serial.printf("report +0x%02X 0x%08lX\r\n", 4 * i, (unsigned long)v);
  }
}
static void ctrlreset() {                          // a plain CTRL-AP reset (no boot command): BOOTMODE must read 0
  want_secure = true;
  if (!connect_q(true)) return;
  uint32_t bm = 0xFFFFFFFFu; int k = ap_reg_rd(4, CTRLAP_BOOTMODE, &bm);
  if (k != 1 || bm != 0) { Serial.printf("refused: BOOTMODE 0x%08lX (%s)\r\n", (unsigned long)bm, ackname(k)); return; }
  int ka = ap_reg_wr(4, CTRLAP_RESET, 1); delay(5); int kb = ap_reg_wr(4, CTRLAP_RESET, 0);
  Serial.printf("CTRL-AP RESET 1 (%s), 0 (%s); waiting 1 s\r\n", ackname(ka), ackname(kb));
  delay(1000);
  bootrep();
}

// 'apwr1 AP ADDR VAL yes' (plan/64 step 2): ONE write through an AP and its read-back, each transfer once, aborted on WAIT / FAULT. For AP0 only
// with the app core held. Used by work/hw_survey.py --pins on disabled peripherals' PSEL registers (each restored by the tool).
static int apX_wr1(int ap, uint32_t addr, uint32_t v) {
  int k = dp_write(0x8, (uint32_t)ap << 24); if (k != 1) return k;
  uint32_t a = addr; k = xfer1(1, 0, 0x4, &a); if (k != 1) return k;
  k = xfer1(1, 0, 0xC, &v); if (k != 1) return k;
  uint32_t r = 0; int n = 0; for (;;) { k = xfer1(0, 1, 0xC, &r); if (k != 2 || ++n >= 2000) break; }
  return k;
}
static int apX_rd1(int ap, uint32_t addr, uint32_t *v) {
  int k = dp_write(0x8, (uint32_t)ap << 24); if (k != 1) return k;
  uint32_t a = addr; k = xfer1(1, 0, 0x4, &a); if (k != 1) return k;
  uint32_t d = 0; k = xfer1(1, 1, 0xC, &d); if (k != 1) return k;
  int n = 0; for (;;) { k = xfer1(0, 1, 0xC, v); if (k != 2 || ++n >= 2000) break; }
  return k;
}
static void apwr1(String args) {
  int s1 = args.indexOf(' '), s2 = s1 < 0 ? -1 : args.indexOf(' ', s1 + 1), s3 = s2 < 0 ? -1 : args.indexOf(' ', s2 + 1);
  if (s1 < 0 || s2 < 0 || s3 < 0 || args.substring(s3 + 1) != "yes") { Serial.print("apwr1 <ap> <hex addr> <hex value> yes\r\n"); return; }
  int ap = (int)parse_hex(args.substring(0, s1)); uint32_t addr = parse_hex(args.substring(s1 + 1, s2)), v = parse_hex(args.substring(s2 + 1, s3));
  want_secure = true;
  if (!connect_q(true)) return;
  if (csw_apply(ap) != 1) { Serial.print("CSW not applied\r\n"); return; }
  if (ap == 0) { uint32_t cw = 0; int k = apX_rd1(0, APP_CPUWAIT, &cw); if (k != 1 || cw != 1) { Serial.print("refused: the app core is not held\r\n"); if (k != 1) dp_write(0x0, 0x1F); return; } }
  int kw = apX_wr1(ap, addr, v); uint32_t rb = 0; int kr = kw == 1 ? apX_rd1(ap, addr, &rb) : 0;
  Serial.printf("APWR AP%d 0x%08lX <- 0x%08lX: write %s, read %s -> 0x%08lX\r\n", ap, (unsigned long)addr, (unsigned long)v, ackname(kw), kw == 1 ? ackname(kr) : "-", (unsigned long)rb);
  if (kw != 1 || kr != 1) dp_write(0x0, 0x1F);
}

static void appgo() {                              // CPUWAIT = 0 on the application core: one AP0 write, aborted on WAIT / FAULT
  want_secure = true;
  if (!connect_q(true)) return;
  int kc = csw_apply(0);
  int k0 = dp_write(0x8, 0);
  uint32_t a = APP_CPUWAIT; int k1 = xfer1(1, 0, 0x4, &a);
  uint32_t z = 0; int k2 = (k1 == 1) ? xfer1(1, 0, 0xC, &z) : 0;
  uint32_t v = 0; int k3 = 0, nwait = 0;
  if (k2 == 1) { for (;;) { k3 = xfer1(0, 1, 0xC, &v); if (k3 != 2 || ++nwait >= 2000) break; } }   // RDBUFF: the posted write's completion
  Serial.printf("CPUWAIT <- 0: CSW %s, select %s, TAR %s, DRW %s, RDBUFF %s (%d WAITs)\r\n", ackname(kc), ackname(k0), ackname(k1),
                k1 == 1 ? ackname(k2) : "-", k2 == 1 ? ackname(k3) : "-", nwait);
  if (k1 != 1 || k2 != 1 || k3 != 1) { int ka = dp_write(0x0, 0x1F); Serial.printf("aborted (%s)\r\n", ackname(ka)); }
}

static void handle(String c) {
  c.trim();
  if (!c.length()) return;
  if (c == "info") info();
  else if (c == "probe") probe();
  else if (c.startsWith("probe2 ")) probe2(c.substring(7));
  else if (c.startsWith("pcs")) pcs(c.substring(3));
  else if (c.startsWith("watch ")) watch(c.substring(6));
  else if (c.startsWith("poke ")) {                          // 'poke A V': one 32-bit write by the debugger to the radio core's address A (hex), read back
    String a = c.substring(5); a.trim(); int sp = a.indexOf(' ');
    if (sp < 0) { Serial.print("poke <hex addr> <hex value>\r\n"); return; }
    uint32_t ad = parse_hex(a.substring(0, sp)), v = parse_hex(a.substring(sp + 1)), back = 0; want_secure = true;
    if (!connect_q(true)) return;
    int k = mem_write(1, ad, v); mem_read(1, ad, &back);
    Serial.printf("poke 0x%08lX = 0x%08lX: %s, read back 0x%08lX done\r\n", (unsigned long)ad, (unsigned long)v, ackname(k), (unsigned long)back);
  }
  else if (c.startsWith("gpulse ")) {                     // 'gpulse US' (2026-12-17, plan/73 B1): the radio core's P2.08 (sensor_init's 0x48: OUTCLR / OUTSET) low for US us,
    uint32_t us = parse_hex(c.substring(7)); want_secure = true; //  timed here (two back-to-back debugger writes): sensor_init pulses it low 1.5 ms (0x5DC) at every boot
    if (us > 0x4E20) { Serial.print("gpulse: <= 0x4E20 us (hex)\r\n"); return; }
    if (!connect_q(true)) return;
    uint32_t c0 = ARM_DWT_CYCCNT; int k1 = mem_write_once(1, 0x5F938408u, 0x100u); uint32_t c1 = ARM_DWT_CYCCNT;
    while ((ARM_DWT_CYCCNT - c1) / 600u < us) { }
    uint32_t c2 = ARM_DWT_CYCCNT; int k2 = mem_write_once(1, 0x5F938404u, 0x100u); uint32_t c3 = ARM_DWT_CYCCNT;
    Serial.printf("gpulse: clr %s (%lu us), low %lu..%lu us, set %s done\r\n", ackname(k1), (unsigned long)((c1 - c0) / 600u),
                  (unsigned long)((c2 - c1) / 600u), (unsigned long)((c3 - c0) / 600u), ackname(k2));
  }
  else if (c.startsWith("pull ")) {                       // 'pull d|u|n': pin 14's internal pull for the light commands (d: the phototransistor's load)
    char m = c.length() > 5 ? c[5] : 'n';
    PULL14 = m == 'd' ? INPUT_PULLDOWN : m == 'u' ? INPUT_PULLUP : INPUT;
    pinMode(14, PULL14);
    Serial.printf("pin 14: %s\r\n", m == 'd' ? "pull-down" : m == 'u' ? "pull-up" : "no pull");
  }
  else if (c.startsWith("adc")) {                          // 'adc [S] [pin]': the ADC on pin 14 (A0; or the given pin) ten times a second for S seconds (default 5): volts, then min / max /
                                                              // mean of the whole run at full speed in between (the light probe's orientation and placement, plan/51 / plan/57)
    String a = c.substring(3); a.trim();
    int sp = a.indexOf(' ');
    int secs = a.length() ? a.substring(0, sp < 0 ? a.length() : sp).toInt() : 5, pin = sp < 0 ? 14 : a.substring(sp + 1).toInt();
    bool forever = a.length() && secs == 0;               // ('adc 0': until anything arrives on the serial line)
    if (!forever && (secs <= 0 || secs > 60)) secs = 5;
    if (pin == 2 || pin == 3 || pin == 15 || pin == 17) { Serial.print("adc: not an SWD pin\r\n"); return; }
    pinMode(pin, pin == 14 ? PULL14 : INPUT); analogReadResolution(12); analogReadAveraging(1);
    for (int k = 0; forever || k < secs * 10; k++) {
      unsigned long t_end = millis() + 100; uint32_t n = 0, sum = 0; int mn = 4095, mx = 0;
      while ((long)(t_end - millis()) > 0) { int v = analogRead(pin); n++; sum += v; if (v < mn) mn = v; if (v > mx) mx = v; }
      Serial.printf("A%d  mean %.3f V  min %.3f  max %.3f  (%lu samples)\r\n", pin, sum * 3.3f / 4095.0f / n, mn * 3.3f / 4095.0f, mx * 3.3f / 4095.0f, (unsigned long)n);
      if (Serial.available()) { while (Serial.available()) Serial.read(); break; }
    }
    analogReadResolution(10);
  }
  else if (c.startsWith("ledtest")) {                       // 'ledtest S': an LED from 3.3 V to A0 (10 k to GND): pin HIGH = LED off, input = dim on (never LOW: no series resistor)
    int secs = c.length() > 8 ? c.substring(8).toInt() : 10; if (secs < 1 || secs > 120) secs = 10;
    analogReadResolution(12);
    for (int k = 0; k < secs; k++) {
      pinMode(14, OUTPUT); digitalWrite(14, HIGH); Serial.print("LED off (pin high)\r\n");
      delay(500); if (Serial.available()) break;
      pinMode(14, INPUT); delay(20); int v = analogRead(14); Serial.printf("LED dim on: pin %.2f V\r\n", v * 3.3 / 4095);
      delay(480); if (Serial.available()) break;
    }
    pinMode(14, INPUT); Serial.print("ledtest done\r\n");
  }
  else if (c.startsWith("wake")) {                         // 'wake K GAP': K motion starts after >= GAP ms without a MOTION fall (pin 16): per start the time since the last read
                                                              // (NCS fall, pin 18) and to the next 3 reads, us (cycle stamps); stops after K or on any input (work/wake.py)
    int sp = c.indexOf(' ', 5); int k = c.length() > 5 ? c.substring(5).toInt() : 5; int gap = sp > 0 ? c.substring(sp + 1).toInt() : 200;
    if (k < 1 || k > 50) k = 5; if (gap < 5) gap = 200;
    pinMode(18, INPUT); pinMode(16, INPUT); ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    wk_gap_set = gap; wk_state = 0; wk_mot_us = micros(); wk_ncs_last = wk_read_last = ARM_DWT_CYCCNT;
    attachInterrupt(digitalPinToInterrupt(18), wk_ncs, FALLING); attachInterrupt(digitalPinToInterrupt(16), wk_mot, FALLING);
    Serial.printf("WAKE waiting for %d motion starts after >= %d ms quiet (W quiet_ms since_last_read_us next_reads_us...)\r\n", k, gap);
    int got = 0; uint32_t t_on = 0;
    while (got < k && !Serial.available()) {
      if (wk_state == 1) {
        if (!t_on) t_on = millis();
        if (wk_na >= 3 || millis() - t_on > 5000) {
          noInterrupts(); int na = wk_na; uint32_t b = wk_before, gm = wk_gap_ms, a0 = wk_after[0], a1 = wk_after[1], a2 = wk_after[2]; interrupts();
          Serial.printf("X ncs_any %lu first_any_us %.1f motion_falls_after %lu\r\n", (unsigned long)wk_nany, wk_nany ? wk_first_any / 600.0 : -1.0, (unsigned long)wk_nmot);
          Serial.printf("W %lu %.2f", (unsigned long)gm, b / 600.0);
          uint32_t aa[3] = {a0, a1, a2}; for (int j = 0; j < na; j++) Serial.printf(" %.2f", aa[j] / 600.0);
          Serial.print("\r\n"); got++; t_on = 0; wk_state = 0;
        }
      }
    }
    detachInterrupt(digitalPinToInterrupt(18)); detachInterrupt(digitalPinToInterrupt(16));
    Serial.print("WAKE done\r\n");
  }
  else if (c.startsWith("rgap")) {                         // 'rgap S MIN': for S seconds (0: until any input) every sensor read (NCS falls, pin 18) timed; each interval >= MIN us
                                                              // printed as it happens (G ms_since_start gap_us falls_in_the_read_before), a summary at the end
    int sp = c.indexOf(' ', 5); int secs = c.length() > 5 ? c.substring(5).toInt() : 60; int mn = sp > 0 ? c.substring(sp + 1).toInt() : 400;
    if (secs < 0) secs = 60; if (mn < 50) mn = 400;
    pinMode(18, INPUT); pinMode(16, INPUT); ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    noInterrupts(); rg_n = 0; rg_qn = 0; rg_falls = 0; rg_mot = 0; rg_max = 0; rg_min = mn; rg_last = ARM_DWT_CYCCNT;
    for (int k = 0; k < 34; k++) rg_h[k] = 0; for (int k = 0; k < 8; k++) rg_fpr[k] = 0; interrupts();
    uint32_t m0 = millis(), shown = 0, tick = m0;
    attachInterrupt(digitalPinToInterrupt(18), rg_ncs, FALLING); attachInterrupt(digitalPinToInterrupt(16), rg_motf, FALLING);
    Serial.printf("RGAP %d s, gaps >= %d us (G ms gap_us falls_before)\r\n", secs, mn);
    uint32_t lastn = 0, lastm = 0;
    while (!Serial.available() && (secs == 0 || millis() - m0 < (uint32_t)secs * 1000u)) {
      while (shown < rg_qn && shown < RG_Q) { Serial.printf("G %lu %.1f %lu\r\n", (unsigned long)(rg_qt[shown] - m0), rg_qg[shown] / 600.0, (unsigned long)rg_qf[shown]); shown++; }
      if (millis() - tick >= 1000u) { tick += 1000u; uint32_t n = rg_n, m = rg_mot; Serial.printf("S %lu reads/s %lu motion/s %lu\r\n", (unsigned long)((tick - m0) / 1000u), (unsigned long)(n - lastn), (unsigned long)(m - lastm)); lastn = n; lastm = m; }
    }
    detachInterrupt(digitalPinToInterrupt(18)); detachInterrupt(digitalPinToInterrupt(16));
    Serial.printf("H reads %lu gaps_logged %lu max_us %.1f; interval bins of 50 us:", (unsigned long)rg_n, (unsigned long)rg_qn, rg_max / 600.0);
    for (int k = 0; k < 34; k++) if (rg_h[k]) Serial.printf(" %d:%lu", k * 50, (unsigned long)rg_h[k]);
    Serial.print("\r\nF falls per read:"); for (int k = 1; k < 8; k++) if (rg_fpr[k]) Serial.printf(" %d:%lu", k, (unsigned long)rg_fpr[k]);
    Serial.print("\r\nRGAP done\r\n");
  }
  else if (c == "live") {                                  // 'live' (2026-12-14): a wiring check you can watch. Every 100 ms until any input: the light probe (pin 14,
                                                              // 12 bit) min / avg / max over that window, the NCS (pin 18) and MOTION (pin 16) falls counted, and
                                                              // whether the debug port answers (once a second). Read only
    pinMode(14, PULL14); pinMode(18, INPUT); pinMode(16, INPUT); analogReadResolution(12); analogReadAveraging(1);
    ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    fe_n = 0;
    attachInterrupt(digitalPinToInterrupt(18), fe_ncs, FALLING); attachInterrupt(digitalPinToInterrupt(16), fe_mot, FALLING);
    while (Serial.available()) Serial.read();
    Serial.print("live: light min/avg/max, NCS falls, MOTION falls per 100 ms; SWD once a second. Any key stops.\r\n");
    for (uint32_t win = 0; !Serial.available(); win++) {
      uint32_t t0 = millis(), lo = 4095, hi = 0, sum = 0, n = 0;
      fe_n = 0;
      while (millis() - t0 < 100) { uint32_t a = analogRead(14); if (a < lo) lo = a; if (a > hi) hi = a; sum += a; n++; }
      int ne = fe_n > FE_MAX ? FE_MAX : fe_n, nn = 0, nm = 0;
      for (int j = 0; j < ne; j++) { if (fe_t[j] & 1u) nm++; else nn++; }
      if (fe_n > FE_MAX) nn = -1;
      char sw[24] = "";
      if (win % 10 == 0) {
        detachInterrupt(digitalPinToInterrupt(18)); detachInterrupt(digitalPinToInterrupt(16));
        uint32_t id = 0; pinMode(CLK, OUTPUT); digitalWrite(CLK, HIGH); dio_rel();
        ones(56); wbits(0xE79E, 16); ones(56); wbits(0, 4);
        int k = dp_read(0x0, &id);
        snprintf(sw, sizeof sw, "  SWD %s", k == 1 ? "OK" : "no answer");
        pinMode(CLK, INPUT); dio_rel();
        attachInterrupt(digitalPinToInterrupt(18), fe_ncs, FALLING); attachInterrupt(digitalPinToInterrupt(16), fe_mot, FALLING);
      }
      Serial.printf("light %4lu / %4lu / %4lu   NCS %5d   MOTION %4d%s\r\n", (unsigned long)lo, (unsigned long)(n ? sum / n : 0), (unsigned long)hi,
                    nn, nm, sw);
    }
    detachInterrupt(digitalPinToInterrupt(18)); detachInterrupt(digitalPinToInterrupt(16));
    while (Serial.available()) Serial.read();
    Serial.print("live stopped\r\n");
  }
  else if (c.startsWith("ncsl")) {                         // 'ncsl MS' (2026-12-16): NCS / MOTION falls only, for MS ms (up to FE_MAX edges): a whole sensor init
                                                              // sequence (wake / boot), whose write count shows dropped writes (a write that loses the SPI claim never pulls NCS)
    int ms = c.length() > 5 ? c.substring(5).toInt() : 200; if (ms < 1 || ms > 5000) ms = 200;
    pinMode(18, INPUT); pinMode(16, INPUT);
    ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    fe_n = 0; uint32_t t0 = ARM_DWT_CYCCNT, u0 = millis();
    attachInterrupt(digitalPinToInterrupt(18), fe_ncs, FALLING); attachInterrupt(digitalPinToInterrupt(16), fe_mot, FALLING);
    while (millis() - u0 < (uint32_t)ms && fe_n < FE_MAX) { }
    detachInterrupt(digitalPinToInterrupt(18)); detachInterrupt(digitalPinToInterrupt(16));
    int ne = fe_n > FE_MAX ? FE_MAX : fe_n;
    Serial.printf("NCSL %d ms, %d edges%s\r\n", (int)(millis() - u0), ne, fe_n >= FE_MAX ? " (full)" : "");
    for (int k = 0; k < ne; k += 20) { Serial.print("E"); for (int j = k; j < k + 20 && j < ne; j++) Serial.printf(" %u %u", (fe_t[j] & ~1u) - t0, fe_t[j] & 1); Serial.print("\r\n"); }
    Serial.print("NCSL done\r\n");
  }
  else if (c.startsWith("frxe")) {                         // 'frxe N': N light samples (pin 14, 12 bit) each with its cycle stamp, plus every falling edge of pin 18 (NCS: a read's
                                                              // start) and pin 16 (MOTION) by interrupt, cycle-stamped (600 MHz: ~0.1 us + the IRQ entry). One clock for both (work/fs_phase.py)
    int n = c.length() > 5 ? c.substring(5).toInt() : 8000; if (n < 100 || n > 8000) n = 8000;
    pinMode(14, PULL14); pinMode(18, INPUT); pinMode(16, INPUT); analogReadResolution(12); analogReadAveraging(1);
    static uint16_t lv[8000]; static uint32_t lt[8000];
    ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    for (int k = 0; k < 200; k++) analogRead(14);
    fe_n = 0;
    uint32_t t0 = ARM_DWT_CYCCNT;
    attachInterrupt(digitalPinToInterrupt(18), fe_ncs, FALLING); attachInterrupt(digitalPinToInterrupt(16), fe_mot, FALLING);
    for (int k = 0; k < n; k++) { lt[k] = ARM_DWT_CYCCNT; lv[k] = (uint16_t)analogRead(14); }
    detachInterrupt(digitalPinToInterrupt(18)); detachInterrupt(digitalPinToInterrupt(16));
    uint32_t dt = ARM_DWT_CYCCNT - t0; int ne = fe_n > FE_MAX ? FE_MAX : fe_n;
    Serial.printf("FRXE %d samples, %.4f us each, %d edges%s, cycles at %u Hz (R: cycle adc pairs; E: cycle tag, tag 0 NCS 1 MOTION)\r\n",
                  n, dt / 600.0 / n, ne, fe_n > FE_MAX ? " (overflow)" : "", (unsigned)F_CPU_ACTUAL);
    for (int k = 0; k < n; k += 20) { Serial.print("R"); for (int j = k; j < k + 20 && j < n; j++) Serial.printf(" %u %u", lt[j] - t0, lv[j]); Serial.print("\r\n"); }
    for (int k = 0; k < ne; k += 20) { Serial.print("E"); for (int j = k; j < k + 20 && j < ne; j++) Serial.printf(" %u %u", (fe_t[j] & ~1u) - t0, fe_t[j] & 1); Serial.print("\r\n"); }
    Serial.print("FRXE done\r\n");
  }
  else if (c.startsWith("frx")) {                          // 'frx N': N samples back to back of pin 14 (the light probe, 12 bit) and pin 18 (the sensor's NCS through 1 k: a read's chip
                                                              // select, digital), each sample's word: adc | ncs << 15. Frame flashes and reads on one clock (plan/57 stage 0 + 1; work/frx.py)
    int n = c.length() > 4 ? c.substring(4).toInt() : 8000; if (n < 100 || n > 8000) n = 8000;
    pinMode(14, PULL14); pinMode(18, INPUT); pinMode(16, INPUT); analogReadResolution(12); analogReadAveraging(1);
    static uint16_t fb[8000];
    ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    for (int k = 0; k < 200; k++) analogRead(14);
    uint32_t t0 = ARM_DWT_CYCCNT;
    for (int k = 0; k < n; k++) { uint16_t ncs = digitalReadFast(18), mot = digitalReadFast(16); fb[k] = (uint16_t)analogRead(14) | (uint16_t)(mot << 14) | (uint16_t)(ncs << 15); }
    uint32_t dt = ARM_DWT_CYCCNT - t0;
    Serial.printf("FRX %d samples, %.4f us each (adc 12 bit | motion << 14 | ncs << 15)\r\n", n, dt / 600.0 / n);
    for (int k = 0; k < n; k += 40) { Serial.print("R"); for (int j = k; j < k + 40 && j < n; j++) Serial.printf(" %u", fb[j]); Serial.print("\r\n"); }
    Serial.print("FRX done\r\n");
  }
  else if (c.startsWith("ledraw")) {                        // 'ledraw N': N raw A0 samples back to back (<= 8000), their period: for a spectrum on the host
    int n = c.length() > 7 ? c.substring(7).toInt() : 8000; if (n < 100 || n > 8000) n = 8000;
    pinMode(14, PULL14); analogReadResolution(12); analogReadAveraging(1);
    static uint16_t buf[8000];
    ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    for (int k = 0; k < 200; k++) analogRead(14);          // (settle)
    uint32_t t0 = ARM_DWT_CYCCNT;
    for (int k = 0; k < n; k++) buf[k] = analogRead(14);
    uint32_t dt = ARM_DWT_CYCCNT - t0;
    Serial.printf("LEDRAW %d samples, %.4f us each (12 bit)\r\n", n, dt / 600.0 / n);
    for (int k = 0; k < n; k += 40) { Serial.print("R"); for (int j = k; j < k + 40 && j < n; j++) Serial.printf(" %d", buf[j]); Serial.print("\r\n"); }
    Serial.print("LEDRAW done\r\n");
  }
  else if (c.startsWith("led")) {                           // 'led MS': the sensor's illumination on a phototransistor at A0 (pin 14; 3.3 V -> collector, emitter -> A0, 10 k to GND)
    int ms = c.length() > 4 ? c.substring(4).toInt() : 200; if (ms < 10 || ms > 5000) ms = 200;
    pinMode(14, PULL14); analogReadResolution(10); analogReadAveraging(1);
    static uint16_t raw[400]; static uint32_t edge[20000];
    ARM_DEMCR |= ARM_DEMCR_TRCENA; ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
    uint32_t t0 = ARM_DWT_CYCCNT; int mn = 1023, mx = 0; uint32_t sum = 0;
    for (int k = 0; k < 400; k++) { int v = analogRead(14); raw[k] = v; if (v < mn) mn = v; if (v > mx) mx = v; sum += v; }
    uint32_t dt = ARM_DWT_CYCCNT - t0;
    Serial.printf("LED survey: 400 samples, %.3f us each, min %d max %d mean %lu (of 1023)\r\n", dt / 600.0 / 400, mn, mx, (unsigned long)(sum / 400));
    Serial.print("RAW"); for (int k = 0; k < 400; k++) Serial.printf(" %d", raw[k]); Serial.print("\r\n");
    if (mx - mn < 12) { Serial.print("LED: no swing (move the sensor over the phototransistor, check the wiring) done\r\n"); return; }
    int th = (mn + mx) / 2, hy = (mx - mn) / 8; int hi = analogRead(14) > th; int n = 0; uint32_t end = ARM_DWT_CYCCNT + (uint32_t)ms * 600000u, ns = 0;
    while ((int32_t)(ARM_DWT_CYCCNT - end) < 0 && n < 20000) {
      int v = analogRead(14); ns++;
      if (!hi && v > th + hy) { hi = 1; edge[n++] = ARM_DWT_CYCCNT; } else if (hi && v < th - hy) hi = 0;
    }
    Serial.printf("LED edges: %d rising in %d ms (threshold %d +- %d, %lu samples)\r\n", n, ms, th, hy, (unsigned long)ns);
    if (n > 2) {
      uint32_t dmin = 0xFFFFFFFF, dmax = 0; double s1 = 0;
      for (int k = 1; k < n; k++) { uint32_t d = edge[k] - edge[k - 1]; if (d < dmin) dmin = d; if (d > dmax) dmax = d; s1 += d; }
      double mean = s1 / (n - 1);
      Serial.printf("LED period: mean %.4f us (%.1f Hz), min %.3f, max %.3f us\r\n", mean / 600.0, 600e6 / mean, dmin / 600.0, dmax / 600.0);
      Serial.print("DT"); for (int k = 1; k < n && k < 600; k++) Serial.printf(" %lu", (unsigned long)(edge[k] - edge[k - 1])); Serial.print("\r\n");
    }
    Serial.print("LED done\r\n");
  }
  else if (c.startsWith("tog ")) {                          // 'tog P S': pin P high / low once a second for S seconds (to find it with a meter / LED), then an input again; never the SWD pins
    int sp = c.indexOf(' ', 4); int pin = c.substring(4, sp < 0 ? c.length() : sp).toInt(); int secs = sp < 0 ? 30 : c.substring(sp + 1).toInt();
    if (pin == CLK || pin == DIO_OUT || pin == DIO_A || pin == RST || pin < 0 || pin > 41) { Serial.printf("tog: pin %d refused (SWD or out of range)\r\n", pin); return; }
    if (secs < 1 || secs > 600) secs = 30;
    pinMode(pin, OUTPUT);
    for (int k = 0; k < 2 * secs; k++) {
      digitalWrite(pin, k & 1 ? LOW : HIGH); Serial.printf("pin %d %s\r\n", pin, k & 1 ? "low" : "HIGH (3.3 V)");
      for (int w = 0; w < 50; w++) { delay(10); if (Serial.available()) { k = 2 * secs; break; } }
    }
    pinMode(pin, INPUT); Serial.printf("tog done: pin %d an input again\r\n", pin);
  }
  else if (c.startsWith("half ")) { int h = c.substring(5).toInt(); if (h >= 0 && h <= 200) HALF = h; Serial.printf("half period %d us\r\n", HALF); }
  else if (c.startsWith("dmode ")) { DMODE = c.substring(6).toInt() ? 1 : 0; if (DMODE) pinMode(DIO_A, INPUT); Serial.printf("SWDIO read: %s\r\n", DMODE ? "digital" : "ADC"); }
  else if (c.startsWith("speed")) {                       // 'speed N': N reads of DPIDR (expected 0x6BA02477) and N radio-core reads of one MRAM word: errors and time
    int n = c.substring(5).toInt(); if (n <= 0) n = 1000;
    want_secure = true;
    if (!connect_q(true)) return;
    uint32_t ref = 0, bad = 0, bad2 = 0, v;
    mem_read_q(1, 0x0E067000, &ref);
    unsigned long t0 = micros();
    for (int k = 0; k < n; k++) { v = 0; if (dp_read(0x0, &v) != 1 || v != 0x6BA02477u) bad++; }
    unsigned long t1 = micros();
    for (int k = 0; k < n; k++) { v = 0; if (mem_read_q(1, 0x0E067000, &v) != 1 || v != ref) bad2++; }
    unsigned long t2 = micros();
    Serial.printf("speed: DPIDR %d reads %lu us (%lu bad); MRAM word 0x%08lX %d reads %lu us (%lu bad); half %d, %s\r\n", n, t1 - t0, (unsigned long)bad,
                  (unsigned long)ref, n, t2 - t1, (unsigned long)bad2, HALF, DMODE ? "digital" : "ADC");
  }
  else if (c == "bootsel") dump(SEL_LO, (SEL_HI - SEL_LO) / 4);
  else if (c == "bloader") dump(0x0E053000, 0x5000);
  else if (c.startsWith("dump ")) {
    int sp = c.indexOf(' ', 5);
    if (sp < 0) { Serial.print("dump <hex start> <hex words> [ap]\r\n"); return; }
    int sp2 = c.indexOf(' ', sp + 1);                         // (2026-12-10: [ap], default 1 the radio core; 0 the application core, plan/58)
    dump(parse_hex(c.substring(5, sp)), parse_hex(sp2 < 0 ? c.substring(sp + 1) : c.substring(sp + 1, sp2)), sp2 < 0 ? 1 : (int)parse_hex(c.substring(sp2 + 1)));
  }
  else if (c == "apregs") {                                // 'apregs' (plan/63): each AP's IDR and CSW, the CTRL-AP's (AP4) first 16 registers. Read only: AP
                                                              // registers, never memory behind an AP (a sleeping domain's bus can hang the port: 2026-12-13)
    want_secure = true;
    if (!connect_q(true)) return;
    for (int ap = 0; ap < 5; ap++) {
      uint32_t idr = 0, csw = 0; int k1 = ap_reg_rd(ap, 0xFC, &idr); int k2 = ap_reg_rd(ap, 0x00, &csw);
      Serial.printf("AP%d IDR 0x%08lX (%s)  CSW 0x%08lX (%s)\r\n", ap, (unsigned long)idr, ackname(k1), (unsigned long)csw, ackname(k2));
    }
    for (int r = 0; r < 0x40; r += 4) { uint32_t v = 0; int k = ap_reg_rd(4, r, &v); Serial.printf("CTRL-AP +0x%02X 0x%08lX (%s)\r\n", r, (unsigned long)v, ackname(k)); }
    Serial.print("apregs done (read only)\r\n");
  }
  else if (c.startsWith("apread1 ")) {                     // 'apread1 AP ADDR' (plan/63): ONE memory read through an AP, no retries. Each SWD transfer once
                                                              // (xfer1: a WAIT is reported, not retried); on WAIT / FAULT the access is cancelled
                                                              // (DP ABORT: DAPABORT + the sticky clears) and CTRL/STAT shown. Read only
    int sp = c.indexOf(' ', 8);
    if (sp < 0) { Serial.print("apread1 <ap> <hex addr>\r\n"); return; }
    int ap = (int)parse_hex(c.substring(8, sp)); uint32_t addr = parse_hex(c.substring(sp + 1));
    want_secure = true;
    if (!connect_q(true)) return;
    int kc0 = csw_apply(ap);                                  // (the AP's CSW for secure transfers, as dump / mem_read have it)
    int k0 = dp_write(0x8, (uint32_t)ap << 24);
    uint32_t a = addr; int k1 = xfer1(1, 0, 0x4, &a);           // TAR
    if (kc0 != 1) Serial.printf("CSW not applied (%s)\r\n", ackname(kc0));
    uint32_t dummy = 0; int k2 = (k1 == 1) ? xfer1(1, 1, 0xC, &dummy) : 0;   // DRW (posted)
    uint32_t v = 0; int k3 = 0, nwait = 0;                     // RDBUFF: a WAIT is "not done yet" (a slow access), retried up to 2000 times, then aborted
    if (k2 == 1) { for (;;) { k3 = xfer1(0, 1, 0xC, &v); if (k3 != 2 || ++nwait >= 2000) break; } }
    Serial.printf("AP%d 0x%08lX: select %s, TAR %s, DRW %s, RDBUFF %s (%d WAITs) -> 0x%08lX\r\n", ap, (unsigned long)addr, ackname(k0), ackname(k1),
                  k1 == 1 ? ackname(k2) : "-", k2 == 1 ? ackname(k3) : "-", nwait, (unsigned long)v);
    if (k1 != 1 || k2 != 1 || k3 != 1) {
      int ka = dp_write(0x0, 0x1F);                           // ABORT: DAPABORT | STKCMPCLR | STKERRCLR | WDERRCLR | ORUNERRCLR
      uint32_t cs = 0; int kc = dp_read(0x4, &cs);
      Serial.printf("aborted (%s); CTRL/STAT 0x%08lX (%s)\r\n", ackname(ka), (unsigned long)cs, ackname(kc));
    }
    Serial.print("apread1 done\r\n");
  }
  else if (c == "debugwait yes") debugwait();
  else if (c == "debugwait") Serial.print("type exactly: debugwait yes\r\n");
  else if (c == "appgo yes") appgo();
  else if (c.startsWith("apwr1 ")) apwr1(c.substring(6));
  else if (c == "pcadd yes") pcedit(true);
  else if (c == "pcdel yes") pcedit(false);
  else if (c == "pcadd dppi yes") pcedit(true, PC_DPPI);
  else if (c == "bootrep") bootrep();
  else if (c == "ctrlreset yes") ctrlreset();
  else if (c == "mramtest yes") mramtest(0);
  else if (c == "mramtest set yes") mramtest(1);
  else if (c == "mramtest clr yes") mramtest(2);
  else if (c == "bmclear") { want_secure = true; if (connect_q(true)) { int k = ap_reg_wr(4, CTRLAP_BOOTMODE, 0); uint32_t v = 9; int k2 = ap_reg_rd(4, CTRLAP_BOOTMODE, &v); Serial.printf("BOOTMODE <- 0 (%s), reads 0x%08lX (%s)\r\n", ackname(k), (unsigned long)v, ackname(k2)); } }
  else if (c.startsWith("bloop")) bloop(c.substring(5));
  else if (c.startsWith("bpower")) bpower(c.substring(6));
  else if (c == "bl yes") bl_enter(BL_SYSRESET);
  else if (c == "rxbl yes") bl_enter(RX_BL_SYSRESET);       // the receiver (plan/48): its bootloader's reset routine
  else if (c == "runapp") runapp();
  else if (c == "catchboot") catchboot();
  else if (c == "reboot") reboot_core();
  else if (c == "dbg") dbgtest();
  else if (c == "why2") why2();
  else if (c == "dfu2") dfu2();
  else if (c == "boot yes") boot();
  else if (c == "boot") Serial.print("type exactly: boot yes\r\n");
  else if (c == "slow") { HALF = 50; Serial.print("10 kHz\r\n"); }
  else if (c == "fast") { HALF = 10; Serial.print("50 kHz\r\n"); }
  else if (c == "rel") { pinMode(CLK, INPUT); dio_rel(); Serial.print("released\r\n"); }
  else if (c == "v") Serial.printf("SWDIO %.2f V\r\n", dio_v());
  else if (c == "t1") Serial.printf("TP1 %.2f V\r\n", rst_v());
  else Serial.print("? info probe dump bootsel bloader bloop bpower dbg why2 dfu2 'boot yes' 'bl yes' runapp catchboot reboot slow fast rel v t1\r\n");
}

void setup() {
  pinMode(CLK, INPUT); pinMode(DIO_OUT, INPUT); pinMode(DIO_A, INPUT); pinMode(RST, INPUT);
  analogReadResolution(10); analogReadAveraging(1);
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.print("ko1 SWD (radio core). Pins released. Commands: info probe dump bootsel bloader dbg why2 dfu2 'boot yes' slow fast rel v t1\r\n");
}

void loop() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\r' || ch == '\n') { handle(buf); buf = ""; }
    else if (buf.length() < 600) buf += ch;         // (watch's address lists: 2026-12-11, was 40)
  }
}
