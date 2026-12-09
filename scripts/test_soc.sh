#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

cd "$AI_SOC_ROOT"
mkdir -p build results/tests

verilator --binary --assert -Wall -j 2 --top-module native_arbiter_tb --Mdir build/arbiter \
	rtl/native_arbiter.sv tb/native_arbiter_tb.sv >build/build_arbiter.log 2>&1 || {
	cat build/build_arbiter.log
	exit 1
}
build/arbiter/Vnative_arbiter_tb | tee results/tests/arbiter.log
verilator --binary --assert -Wall -j 2 -Irtl --top-module tensor_transfer_tb --Mdir build/transfer \
	rtl/tensor_transfer.sv tb/tensor_transfer_tb.sv >build/build_transfer.log 2>&1 || {
	cat build/build_transfer.log
	exit 1
}
build/transfer/Vtensor_transfer_tb | tee results/tests/transfer.log

python3 scripts/gen_smoke.py
for label in ordinary fused cpu pool_packed pool_tail pool_cpu copy_identity copy_scaled copy_unaligned slice_word slice_tail; do
	build/soc/Vdet_soc_top "build/smoke_${label}.mem" build/firmware.bin "build/smoke_${label}.checks" "build/smoke_${label}.boxes" 3 | tee "results/tests/smoke_${label}.log"
done

for wait in irq poll; do
	build/soc/Vdet_soc_top build/smoke_transfer.mem build/firmware.bin \
		build/smoke_transfer.checks "build/smoke_transfer_$wait.boxes" 15 3 3 "$wait" \
		| tee "results/tests/smoke_transfer_$wait.log"
done
python3 - <<'PY'
import json
from pathlib import Path

def whole(mode):
	return next(json.loads(line[4:]) for line in Path(f"results/tests/smoke_transfer_{mode}.log").read_text().splitlines()
		if line.startswith('ROI {"id":65534'))

irq, poll = whole("irq"), whole("poll")
assert irq["mmio_status_reads"] == 4 < poll["mmio_status_reads"]
assert irq["waitirq"] > 0 == poll["waitirq"]
assert irq["copy_cpu_port"]["write_bytes"] == 140
assert irq["copy_accel_port"]["write_bytes"] == 105
assert irq["copy_cpu_port"] == poll["copy_cpu_port"] and irq["copy_accel_port"] == poll["copy_accel_port"]
print("Split memory and completion IRQ integration PASS")
PY

for engine in conv pool; do
	log="results/tests/smoke_irq_bad_$engine.log"
	if build/soc/Vdet_soc_top "build/smoke_irq_bad_$engine.mem" build/firmware.bin \
		build/smoke_transfer.checks "build/smoke_irq_bad_$engine.boxes" 3 3 0 irq >"$log" 2>&1; then
		echo "Expected $engine failure" >&2
		exit 1
	fi
	grep -Eq "FAIL $engine( accelerator)?$" "$log"
	if grep -Eq 'timeout|unexpected IRQ|CPU trap' "$log"; then
		cat "$log"
		exit 1
	fi
	echo "Expected $engine error IRQ PASS" | tee -a "$log"
done
