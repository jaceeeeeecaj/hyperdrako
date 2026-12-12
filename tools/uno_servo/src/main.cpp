// uno_servo -- an SG90 on pin 9 driven over serial (115200, lines end in CR or LF):
//   a DEG                  go to DEG (0..180)
//   sweep FROM TO MS       constant speed FROM -> TO in MS ms (1 deg steps, evenly timed)
//   tap DOWN UP HOLD_MS    press (DOWN), hold, release (UP); prints the press / release times (us since boot)
//   loop FROM TO MS [PAUSE_MS]  sweep FROM -> TO -> FROM ... forever (constant speed each way, PAUSE_MS at each end, default 0);
//                          prints "L <n> <dir> <t0_us> <t1_us>" per leg; any input stops it. Also starts by itself at power-up
//                          (LOOP_AT_BOOT) so the rig runs with no PC attached.
//   off                    detach (no holding torque, no buzz)
#include <Arduino.h>
#include <Servo.h>
static Servo sv;
static String line;

static void go(int deg) { if (!sv.attached()) sv.attach(9); sv.write(constrain(deg, 0, 180)); }

#ifndef LOOP_AT_BOOT
#define LOOP_AT_BOOT "loop 30 150 1500 0"
#endif
// constant-speed leg a -> b over ms; returns false (servo left where it is) when serial input arrives
static bool leg(int a, int b, long ms) {
  int n = abs(b - a); if (n == 0) return true;
  unsigned long t0 = micros(); long step_us = ms * 1000L / n;
  for (int k = 1; k <= n; k++) {
    go(a + (b > a ? k : -k));
    while ((long)(micros() - t0) < (long)k * step_us) { if (Serial.available()) return false; }
  }
  return true;
}
static void run_loop(int a, int b, long ms, long pause) {
  if (a == b || ms < 1) { Serial.println(F("loop: nothing to do")); return; }
  go(a); delay(300);
  Serial.print(F("loop ")); Serial.print(a); Serial.print(' '); Serial.print(b); Serial.print(' '); Serial.print(ms);
  Serial.print(' '); Serial.print(pause); Serial.println(F(" (any input stops)"));
  for (unsigned long n = 0;; n++) {
    bool fwd = !(n & 1); unsigned long t0 = micros();
    if (!leg(fwd ? a : b, fwd ? b : a, ms)) break;
    Serial.print(F("L ")); Serial.print(n); Serial.print(fwd ? F(" + ") : F(" - ")); Serial.print(t0); Serial.print(' '); Serial.println(micros());
    unsigned long p0 = millis(); while ((long)(millis() - p0) < pause) if (Serial.available()) goto out;
  }
out:
  while (Serial.available()) Serial.read();
  Serial.println(F("loop stopped"));
}

static void cmd(String c) {
  c.trim();
  int a1, a2, a3, a4 = -1;
  if (c.startsWith("a ")) { go(c.substring(2).toInt()); Serial.print(F("at ")); Serial.println(c.substring(2).toInt()); }
  else if (sscanf(c.c_str(), "sweep %d %d %d", &a1, &a2, &a3) == 3) {
    int n = abs(a2 - a1); if (n == 0 || a3 < 1) { Serial.println(F("sweep: nothing to do")); return; }
    go(a1); delay(300);
    unsigned long t0 = micros(); long step_us = (long)a3 * 1000L / n;
    for (int k = 1; k <= n; k++) { go(a1 + (a2 > a1 ? k : -k)); while ((long)(micros() - t0) < (long)k * step_us) { } }
    Serial.print(F("sweep done in ")); Serial.print((micros() - t0) / 1000); Serial.println(F(" ms"));
  }
  else if (sscanf(c.c_str(), "tap %d %d %d", &a1, &a2, &a3) == 3) {
    go(a2); delay(300);
    unsigned long t_down = micros(); go(a1); delay(a3);
    unsigned long t_up = micros(); go(a2); delay(300);
    Serial.print(F("tap down at ")); Serial.print(t_down); Serial.print(F(" us, up at ")); Serial.print(t_up); Serial.println(F(" us"));
  }
  else if (sscanf(c.c_str(), "loop %d %d %d %d", &a1, &a2, &a3, &a4) >= 3) run_loop(a1, a2, a3, a4 < 0 ? 0 : a4);
  else if (c == "off") { sv.detach(); Serial.println(F("off")); }
  else if (c.length()) Serial.println(F("? a DEG | sweep FROM TO MS | tap DOWN UP HOLD_MS | loop FROM TO MS [PAUSE_MS] | off"));
}

void setup() { Serial.begin(115200); Serial.println(F("uno_servo ready")); delay(500); cmd(F(LOOP_AT_BOOT)); }
void loop() {
  while (Serial.available()) { char ch = Serial.read(); if (ch == '\r' || ch == '\n') { cmd(line); line = ""; } else if (line.length() < 60) line += ch; }
}
