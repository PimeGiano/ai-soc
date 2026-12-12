# AI SoC 文档

本项目在 Verilator 中运行 PicoRV32 裸机固件，卷积和池化使用独立于 CPU 的张量内存，并以 IRQ 通知任务完成，执行两个 160×160 INT8 目标检测模型。图融合消除了检测颈部的上采样拼接张量、YOLOv4-tiny 池化前的部分拼接张量，以及 YOLOv3-tiny 部分 Conv → MaxPool 的卷积中间张量。卷积调度还支持相邻空间 tile 共享 W。

| 想了解的问题 | 从这里开始 |
|---|---|
| 一张图片怎样经过主机、SoC 和测试平台？ | [设计与数据流](design.md) |
| 怎样跑起来，应该看哪些日志？ | [实现与复现](implementation.md) |
| CPU 的取指、MMIO 和两个 DMA 怎样接到主存？ | [系统接线](interface-guide.md) |
| 驱动应怎样填寄存器、描述符和图记录？ | [接口规范](interfaces.md) |
| 跨帧流水线吞吐与单帧延迟如何变化？ | [跨帧流水线实验](pipeline-report.md) |
| 内存拆分与完成通知如何测量？ | [独立内存与完成通知实验报告](split-memory-report.md) |
| 哪些优化已经测过，周期和字节怎么读？ | [性能与消融](performance.md) |
| 逐项关闭优化会怎样，精度差距来自哪里？ | [优化消融与检测精度实验](ablation-accuracy-report.md) |
| 想从小算例入手，逐步读到完整模型？ | [学习指南](learning-guide.md) |

首次接手可以先看数据流，再运行 [quick 验证](implementation.md#快速验证)，随后沿 [固件与硬件边界](interface-guide.md#沿一次卷积任务读接线) 跟踪一层。演示、主机精度评价和结构综合的证据范围见 [验证说明](implementation.md#如何读取验证证据)。
