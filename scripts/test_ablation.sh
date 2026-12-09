#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"
cd "$AI_SOC_ROOT"
mkdir -p build results/tests
python3 scripts/gen_vectors.py
for variant in serial no_prefetch no_tile_pair; do
	prefetch=1
	gather=1
	pair=1
	[[ "$variant" == serial ]] && gather=0
	[[ "$variant" == no_prefetch ]] && prefetch=0
	[[ "$variant" == no_tile_pair ]] && pair=0
	folder="$AI_SOC_ROOT/build/accel_${variant}"
	verilator --cc --exe --build --assert -Wall -j 2 -Irtl -Irtl/det_accelerator --top-module det_accelerator \
		-GENABLE_PREFETCH="$prefetch" -GENABLE_BANKED_GATHER="$gather" -GENABLE_TILE_PAIR="$pair" --Mdir "$folder" \
		rtl/*.sv rtl/det_accelerator/*.sv "$AI_SOC_ROOT/tb/accelerator.cpp" -CFLAGS "-O3 -I$AI_SOC_ROOT/tb" \
		>"build/build_${variant}.log" 2>&1 || {
		cat "build/build_${variant}.log"
		exit 1
	}
	"$folder/Vdet_accelerator" build/vectors.mem build/jobs.txt 0 "$prefetch" >"results/tests/ablation_${variant}.log"
done
printf 'Accelerator ablations PASS (serial gather / no prefetch / no tile pair)\n'
