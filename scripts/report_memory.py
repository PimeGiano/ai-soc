"""Validate benchmark outputs and generate the split-memory report."""

import csv
import json
from pathlib import Path
import struct

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
BENCH = RESULTS / "benchmarks"
MODELS = ("yolov3-tiny", "yolov4-tiny")
PHASES = ("load", "gather", "partial", "param", "output", "control")
PORTS = ("cpu_data", "cpu_instr", "conv_dma", "pool_dma", "copy_cpu_port", "copy_accel_port")
MATRIX = (
	("F", 0, 0, "irq"), ("F", 3, 0, "irq"), ("F", 15, 0, "irq"), ("F", 3, 3, "irq"),
	("F", 0, 0, "poll"), ("F", 3, 0, "poll"), ("M", 0, 0, "irq"), ("M", 3, 0, "irq"),
)


def load_log(file):
	text = file.read_text()
	assert "DETECTION SOC PASS" in text, file
	records = [json.loads(line[4:]) for line in text.splitlines() if line.startswith("ROI ")]
	rows = {r["id"]: r for r in records}
	assert len(rows) == len(records), file
	return rows


def transferred(r):
	return sum(r[p]["write_bytes"] for p in ("copy_cpu_port", "copy_accel_port"))


def device_cycles(r, bit):
	return sum(n for mask, n in enumerate(r["busy_mask_cycles"]) if mask & (1 << bit))


def pct(x, y):
	return f"{100 * x / y:.2f}%" if y else "—"


def check_boxes(raw, expected):
	assert len(raw) == 4 + 24 * len(expected)
	assert struct.unpack_from("<I", raw)[0] == len(expected)
	for i, box in enumerate(expected):
		actual = struct.unpack_from("<5fI", raw, 4 + 24 * i)
		assert actual[5] == box[5]
		np.testing.assert_allclose(actual[:5], box[:5], atol=3e-4, rtol=3e-4)


layers, whole, post, canonical = [], {}, {}, {}
for model in MODELS:
	for mode, accel_delay, cpu_delay, wait in MATRIX:
		name = f"{model}_{mode}-a{accel_delay}-c{cpu_delay}-{wait}"
		rows = load_log(BENCH / f"{name}.log")
		ref = json.loads((RESULTS / "models" / f"{model}_{mode}/reference.json").read_text())
		raw = (BENCH / f"{name}.bin").read_bytes()
		check_boxes(raw, ref["boxes"])
		assert canonical.setdefault(model, raw) == raw, name
		whole[name] = rows.pop(65534)
		post[name] = rows.pop(65533)["cycles"]
		ops = ref["operator_layers"]
		assert list(rows) == list(range(4096, 4096 + len(ops))), name
		for r in [whole[name], *rows.values()]:
			assert sum(r["busy_mask_cycles"]) == r["cycles"], name
			assert sum(r["conv_phase_cycles"]) == device_cycles(r, 0), name
			assert r["prefetch_wait"] <= r["conv_phase_cycles"][5], name
			assert r["waitirq_with_job"] <= r["waitirq"] <= r["cycles"], name
			if wait == "poll":
				assert r["waitirq"] == 0, name
		for r, op in zip(rows.values(), ops):
			layer = dict(case=name, layer=op["layer"], operator=op["type"], cycles=r["cycles"],
				conv_busy=device_cycles(r, 0), pool_busy=device_cycles(r, 1), copy_busy=device_cycles(r, 2),
				waitirq=r["waitirq"], mmio_status_reads=r["mmio_status_reads"], mac_cycles=r["mac"],
				prefetch_wait=r["prefetch_wait"], copy_payload=transferred(r),
				cpu_port_wait=r["cpu_port_wait"], accel_port_wait=r["accel_port_wait"],
				both_ports_complete=r["both_ports_complete"])
			layer.update(zip(PHASES, r["conv_phase_cycles"]))
			for port in PORTS:
				layer.update({f"{port}_{k}": v for k, v in r[port].items()})
			layers.append(layer)

