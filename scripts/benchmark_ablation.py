"""Single-image SoC ablations. All production RTL defaults remain enabled."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from export_model import export

ROOT = Path(__file__).resolve().parents[1]
MODELS = ("yolov3-tiny", "yolov4-tiny")
RTL = {
	"baseline": (),
	"no_banks": ("ENABLE_BANKED_GATHER",),
	"no_prefetch": ("ENABLE_PREFETCH",),
	"no_weight_reuse": ("ENABLE_TILE_PAIR", "ENABLE_PERSISTENT_WEIGHTS"),
}
GRAPH = {
	"no_route_conv": "fuse_route_conv",
	"no_concat_pool": "fuse_pool",
	"no_conv_pool": "fuse_conv_pool",
}


def build(variant):
	work = ROOT / "build/ablation" / variant
	work.mkdir(parents=True, exist_ok=True)
	with (work / "compile.log").open("w") as log:
		subprocess.run(
			[
				"verilator",
				"--cc",
				"--exe",
				"--build",
				"--assert",
				"-Wall",
				"-j",
				"2",
				"-Irtl",
				"-Irtl/det_accelerator",
				"--top-module",
				"det_soc_top",
				*[f"-G{name}=0" for name in RTL[variant]],
				"--Mdir",
				work,
				"sim/vendor.vlt",
				"third_party/picorv32.v",
				*sorted(Path("rtl").glob("*.sv")),
				*sorted(Path("rtl/det_accelerator").glob("*.sv")),
				ROOT / "tb/soc.cpp",
				"-CFLAGS",
				f"-O3 -I{ROOT / 'tb'}",
			],
			stdout=log,
			stderr=subprocess.STDOUT,
			check=True,
		)


def run(case, dest):
	model, variant = case
	graph = ROOT / "build/ablation" / model / (variant if variant in GRAPH else "baseline")
	work = dest / model / variant
	work.mkdir(parents=True, exist_ok=True)
	exe = ROOT / "build/ablation" / (variant if variant in RTL else "baseline") / "Vdet_soc_top"
	shutil.copyfile(graph / "manifest.json", work / "manifest.json")
	with (work / "run.log").open("w") as log:
		subprocess.run(
			[
				exe,
				graph / "model.mem",
				"build/firmware.bin",
				graph / "checks.txt",
				work / "boxes.bin",
				"0",
				"3",
				"0",
				"irq",
			],
			stdout=log,
			stderr=subprocess.STDOUT,
			check=True,
		)
	print(model, variant, "PASS", flush=True)


def main():
	p = argparse.ArgumentParser(description=__doc__)
	p.add_argument("--jobs", type=int, default=4)
	p.add_argument("--out", type=Path, default=ROOT / "results/ablation")
	p.add_argument("--variant", choices=(*RTL, *GRAPH))
	args = p.parse_args()
	os.chdir(ROOT)
	args.out.mkdir(parents=True, exist_ok=True)
	subprocess.run(["bash", "scripts/build_firmware.sh"], check=True)
	variants = [args.variant] if args.variant else [*RTL, *GRAPH]
	with ThreadPoolExecutor(max_workers=args.jobs) as pool:
		builds = {
			v: pool.submit(build, v)
			for v in RTL
			if v in variants or (v == "baseline" and any(k in GRAPH for k in variants))
		}
		cases = []
		for model in MODELS:
			for variant in {"baseline", *(v for v in variants if v in GRAPH)}:
				export(
					model,
					"F",
					ROOT / "data/dog.jpg",
					destination=ROOT / "build/ablation" / model / variant,
					**({GRAPH[variant]: False} if variant in GRAPH else {}),
				)
			for variant in variants:
				if (model, variant) in {
					("yolov3-tiny", "no_concat_pool"),
					("yolov4-tiny", "no_conv_pool"),
				}:
					continue
				cases.append((model, variant))
		for future in builds.values():
			future.result()
		list(pool.map(lambda case: run(case, args.out), cases))
	provenance = {
		"firmware_sha256": hashlib.sha256(Path("build/firmware.bin").read_bytes()).hexdigest(),
		"rtl_disabled_parameters": RTL,
		"graph_disabled_features": GRAPH,
		"delay": {"cpu": 0, "accelerator": 0},
		"profile": 3,
		"input": "data/dog.jpg",
	}
	(args.out / "configuration.json").write_text(json.dumps(provenance, indent=2) + "\n")


if __name__ == "__main__":
	main()
