# 系统接线、独立内存与完成通知

```mermaid
flowchart LR
    C["PicoRV32"] --> IC["取指缓存"]
    IC --> D{"CPU 地址译码"}
    D -->|"本地内存请求"| A["CPU 口 2 路轮询"]
    A --> CM["CPU 内存"]
    D -->|"配置"| CV["卷积引擎"]
    D -->|"配置"| P["池化引擎"]
    D -->|"配置"| T["张量搬运器"]
    CV --> B["加速器口 3 路轮询"]
    P --> B
    T --> A
    T --> B
    B --> AM["加速器内存"]
    CV -. "完成 / 错误 IRQ3" .-> C
    P -. "完成 / 错误 IRQ4" .-> C
    T -. "完成 / 错误 IRQ5" .-> C
```

`det_soc_top` 有两组独立的原生 32 位内存接口。CPU 普通读写只进入 CPU 口，卷积与池化 DMA 只进入加速器口。相同的数值地址在两侧指向不同存储。张量搬运器通过一字暂存寄存器，在一个端口读，在另一个端口写，显式完成跨域复制。 [SoC RTL](../rtl/det_soc_top.sv) · [搬运器 RTL](../rtl/tensor_transfer.sv)

## 仲裁和完成通知

- CPU 内存口只在 CPU 和搬运器之间轮询。取指缓存命中在 CPU 侧完成。普通数据访问由 CPU 口服务，卷积 DMA 无法占用此端口。
- 加速器内存口在卷积、池化和搬运器之间轮询。两个仲裁器各自锁定等待中的事务。内存外设可在同一拍分别完成两条请求。
- 三个 CSR 窗口由 CPU 地址优先译码，本地返回 ready 和数据。卷积描述符、权重和张量由加速器端口取读。HAL 支持独立提交和完成确认，确认时读一次状态并 W1C 清除。事件保持到软件确认，因此即刻完成或即刻报错也可以唤醒。 [CSR 和内存映射](interfaces.md)

PicoRV32 的向量入口保持屏蔽，`waitirq` 直接观察 pending。因此默认驱动能睡眠等待并在下一条指令继续执行。PicoRV32 内建计时器负责超时事件。单帧诊断固件可同步等待。多帧固件分别启动设备，在 CPU 的短工作段之间读取完成事件位图；没有 CPU 工作时执行 waitirq。 [驱动](../firmware/driver.c)

## 跨域张量流

原始输入随镜像初始化。CPU 图表、检测头元数据、工作区与栈只由 CPU 使用，卷积描述符、权重和量化参数装入加速器侧。硬件算子之间的结果保留在加速器内存。多帧模式使用两套可变张量区，权重在两槽之间共享。CPU 软件算子先回读它需要的硬件输出，执行后把结果送到加速器内存供后续使用。多帧模式只回读检测头作为 CPU 解码所需的数据，回读计入推理。诊断路径可以另做逐层校验。B0 图全程在 CPU 侧执行。 [图解释器](../firmware/main.c) · [导出器](../scripts/export_model.py)

## 卷积引擎内部职责

[det_accelerator.sv](../rtl/det_accelerator/det_accelerator.sv) 实例化卷积调度器和池化引擎。卷积调度器通过组合控制信号调用下表模块。

| 模块 | 职责 |
|---|---|
| det_conv_descriptor | 主/融合描述符的地址、参数和容量检查 |
| det_conv_counters | 计数和卷积 CSR 读回 |
| det_conv_tile_buffer | X/W 两槽的物理地址、bank 冲突检测及操作数收集 |
| det_conv_datapath | 部分和与输出 SRAM、4×4 MAC、输出定点转换和可选的 2×2 MaxPool |
| tile_prefetch | 后台准备下一工作项的 X，按调度装载 W |
| fuse_requant | 前台融合输入转换及握手 |

前台和后台均把逻辑索引交给 `det_conv_tile_buffer`，由它生成 2 位 bank 编号和 bank 内字地址（X 为 9 位，W 为 8 位）。前台读写活动槽，后台写非活动槽。X 和 W 独立选槽，成对 tile 可以保持 W 槽不变。每槽 X 的四个 bank 合计 36 位读地址，W 合计 32 位，两者各返回 128 位读数据，收集后形成两个各 32 位的操作数向量。

