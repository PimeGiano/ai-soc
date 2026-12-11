"""Run multiframe detection on the PicoRV32 SoC simulator."""

import argparse
import csv
import hashlib
import itertools
import json
import struct
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np
from export_model import export
from memory import Image
from model import Image as PILImage
from model import draw
from PIL import ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parents[1]
HEADER = 0x01008000
MASK = 0x3FFFFFFF
EVENTS = (
	"",
	"prepare_begin",
	"prepare_end",
	"graph_begin",
	"graph_end",
	"decode_begin",
	"decode_end",
	"cpu_operator_begin",
	"cpu_operator_end",
	"upload_begin",
	"upload_end",
	"slot_wait",
	"slot_release",
)


def words(data):
	return list(struct.unpack(f"<{len(data) // 4}I", data))


def read_image(path):
	data = path.read_bytes()
	parts = []
	offset = 4
	for _ in range(struct.unpack_from("<I", data)[0]):
		addr, size = struct.unpack_from("<II", data, offset)
		offset += 8
		parts.append((addr, data[offset : offset + size]))
		offset += size
	assert offset == len(data)
	return parts


def prepare_reference(photo, pixels):
	with PILImage.open(photo) as im:
		rgb = np.asarray(im.convert("RGB"))
	h, w = rgb.shape[:2]
	if max(w, h) > 65535:
		raise ValueError("RGB image dimensions must fit in 16 bits")
	nw, nh = max(1, 160 * w // max(w, h)), max(1, 160 * h // max(w, h))
	x, y = (160 - nw) // 2, (160 - nh) // 2
	meta = {"original": [w, h], "resized": [nw, nh], "offset": [x, y], "size": 160}
	canvas = None
	if pixels:
		canvas = np.full((160, 160, 3), 128, dtype=np.uint8)
		canvas[y : y + nh, x : x + nw] = rgb[
			np.arange(nh)[:, None] * h // nh, np.arange(nw) * w // nw
		]
	return rgb, (canvas, meta)


def slot_tables(image, table, alternate):
	h = words(table[HEADER])
	ops = words(table[h[2]])
	heads = words(table[h[5]])
	input_addr = 0x01010000
	mutable = {input_addr, *ops[3::24]}
	mapping = {a: image.put(bytes(len(table[a]))) for a in sorted(mutable)} if alternate else {}

	for i in range(0, len(ops), 24):
		for j in (1, 2, 3):
			ops[i + j] = mapping.get(ops[i + j], ops[i + j])
		if alternate and ops[i] == 1:
			d = words(table[ops[i + 14]])
			for j in (0, 2):
				d[j] = mapping.get(d[j], d[j])
			if d[24]:
				f = words(table[d[24]])
				for j in (0, 4):
					f[j] = mapping.get(f[j], f[j])
				d[24] = image.words(f, bank="accel")
			ops[i + 14] = image.words(d, bank="accel")
	for i in range(0, len(heads), 16):
		heads[i] = mapping.get(heads[i], heads[i])
	h[2] = image.words(ops, bank="cpu")
	h[5] = image.words(heads, bank="cpu")
	h[9] = mapping.get(input_addr, input_addr)
	return image.words(h, bank="cpu"), sum(len(table[a]) for a in mutable), heads[::16]


def fixture(model, photos, work, verify):
	refs = {}
	for photo in dict.fromkeys(photos):
		make_reference = verify or not refs
		raw, prepared = prepare_reference(photo, make_reference)
		dest = work / f"reference-{len(refs)}"
		meta = {"preprocess": prepared[1]}
		if make_reference:
			export(
				model,
				"F",
				photo,
				calibration=[ROOT / "data/dog.jpg"],
				destination=dest,
				prepared=prepared,
			)
			if verify:
				meta = json.loads((dest / "manifest.json").read_text())
		refs[photo] = raw, meta, dest
	first = next(iter(refs.values()))
	parts = read_image(first[2] / "model.mem")
	table = {a & MASK: b for a, b in parts}
	image = Image()
	image.parts = [(a, b) for a, b in parts if (a & MASK) not in (HEADER, 0x01010000)]
	image.next = max((a & MASK) + len(b) for a, b in parts)
	s0, footprint, head0 = slot_tables(image, table, False)
	s1, _, head1 = slot_tables(image, table, True)
	addresses = {}
	for photo, (raw, _, _) in refs.items():
		addresses[photo] = image.put(raw.tobytes(), bank="cpu")
	frames = []
	checks = []
	for i, photo in enumerate(photos):
		raw = refs[photo][0]
		h, w = raw.shape[:2]
		frames += [addresses[photo], w, h, image.put(bytes(2404), bank="cpu")]
		if verify:
			layers = {l["address"]: l for l in refs[photo][1]["layers"]}
			for source, target in zip(head0, head1 if i & 1 else head0):
				ref = layers[source]
				checks.append(f"{i} {target} {int(np.prod(ref['shape']))} {ref['reference']}\n")
	(work / "heads.txt").write_text("".join(checks))
	frame_table = image.words(frames, bank="cpu")
	return (
		image,
		[0x50495045, len(photos), frame_table, s0, s1, 0, 0, 0, 0] + [0] * 7,
		refs,
		footprint,
	)


def parse(log, frames, mode):
	events, states, roi = [], [], None
	raw = log.read_text()
	for line in raw.splitlines():
		if line.startswith("EVENT "):
			cycle, kind, frame = map(int, line.split()[1:])
			events.append([cycle, EVENTS[kind], frame])
		elif line.startswith("STATE "):
			states.append(list(map(int, line.split()[1:])))
		elif line.startswith("ROI "):
			roi = json.loads(line[4:])
	assert roi is not None and f"DETECTION BATCH PASS frames={frames} " in raw
	by_frame = [{name: c for c, name, f in events if f == i} for i in range(frames)]
	for i, f in enumerate(by_frame):
		order = [
			f[k]
			for k in (
				"prepare_begin",
				"prepare_end",
				"graph_begin",
				"graph_end",
				"decode_begin",
				"decode_end",
			)
		]
		assert order == sorted(order), (i, f)
		if i >= 2:
			assert by_frame[i - 2]["decode_end"] <= f["prepare_begin"], (i, f)
			if mode == "pipeline":
				assert (
					f["slot_wait"]
					<= by_frame[i - 2]["decode_begin"]
					< by_frame[i - 2]["decode_end"]
					<= f["slot_release"]
					<= f["prepare_begin"]
				), (i, f)
		assert f["upload_end"] <= f["graph_end"]
		for stage in ("prepare", "graph", "decode"):
			f[stage + "_cycles"] = f[stage + "_end"] - f[stage + "_begin"]
		f["latency_cycles"] = f["decode_end"] - f["prepare_begin"]
	start, end = by_frame[0]["prepare_begin"], by_frame[-1]["decode_end"]
	assert abs(roi["cycles"] - (end - start)) < 1000
	cpu_ops = list(
		zip(
			(c for c, name, _ in events if name == "cpu_operator_begin"),
			(c for c, name, _ in events if name == "cpu_operator_end"),
			strict=True,
		)
	)
	cpu_overlap = {}
	for stage in ("prepare", "decode"):
		parallel = 0
		for (s, mask), (e, _) in itertools.pairwise(states):
			if not mask & 3 or mask & 64:
				continue
			for f in by_frame:
				a, b = max(s, f[stage + "_begin"]), min(e, f[stage + "_end"])
				if a < b:
					parallel += b - a - sum(max(0, min(b, y) - max(a, x)) for x, y in cpu_ops)
		cpu_overlap[stage] = parallel
	irq_rises = []
	for i in range(3):
		busy, irq = 1 << i, 8 << i
		completed = 0
		for (_, a), (cycle, b) in itertools.pairwise(states):
			finished = bool(a & busy) and not b & busy
			signalled = not a & irq and bool(b & irq)
			assert finished == signalled, (cycle, i, a, b)
			assert not (b & busy and b & irq), (cycle, i, b)
			completed += signalled
		irq_rises.append(completed)
	assert states[-1][1] & 63 == 0 and all(irq_rises)
	if frames > 1:
		if mode == "serial":
			assert not any(cpu_overlap.values())
		else:
			assert all(cpu_overlap.values()), cpu_overlap
	return {
		"roi": roi,
		"frames": by_frame,
		"events": events,
		"states": states,
		"irq_rises": irq_rises,
		"frames_per_million_cycles": frames * 1e6 / roi["cycles"],
		"cpu_overlap": cpu_overlap,
	}


def font(size):
	return ImageFont.truetype("DejaVuSans.ttf", size)


def timeline(result, path):
	img = PILImage.new("RGB", (1400, 562), "white")
	d = ImageDraw.Draw(img)
	d.text((25, 16), "SoC execution timeline (actual RTL trace)", fill="#172554", font=font(29))
	x0, scale = 200, 1150 / result["roi"]["cycles"]
	start = result["frames"][0]["prepare_begin"]
	lanes = [
		(
			"CPU preprocess",
			"#2563eb",
			[(f["prepare_begin"], f["prepare_end"]) for f in result["frames"]],
		),
		(
			"CPU decode/NMS",
			"#4338ca",
			[(f["decode_begin"], f["decode_end"]) for f in result["frames"]],
		),
	]
	begins = [c for c, name, _ in result["events"] if name == "cpu_operator_begin"]
	ends = [c for c, name, _ in result["events"] if name == "cpu_operator_end"]
	lanes.append(("CPU graph ops", "#541c70", list(zip(begins, ends))))
	for name, color, bit in [
		("Conv busy", "#047857", 1),
		("Pool busy", "#52a07c", 2),
		("Transfer busy", "#be620b", 4),
		("CPU waitirq", "#64748b", 64),
	]:
		lanes.append(
			(
				name,
				color,
				[
					(a, b)
					for (a, mask), (b, _) in itertools.pairwise(result["states"])
					if mask & bit
				],
			)
		)

	for k, (name, color, ranges) in enumerate(lanes):
		y = 85 + k * 61
		d.text((15, y + 4), name, fill="#172554", font=font(18))
		d.line((x0, y + 32, 1350, y + 32), fill="#dbeafe")
		for i, (a, b) in enumerate(ranges):
			left, right = max(x0, x0 + (a - start) * scale), min(1350, x0 + (b - start) * scale)
			if right > left:
				d.rectangle((left, y, right, y + 26), fill=color)
				if k < 2 and right - left > 20:
					d.text((left + 2, y + 4), str(i + 1), fill="white", font=font(15))
	for i in range(6):
		d.text(
			(x0 + 230 * i - 12, 524),
			f"{result['roi']['cycles'] * i / 5e6:.1f}",
			fill="#334155",
			font=font(16),
		)
	d.text((15, 524), "Million cycles", fill="#334155", font=font(18))
	img.save(path)


def write_summary(out, meta):
	lines = [f"{meta['model']} · {meta['frame_count']} 帧"]
	for mode, run in meta["runs"].items():
		r = run["roi"]
		latencies = [f["latency_cycles"] for f in run["frames"]]
		lines.extend(
			[
				f"{mode}  总周期 {r['cycles']:,}",
				f"吞吐率 {run['frames_per_million_cycles']:.4f} 帧/百万周期",
				f"端到端单帧延迟 {r['cycles'] / len(latencies):,.0f} 周期/帧",
				f"单帧延迟 {sum(latencies) / len(latencies):,.0f} 周期",
				f"跨内存搬运 {r['copy_cpu_port']['write_bytes'] + r['copy_accel_port']['write_bytes']:,} B",
			]
		)
	(out / "summary.txt").write_text("\n".join(lines) + "\n")


def main():
	p = argparse.ArgumentParser(description=__doc__)
	p.add_argument("--model", choices=("yolov3-tiny", "yolov4-tiny"), default="yolov3-tiny")
	p.add_argument("--frames", type=int, default=4)
	p.add_argument("--images", nargs="+", type=Path)
	p.add_argument("--benchmark-inputs", action="store_true", help="use the recorded benchmark inputs")
	p.add_argument("--mode", choices=("serial", "pipeline", "both"), default="pipeline")
	p.add_argument("--delay", type=int, default=0)
	p.add_argument("--cpu-delay", type=int, default=0)
	p.add_argument("--out", type=Path)
	p.add_argument("--verify-heads", action="store_true")
	p.add_argument(
		"--reuse-logs",
		action="store_true",
		help="validate existing logs and box files for the supplied inputs",
	)
	p.add_argument("--prepared", action="store_true", help=argparse.SUPPRESS)
	args = p.parse_args()
	if not 1 <= args.frames <= 64:
		p.error("frames must be 1..64")
	out = (
		args.out or ROOT / "results/demos" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
	).resolve()
	out.mkdir(parents=True, exist_ok=args.reuse_logs)
	work = ROOT / "build/multiframe" / (out.name + "-" + args.model)
	work.mkdir(parents=True, exist_ok=True)
	if not args.prepared and not args.reuse_logs:
		subprocess.run(["python3", "scripts/fetch_models.py"], cwd=ROOT, check=True)
		for script in ("build_firmware.sh", "build_soc.sh"):
			subprocess.run(["bash", f"scripts/{script}"], cwd=ROOT, check=True)
	if args.images:
		photos = [p.resolve() for p in args.images]
	elif args.benchmark_inputs:
		base = ROOT / "data/dog.jpg"
		with PILImage.open(base) as original:
			mirrored = work / "mirror.png"
			ImageOps.mirror(original.convert("RGB")).save(mirrored)
			portrait = work / "crop.png"
			original.convert("RGB").crop((40, 25, 550, 560)).save(portrait)
		photos = [base, mirrored, portrait][: args.frames]
	else:
		photos = [ROOT / "data/dog.jpg"] + [
			ROOT / "data/demo" / name
			for name in ("000000000285.jpg", "000000015497.jpg", "000000023272.jpg")
		]
	photos = [photos[i % len(photos)] for i in range(args.frames)]
	image, head, refs, footprint = fixture(args.model, photos, work, args.verify_heads)
	meta = {
		"model": args.model,
		"frame_count": args.frames,
		"delay": args.delay,
		"cpu_delay": args.cpu_delay,
		"additional_tensor_slot_bytes_per_domain": footprint,
		"inputs": [
			{"name": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in photos
		],
		"runs": {},
	}
	canonical = None
	labels = (ROOT / "data/coco.names").read_text().splitlines()
	for mode in ("serial", "pipeline") if args.mode == "both" else (args.mode,):
		log, result = out / f"{mode}.log", out / f"{mode}.bin"
		if not args.reuse_logs:
			head[8] = int(mode == "serial")
			mem = work / "batch.mem"
			image.parts.append((HEADER | 0x80000000, struct.pack("<16I", *head)))
			image.write(mem)
			image.parts.pop()
			checks = work / "heads.txt" if args.verify_heads else "-"
			with log.open("w") as stream:
				subprocess.run(
					[
						ROOT / "build/soc/Vdet_soc_top",
						mem,
						ROOT / "build/firmware.bin",
						checks,
						result,
						str(args.delay),
						"0",
						str(args.cpu_delay),
					],
					cwd=ROOT,
					stdout=stream,
					stderr=subprocess.STDOUT,
					check=True,
				)
		raw = result.read_bytes()
		assert len(raw) == 2404 * args.frames
		if canonical is not None:
			assert raw == canonical, "serial and pipeline boxes differ"
		canonical = raw
		stats = parse(log, args.frames, mode)
		if args.verify_heads:
			assert (
				sum(l.startswith("HEAD PASS ") for l in log.read_text().splitlines())
				== 2 * args.frames
			)
		meta["runs"][mode] = stats
		with (out / f"trace-{mode}.csv").open("w", newline="") as f:
			rows = csv.writer(f)
			rows.writerow(["cycle", "event", "frame"])
			rows.writerows(stats["events"])
		timeline(stats, out / f"timeline-{mode}.png")
		if mode == "serial" and args.mode == "both":
			continue
		for i, photo in enumerate(photos):
			block = raw[i * 2404 : (i + 1) * 2404]
			n = struct.unpack_from("<I", block)[0]
			boxes = [struct.unpack_from("<5fI", block, 4 + j * 24) for j in range(n)]
			ref = refs[photo][1]
			if args.verify_heads:
				expected = ref["boxes"]
				assert len(boxes) == len(expected), (i, boxes, expected)
				for a, b in zip(boxes, expected):
					assert a[-1] == b[-1]
					np.testing.assert_allclose(a[:5], b[:5], rtol=3e-4, atol=3e-4)
			draw(photo, boxes, ref["preprocess"], out / f"frame-{i + 1:03}.png", labels=labels)
			(out / f"frame-{i + 1:03}.json").write_text(json.dumps(boxes) + "\n")
	(out / "metrics.json").write_text(json.dumps(meta, indent=2) + "\n")
	write_summary(out, meta)
	for mode, run in meta["runs"].items():
		print(
			f"{mode}: {run['roi']['cycles']:,} cycles, {run['frames_per_million_cycles']:.4f} frames/Mcycle"
		)
	print(out)


if __name__ == "__main__":
	main()
