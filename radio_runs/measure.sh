#!/bin/bash
# radio chain measurement: run from the hyperdrako folder, mouse WIRELESS (no cable), receiver plugged in.
cd "$(dirname "$0")/.."
D=radio_runs/$(date +%Y%m%d-%H%M%S); mkdir -p $D
run(){ echo "### $*" | tee -a $D/log.txt; timeout 90 "$@" 2>&1 | tee -a $D/log.txt; }
run ./ko1 features installed
run ./ko1 cfg --via receiver get polling
run ./ko1 cfg --via receiver rxservo status
run ./ko1 link channels show
POLL0=$(grep -A3 "get polling" $D/log.txt | grep -o -E "[0-9]{3,4}" | head -1)
for RATE in ${RATES:-4000 8000}; do
  run ./ko1 cfg --via receiver set polling $RATE
  sleep 2
  ./ko1 link once --json > $D/link0_$RATE.json 2>&1
  run ./ko1 chain start
  echo ">>> $RATE Hz: MOVE THE MOUSE in steady fast circles now (25 s)"; sleep 3
  run ./ko1 e2e raw --seconds 20 --label radio_$RATE --out $D
  ./ko1 chain once --json > $D/chain_$RATE.json 2>&1; run ./ko1 chain once
  ./ko1 link once --json > $D/link1_$RATE.json 2>&1
  run ./ko1 chain stop
done
[ -n "$POLL0" ] && run ./ko1 cfg --via receiver set polling $POLL0
echo "done: $D"