P 使用 11 位地址和 32 位部分和，高位选择组内空间 tile。O 使用 8 位字地址，RESULT 根据输出模式直接写入量化结果或用同一地址读改写 2×2 窗口的最大值。WRITE_OUT 阶段复用该读端口，由调度器按目的地址和剩余通道数生成 DMA 字节选通。

融合输入请求的字段是：cfg_valid(1)、m0/m1(各31)、s0/s1(各6)、in_valid(1)、src_id(1)、in_data(8)、in_token(16，固定0)、out_ready(1)。应答是cfg_ready/in_ready/out_valid（各1）、out_data(8)；out_token(16)未接使用者。

预取配置字段是：start/consume/fused/load_weights（各1）；src/weight/src0/src1/width0/width1/channels0/channels1/order（各32）；multiplier0/1（各31）、shift0/1（各6）；height/width/cin/cout/kh/kw/tic/toc/x_ic/w_ic/oc/xh/xw/ytop/xtop（各32）。busy/done为各1位；读请求read_valid/read_addr为1/32，返回read_ready/read_data为1/32；写侧x_write/w_write/write_index/write_data/write_strobe为1/1/13/32/4。

### det_accelerator的全部外部端口

| 方向 | 名称 | 位宽 | 含义 |
|---|---|---:|---|
| 输入 | clk、rst | 各1 | 时钟、复位 |
| 输入 | reg_valid、reg_addr、reg_wdata、reg_wstrb | 1、8、32、4 | CSR请求 |
| 输出 | reg_ready、reg_rdata | 1、32 | CSR应答 |
| 输出 | dma_valid、dma_addr、dma_wdata、dma_wstrb | 1、32、32、4 | 主动访问主存的请求 |
| 输入 | dma_ready、dma_rdata | 1、32 | 卷积主存应答 |
| 输入 | pool_reg_valid | 1 | 池化 CSR 请求有效，共用 reg_addr、reg_wdata、reg_wstrb |
| 输出 | pool_reg_ready、pool_reg_rdata | 1、32 | 池化 CSR 应答 |
| 输出 | pool_dma_valid、pool_dma_addr、pool_dma_wdata、pool_dma_wstrb | 1、32、32、4 | 池化主存请求 |
| 输入 | pool_dma_ready、pool_dma_rdata | 1、32 | 池化主存应答 |

两个引擎分别输出 `busy` 和 `irq`，聚合后的 bit0 对应卷积、bit1 对应池化。

## 顶层端口和仿真

| 端口 | 位宽 | 含义 |
|---|---:|---|
| `clk/rst/trap` | 各 1 | 时钟、同步复位、CPU 异常 |
| `cpu_mem_valid/addr/wdata/wstrb` | 1/32/32/4 | CPU 内存口请求 |
| `cpu_mem_ready/rdata` | 1/32 | CPU 内存口完成与读数据 |
| `accel_mem_valid/addr/wdata/wstrb` | 1/32/32/4 | 加速器内存口请求 |
| `accel_mem_ready/rdata` | 1/32 | 加速器内存口完成与读数据 |
| `cpu_mem_instr/cpu_mem_copy` | 各 1 | CPU 端口当前请求分别为取指或搬运 |
| `accel_mem_grant` | 3 | 从低位起为卷积、池化、搬运器 |
| `job_busy/job_irq` | 各 3 | 从低位起为卷积、池化、搬运器 |

每口保持一个在途事务，`valid && ready` 上升沿完成，背压时保持载荷。CPU 侧模型提供 64 KiB 程序区和 64 MiB 数据区，加速器侧独立建模 64 MiB 数据区。测试平台分别设置随机等待上限，并对两口独立检查请求稳定性。板级集成需为这两组接口分别提供存储控制器。 [测试平台](../tb/soc.cpp) · [实验报告](split-memory-report.md)
