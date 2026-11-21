#!/bin/bash
# kbuild.sh APP BUILD_DIR [extra cmake args]: a reference build for the nRF54H20 radio core (NCS v3.1.0 / Zephyr ncs-v3.1.0, GCC 12.2)
set -e
cd /root/zref; . venv/bin/activate; export ZEPHYR_BASE=/root/zref/zephyr
app=$1; bd=$2; shift 2
rm -rf "$bd"
cmake -GNinja -B "$bd" -S "$app" -DBOARD=nrf54h20dk/nrf54h20/cpurad -DZEPHYR_TOOLCHAIN_VARIANT=cross-compile \
  -DCROSS_COMPILE=/root/zref/sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi- \
  -DZEPHYR_MODULES="/root/zref/modules/hal/nordic;/root/zref/modules/lib/cmsis_6" "$@" > "$bd.cfg.log" 2>&1 || { tail -20 "$bd.cfg.log"; exit 1; }
ninja -C "$bd" > "$bd.log" 2>&1 || { grep -E " error|undefined reference" "$bd.log" | head -10; exit 1; }
grep -E "FLASH:|RAM:" "$bd.log" | head -3
