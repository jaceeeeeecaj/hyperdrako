#!/bin/sh
# rx_ab.sh LABEL N: N short bursts (quick_cmp, the receiver's host side), the mouse in wireless mode
PY=${PY:-python3}
timeout -k 5 30 python3 work/ko1_dbg.py --via wired link wireless >/dev/null 2>&1; sleep 5
timeout -k 5 30 python3 work/ko1_dbg.py --via wired link wireless >/dev/null 2>&1; sleep 3
for i in $(seq 1 $2); do QC_NODE=receiver timeout -k 5 120 nice $PY -u work/quick_cmp.py "$1" --rounds 1 --seconds 2 --settle 0.3 2>&1 | grep "^$1:"; done