with (BENCH / "layers.csv").open("w", newline="") as f:
	writer = csv.DictWriter(f, fieldnames=layers[0].keys(), lineterminator="\n")
	writer.writeheader()
	writer.writerows(layers)
(BENCH / "whole.json").write_text(json.dumps({"inference": whole, "decode_cycles": post}, indent=2) + "\n")

lines = [
	"# 独立内存与完成通知实验报告", "",
	"## 实验设置", "",
	"CPU 程序和工作数据与加速器张量位于独立内存。跨域张量由搬运器显式复制，卷积、池化和搬运完成后以电平 IRQ 唤醒 PicoRV32。"
	"图解释器按依赖顺序提交任务。测试同一张 dog.jpg、160×160 INT8 输入，M 保留软件物化路径，F 启用已有融合。"
	"a/c 表示加速器与 CPU 内存的附加随机等待上限，两条端口各用固定种子。"
	"整网区间包含图执行所需的搬运，解码/NMS 单独计时。逐层校验的回读、哈希、打印和镜像装载在推理区间之外。", "",
	f"16 组整网运行通过逐层检查，共 {len(layers)} 条算子记录。各运行及 M/F 图的检测框逐字节一致，并通过独立 NumPy 对照。"
	" [原始日志与逐层数据](../results/benchmarks)", "",
	"## 整网、解码与搬运", "",
	"| 模型 | 图 | a/c | 等待 | 整网周期 | 解码/NMS 周期 | 卷积和池化 DMA 字节 | 跨域有效载荷 B |",
	"|---|---|---|---|---:|---:|---:|---:|",
]
for model in MODELS:
	for mode, a, c, wait in MATRIX:
		name = f"{model}_{mode}-a{a}-c{c}-{wait}"
		r = whole[name]
		dma = r["dma"]["read_bytes"] + r["dma"]["write_bytes"]
		lines.append(f"| {model} | {mode} | {a}/{c} | {wait} | {r['cycles']:,} | {post[name]:,} | {dma:,} | {transferred(r):,} |")

lines += [
	"", "有效载荷按两侧写入字节求和，每个复制字节计一次。原始日志分别给出源端读和目的端写。"
	"不足四字节的尾部读一个完整字并按字节选通写回。", "",
	"## IRQ 与轮询的同版本对照", "",
	"| F 图 | a/c | 轮询周期 | IRQ 周期 | 状态读，轮询 → IRQ | IRQ 休眠占整网 | CPU 取指读，轮询 → IRQ | 双口同拍完成，轮询 → IRQ |",
	"|---|---|---:|---:|---:|---:|---:|---:|",
]
for model in MODELS:
	for a in (0, 3):
		p, i = (whole[f"{model}_F-a{a}-c0-{wait}"] for wait in ("poll", "irq"))
		assert p["dma"] == i["dma"] and transferred(p) == transferred(i)
		assert i["both_ports_complete"] > 0, model
		lines.append(f"| {model} | {a}/0 | {p['cycles']:,} | {i['cycles']:,} | "
			f"{p['mmio_status_reads']:,} → {i['mmio_status_reads']:,} | {pct(i['waitirq'], i['cycles'])} | "
			f"{p['cpu_instr']['reads']:,} → {i['cpu_instr']['reads']:,} | "
			f"{p['both_ports_complete']:,} → {i['both_ports_complete']:,} |")
lines += [
	"", "两种通知方式的整网延迟接近。CPU 休眠把重复状态读降为每次任务一次。指令缓存已吸收大部分轮询取指，"
	"因此外部取指变化远小于状态读变化。休眠周期说明 CPU 等待期间暂停执行，实际功耗需板级测量。", "",
	"## 与共享内存版本对照", "",
	"| F 图 | 等待设置 | 共享内存周期 | 独立内存周期 | 周期差及变化比例 |",
	"|---|---|---:|---:|---:|",
]
for model in MODELS:
	for a in (0, 3):
		b = load_log(RESULTS / "history" / "shared_9248402" / f"{model}_F-d{a}.log")[65534]["cycles"]
		i = whole[f"{model}_F-a{a}-c0-irq"]["cycles"]
		lines.append(f"| {model} | {a} | {b:,} | {i:,} | {i-b:+,} ({(i / b - 1):+.3%}) |")
