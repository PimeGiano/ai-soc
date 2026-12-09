#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

cd "$AI_SOC_ROOT"

mkdir -p build results/structure
export ENABLE_TILE_PAIR="${ENABLE_TILE_PAIR:-1}"
verilator --cc --exe --build --assert -Wall -j 2 -Irtl -Irtl/det_accelerator --top-module det_soc_top -GENABLE_TILE_PAIR="$ENABLE_TILE_PAIR" --Mdir "$AI_SOC_ROOT/build/soc" \
	sim/vendor.vlt third_party/picorv32.v rtl/*.sv rtl/det_accelerator/*.sv "$AI_SOC_ROOT/tb/soc.cpp" \
	-CFLAGS "-O3 -I$AI_SOC_ROOT/tb" >build/build_soc.log 2>&1 || {
	cat build/build_soc.log
	exit 1
}

python3 - <<'PY_BUILD'
import hashlib, json, os
from pathlib import Path

files = sorted(Path("rtl").rglob("*.sv")) + sorted(Path("rtl").rglob("*.vh")) + [Path("third_party/picorv32.v")]
h = hashlib.sha256()
for p in files:
	h.update(str(p).encode())
	h.update(p.read_bytes())
Path("results/structure/build.json").write_text(
	json.dumps({"rtl_sha256": h.hexdigest(), "files": [str(p) for p in files],
		"firmware_sha256": hashlib.sha256(Path("build/firmware.bin").read_bytes()).hexdigest(),
		"parameters": {"ENABLE_ICACHE": 1, "ENABLE_PREFETCH": 1, "ENABLE_BANKED_GATHER": 1,
			"ENABLE_TILE_PAIR": int(os.environ["ENABLE_TILE_PAIR"])}}, indent=2) + "\n"
)
PY_BUILD
