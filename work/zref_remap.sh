#!/bin/bash
cd /root/zref || exit 1
# remap.sh OUTDIR REF...  : zmatch every reference (+ libc, libgcc) against both images, merge, map
. /root/zref/venv/bin/activate; W=/app/hyperdrako/work; F=/app/hyperdrako/official-firmware
O=$1; shift; mkdir -p $O
LIBC=$(find /root/zref/sdk -path "*picolibc*thumb/v8-m.main*/libc.a")
LG=$(find /root/zref/sdk -path "*picolibc*thumb/v8-m.main*/libgcc.a")
for d in mouse dongle; do
 for r in "$@"; do python3 $W/zmatch.py $F/54H_${d}_Cpurad_App_v01.09.02.05.hex build/$r/zephyr/zephyr.elf build/$r/zephyr/zephyr.map --out $O/m_${d}_$r.csv >$O/l_${d}_$r.txt 2>&1 & done
 n=0; for l in $LIBC $LG; do n=$((n+1)); python3 $W/zmatch.py $F/54H_${d}_Cpurad_App_v01.09.02.05.hex $l --out $O/m_${d}_lib$n.csv >$O/l_${d}_lib$n.txt 2>&1 & done
done; wait
for d in mouse dongle; do python3 $W/zmerge.py $O/names_$d.csv $O/m_${d}_*.csv; python3 $W/zmap.py $F/54H_${d}_Cpurad_App_v01.09.02.05.hex $O/names_$d.csv --top 3 --out $O/functions_$d.csv; done
echo $LIBC $LG
