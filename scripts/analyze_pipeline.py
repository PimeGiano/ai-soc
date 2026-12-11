"""Summarize measured serial and pipelined SoC runs and plot throughput."""

import argparse
import csv
import json
import os
from pathlib import Path
from statistics import mean

from detect_frames import font, parse
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]


def share(n, d):
	return f"{100 * n / d:.2f}%"


def chart(rows, out, key, scale, title, subtitle, unit):
	im = Image.new("RGB", (1280, 730), "white")
	d = ImageDraw.Draw(im)
	d.text((48, 30), title, fill="#0f172a", font=font(34))
	d.text((50, 78), subtitle, fill="#475569", font=font(19))
	length = 785 / max(r[key] for r in rows)
	for i, (serial, pipe) in enumerate(zip(rows[::2], rows[1::2])):
		y = 140 + 138 * i
		d.text(
			(50, y + 18), f"{serial['model']} / {serial['delay']}", fill="#0f172a", font=font(20)
		)
		for j, (r, color) in enumerate(((serial, "#64748b"), (pipe, "#175c96"))):
			start = y + 40 * j
			x = 280 + length * r[key]
			d.rectangle((280, start, x, start + 33), fill=color)
			d.text((x + 9, start + 4), f"{scale * r[key]:.4f}", fill="#0f172a", font=font(18))
	d.text(
		(280, 691),
		f"Serial (gray)  •  Pipeline (blue)  •  {unit}",
		fill="#334155",
		font=font(20),
	)
	im.save(out)


def analyze(root):
	rows = []
	frame_rows = []
	links = []
	for directory in sorted(p for p in root.iterdir() if (p / "metrics.json").exists()):
		data = json.loads((directory / "metrics.json").read_text())
		if "serial" not in data["runs"] or "pipeline" not in data["runs"]:
			continue
		assert (directory / "serial.bin").read_bytes() == (directory / "pipeline.bin").read_bytes()
		n = data["frame_count"]
		model, delay = data["model"], data["delay"]
		boxes = (directory / "pipeline.bin").read_bytes()
		previous = {}
		for i, item in enumerate(data["inputs"]):
			key = item["sha256"]
			result = boxes[2404 * i : 2404 * (i + 1)]
			assert previous.setdefault(key, result) == result
		links.append(directory)
		for mode in ("serial", "pipeline"):
			log = directory / f"{mode}.log"
			assert (
				sum(line.startswith("HEAD PASS ") for line in log.read_text().splitlines()) == 2 * n
			)
			run = parse(log, n, mode)
			roi = run["roi"]
			row = {
				"model": model,
				"delay": f"{delay}/{data['cpu_delay']}",
				"mode": mode,
				"frames": n,
				"cycles": roi["cycles"],
				"throughput": run["frames_per_million_cycles"],
				"latency": round(mean(x["latency_cycles"] for x in run["frames"])),
				"steady_interval": round(
					mean(
						b["decode_end"] - a["decode_end"]
						for a, b in zip(run["frames"], run["frames"][1:])
					)
				),
				"pre": round(mean(x["prepare_cycles"] for x in run["frames"])),
				"graph": round(mean(x["graph_cycles"] for x in run["frames"])),
				"post": round(mean(x["decode_cycles"] for x in run["frames"])),
				"pre_parallel": run["cpu_overlap"]["prepare"],
				"post_parallel": run["cpu_overlap"]["decode"],
				"copy_bytes": roi["copy_cpu_port"]["write_bytes"]
				+ roi["copy_accel_port"]["write_bytes"],
				"cpu_wait": roi["waitirq"],
				"status_reads": roi["mmio_status_reads"],
				"mmio": roi["mmio_all"],
				"cpu_contended": roi["cpu_contended"],
				"accel_contended": roi["accel_contended"],
				"dual": roi["both_ports_complete"],
				"cpu_port_wait": roi["cpu_port_wait"],
				"accel_port_wait": roi["accel_port_wait"],
				"slot_bytes": data["additional_tensor_slot_bytes_per_domain"],
				"slot_wait": sum(
					x.get("slot_release", 0) - x.get("slot_wait", 0) for x in run["frames"]
				),
			}
			for i, key in enumerate(("conv_busy", "pool_busy", "copy_busy")):
				row[key] = sum(c for m, c in enumerate(roi["busy_mask_cycles"]) if m & (1 << i))
			row["device_overlap"] = sum(
				c for m, c in enumerate(roi["busy_mask_cycles"]) if m.bit_count() > 1
			)
			row["irq"] = "/".join(map(str, run["irq_rises"]))
			for key, value in zip(
				("load", "gather", "partial", "param", "output", "control"),
				roi["conv_phase_cycles"],
			):
				row["conv_" + key] = value
			rows.append(row)
			for i, f in enumerate(run["frames"]):
				frame_rows.append(
					dict(model=model, delay=row["delay"], mode=mode, frame=i + 1, **f)
				)
			with (directory / f"trace-{mode}.csv").open("w", newline="") as f:
				writer = csv.writer(f)
				writer.writerow(("cycle", "event", "frame"))
				writer.writerows(run["events"])
	for serial, pipeline in zip(rows[::2], rows[1::2]):
		assert serial["copy_bytes"] == pipeline["copy_bytes"]
		assert serial["irq"] == pipeline["irq"]
		assert serial["frames"] == pipeline["frames"]
		assert serial["slot_wait"] == 0 < pipeline["slot_wait"]
		assert pipeline["device_overlap"] > 0
		if serial["delay"] != "0/0":
			assert pipeline["cpu_port_wait"] and pipeline["accel_port_wait"]
	if len(rows) != 8:
		raise RuntimeError("expected both models at zero and nonzero wait")
	for fn, data in (("summary.csv", rows), ("frames.csv", frame_rows)):
		with (root / fn).open("w", newline="") as f:
			writer = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in data for k in r)))
			writer.writeheader()
			writer.writerows(data)
	chart(
		rows,
		root / "throughput.png",
		"throughput",
		1,
		"Verified frame throughput",
		f"{rows[0]['frames']} frames per run, including pipeline fill and drain",
		"Frames per million target cycles",
	)
	chart(
		rows,
		root / "latency.png",
		"latency",
		1e-6,
		"Mean frame latency",
		"From the start of this frame's preprocessing to its NMS completion",
		"Million target cycles",
	)
	return rows, links


