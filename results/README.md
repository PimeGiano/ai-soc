# 仿真结果索引

- [ablation](ablation) 保存单图逐项消融原始日志、逐算子周期与访存、分 bank 结构和 COCO 精度对照。[实验报告](../docs/ablation-accuracy-report.md)

- [pipeline](pipeline) 保存跨帧流水线对照、逐帧 CSV、硬件与软件事件日志、时序图和检测结果。
- `demos/` 是验收命令按运行时间创建的目录。
- [benchmarks](benchmarks) 保存独立内存的 16 组整网及逐层日志、整网计数 JSON 和逐层 CSV。实验口径与结论见 [报告](../docs/split-memory-report.md)。
- [tests](tests) 保存定向测试、卷积算子、压力测试、CPU 小图和消融日志。
- [models](models) 保存模型的图清单、整网与融合子图测量、检测框对照和代表性可视化。
- [structure](structure) 保存构建指纹、卷积 scratch、指令缓存、池化和互连结构检查。
- [accuracy](accuracy) 保存已有的主机 COCO 子集校准及精度记录。该记录的后端为主机参考实现。
- [history](history) 保存仍用于对照的早期性能快照及共享内存基线。过时的结构指纹、旧版测试日志和下载过程日志已由对应的现行证据替代或移除。

[结果汇总](summary.md) 为常规测试摘要，[长期版本对照](performance.md) 包含更早基线。完整复现入口见 [实现文档](../docs/implementation.md)。
