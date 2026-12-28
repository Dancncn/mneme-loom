# SKY130 HD 物理实现


> **状态**：本文记录 v1（单通道 64 B/拍 + 跨批计划表）。该结构与计划表已在[架构 v2](channels-v2.md) 中推翻，本文保留为测量记录。
本实验从 [ASIC 综合](asic.md) 的 `loom_soc` 整机网表出发，把 PicoRV32、MMIO、执行计划选择器、两条访存路径与点积单元放入同一块版图。外存仍在模块边界之外，SoC 使用外部延迟提示。四套策略对照电路各自的面积与延迟仍沿用综合阶段的独立测量。

![整机布线与中心区域六倍放大图](layout.jpg)

[绘图脚本](../physical/render.py) 读取 DEF 的放置坐标、走线和电源网以及 LEF 单元尺寸。颜色区分互连层，灰色为供电条带。预览省略过孔、引脚形状和单元内部图形。完整几何可在 KLayout 中打开 `build/physical/loom_soc.gds` 检查。

## 版图与时钟

| 项目 | 本次设置或结果 |
| --- | --- |
| 版图外框 | 627.88 × 627.88 µm，约 0.3942 mm² |
| 标准单元行区域 | 603.06 × 601.12 µm，221 行 |
| 初始目标利用率 | 40%，全局放置目标密度 0.54 |
| 顶层信号引脚 | 192 个，分布在 met2 和 met3 |
| 信号、时钟走线 | 信号 met1 至 met5，时钟 met3 至 met5 |
| 电源网 | met1 标准单元电源轨，met4 和 met5 电源条带 |
| 时钟树 | 479 个时钟缓冲器，2,880 个寄存器，402 个平衡负载 |
| 首次全局布线 | 资源使用率 31.74%，总溢出 0 |

综合阶段的 0.1456 mm² 是标准单元面积之和。物理版图需要为布线、供电、时钟树和后续时序修复预留空间。版图外框尚未包含封装焊盘、完整 I/O 环和片外存储器。

## 布线后实测

[布线后分析脚本](../physical/timing.tcl)重新读取 OpenDB 数据库，使用实际传播的时钟、同一份提取后的 SPEF 和三份不同的标准单元时序表。约束沿用 [ASIC 实验](../synth/asic.sdc)的 50 ns 周期及输入输出延迟。各列为最差路径余量，正数表示满足约束。

| 工况 | 布线前建立 | 布线后建立 | 布线前保持 | 布线后保持 |
| --- | ---: | ---: | ---: | ---: |
| TT，1.80 V，25°C | 40.145 ns | 39.374 ns | 0.186 ns | 0.300 ns |
| SS，1.40 V，−40°C | 8.118 ns | **4.568 ns** | 0.774 ns | 0.297 ns |
| FF，1.95 V，100°C | 43.622 ns | 42.114 ns | 0.082 ns | **0.245 ns** |

三组工况中最紧的建立时间约束来自慢工况，终点为 `accel.selector.engine.mac.acc[31]_reg`。按本实验的固定接口预算推算，该路径需要约 45.43 ns，约合 22.01 MHz。这个值仅表示该组模型的单周期建立时间界限。所有工况共享一套互连寄生，未单独覆盖互连工艺变化和片上变化。

| 最终核验 | 结果 |
| --- | --- |
| OpenROAD 详细布线 | 659,487 µm 走线，118,433 个布线过孔，0 处布线违规 |
| 电源与天线 | VDD、VSS 分别连通，0 条违规网络，0 个违规引脚 |
| OpenRCX | 13,468 个网络，75,934 个电阻段，167,986 个耦合电容 |
| OpenSTA | 三组工况均满足 20 MHz，未报告过渡时间与负载电容超限 |
| GDSII 回读 | 49,189 个单元实例，含 30,445 个填充单元与 181 个天线保护二极管。含供电网共 134,053 个过孔实例 |
| KLayout 独立检查 | 最终 GDSII 在 ORFS 的后端互连与网格规则下报告 0 处违规，LI1 信号与填充单元电源轨无重叠 |
| 网表仿真 | PicoRV32 执行相同固件，7 批、14 笔点积的输出与关键事件周期和 RTL 逐字节一致 |

[检查脚本](../physical/check.py)还核对了 SPEF 覆盖范围。466 个没有负载的输出包括 64 个常量单元未用的高电平输出和 402 个时钟平衡单元的空输出。没有部分标注的驱动端。门级功能验证采用零延迟单元模型，时序验证独立由 OpenSTA 执行。

## 物理设计流程

