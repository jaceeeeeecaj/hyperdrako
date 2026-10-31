#!/bin/sh
# Rebuild every FWIR (about 15 s). Run from the repo root. Patched images are built only when present (apply_patch.py makes them).
set -e
F="python3 work/fwir.py build"
D="--ram-block 0x0E0C44BC:0x230007A0:0x3B48 --symbols work/fwir_symbols_dongle_rad.txt"
M="--symbols work/fwir_symbols_mouse.txt"
mkdir -p out/ir
$F official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o out/ir/mouse_stock.fwir $M
$F official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex -o out/ir/dongle_rad_stock.fwir $D
$F official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex -o out/ir/dongle_app_stock.fwir --ram-block none
[ -f patched_ABLODLOCKDBTRACKCLICKRX.hex ] && $F patched_ABLODLOCKDBTRACKCLICKRX.hex -o out/ir/mouse_click.fwir $M
[ -f patched_RXABSSOF_RAD.hex ] && $F patched_RXABSSOF_RAD.hex -o out/ir/dongle_rad_rxabssof.fwir $D
if [ -f patched_ABLODLOCKDBTRACKCLICKRX.hex ]; then       # the R2 variant (IRQ 418/421 at hardware level 3), for the static comparison
  python3 out/irq_level_patch.py spec patched_ABLODLOCKDBTRACKCLICKRX.hex --level 3 -o out/ir/_q3.json >/dev/null
  python3 out/apply_patch.py patched_ABLODLOCKDBTRACKCLICKRX.hex out/ir/_q3.json out/ir/_q3.hex >/dev/null
  $F out/ir/_q3.hex -o out/ir/mouse_click_q3.fwir $M
  rm -f out/ir/_q3.json out/ir/_q3.hex
fi
echo "diffs:  python3 work/fwir_analyze.py diff --ir out/ir/mouse_stock.fwir out/ir/mouse_click.fwir"
echo "        python3 work/fwir_analyze.py diff --ir out/ir/dongle_rad_stock.fwir out/ir/dongle_rad_rxabssof.fwir"
echo "        python3 work/fwir_analyze.py diff --ir out/ir/mouse_click.fwir out/ir/mouse_click_q3.fwir     # R2: IRQ 418/421 at level 3"
