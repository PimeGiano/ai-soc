"""Validate single-image SoC experiments and export one row per measured ROI."""

import csv
import json
import math
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results/ablation"
PHASES = ("load", "gather_mac", "partial", "param", "output", "control")
MODELS = ("yolov3-tiny", "yolov4-tiny")
CASES = {
	"baseline": "完整优化",
	"no_route_conv": "关闭上采样/拼接→卷积融合",
	"no_concat_pool": "关闭拼接→池化融合",
	"no_conv_pool": "关闭卷积→池化融合",
	"no_banks": "关闭 X/W 分 bank",
	"no_prefetch": "关闭双槽预取",
	"no_weight_reuse": "关闭跨空间块权重复用",
}


def collect():
	rows, changes = [], []
	for model in MODELS:
		directory = OUT / model
		for variant, label in CASES.items():
			if (model, variant) in {
				("yolov3-tiny", "no_concat_pool"),
				("yolov4-tiny", "no_conv_pool"),
			}:
				continue
			folder = directory / variant
			log = (folder / "run.log").read_text()
			assert "DETECTION SOC PASS" in log, folder
			assert (folder / "boxes.bin").read_bytes() == (
				directory / "baseline/boxes.bin"
			).read_bytes()
			manifest = json.loads((folder / "manifest.json").read_text())
			ops = manifest["operator_layers"]
			hashes = {o["layer"]: o["hash"] for o in ops}
			rois = {}
			for line in log.splitlines():
				if line.startswith("ROI "):
					r = json.loads(line[4:])
					rois[r["id"]] = r
			assert set(rois) == {65533, 65534, *(0x1000 + i for i in range(len(ops)))}
			fusions = [
				manifest["fusions"],
				len(manifest["pool_fusions"]),
				len(manifest["conv_pool_fusions"]),
			]
			if variant == "baseline":
				base_rois, base_hashes, base_fusions = rois, hashes, fusions
				boxes = (folder / "boxes.bin").read_bytes()
				count = struct.unpack_from("<I", boxes)[0]
				assert count == len(manifest["boxes"])
				for i, expected in enumerate(manifest["boxes"]):
					actual = struct.unpack_from("<5fI", boxes, 4 + 24 * i)
					assert actual[-1] == expected[-1]
					assert all(
						math.isclose(a, b, rel_tol=3e-4, abs_tol=3e-4)
						for a, b in zip(actual[:-1], expected[:-1])
					)
			common = hashes.keys() & base_hashes.keys()
			assert common and all(hashes[i] == base_hashes[i] for i in common), (model, variant)
			expected = base_fusions.copy()
			if variant.startswith(("no_route", "no_concat", "no_conv")):
				index = list(CASES).index(variant) - 1
				assert expected[index] > 0
				expected[index] = 0
			assert fusions == expected, (model, variant, fusions)
			for rid, r in rois.items():
				seq = rid - 0x1000
				op = (
					ops[seq]
					if rid < 65533
					else {"layer": "", "type": "whole_graph" if rid == 65534 else "decode_nms"}
				)
				row = {
					"model": model,
					"variant": variant,
					"roi": rid,
					"layer": op["layer"],
					"operator": op["type"],
				}
				row.update({k: v for k, v in r.items() if isinstance(v, int) and k != "id"})
				for k, v in r.items():
					if isinstance(v, dict):
						row.update({f"{k}_{metric}": count for metric, count in v.items()})
				for i, name in enumerate(("conv", "pool", "copy")):
					row[f"{name}_busy_cycles"] = sum(
						c for mask, c in enumerate(r["busy_mask_cycles"]) if mask & (1 << i)
					)
				row.update(
					{f"conv_{phase}_cycles": v for phase, v in zip(PHASES, r["conv_phase_cycles"])}
				)
				row["cross_memory_bytes"] = (
					r["copy_cpu_port"]["write_bytes"] + r["copy_accel_port"]["write_bytes"]
				)
				row["dma_bus_bytes"] = r["dma"]["read_bytes"] + r["dma"]["write_bytes"]
				row["idle_device_cycles"] = r["busy_mask_cycles"][0]
				rows.append(row)
				if rid == 65534:
					b = base_rois[rid]
					changes.append(
						(
							model,
							label,
							r["cycles"],
							r["cycles"] - b["cycles"],
							r["cycles"] / b["cycles"] - 1,
							row["dma_bus_bytes"],
							row["cross_memory_bytes"],
							fusions,
							len(ops),
						)
					)
	with (OUT / "regions.csv").open("w", newline="") as f:
		writer = csv.DictWriter(f, fieldnames=list(rows[0]))
		writer.writeheader()
		writer.writerows(rows)
	baselines = {
		(r["model"], r["layer"], r["operator"]): r for r in rows if r["variant"] == "baseline"
	}
	stage_fields = (
		"cycles",
		"dma_bus_bytes",
		"cross_memory_bytes",
		"conv_load_cycles",
		"conv_gather_mac_cycles",
	)
	with (OUT / "operator_deltas.csv").open("w", newline="") as f:
		writer = csv.writer(f)
		writer.writerow(
			(
				"model",
				"variant",
				"cfg_layer",
				"operator",
				"baseline_roi",
				"variant_roi",
				*(f"delta_{k}" for k in stage_fields),
			)
		)
		for r in rows:
			if r["variant"] == "baseline":
				continue
			b = baselines.get((r["model"], r["layer"], r["operator"]))
			writer.writerow(
				[
					r["model"],
					r["variant"],
					r["layer"],
					r["operator"],
					b["roi"] if b else "",
					r["roi"],
					*(r[k] - b[k] if b else "" for k in stage_fields),
				]
			)
	with (OUT / "comparison.csv").open("w", newline="") as f:
		writer = csv.writer(f)
		writer.writerow(
			(
				"model",
				"variant",
				"cycles",
				"delta_cycles",
				"delta_fraction",
				"dma_bytes",
				"copy_payload_bytes",
				"fusions",
				"hardware_software_ops",
			)
		)
		writer.writerows(changes)
	return changes