lines += [
	"", "共享基线取自 9248402 的同模型记录。等待 0 给出最直接的结构对照。等待 3 时，旧版对共享请求插入等待，"
	"新版对加速器口插入等待且 CPU 口为 0。双口同时加等待见上表 3/3 行。YOLOv4-tiny 的软件算子需要跨域搬运，"
	"拆分后整网周期略有增加。 [共享基线日志](../results/history/shared_9248402)", "",
	"## 周期组成", "",
	"| F 图 IRQ | a/c | 卷积忙 | 池化忙 | 搬运忙 | 三设备空闲 | LOAD | GATHER | PARTIAL | PARAM | OUTPUT | CONTROL |",
	"|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
]
for model in MODELS:
	for a, c in ((0, 0), (3, 0), (3, 3), (15, 0)):
		r = whole[f"{model}_F-a{a}-c{c}-irq"]
		devices = [device_cycles(r, i) for i in range(3)] + [r["busy_mask_cycles"][0]]
		shares = [pct(n, r["cycles"]) for n in devices]
		phases = [pct(n, devices[0]) for n in r["conv_phase_cycles"]]
		lines.append(f"| {model} | {a}/{c} | " + " | ".join(shares + phases) + " |")
lines += [
	"", "设备忙的分母是整网周期，六个卷积阶段的分母是卷积忙周期。三设备空闲包含 CPU 软件算子、提交与唤醒开销。"
	"设备并行时各设备忙可重叠，原始 busy_mask_cycles 按组合记录。预取等待属于 CONTROL，CPU 休眠与设备忙重叠。", "",
	"### delay=0 的最长五个逐层区间", "",
	"| F 图 | 层 | 算子 | 周期 | 占整网 | 卷积忙周期 | 搬运忙周期 |",
	"|---|---:|---|---:|---:|---:|---:|",
]
for model in MODELS:
	name = f"{model}_F-a0-c0-irq"
	top = sorted((r for r in layers if r["case"] == name), key=lambda r: -r["cycles"])[:5]
	for r in top:
		lines.append(f"| {model} | {r['layer']} | {r['operator']} | {r['cycles']:,} | "
			f"{pct(r['cycles'], whole[name]['cycles'])} | {r['conv_busy']:,} | {r['copy_busy']:,} |")
lines += [
	"", "## 验证方法与复现", "",
	"RTL 顶层暴露两条独立 32 位端口，测试平台分别保存字节数组、请求和背压状态。"
	"定向测试覆盖跨域链路、尾字节、错误 IRQ 与复位。独立测试包括 158 组卷积（等待 0/3/15）、12 组压力用例、124 组有效池化和 9 组非法池化、2,048 个转换样本、取指缓存与仲裁。结构综合检查 30,208 B 卷积 scratch 和搬运器。"
	"本报告记录 RTL 仿真周期与结构级容量，尚无板级频率及功耗结果。 [验证日志](../results/tests) · [结构结果](../results/structure)", "",
	"~~~bash", "bash scripts/run_all.sh quick", "bash scripts/test_ablation.sh",
	"for model in yolov3-tiny yolov4-tiny; do",
	"    for mode in M F; do",
	'        OPENBLAS_NUM_THREADS=2 python3 scripts/export_model.py --model "$model" --mode "$mode"',
	"    done", "done", "python3 scripts/benchmark_memory.py --jobs 4", "python3 scripts/report_memory.py", "~~~", "",
	"权重按项目 README 获取。逐层数据还包含各内存端口事务和字节、背压、MAC 和预取等待。"
	" [逐层 CSV](../results/benchmarks/layers.csv) · [整网计数 JSON](../results/benchmarks/whole.json)",
]
(ROOT / "docs/split-memory-report.md").write_text("\n".join(lines) + "\n")
print(f"Verified {len(whole)} runs with {len(layers)} operator rows")