1. [常量连接](../physical/ties.ys)复用已插入扇出缓冲器的 JSON 网表，添加 64 个物理常量驱动单元。
2. [OpenROAD 放置与布线](../physical/route.tcl)建立行、轨道和供电网，放置引脚与单元，构造时钟树，按典型工况修复保持时间。首轮插入 145 个保持缓冲器。全局路由规划走线区域，详细路由再确定每条线和每个过孔的位置。
3. [OpenRCX](https://openroad.readthedocs.io/en/latest/main/openroad/rcx/README.html) 从已布线的几何中提取电阻、电容和耦合电容。首轮布线器报告零冲突，但单独的天线检查发现 87 条网络、108 个引脚违规。慢工况下从 `job_bases[1]` 到 CPU 读数据寄存器的最差保持余量为 −0.506 ns。降低主频不能解决同一时钟沿上的保持问题。
4. [修复流程](../physical/refine.tcl)从详细路由数据库重新加载设计，插入 110 个天线保护二极管。按慢工况对短路径增加 34 个缓冲器，重新合法化放置并布线。修复器可能使用线负载估计，最终余量由新网表和重新提取的 SPEF 计算。
5. 时序修复改变了部分路径，再次检查并按 15% 的天线比值余量追加 61 个二极管。最终布线前先放置填充单元，使路由器能看到单元内部的局部互连障碍物。这一步很重要，先布线再填充会使电源轨可能与信号线重叠。
6. 布线后逐轮复查天线效应。本次剩余的 6 条、1 条违规网络分别追加 8 个、2 个二极管，每轮重新放置填充单元并布线。脚本最多重试四轮，仍有违规会使最终检查失败。
7. [输出与检查](../physical/finish.tcl)检查电源网、导出 DEF 与逻辑网表并提取最终寄生参数。[KLayout 脚本](../physical/gds.py)合并标准单元 GDS 与顶层布线，重新读取文件，核对顶层、边界、单元总数和金属层几何统计。脚本还分别提取顶层 LI1 信号与填充单元内部 LI1 电源轨，检查两组图形有无直接重叠。

## 复现

在 [ASIC 实验环境](asic.md#如何复现)上增加 [OpenROAD](https://github.com/Precision-Innovations/OpenROAD/releases/tag/2024-12-14)、KLayout Python 包、Pillow 和 DejaVu 字体。测试版本为 OpenROAD `v2.0-17598-ga008522d8`、KLayout 0.30.14。OpenROAD 的可执行文件需要与系统动态库兼容。命令从仓库根目录执行，布局与检查的日志保存在 `build/physical/`。

```sh
sudo apt install fonts-dejavu-core python3-venv
python3 -m venv build/physical-venv
build/physical-venv/bin/python -m pip install klayout==0.30.14 'Pillow>=9.1'
make physical LAYOUT_PYTHON=build/physical-venv/bin/python
make physical-drc LAYOUT_PYTHON=build/physical-venv/bin/python
```

可用 `OPENROAD=/absolute/path/to/openroad` 指定可执行文件。WSL 也可用 `LAYOUT_PYTHON=python.exe` 调用已安装依赖的 Windows Python。首次运行会下载 [ORFS SKY130 HD 平台](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/tree/df44b09f7fa26c05714b9670d860253315c9145d/flow/platforms/sky130hd)所需文件并核对 SHA-256。寄生提取规则沿用上游指向 sky130hs 的链接。WSL 没有网络时，可先在 Windows 运行 `python physical/fetch.py` 和 `python synth/sky130.py`。

| 命令 | 输出 |
| --- | --- |
| `make physical` | 从 ASIC 回归开始，生成版图、时序报告与验证结果 |
| `make physical-export` | 从现有 DEF 生成 `loom_soc.gds`、`gds.json`、`layout.png` 和 `layout.jpg` |
| `make physical-check` | 重放布线后逻辑网表，对照 RTL 事件，重新生成 `timing.csv` 与三个工况的路径报告 |
| `make physical-drc` | 独立运行 ORFS 提供的 KLayout 后端与网格检查，输出 `layout.lyrdb` |

生成的库文件、数据库、GDSII 和 SPEF 均留在本地构建目录。仓库保留复现脚本、结果摘要和预览图。工具版本与并行调度可能影响放置、布线与时序。

## 检查范围

OpenROAD 这个版本会跳过部分不含 CUTCLASS 的 LEF58_ENCLOSURE 规则。电源连通性检查只判断 VDD、VSS 是否连通，不包含 IR 压降或电迁移分析。KLayout 的 ORFS 规则开启 BEOL 和网格检查，未启用 FEOL 全部规则。当前结果用于工程研究，尚未通过完整代工厂 DRC、LVS 或流片签核。
