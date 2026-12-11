# AI SoC 多帧目标检测

本项目用 PicoRV32 和专用加速器运行 YOLOv3-tiny、YOLOv4-tiny，输入照片后输出带目标边界框、类别和置信度的图像。支持连续多帧检测。

## 配置运行环境

在 Ubuntu 或 Debian 中进入项目目录，安装 Verilator 5.x、RISC-V 裸机工具链及 Python 依赖。

~~~bash
sudo apt-get install -y verilator g++ make gcc-riscv64-unknown-elf binutils-riscv64-unknown-elf fonts-dejavu-core python3-venv
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-detection.txt
~~~

## 验收运行

~~~bash
OPENBLAS_NUM_THREADS=2 python3 scripts/detect_frames.py --model yolov3-tiny --frames 4
~~~

首次运行会获取并校验模型权重。默认检测 4 张不同的照片，命令结束后会打印本次目录 `results/demos/<时间>`，其中包含带框、类别和置信度的结果图，以及周期、吞吐统计和执行时序图。将模型参数换成 `yolov4-tiny` 可运行另一模型。
