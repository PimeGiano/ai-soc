# 已实现融合检测接口 v2.1

本文件描述实际RTL，取代原v0.2草案的内部端口设想。所有地址/字段的唯一机器可读来源是 [registers.json](../spec/registers.json)，由scripts/gen_spec.py生成C/SV常量。实际实现差异和复现边界见 [implementation.md](implementation.md)。

## 按功能定位

| 场景 | 此页入口 |
|---|---|
| 查地址空间、传输宽度和完成规则 | [原生总线](#1-全局与i1i2i3) |
| CPU 提交普通或融合卷积任务 | [卷积 CSR](#2-i2csr相对0x10000100)、[描述符](#3-i8主描述符与融合子描述符) |
| 查调度器内部和重定标握手 | [内部边界](#4-i4i5i6i7实际内部边界)、[输入转换器](#5-i9已实现输入转换器) |
| 解读固件执行图、ROI 和池化配置 | [图与 ROI](#6-固件图与系统roi)、[池化](#22池化引擎) |

## 1. 全局与I1/I2/I3

全局单时钟，rst 同步高有效。每个内存端口支持一笔在途事务。valid 发送方无需等待 ready，背压时保持载荷，valid 与 ready 同为 1 的上升沿完成事务。CPU 与加速器拥有独立存储响应。两个端口分别仲裁，CPU 口服务 CPU 与搬运器，加速器口服务卷积、池化与搬运器。复位取消未完成任务，已经提交的写入保留。驱动须根据图依赖防止读写同一张量发生重叠。

| 信号 | 位宽 | 方向 |
|---|---:|---|
| mem_valid / dma_valid / reg_valid | 1 | 主→从 |
| addr | 32 | 主→从，字节地址，传输字地址对齐 |
| wdata | 32 | 主→从 |
| wstrb | 4 | 主→从，0读，非0按字节写 |
| ready | 1 | 从→主，当前事务完成 |
| rdata | 32 | 从→主，读完成拍有效 |

I1 是 CPU 原生口，I2 是 CPU 地址译码后的 CSR，I3 是卷积和池化的加速器内存口。顶层两组内存口分别以 `cpu_mem_`、`accel_mem_` 为前缀。 [接线](interface-guide.md)

| 地址 | 内存域和用途 |
|---|---|
| 0x00000000～0x0000ffff | CPU 内存，代码与只读常量 |
| 0x01000000～0x01007fff | CPU 内存，固件全局/候选框工作区 |
| 0x01008000 | CPU 内存，64 字节图头 |
| 0x01010000～0x04efffff | 两侧相同数值地址的独立张量窗口 |
| 0x04f00000～0x04ffffff | CPU 栈保留区，栈顶 0x05000000 |
| 0x10000100～0x100001ff | 卷积 CSR |
| 0x10000200～0x100002ff | 池化 CSR |
| 0x10000300～0x100003ff | 张量搬运 CSR |
| 0x20000000 / 0x20000004 / 0x20000008 | CPU 仿真打印、退出码和 ROI 标记 |

卷积和池化 DMA 的数据范围是加速器侧的 `[0x01000000, 0x05000000)`。搬运器仅访问两侧共有的张量地址窗口，要求地址四字节对齐、长度为正数，检查扩位后的末端。镜像记录的地址 bit31 标注 CPU，bit30 标注加速器，加载时去掉标记。无标记的旧测试记录两侧均加载。

## 2. I2：CSR（相对0x10000100）

| 偏移 | 名称 | 语义 |
|---|---|---|
| 0x00 | CTRL | 写1启动，其余写拒绝 |
| 0x04 | STATUS | bit0 BUSY，bit1 DONE、bit2 ERROR、bit3 REJECT为sticky/W1C |
| 0x08 | DESC_ADDR | 空闲可写，16字节对齐 |
| 0x0c | ERROR_CODE | 2配置/容量，3对齐，4范围/输出重叠，5量化/累加溢出，6状态错误 |
| 0x10/14 | JOB_CYCLES_LO/HI | 64位BUSY周期 |
| 0x18/1c | COMPUTE_CYCLES_LO/HI | 64位MAC使能周期 |
| 0x20/24 | READ_WORDS_LO/HI | DMA完成读字数，包含描述符/参数 |
| 0x28/2c | WRITE_BYTES_LO/HI | DMA完成写字节数 |
| 0x30/34 | DMA_WAIT_LO/HI | valid未ready周期 |
| 0x3c | VERSION | 0x00020100（保留原接口；以下计数器为向后兼容扩展） |
| 0x40/44 | LOAD_CYCLES_LO/HI | X清零、源加载/转换/散写、权重加载 |
| 0x48/4c | GATHER_CYCLES_LO/HI | X/W并行取数及最后MAC排空 |
| 0x50/54 | PARTIAL_CYCLES_LO/HI | P读取、恢复、保存 |
| 0x58/5c | PARAM_CYCLES_LO/HI | 参数校验及微块量化参数读取 |
| 0x60/64 | OUTPUT_CYCLES_LO/HI | RESULT及DMA写回 |
| 0x68/6c | CONTROL_CYCLES_LO/HI | 其他控制与描述符阶段 |
| 0x70/74 | FAST_GATHER_LO/HI | 四路并行取数拍数 |
| 0x78/7c | SERIAL_GATHER_LO/HI | bank冲突时逐lane取数拍数 |
| 0x80/84 | PREFETCH_ACTIVE_LO/HI | 后台预取忙周期 |
| 0x88/8c | PREFETCH_MAC_LO/HI | 后台忙与core_step同时发生的周期 |
| 0x90/94 | PREFETCH_WAIT_LO/HI | 调度器等待下一 Cin 块或组内下一个空间 tile 预取就绪的周期 |


busy期间写配置/START及时应答、忽略且置REJECT；STATUS清状态仍可用。部分字/非对齐写拒绝；保留读0。空闲START锁存地址、清状态/计数，描述符地址非法不读总线；其他非法配置可能读取描述符/参数，但禁止输入/权重和输出访问。最终输出写完成后才DONE。忙时64位计数可能撕裂，正式读数在完成后进行。驱动有20亿cycle超时，仿真有独立watchdog。

## 3. I8：主描述符与融合子描述符

主描述符128B，32个little-endian uint32，字段顺序与spec.json一致。

| 字偏移 | 字段 | 约束 |
|---|---|---|
| 0..3 | SRC,WEIGHT,DST,QPARAM | 基址4字节对齐，融合时SRC=0 |
| 4..7 | H,W,CIN,COUT | H/W=1..160，通道=1..1024 |
| 8..11 | KH,KW,SH,SW | 方核1/3，等步长1/2，groups1、dilation1 |
| 12..15 | PT,PB,PL,PR | 四边padding各0/1 |
| 16..17 | HOUT,WOUT | 池化前的卷积输出尺寸，等于 floor((输入+两边padding−kernel)/stride)+1 |
| 18..21 | TH,TW,TIC,TOC | 空间1..16，通道4/8/16，满足单槽 X 8 KiB、W 2,304 B、P 4 KiB、O 1 KiB 的容量约束 |
| 22 | ACT | 0 linear、1 ReLU、2 leaky |
| 23 | FLAGS | bit0 必须为 1，bit2 启用双源输入融合，bit3 启用卷积输出 2×2、stride 2 最大池化，bit1 和其他位必须为 0 |
| 24 | FUSE_ADDR | 融合时指向16字节对齐64B子描述符，普通模式0 |
| 25..31 | RESERVED | 0 |

激活连续NHWC INT8，权重连续OHWI INT8。参数每输出通道5个字：signed32 bias、m_pos、s_pos、m_neg、s_neg。m≤0x7fffffff，s≤62；linear两组相同，ReLU负乘数0，leaky导出器将斜率包含在负支比例。64位乘移，半值远离零，饱和[-127,127]。输出bias前后都不在每个Cin块重复量化。最后bias加法检查INT32范围。

启用 bit3 时，TH 与 TW 必须为偶数，使各 tile 起点与池化窗口对齐。HOUT/WOUT 仍描述卷积输出，DST 存放连续 NHWC 的 `ceil(HOUT/2)×ceil(WOUT/2)×COUT` 个 INT8。归约在卷积定点量化后进行，右边和底边的缺失样本按 −127 处理。bit2 与 bit3 可以同时启用。

融合子描述符16字：

| 字偏移 | 字段 | 含义 |
|---|---|---|
| 0..3 | SRC0,H0,W0,C0 | 低分辨率源 |
| 4..7 | SRC1,H1,W1,C1 | 高分辨率源 |
| 8..9 | R0,R1 | 必须2/1 |
| 10..13 | M0,S0,M1,S1 | 两路输入转共同尺度，约束同上 |
| 14 | ORDER | 0低后高，1高后低 |
| 15 | RESERVED | 0 |

要求H0*2=H1=主H、W0*2=W1=主W、C0+C1=主CIN、各源通道>0。padding先判越界返回0；再按ORDER选通道源，低路坐标floor(y/2),floor(x/2)，高路恒等。一次Tic跨源边界时分别填充，共享同一个X bank；低路转换后散写到当前块交集内最多2×2位置。无完整虚拟张量主存地址，源/子描述符区间均受范围和重叠保护。

## 4. I4/I5/I6/I7：实际内部边界

I4 位于卷积引擎。X、W 各有两个独立切换的槽，每槽四个单读、字节选通写 bank。X bank 为 512×32 位，W bank 为 144×32 位。前台访问活动槽，后台填入下一份 X 和所需的 W。相邻空间 tile 复用同一 W 时只切换 X 槽。P 为 2048×INT32，按空间 tile 分成两份 4 KiB。O 为 256×32 位，融合输出模式在同一个 O 读写端口上归约量化结果。默认卷积 scratch 为 29.5 KiB。关闭 `ENABLE_TILE_PAIR` 时 P 为 1024×INT32，总计 25.5 KiB。

| conv_core端口（I5/I6） | 位宽 | 语义 |
|---|---:|---|
| clear | 1 | 首个Cin块开始微块时清16个累加器 |
| restore,index,restore_data | 1/4/32 | 计算前按index串行恢复，restore时不step |
| step,a_vector,b_vector | 1/32/32 | 每vector4个INT8，广播到4×4；step执行一个K位置 |
| index,result | 4/32 | 按index读出累加器，控制器串行保存P或量化 |

微块含4个空间位置×4个输出通道。P索引为`(m0+r)*TOC+n0+c`，只保存有效位置；后续Cin块先读P再restore，首块clear，最后块加bias并量化到O。输出排空逐字节，wstrb只选目标lane，全部ready后才任务完成。I7是requant模块的value signed32、multiplier31、shift6输入及signed8结果，为组合算术接口，不是草案中的流式输出总线。

## 5. I9：已实现输入转换器

| 端口 | 位宽 | 语义 |
|---|---:|---|
| cfg_valid/ready,m0,m1,s0,s1 | 1/1/31/31/6/6 | 输出为空时配置两支参数 |
| in_valid/ready,src_id,in_data,in_token | 1/1/1/8/16 | 输入样本；signed8，tag透明传递 |
| out_valid/ready,out_data,out_token | 1/1/8/16 | 转换结果，阻塞时保持 |

一项弹性输出寄存器，复位丢弃在途输出并使配置无效。控制器一次仅发一个样本，token固定0；收到转换结果并完成全部散写后才推进源坐标。输入/输出转换是独立物理模块，无共享乘法器仲裁假设。单位测试覆盖2048个极值/移位/负值样本和随机背压、复位。

## 6. 固件图与系统ROI

图头 16 字位于 0x01008000，依次包含 magic=0x44455431、nops、ops_addr、mode（2 为纯 CPU 卷积）、nheads、heads_addr、boxes_addr、profile，wait_mode（0 为 IRQ，1 为轮询对照），其余为 0。24 字操作记录包含来源/目标、形状、参数、描述符、预期哈希/字节数、层号和 ROI 边界。type1 是卷积，2 是池化，3 是转换拼接，4 是通道切片，5 是上采样，6 是按分支复用池化引擎的融合拼接池化。

type6 通过 src0/src1 指向两路已有张量，用 H/W/C0/C1 描述它们的共同空间形状与各自通道数，用 M0/S0、M1/S1 将两路转换到共同输出尺度。固件提交两次池化，使用相同 stride 和目标像素步幅 C0+C1，写入基址分别为 DST 和 DST+C0。完成两个任务后，下游读取完整的 NHWC 池化输出。

16字检测头记录布局见export_model.py；输出为count uint32后接最多100个24字节Box（5个float32坐标/score，uint32类别）。CPU解码与NumPy按3e-4容差比较，NaN不接受。

ROI 写 0x20000008，bit31 置 1 开始，清 0 结束，低 16 位为 ID。profile=0 测融合子图，profile=1 测整网（65534），profile=2 用 4096 加操作索引逐算子测量，profile=3 在整网区间内同时测逐算子。解码/NMS 用 65533，逐层校验和打印在计时之外。日志分别记录 CPU 数据/取指、卷积 DMA、池化 DMA、搬运器两侧事务、背压、休眠、设备忙组合及卷积阶段。

阶段计数器在START/复位清零，BUSY时每拍恰好增加一组，完成后六组之和等于JOB_CYCLES。READ_DISPATCH/READ_BUS归入read_return对应的阶段，包含总线等待。COMPUTE_CYCLES单独统计实际core_step；因MAC与GATHER重叠，不能再与六组相加。WRITE_BYTES仍统计有效字节数，整字写一次增加4。

后台预取与前台阶段重叠，因此六组阶段计数仍按前台状态互斥归类，后台剩余时间在IC_NEXT记CONTROL；不能把PREFETCH_ACTIVE再与六组相加。READ_WORDS/DMA_WAIT计入前台与后台实际总线活动。FAST+SERIAL+排空拍数等于GATHER_CYCLES。

指令缓存只覆盖地址0x00000000～0x0000ffff中的取指读取，256个32位数据字、6位标签、有效位；普通数据读取与MMIO始终旁路。CPU对程序区的完成写入会失效对应行，复位清有效位。加速器DMA已被范围校验限制在数据区。

## 2×2池化引擎

基址0x10000200，由spec/registers.json生成POOL_BASE和POOL_REG_*；与卷积CSR窗口独立。两引擎同属 `det_accelerator`。池化 DMA、卷积 DMA 和搬运器共享加速器侧三路轮询，等待期间锁定请求。ROI将卷积与池化完成事务一起记为DMA。

| 偏移 | 名称 | 含义 |
|---|---|---|
| 0x00 / 0x04 | SRC / DST | 对齐的NHWC INT8输入/输出地址 |
| 0x08 / 0x0c / 0x10 | H / W / C | 1..160、1..160、1..1024 |
| 0x14 | STRIDE | 1或2；kernel固定2×2 |
| 0x18 | START | 写 1 启动连续 NHWC 池化，写 2 启动跨步幅写回与重定标，校验失败不发 DMA |
| 0x1c | STATUS | bit0 忙，bit1 完成、bit2 错误为 W1C，下次 START 同时重置状态 |
| 0x20 / 0x24 | CYCLES_LO/HI | 完成后读取64位忙周期 |
| 0x28 | DST_PITCH | START=2 的目标像素步幅，单位字节，C..1024 |
| 0x2c / 0x30 | Q_MULT / Q_SHIFT | START=2 的非负 31 位乘数与 0..62 右移位数 |
| 0x34 | CAPABILITIES | 只读，bit0 表示支持 START=2 |

源和目标基址须字对齐，位于数据区且区间互不重叠。START=2 校验的输出区间包含跨步幅空隙，跨度为 `(Hout×Wout−1)×DST_PITCH+C`。输出写只选本分支的 C 个字节。C 和输出步幅均为 4 的倍数时使用四通道打包，否则逐字节访问。输出高宽为 floor((H−1)/stride)+1 和 floor((W−1)/stride)+1。

普通任务以 −127 为比较初值。带非恒等重定标的任务以 −128 为初值，仅对有效样本取最大值，再用与卷积一致的舍入和饱和规则重定标。每个输出窗口至少有一个有效样本，重定标结果不低于 −127，等价于先重定标有效输入再做 −127 填充池化。START=1 忽略扩展配置。

firmware的type2操作在mode!=2、kernel=2时调用det_pool；mode=2或其他kernel保留CPU实现，因此B0仍是CPU卷积/池化基线。独立池化负责已有 type2、type6 图操作。直接相邻且单消费者的 2×2、stride 2 Conv → MaxPool 可用一个 type1 卷积任务执行，池化由描述符 bit3 配置。


## 张量搬运与 IRQ

| 0x10000300 相对偏移 | 字段 | 语义 |
|---|---|---|
| 0x00 | ADDR | 两侧相同的字节地址，必须四字节对齐 |
| 0x04 | LENGTH | 有效字节数，可带 1～3 个尾字节 |
| 0x08 | START | 写 0 从加速器复制到 CPU，写 1 反向 |
| 0x0c | STATUS | bit0 BUSY，bit1 DONE，bit2 ERROR，后两位 W1C |
| 0x10 | EVENTS | 只读状态位图，bit0 卷积、bit1 池化、bit2 搬运，读取不清事件 |

每个字先完成源端读，再向目的端写入。目的端最后一次写完成后置 DONE。CFG 错误不会发 DMA。忙时拒绝修改，错误在空闲后通知 CPU。复位丢弃在途字和状态，已提交的字保留。

卷积、池化、搬运 IRQ 为 PicoRV32 bit3、4、5，均用空闲且有完成或错误的状态产生电平。清 STATUS 后撤销。固件用 PicoRV32 的 `waitirq` 指令等待 pending，保持 IRQ 向量屏蔽，返回后读取并清状态。bit0 为 20 亿目标周期超时计时器。直接测试可选轮询对照。

## 多帧图头与跟踪

多帧图头 magic 为 `0x50495045`，字 1 为帧数，字 2 为帧记录表，字 3、4 为两个槽的普通图头地址。字 8 为调度选择，0 流水，1 串行。每条帧记录为四字，依次是 CPU RGB 地址、宽、高和检测框输出地址。每槽图头字 9 是目标 INT8 输入地址。所有其它图记录沿用单帧格式。

仿真跟踪 MMIO `0x2000000c` 用低 8 位记录事件，高位记录帧号。日志中的 EVENT 来自固件阶段边界，STATE 来自 RTL 的 busy、IRQ 和 waitirq 状态变化。逐检测头检查由仿真平台读取 CPU 侧内存，可通过命令行打开。