def report_section(rows):
	report = ROOT / "docs/ablation-accuracy-report.md"
	mark = "<!-- GENERATED_MEASUREMENTS -->"
	text = report.read_text()
	before, _, after = text.partition(mark)
	if mark in after:
		after = after.split(mark, 1)[1]
	lines = [
		"## 整网结果",
		"",
		"| 模型 | 取消项 | 整网周期 | 相对完整配置 | 卷积+池化 DMA B | 跨域载荷 B | 执行算子数 |",
		"|---|---|---:|---:|---:|---:|---:|",
	]
	for model, label, cycles, diff, pct, dma, copy, _, count in rows:
		lines.append(
			f"| {model} | {label} | {cycles:,} | {diff:+,} ({pct:+.2%}) | {dma:,} | {copy:,} | {count} |"
		)
	lines.extend(
		[
			"",
			"DMA 字节按卷积与池化事务的读写字节求和。跨域载荷按两个目的端的写入字节求和，每个有效字节计一次。",
			"当融合两个或三个算子时，逐步对照应合计展开路径的整段周期。按算子类型和 cfg 层号制作的差值表只填写同类型、同层号的配对行。",
			"",
			(
				"[整网 CSV](../results/ablation/comparison.csv) · [逐步周期与流量 CSV](../results/ablation/regions.csv) · "
				"[同层同算子差值 CSV](../results/ablation/operator_deltas.csv) · [原始日志](../results/ablation)"
			),
			"",
			"## 周期分解",
			"",
			(
				"下表中的 LOAD、GATHER/MAC、PARTIAL、PARAM、OUTPUT、CONTROL 是卷积忙区间内的互斥阶段。"
				"GATHER/MAC 包含访存取数与其重叠的 MAC，实际 MAC 活动在 CSV 的 mac 列。"
				"前台与后台总线流量计在对应端口，跨域复制可分源读和目的写。事件驱动等待见 waitirq 列。"
			),
			"",
			"| 模型 | 配置 | LOAD | GATHER/MAC | PARTIAL | PARAM | OUTPUT | CONTROL | 预取等待 | 池化忙 | 搬运忙 |",
			"|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
		]
	)
	with (OUT / "regions.csv").open() as f:
		regions = list(csv.DictReader(f))
		for r in regions:
			if r["roi"] != "65534":
				continue
			cols = [f"conv_{x}_cycles" for x in PHASES] + [
				"prefetch_wait",
				"pool_busy_cycles",
				"copy_busy_cycles",
			]
			lines.append(
				f"| {r['model']} | {CASES[r['variant']]} | "
				+ " | ".join(f"{int(r[k]):,}" for k in cols)
				+ " |"
			)
	lines.extend(
		[
			"",
			"## 三种融合的局部路径",
			"",
			"层号来自原 cfg，从 0 开始。展开周期按实际执行顺序列出，本组 DMA 与跨域载荷分别显示开启 → 关闭。",
			"",
			"| 模型 | cfg 层 | 融合周期 | 展开后各步骤周期 | 局部周期增加 | DMA B | 跨域载荷 B |",
			"|---|---|---:|---|---:|---:|---:|",
		]
	)
	groups = [
		("yolov3-tiny", "no_route_conv", [(19, 20, 21)]),
		("yolov4-tiny", "no_route_conv", [(33, 34, 35)]),
		("yolov3-tiny", "no_conv_pool", [(0, 1), (2, 3), (4, 5), (6, 7)]),
		("yolov4-tiny", "no_concat_pool", [(8, 9), (16, 17), (24, 25)]),
	]
	by_layer = {(r["model"], r["variant"], r["layer"]): r for r in regions}
	for model, variant, layers in groups:
		for cfg_layers in layers:
			a = by_layer[model, "baseline", str(cfg_layers[-1])]
			b = [by_layer[model, variant, str(j)] for j in cfg_layers]
			steps = " + ".join(f"{r['operator']} {int(r['cycles']):,}" for r in b)
			delta = sum(int(r["cycles"]) for r in b) - int(a["cycles"])
			data = [
				f"{int(a[key]):,} → {sum(int(r[key]) for r in b):,}"
				for key in ("dma_bus_bytes", "cross_memory_bytes")
			]
			lines.append(
				f"| {model} | {', '.join(map(str, cfg_layers))} | {int(a['cycles']):,} | {steps} | {delta:+,} | "
				+ " | ".join(data)
				+ " |"
			)
	report.write_text(before + mark + "\n\n" + "\n".join(lines) + "\n\n" + mark + after)


if __name__ == "__main__":
	report_section(collect())
