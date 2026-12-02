# 系统接线：CPU、MMIO、DMA 与主存

本页以 [det_soc_top.sv](../rtl/det_soc_top.sv) 为准。字段、地址和状态码见 [接口规范](interfaces.md)。下面的框图只画请求方向，应答沿选中的原路径返回。

```mermaid
flowchart LR
    C["PicoRV32"] --> IC["取指缓存：命中直接返回"]
    IC -->|未命中、数据、MMIO| D{"CPU 地址译码"}
    D -->|0x100001xx| R1["卷积 CSR"]
    D -->|0x100002xx| R2["池化 CSR"]
    D -->|其他请求| A["三路轮询仲裁"]
    CV["卷积 DMA"] --> A
    P["池化 DMA"] --> A
    A --> M["mem_*：测试平台主存"]
```

## 沿一次卷积任务读接线

1. 固件先在数据区写好描述符，再通过 MMIO 写 DESC_ADDR、CTRL。地址译码将其送到卷积 CSR。
2. 卷积 DMA 从数据区读取描述符和张量，经三路轮询仲裁访问外部主存。主存等待期间保持当前请求和载荷，完成拍才推进地址。
3. 卷积写完输出，STATUS 报告完成，CPU 轮询返回并执行下一条图记录。池化任务经池化 CSR 提交，池化 DMA 接入同一个主存仲裁器。
4. CPU 取指命中从 I-cache 返回，未命中才发出总线请求。`cpu_instr` 只用于缓存判断和顶层访存统计。

## 取指命中与共享总线

`ci` 是PicoRV32的 `mem_instr` 输出，表示CPU当前请求是取指。它在顶层有两个用途：

1. `instruction_cache.cpu_instr(ci)`：与地址、写选通一起判断请求能否命中取指缓存。
2. `assign mem_instr = mem_grant[0] && ci`：标记当前外部请求是否为 CPU 取指，主存仲裁按请求有效位分配端口。

取指未命中时，CPU 的请求进入主存仲裁。仲裁选中 CPU 后，顶层用 `ci` 标记该请求。

缓存使用以下组合关系（`rtl/instruction_cache.sv`）：

```systemverilog
bus_valid = cpu_valid && !hit && !rst;
cpu_ready = !rst && (hit || bus_ready);
cpu_rdata = hit ? words[index] : bus_rdata;
```

- 命中：缓存直接给CPU返回指令并完成握手，`cbv=0`，不发起这一次外部读。
- 未命中：`cbv=cv`，请求到总线，收到返回数据后交给CPU并填入缓存。
- CPU 数据读写、MMIO 和不可缓存的取指经同一个缓存总线出口进入 CPU 地址译码。
- 地址 `ca`、写数据 `cw` 和写选通 `cs` 由 CPU 直接送到 CSR 端口和主存仲裁器。I-cache 通过 `cbv` 门控请求，并通过 `cr/cd` 给 CPU 返回命中或总线应答。

缓存容量为256个32位字，共1KiB数据；只缓存64KiB程序窗口内、对齐的指令读取。CPU写程序窗口会使对应缓存行失效。每次miss只填一个32位字，没有突发cache-line refill。

`ENABLE_ICACHE=0` 时直接 `cbv=cv, cr=cbr, cd=cbd`。CPU/缓存图按默认启用配置绘制。

### CPU＋缓存组合的对外接口

| 方向（相对组合） | 名称 | 位宽 | 连接位置 |
|---|---|---:|---|
| 输入 | clk、rst | 各1 | 全局时钟复位；CPU的resetn=!rst |
| 输入 | cbr、cbd | 1、32 | 按地址选择 CSR 或主存应答 |
| 输出 | cbv | 1 | CPU 地址译码后的 CSR 或 arb.m_valid[0] |
| 输出 | ca、cw、cs | 32、32、4 | CSR 及主存仲裁器第 0 路载荷 |
| 输出 | ci | 1 | 顶层外部取指标记逻辑 |
| 输出 | trap | 1 | 顶层trap输出 |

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

SoC 保留两个引擎各自的 CSR 地址窗口和 DMA 仲裁端点。

## SoC 顶层端口

相对 `det_soc_top`，共11个命名端口：4个输入、7个输出。没有外部CSR端口，CPU在SoC内部发起CSR访问。

| 方向 | 信号 | 位宽 | 用途 |
|---|---|---:|---|
| 输入 | clk | 1 | 时钟 |
| 输入 | rst | 1 | 高有效同步复位 |
| 输入 | mem_ready | 1 | 本次外部请求已完成 |
| 输入 | mem_rdata | 32 | 外部读返回数据 |
| 输出 | trap | 1 | CPU陷阱标记 |
| 输出 | mem_valid | 1 | 外部请求有效 |
| 输出 | mem_addr | 32 | 字节地址 |
| 输出 | mem_wdata | 32 | 写数据 |
| 输出 | mem_wstrb | 4 | 每个bit控制一个字节写入；0000表示读 |
| 输出 | mem_dma | 1 | 外部有效请求是否来自卷积/池化DMA的统计标记 |
| 输出 | mem_instr | 1 | 外部有效请求是否为CPU取指的统计标记 |

`mem_dma` 和 `mem_instr` 来自当前 grant，随有效请求保持稳定。测试平台在 `mem_valid && mem_ready` 的完成拍用这两个信号分类统计。

## 请求选路和应答

CPU 地址 `0x100001xx` 和 `0x100002xx` 分别路由到卷积和池化 CSR。CPU 的其余总线请求、卷积 DMA、池化 DMA 分别占据 `native_arbiter` 的第 0、1、2 路。CSR 访问可与 DMA 主存事务同拍完成。

仲裁器从最近完成方的下一路开始按 CPU → 卷积 → 池化的顺序扫描，跳过空闲端口。未完成事务保留 grant 和载荷，直到主存应答。完成拍只向被授予的端口返回 ready。主存读数据广播给三路，只有获得 ready 的请求方消费数据。CPU 的本地 CSR 访问按地址返回对应的 CSR 读数据和 ready。

### 协议与主存模型

这是一次一笔在途请求的native valid/ready协议：valid持续有效，地址/写数据/strobe在等待期间稳定，**valid && ready表示这笔操作完成**。读时wstrb=0000；写时bit0对应wdata[7:0]，bit3对应wdata[31:24]。所有操作共享32位数据线，读和写没有独立并行通道。

当前RTL里没有DDR控制器、AXI总线或实际主存RAM实例。主存由仿真环境提供：

| 文件 | 代码位置/内容 |
|---|---|
| `tb/soc.cpp` | tick中检测t.mem_valid，插入随机等待，检查addr/wdata/wstrb稳定；完成时驱动t.mem_ready及t.mem_rdata，写入调用mem.write |
| `tb/memory.hpp` | Memory::code为64KiB、data为64MiB；at做地址映射，read按小端组合4字节，write按4位strobe逐字节更新 |

程序窗口为 `[0x00000000,0x00010000)`，数据窗口为 `[0x01000000,0x05000000)`。`0x20000000/04/08`由testbench处理打印、退出和ROI统计标记，不能误画成主存RAM容量的一部分。实际接FPGA/芯片时，需要在mem_*外侧加主存控制器/协议适配及对应的物理存储。
