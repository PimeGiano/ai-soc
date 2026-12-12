"""Collect measured COCO metrics and verify that the accuracy controls share the same images."""

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results/ablation/accuracy"
METRICS = ("AP", "AP50", "AP75", "AP_small", "AP_medium", "AP_large", "AR100")
VARIANTS = ("fp416", "fp416-stretch", "int160", "demo160", "deploy160")
MODELS = ("yolov3-tiny", "yolov4-tiny")


def collect():
	rows = []
	eval_ids = None
	for model in MODELS:
		manifest = json.loads((OUT.parent / model / "baseline/manifest.json").read_text())
		weights = manifest["weights_sha256"]
		for variant in VARIANTS:
			data = json.loads((OUT / f"{model}-{variant}" / "metrics.json").read_text())
			assert data["images"] == 500
			if eval_ids is None:
				eval_ids = data["evaluation_ids"]
				assert len(set(eval_ids)) == 500
			assert data["evaluation_ids"] == eval_ids
			assert data["weights_sha256"] == weights
			for key in ("float", "int8", "int8_threshold_025"):
				if key in data:
					rows.append(
						[
							model,
							variant,
							key,
							data["size"],
							data["images"],
							data["calibration_images"],
							*(100 * data[key][metric] for metric in METRICS),
						]
					)
	with (OUT / "summary.csv").open("w", newline="") as f:
		writer = csv.writer(f)
		writer.writerow(
			(
				"model",
				"variant",
				"precision",
				"image_size",
				"images",
				"calibration_images",
				*METRICS,
			)
		)
		writer.writerows(rows)
	return rows


def report_section(rows):
	report = ROOT / "docs/ablation-accuracy-report.md"
	mark = "<!-- GENERATED_ACCURACY -->"
	before, _, after = report.read_text().partition(mark)
	if mark in after:
		after = after.split(mark, 1)[1]
	labels = {
		"fp416": "416 双线性",
		"fp416-stretch": "416 双线性直接缩放",
		"int160": "160 双线性，独立校准",
		"demo160": "160 双线性，单图校准",
		"deploy160": "160 最近邻，单图校准",
	}
	lines = [
		"### 实测 COCO 指标（%）",
		"",
		"| 模型 | 输入/校准 | 数值类型 | AP | AP50 | AP75 | AP 小 | AP 中 | AP 大 | AR100 |",
		"|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
	]
	values = {}
	for model, variant, key, _, _, _, *scores in rows:
		if key == "float" and variant == "demo160":
			continue
		precision = {"float": "FP32", "int8": "INT8", "int8_threshold_025": "INT8，阈值 0.25"}[key]
		values[model, variant, key] = scores
		formatted = " | ".join(f"{v:.2f}" for v in scores)
		lines.append(f"| {model} | {labels[variant]} | {precision} | {formatted} |")
	lines.extend(
		[
			"",
			"### 配对差值与归因",
			"",
			"表中数值以百分点计，按右侧配置减左侧配置。指标可正可负，均用同一 500 张图计算。",
			"",
			"| 模型 | 单因素变化 | AP 差 | AP50 差 | 小目标 AP 差 |",
			"|---|---|---:|---:|---:|",
		]
	)
	controls = [
		("保比例填充 → 直接缩放（416、FP32）", ("fp416", "float"), ("fp416-stretch", "float")),
		("416 → 160（FP32、双线性）", ("fp416", "float"), ("int160", "float")),
		("FP32 → INT8（160、双线性、独立校准）", ("int160", "float"), ("int160", "int8")),
		("100 图校准 → 单图校准（INT8、双线性）", ("int160", "int8"), ("demo160", "int8")),
		("双线性 → 最近邻（INT8、单图校准）", ("demo160", "int8"), ("deploy160", "int8")),
		(
			"阈值 0.001 → 0.25（INT8、最近邻）",
			("deploy160", "int8"),
			("deploy160", "int8_threshold_025"),
		),
	]
	for model in MODELS:
		for title, a, b in controls:
			start, end = values[(model, *a)], values[(model, *b)]
			lines.append(
				f"| {model} | {title} | {end[0] - start[0]:+.2f} | {end[1] - start[1]:+.2f} | {end[3] - start[3]:+.2f} |"
			)
	lines.extend(
		[
			"",
			"| 模型 | 公开参考 AP / AP50 | 本实验 416 letterbox AP / AP50 | 本实验 416 直接缩放 AP / AP50 |",
			"|---|---:|---:|---:|",
		]
	)
	for model, official in zip(MODELS, ((16.6, 33.1), (21.7, 40.2)), strict=True):
		letterbox = values[model, "fp416", "float"]
		stretch = values[model, "fp416-stretch", "float"]
		lines.append(
			f"| {model} | {official[0]:.2f} / {official[1]:.2f} | "
			f"{letterbox[0]:.2f} / {letterbox[1]:.2f} | {stretch[0]:.2f} / {stretch[1]:.2f} |"
		)
	lines.extend(
		[
			"",
			(
				"[完整精度 CSV](../results/ablation/accuracy/summary.csv) · "
				"[评价日志、预测与数据集 ID](../results/ablation/accuracy)"
			),
		]
	)
	report.write_text(before + mark + "\n\n" + "\n".join(lines) + "\n\n" + mark + after)


if __name__ == "__main__":
	report_section(collect())
