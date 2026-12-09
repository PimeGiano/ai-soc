# 多尺度特征融合与卷积协同加速 SoC

真实PicoRV32运行裸机C，通过可配置INT8卷积加速器执行YOLOv3-tiny / YOLOv4-tiny。核心设计将“2×最近邻上采样 → 通道拼接 → 卷积”改成双源取数、输入尺度转换与片上散写，省去完整上采样和拼接张量的主存物化。硬件按描述符运行，同一RTL用于两个模型。CPU 与加速器各有独立内存端口，跨域张量显式搬运，完成事件唤醒 PicoRV32。当前还包含四路分bank、X/W 独立双槽预取、跨空间 tile 权重复用、卷积输出池化、1 KiB 指令缓存和独立 2×2 池化引擎。

## 文档

从 [文档导航](docs/README.md) 进入。初次阅读可以先看 [设计与数据流](docs/design.md)，随后用 [学习指南](docs/learning-guide.md) 从小算例走到完整模型。

## 运行

```bash
git clone https://github.com/PimeGiano/ai-soc.git
cd ai-soc
```

full会分别测子图和整网，包含多次完整仿真，需要数分钟到数十分钟；quick不下载模型。首次full若缺权重，按data/sources.json下载并校验。accuracy首次下载官方标注及600张图片，需要网络。新机器先按下述步骤安装依赖。脚本从任意目录可执行。

Ubuntu / Debian依赖示例：

```bash
sudo apt-get update
sudo apt-get install -y git verilator yosys g++ make gcc-riscv64-unknown-elf binutils-riscv64-unknown-elf python3-venv
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-detection.txt
bash scripts/run_all.sh quick
```

需要Verilator 5.x、支持RV32IM/ilp32的裸机工具链及其libgcc。Python依赖必须在运行脚本时的`python3`环境中可用。项目不依赖开发者本机的tools目录；工具可从PATH使用，也可通过AI_CHIP_ENV指定工具环境文件。仓库不包含预训练权重、COCO图像、工具链或build产物，full/accuracy会按需获取资源。

运行模式：

```bash
bash scripts/run_all.sh quick      # RTL单元、真实CPU小图、异常/等待/复位、结构综合
bash scripts/run_all.sh full       # 两模型M/F完整CPU+RTL推理，逐层比较、解码NMS、性能对照
bash scripts/run_all.sh accuracy   # 100张独立校准+500张COCO评价，官方COCOeval，主机执行
```

单独运行：

```bash
bash scripts/run_model.sh yolov3-tiny F 0 0  # 模型、M/F/B0、额外等待上限、ROI模式
bash scripts/run_model.sh yolov4-tiny M 0 1  # 整网
bash scripts/run_model.sh yolov4-tiny F 0 2  # 逐算子
```

B0是已实现的纯CPU卷积路径，完整模型仿真很慢；quick验证小图CPU基线，默认full重点对照相同阵列的M/F。

## 实验与证据

- [性能与消融](docs/performance.md) 给出跨 tile 权重复用、卷积输出池化和拼接池化的消融与计数口径。
- [实现与复现](docs/implementation.md) 列出源码入口、验证范围与复跑命令。
- [系统接线](docs/interface-guide.md) 和 [接口规范](docs/interfaces.md) 记录 RTL 连接、寄存器和描述符。
- [独立内存与完成通知实验报告](docs/split-memory-report.md) 给出整网对照、周期构成和逐层 CSV。
- [已有日志汇总](results/summary.md) 对应目录中保存的测试和模型结果。

M 图由 CPU 物化上采样和拼接，再提交普通卷积。F 图用双源融合取数供同一卷积引擎，并可消除匹配的池化前拼接。YOLOv4-tiny F 的新规则命中三处；160×160 INT8、delay=0 的同版本消融中，整网推理从 64,782,206 降至 56,466,917 周期。解码/NMS 在真实 CPU 仿真中执行，周期单列。

演示为160×160、batch1；默认dog.jpg量化标记demo-only，独立COCO精度实验另用100张train校准/500张val评价。主机精度与RTL集成样本范围明确区分。图像预处理在主机执行，无摄像头、FPGA、实际FPS或功耗测量。资源报告为保留memory cell的RTL结构统计，不是门级面积/时序。

## 项目结构

项目按职责直接使用 `rtl/`、`firmware/`、`tb/`、`scripts/`、`spec/`、`data/`、`results/`、`docs/`。卷积和池化引擎位于 `rtl/det_accelerator/`，由同名顶层接入 SoC。spec生成C/SV常量。卷积 scratch 默认为 29.5 KiB。X 每槽 8 KiB，W 每槽 2,304 B，各有两个槽，每槽四个 bank。P 为两个 4 KiB 分区，O 为 1 KiB。1KiB指令缓存另有192B标签和32B有效位，不计入卷积scratch。双缓冲自动启用；旧FLAGS.bit1仍为保留位并拒绝。

旧GEMM/MNIST代码、报告、数据和设计归档已删除。当前源码、框图、接口与脚本统一围绕目标检测主线。

协作方式见[贡献说明](CONTRIBUTING.md)：public允许公开clone；直接push需要写权限，其他贡献者通过fork和PR参与。

性能优化的设计、计数口径与前后测量见 [性能记录](docs/performance.md)。
