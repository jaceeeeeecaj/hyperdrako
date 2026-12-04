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
[ -f patched_RXABSSOF_RAD.hex ] && $F patched_RXABSSOF_RAD.hex -o out/ir/dongle_rad_rxabssof.fwir $D
echo "diff:   python3 work/fwir_analyze.py diff --ir out/ir/dongle_rad_stock.fwir out/ir/dongle_rad_rxabssof.fwir"
