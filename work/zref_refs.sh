#!/bin/bash
# zref_refs.sh: every reference build the maps use (after zref_setup.sh; about a minute)
cd /root/zref; mkdir -p apps build; rm -rf apps/kitchen; cp -a /app/hyperdrako/work/zref_app apps/kitchen
K=/app/hyperdrako/work/zref_kbuild.sh; G=-DEXTRA_LDFLAGS=-Wl,--no-gc-sections
old(){ n=$1 c=$2; shift 2; bash $K apps/kitchen build/$n -DDTC_OVERLAY_FILE=usbd_next.overlay "-DEXTRA_CONF_FILE=usbd_next_prj.conf;$c" $@; }
ext(){ n=$1 c=$2; shift 2; bash $K apps/kitchen build/$n -DDTC_OVERLAY_FILE=ext.overlay "-DEXTRA_CONF_FILE=ext_usb.conf;$c" $@; }
old kitchen extra.conf & old kitchen_sof extra_sof.conf & old kitchen2 extra2.conf $G &
ext x_base e_base.conf & ext x_nogc e_base.conf $G & ext x_pmd "e_base.conf;e_pmd.conf" $G & ext x_pmr "e_base.conf;e_pmr.conf" $G &
ext x_o2 "e_base.conf;e_o2.conf" & wait
# the second app: Nordic's radio_test sample (copied from the sdk-nrf tree, not kept in the repo: its licence), nrfx drivers, SEGGER RTT
mkdir -p modules/debug/segger; [ -d modules/debug/segger/.git ] || (cd modules/debug/segger && git init -q && git fetch -q --depth 1 https://github.com/zephyrproject-rtos/segger.git cf56b1d9c80f81a26e2ac5727c9cf177116a4692 && git checkout -q FETCH_HEAD)
rm -rf apps/kitchen3; cp -a apps/kitchen apps/kitchen3; cp /app/hyperdrako/work/zref_app3/* apps/kitchen3/; cp nrf/samples/peripheral/radio_test/src/radio_test.[ch] apps/kitchen3/src/
M="-DZEPHYR_MODULES=/root/zref/modules/hal/nordic;/root/zref/modules/lib/cmsis_6;/root/zref/modules/debug/segger"
rt(){ bash $K apps/kitchen3 build/$1 -DDTC_OVERLAY_FILE=ext.overlay "-DEXTRA_CONF_FILE=ext_usb.conf;$2" $G "$M"; }
rt x_rt "e_base.conf;e_nrfx.conf"; rt x_rtt "e_base.conf;e_nrfx.conf;e_rtt.conf"
