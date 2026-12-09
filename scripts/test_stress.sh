#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"
cd "$AI_SOC_ROOT"
mkdir -p build results/tests
python3 scripts/gen_stress.py
for delay in 0 15; do
	build/accel/Vdet_accelerator build/stress/vectors.mem build/stress/jobs.txt "$delay" \
		>"results/tests/stress_delay${delay}.log"
done
printf 'Capacity/scheduling/input-output fusion stress PASS\n'