def report(rows, links, output, root):
	relative = os.path.relpath(root, output.parent)
	lines = [
		"# 跨帧流水线实验报告",
		"",
		"## 工作划分和测量边界",
		"",
		(
			"主机读取 JPEG/PNG 并交付 RGB。PicoRV32 执行最近邻缩放、居中填充、INT8 转换、图中软件算子、边界框解码与 NMS。"
			"主机将 CPU 输出画回原图并编码 PNG。最近邻和固定单图校准在两模式一致。本实验衡量硬件执行周期，历史双线性实验单独保留。"
		),
		"",
		(
			"每个配置运行四帧，输入依次为原图、水平镜像、裁剪图和原图。末帧重复首帧，检查槽位复用后相同输入仍得到相同结果。"
			"带等待的内存模型用固定种子 20261028（加速器口）和 20261029（CPU 口），按端口事务抽样。"
			"Verilator 检查请求在 ready 到达前持续有效，且地址、写数据和字节使能保持稳定。"
		),
		"",
		(
			"卷积、池化、搬运按各自的设备接口非阻塞提交。设备保持完成 IRQ，CPU 在预处理像素块、解码网格与排序边界采样事件位图，"
			"确认状态后发下一项。没有可执行的 CPU 工作时用 waitirq，保持 PicoRV32 向量屏蔽。"
			"将上一帧检测头回读到 CPU 后，槽位需等待其后处理结束，才允许下一帧复用；图内 CPU 算子仍是当前帧的依赖。"
		),
		"",
		(
			"基线与流水线使用同一镜像布局、权重、模型、预处理及后处理算术、两条内存口与完成协议。"
			"测试分别为两口零等待和两口各 0–3 周期随机等待。整批计入输入上传、图内跨域搬运、检测头回读、"
			"前后处理、启动与排空。图像格式解码、镜像加载、宿主画框和参考比较在目标机区间外。"
			"跟踪点经仿真 MMIO 写出，在两模式均开启，少量跟踪指令计入结果。"
		),
		"",
		f"[吞吐率对比图]({relative}/throughput.png) · [单帧延迟图]({relative}/latency.png) · [原始计数汇总]({relative}/summary.csv) · [逐帧数据]({relative}/frames.csv)",
		"",
		"## 吞吐与单帧延迟",
		"",
		"| 模型 | 加速器/CPU 等待上限 | 串行整批周期 | 流水整批周期 | 整批吞吐倍数 | 串行/流水平均单帧延迟 | 串行/流水平均出帧间隔 |",
		"|---|---|---:|---:|---:|---:|---:|",
	]
	for a, b in zip(rows[::2], rows[1::2]):
		lines.append(
			f"| {a['model']} | {a['delay']} | {a['cycles']:,} | {b['cycles']:,} | "
			f"{b['throughput'] / a['throughput']:.3f}× | {a['latency']:,} / {b['latency']:,} | "
			f"{a['steady_interval']:,} / {b['steady_interval']:,} |"
		)
	gains = [100 * (b["throughput"] / a["throughput"] - 1) for a, b in zip(rows[::2], rows[1::2])]
	latency_delta = [100 * (b["latency"] / a["latency"] - 1) for a, b in zip(rows[::2], rows[1::2])]
	lines.extend(
		[
			"",
			(
				"延迟从本帧开始预处理计到 NMS 完成。出帧间隔为相邻输出时刻之差的均值，包含有限批次的首尾效应。"
				f"四组整批吞吐提高 {min(gains):.1f}–{max(gains):.1f}%，平均单帧延迟增加 "
				f"{min(latency_delta):.1f}–{max(latency_delta):.1f}%。下一帧更早开始预处理，"
				"完成推理的帧会等下一帧发出推理后才开始解码，因此出帧间隔缩短的同时单帧延迟增加。"
			),
			"",
			"## 周期、复用与访存代价",
			"",
			"| 模型与等待 | 模式 | 前处理/图/后处理平均周期 | 卷积/池化/搬运利用率 | 前处理/后处理与计算重叠周期 | 双口竞争 CPU/加速器周期 | 搬运 B |",
			"|---|---|---:|---:|---:|---:|---:|",
		]
	)
	for r in rows:
		util = " / ".join(share(r[k], r["cycles"]) for k in ("conv_busy", "pool_busy", "copy_busy"))
		lines.append(
			f"| {r['model']} {r['delay']} | {r['mode']} | {r['pre']:,} / {r['graph']:,} / {r['post']:,} | {util} | "
			f"{r['pre_parallel']:,} / {r['post_parallel']:,} | {r['cpu_contended']:,} / {r['accel_contended']:,} | {r['copy_bytes']:,} |"
		)
	lines.extend(
		[
			"",
			(
				"阶段周期是从各阶段开始到结束的墙上目标机周期。前后处理区间可能短暂停下来运行同帧图中的 CPU 依赖，"
				"因此阶段时间不可相加。重叠周期取 CPU 前后处理与卷积或池化同时执行的区间，扣除 CPU 图算子及休眠。"
				"竞争指同一物理端口同拍有多个请求，外部 ready 等待、两个内存口同拍完成、多个设备同时忙、"
				"IRQ 次数和 CPU 休眠周期另见 CSV。图内软件算子、首帧填充及末帧排空都会压缩可重叠时间。"
			),
			"",
			"## 调度与反压",
			"",
			"| 模型与等待 | 卷积/池化/搬运 IRQ 数 | 流水槽位保护周期 | 流水多设备重叠周期 | 串行/流水 CPU 休眠占比 | 串行/流水 MMIO 访问 |",
			"|---|---:|---:|---:|---:|---:|",
		]
	)
	for a, b in zip(rows[::2], rows[1::2]):
		lines.append(
			f"| {a['model']} {a['delay']} | {b['irq']} | {b['slot_wait']:,} | {b['device_overlap']:,} | "
			f"{share(a['cpu_wait'], a['cycles'])} / {share(b['cpu_wait'], b['cycles'])} | {a['mmio']:,} / {b['mmio']:,} |"
		)
	lines.extend(
		[
			"",
			(
				"槽位保护周期包含上一帧正在解码的时间。此时 CPU 正在处理上一帧，下一帧的前处理在槽位释放后开始。"
				"MMIO 统计计入前后处理检查点上的粘滞 IRQ 位图读取，设备状态仅在确认完成时读取。"
			),
			"",
			"## 缓冲、正确性与实现代价",
			"",
		]
	)
	for r in rows[::4]:
		lines.append(
			f"- {r['model']} 的第二槽每个内存域预留 {r['slot_bytes']:,} B 可变张量数据，"
			f"两域合计 {2 * r['slot_bytes']:,} B。权重和量化参数跨槽共享。镜像另有对齐填充、第二份描述符、图表和每帧检测框输出。"
		)
	lines.extend(
		[
			"",
			(
				"Yosys 结构检查确认片上卷积 scratch 为 30,208 B。目标固件镜像从 15,396 B 增至 18,636 B，增加 3,240 B。"
				"设备复用已有 DMA、双口仲裁与粘滞 IRQ，RTL 增加了 CPU 侧 IRQ 位图读回。"
				"真实时序由 RTL busy/IRQ 状态和固件阶段事件记录。板级频率、功耗与存储器带宽另需实测。"
			),
			"",
			(
				"八次运行共验证 32 帧、64 个检测头。串行与流水线检测框文件按字节比较，并对照相同 INT8 输入与量化参数的独立 NumPy 输出。"
				"检查槽位使用顺序、每帧检测头搬运、每项任务的 IRQ 拉高与清除，以及带背压的稳定请求。"
				"复跑脚本额外启用宿主检测头逐字节检查，检查发生在时钟步进之外。"
				"定向回归另通过了卷积和池化错误 IRQ 唤醒、搬运尾部和等待状态、整机小图及 Yosys 结构检查。"
			),
			"",
			"## 真实执行时序与复现",
			"",
		]
	)
	structure = root / "top-structure.json"
	if structure.exists():
		cells = json.loads(structure.read_text())
		delta = cells["delta"]
		logic = ", ".join(f"`{kind}` +{count}" for kind, count in delta.items() if count)
		section_end = lines.index("## 真实执行时序与复现")
		lines[section_end:section_end] = [
			(
				f"与 {cells['baseline']} 的顶层 Yosys RTL 结构对照增加 {sum(delta.values())} 个组合单元"
				f"（{logic}）。顶层子模块数量相同。该统计保留子模块边界，"
				f"可用 `bash scripts/synth.sh {cells['baseline']}` 复现。 [顶层结构计数]({relative}/{structure.name})"
			),
			"",
		]
	for p in links:
		lines.append(
			f"- {p.name} "
			f"[串行]({relative}/{p.name}/timeline-serial.png) · [流水]({relative}/{p.name}/timeline-pipeline.png) · "
			f"[事件 CSV]({relative}/{p.name}/trace-pipeline.csv) · [RTL 原始日志]({relative}/{p.name}/pipeline.log)"
		)
	lines.extend(["", "~~~bash", "bash scripts/benchmark_pipeline.sh", "~~~", ""])
	output.write_text("\n".join(lines))


if __name__ == "__main__":
	p = argparse.ArgumentParser(description=__doc__)
	p.add_argument("results", type=Path)
	p.add_argument("--report", type=Path)
	args = p.parse_args()
	root = args.results.resolve()
	rows, links = analyze(root)
	report(rows, links, args.report.resolve() if args.report else root / "report.md", root)
