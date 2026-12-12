#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/env.sh"

cd "$AI_SOC_ROOT"

mkdir -p build/synth results/structure
# Preserve inferred SRAM cells for the structural check.
accel_rtl=(rtl/det_accelerator/*.sv)
yosys -Q -T -p "read_verilog -sv -Irtl/det_accelerator ${accel_rtl[*]}; hierarchy -check -top det_accelerator; proc; opt; memory_dff; memory_share; memory_collect; opt_clean; check; write_json build/synth/netlist.json; stat -json" >build/synth/accelerator.log 2>&1
python3 - <<'PY'
from pathlib import Path
import json

p = Path("build/synth/accelerator.log").read_text()
modules = json.loads(Path("build/synth/netlist.json").read_text())["modules"]
engines = modules["det_accelerator"]["cells"]
assert engines["pool_engine"]["type"] == "pool_accelerator"
conv = modules[engines["conv_engine"]["type"]]["cells"]
datapath = conv["datapath"]["type"]
tile_buffer = modules[conv["tile_buffer"]["type"]]["cells"]
scratch = {}


def collect(module, names, words, copies, prefix=""):
	for name in names:
		cell = modules[module]["cells"][name]
		assert cell["type"] == "$mem_v2", (module, name)
		params = cell["parameters"]
		entry = {key: int(params[key], 2) for key in ("WIDTH", "SIZE", "RD_PORTS", "WR_PORTS")}
		assert entry == {"WIDTH": 32, "SIZE": words, "RD_PORTS": 1, "WR_PORTS": 1}, (name, entry)
		scratch[prefix + name] = {**entry, "instances": copies}


collect(datapath, ["psum"], 2048, 1)
collect(datapath, ["obuf"], 256, 1)
for store, words in [("input_store", 512), ("weight_store", 144)]:
	banks = [cell["type"] for name, cell in tile_buffer.items() if name.endswith(".banked." + store)]
	assert len(banks) == 2 and banks[0] == banks[1], (store, banks)
	bank_names = [name for name, cell in modules[banks[0]]["cells"].items() if cell["type"] == "$mem_v2"]
	assert len(bank_names) == 4, (store, bank_names)
	collect(banks[0], bank_names, words, len(banks), store + "/")
scratch_bytes = sum(m["WIDTH"] * m["SIZE"] // 8 * m["instances"] for m in scratch.values())
assert scratch_bytes == 30208
data, _ = json.JSONDecoder().raw_decode(p[p.rfind("\n{") + 1 :])
Path("results/structure/synthesis.json").write_text(
	json.dumps(
		{
			"stage": "RTL process lowering and memory collection; not gate-level area or timing",
			"statistics": data,
			"implemented_scratch_bytes": scratch_bytes,
			"scratch_memories": scratch,
			"prefetch_read_cache_data_bytes": 16,
			"prefetch_read_cache_tag_valid_bits": 116,
			"reserved_budget_bytes": 40960,
		},
		indent=2,
	)
	+ "\n"
)
print(
	f"Synthesis structural check PASS; actual scratch SRAM {scratch_bytes} bytes; "
	"ping-pong X/W with four single-read/single-write banks per slot"
)
PY

yosys -Q -T -p 'read_verilog -sv rtl/instruction_cache.sv; hierarchy -check -top instruction_cache; proc; opt; memory_dff; memory_share; memory_collect; opt_clean; check; write_json build/synth/cache_netlist.json; stat -json' >build/synth/cache.log 2>&1
python3 - <<'PY_CACHE'
import json
from pathlib import Path
net = json.loads(Path("build/synth/cache_netlist.json").read_text())
memories = {}
for name, cell in net["modules"]["instruction_cache"]["cells"].items():
	if cell["type"] == "$mem_v2":
		p = cell["parameters"]
		memories[name] = {key: int(p[key], 2) for key in ["WIDTH", "SIZE", "RD_PORTS", "WR_PORTS"]}
		assert memories[name]["RD_PORTS"] == memories[name]["WR_PORTS"] == 1
assert sum(m["WIDTH"] * m["SIZE"] for m in memories.values()) == (1024 + 192) * 8
Path("results/structure/cache_synthesis.json").write_text(json.dumps({
	"stage": "RTL structural memory check; not FPGA placement/timing",
	"memories": memories, "data_bytes": 1024, "tag_bytes": 192, "valid_bytes": 32,
	"total_storage_bytes": 1248}, indent=2) + "\n")
print("Instruction cache structure PASS: 1024B data + 192B tags + 32B valid bits")
PY_CACHE

yosys -Q -T -p 'read_verilog -sv -Irtl/det_accelerator rtl/det_accelerator/pool_accelerator.sv rtl/det_accelerator/requant.sv; hierarchy -check -top pool_accelerator; proc; opt; check; stat -json' >build/synth/pool.log 2>&1
python3 - <<'PY_POOL'
import json
from pathlib import Path
text = Path("build/synth/pool.log").read_text()
statistics, _ = json.JSONDecoder().raw_decode(text[text.rfind("\n{") + 1:])
assert statistics["modules"]["\\pool_accelerator"]["num_memory_bits"] == 0
Path("results/structure/pool_synthesis.json").write_text(json.dumps({
	"stage": "RTL process/structural check; no FPGA placement/timing",
	"scratch_bytes": 0, "statistics": statistics}, indent=2) + "\n")
print("Pool engine structural check PASS; no additional scratch RAM")
PY_POOL

yosys -Q -T -p 'read_verilog -sv -Irtl rtl/tensor_transfer.sv rtl/native_arbiter.sv; hierarchy -check; proc; opt; memory_collect; check -assert; write_json build/synth/interconnect.json' >build/synth/interconnect.log 2>&1
python3 - <<'PY_LINK'
import json
from pathlib import Path

modules = json.loads(Path("build/synth/interconnect.json").read_text())["modules"]
summary = {}
for name in ("tensor_transfer", "native_arbiter"):
    cells = modules[name]["cells"]
    assert not any(c["type"].startswith("$mem") for c in cells.values())
    summary[name] = {"rtl_cells": len(cells), "memory_cells": 0}
Path("results/structure/interconnect.json").write_text(json.dumps(summary, indent=2) + "\n")
print("Memory interconnect structural check PASS")
PY_LINK

if (( $# )); then
	top=build/synth/pipeline-top
	mkdir -p "$top" results/pipeline
	git show "$1:rtl/det_soc_top.sv" >"$top/base.sv"
	for variant in base current; do
		source_file="$top/base.sv"
		if [[ $variant == current ]]; then source_file=rtl/det_soc_top.sv; fi
		commands="read_verilog -sv $source_file; hierarchy -top det_soc_top; proc; opt; write_json $top/$variant.json"
		yosys -Q -T -p "$commands" >"$top/$variant.log" 2>&1
	done
	python3 - "$1" <<'PY_TOP'
from collections import Counter
from pathlib import Path
import json, sys

def counts(variant):
    path = Path("build/synth/pipeline-top") / f"{variant}.json"
    cells = json.loads(path.read_text())["modules"]["det_soc_top"]["cells"]
    return Counter(cell["type"] for cell in cells.values())

base, current = counts("base"), counts("current")
delta = {kind: current[kind] - base[kind] for kind in sorted(base.keys() | current.keys())}
Path("results/pipeline/top-structure.json").write_text(json.dumps({
    "baseline": sys.argv[1],
    "stage": "Yosys proc and opt, det_soc_top only, child instances preserved",
    "baseline_cells": dict(sorted(base.items())),
    "pipeline_cells": dict(sorted(current.items())),
    "delta": delta,
}, indent=2) + "\n")
PY_TOP
fi
