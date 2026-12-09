"""Run the split-memory experiment on exported images and one firmware/RTL build."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
MODELS = ("yolov3-tiny", "yolov4-tiny")


def run(case):
	model, mode, accel_delay, cpu_delay, wait = case
	name = f"{model}_{mode}-a{accel_delay}-c{cpu_delay}-{wait}"
	model_dir = ROOT / "build" / f"{model}_{mode}"
	out = ROOT / "results" / "benchmarks"
	out.mkdir(parents=True, exist_ok=True)
	log = out / f"{name}.log"
	with log.open("w") as stream:
		subprocess.run(
			[
				ROOT / "build/soc/Vdet_soc_top",
				model_dir / "model.mem",
				ROOT / "build/firmware.bin",
				model_dir / "checks.txt",
				out / f"{name}.bin",
				str(accel_delay),
				"3",
				str(cpu_delay),
				wait,
			],
			cwd=ROOT,
			stdout=stream,
			stderr=subprocess.STDOUT,
			check=True,
		)
	print(name, "PASS", flush=True)


if __name__ == "__main__":
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--jobs", type=int, default=4)
	args = parser.parse_args()
	cases = [
		(model, mode, a, c, wait)
		for a, c, wait, mode in (
			(0, 0, "irq", "F"), (3, 0, "irq", "F"),
			(0, 0, "poll", "F"), (3, 0, "poll", "F"),
			(0, 0, "irq", "M"), (3, 0, "irq", "M"),
			(3, 3, "irq", "F"), (15, 0, "irq", "F"),
		)
		for model in MODELS
	]
	try:
		with ThreadPoolExecutor(max_workers=args.jobs) as pool:
			for _ in pool.map(run, cases):
				pass
	except subprocess.CalledProcessError as error:
		sys.exit(f"Simulation failed. See results/benchmarks: {error}")
