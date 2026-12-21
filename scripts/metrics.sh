#!/usr/bin/env bash
# v2.0.0 quality metrics: three consecutive suite runs, engine parity,
# self-build against the v1.50 baseline.
set -uo pipefail
cd /home/z/my-project/mandela

for i in 1 2 3; do
    echo "=== suite run $i/3 ==="
    make test > "scripts/v200_suite_$i.log" 2>&1
    rc=$?
    grep -E "passed:|failed:" "scripts/v200_suite_$i.log" | tail -1
    echo "run $i exit=$rc"
    if [ $rc -ne 0 ]; then echo "METRICS FAILURE at run $i"; exit 1; fi
done

echo "=== bench vs baseline ==="
bash scripts/bench.sh > scripts/v200_bench.log 2>&1
tail -10 scripts/v200_bench.log
echo "METRICS DONE"
