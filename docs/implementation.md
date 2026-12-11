# 实现与复现

## 源码入口

| 要追踪的行为 | 首读文件 | 接下来 |
|---|---|---|
| 模型变成可执行镜像 | [export_model.py](../scripts/export_model.py) | [model.py](../scripts/model.py) 导入模型，[memory.py](../scripts/memory.py) 分配地址，[reference.py](../scripts/reference.py) 计算独立参考 |
| 裸机启动并解释静态图 | [start.S](../firmware/start.S)、[main.c](../firmware/main.c) | [link.ld](../firmware/link.ld) 对应程序/栈布局，[driver.c](../firmware/driver.c) 提交任务，[postprocess.c](../firmware/postprocess.c) 解码和 NMS |
| 独立内存、跨域搬运与完成事件 | [det_soc_top.sv](../rtl/det_soc_top.sv) | [tensor_transfer.sv](../rtl/tensor_transfer.sv)、[native_arbiter.sv](../rtl/native_arbiter.sv) · [系统接线](interface-guide.md) |
| 普通或双源卷积 | [det_conv_scheduler.sv](../rtl/det_accelerator/det_conv_scheduler.sv) | [描述符校验](../rtl/det_accelerator/det_conv_descriptor.sv)、[分 bank 取数](../rtl/det_accelerator/det_conv_tile_buffer.sv)、[后台预取](../rtl/det_accelerator/tile_prefetch.sv) |
| 乘加与量化 | [det_conv_datapath.sv](../rtl/det_accelerator/det_conv_datapath.sv) | [conv_core.sv](../rtl/det_accelerator/conv_core.sv)、[requant.sv](../rtl/det_accelerator/requant.sv) |
| 普通或分段写回池化 | [pool_accelerator.sv](../rtl/det_accelerator/pool_accelerator.sv) | [池化接口](interfaces.md#22池化引擎)、[融合消融](performance.md#11-论文方法实验消除拼接到最大池化的中间张量) |
| 验证与计时 | [soc.cpp](../tb/soc.cpp)、[memory.hpp](../tb/memory.hpp) | [卷积计数](../rtl/det_accelerator/det_conv_counters.sv)、[结果汇总脚本](../scripts/summarize.py) |

## 快速验证

按[项目入口](../README.md#运行)安装 Verilator 5.x、支持 RV32IM/ilp32 的裸机工具链、Yosys 及 Python 依赖。以下命令从项目根目录运行。

```bash
bash scripts/run_all.sh quick
```

该模式运行缓存、独立池化、转换器、卷积、压力用例、轮询仲裁、张量搬运、真实 CPU 小图、融合探针和结构综合，无需下载模型权重。跨域小图覆盖卷积 → CPU 切片 → 硬件池化，分别验证 IRQ 和轮询路径。搬运器定向测试覆盖反向读写、字节尾、无效配置和复位。日志见 [验证目录](../results/tests)。

## 完整模型与消融

```bash
bash scripts/run_all.sh full
bash scripts/run_model.sh yolov4-tiny F 0 1
bash scripts/run_model.sh yolov4-tiny F 0 2
```

`full` 会获取缺失权重、生成两模型的 M/F 图、测子图和整网并校验检测框；可能需要数分钟至数十分钟。单模型命令的参数依次是模型、模式、附加访存等待上限、ROI 模式。模式 0 观察颈部融合子图，1 测整网，2 记录逐算子区间，3 同时记录整网和逐算子。解码/NMS 单列。图像预处理、参考检查与打印在推理 ROI 外。

`--disable-pool-fusion` 用于仅改变新增的拼接池化规则，仍保留 F 的颈部融合。开关共用输出目录，保存关闭组的日志和清单后再跑开启组。命令与可核对的对照数值见 [拼接池化实验](performance.md#11-论文方法实验消除拼接到最大池化的中间张量)。

`ENABLE_TILE_PAIR=0` 构建单空间 tile 调度。导出时加 `--disable-conv-pool` 保留独立的 Conv 和 Pool 操作。组合这两个开关可以独立测量权重复用和输出端融合。 [RTL 优化对照](performance.md#13-空间权重复用与卷积输出池化)

## 如何读取验证证据

| 证据 | 回答的问题 |
|---|---|
| 小图逐字节对拍，覆盖等待和复位 | 算术、协议、边界和异常是否符合定义 |
| 逐层 FNV 哈希、测试平台逐字节比较、CPU 输出框对独立 NumPy | 模型调度及整数层结果是否正确，解码输出是否在容差内 |
| 单图演示 | 目标机完整执行可以得到检测框；演示量化清单标记 `calibration_demo_only=true` |
| 独立主机精度评估 | 100 张 COCO train2017 校准、500 张 val2017 评价；同一 160 输入前处理下比较 FP32 与 INT8 |
| Yosys 存储和端口检查 | 29.5 KiB 卷积 scratch、单读/单写 bank、池化没有新增 scratch；板级频率和功耗需另测 |

精度流程用 `bash scripts/run_all.sh accuracy`，首次需要下载图像和标注。精度阈值为 0.001，单图演示阈值为 0.25。生成的 [结果汇总](../results/summary.md) 对应已有日志；较新的单项实验以 [性能记录](performance.md) 的独立对照为准。仿真墙钟衡量仿真器耗时，目标机性能用 ROI 周期与完成的总线字节描述。


## 独立内存实验

[独立内存与完成通知报告](split-memory-report.md) 包含 16 次整网对照、逐层 CSV、各设备及卷积各阶段周期占比和复现命令。仿真位置参数可对 CPU 内存独立加等待，末位 `irq|poll` 可切换同硬件等待机制。结果目录划分见 [results](../results/README.md)。

## 多帧推理

教师验收命令见项目 README。完整串行/流水线矩阵由 `bash scripts/benchmark_pipeline.sh` 复现。它使用同一批图像和量化参数，为两种模型分别运行零等待和双口随机等待，核对检测头与最终框，并输出原始日志、逐帧数据和可视化。正式路径计入输入上传、图内跨域张量复制和检测头回读。检测头检查是宿主仿真功能，通过 `--verify-heads` 选择。

验收默认使用 Darknet 示例 `dog.jpg` 与 COCO val2017 的图像 285、15497 和 23272。基准复现脚本使用 `--benchmark-inputs` 保留既有报告的输入顺序，以便逐项核对历史周期和槽位复用结果。
