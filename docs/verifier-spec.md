# 验证器规格（Verifier Spec）

> [PR #3 原稿](https://github.com/Dancncn/mneme-loom/blob/86a905f/docs/verifier-spec.md)提出了判决规则。本文第 6 节按仿真和穷举结果修订。首版 C2 证书用 `make verify` 复现，[验证记录](verifier.md)列出已覆盖的条件。带索引与 Top-K 的检索实验使用独立格式。

本文件定义四层分工中的**验证器**。它取代 `docs/intent.md` 中"智能 SRAM 单接口"的定位，
与 `docs/architecture.md` 的 72 拍预算表并存（后者描述的是 v0 引擎，本文件描述判决规则）。

---

## 0. 四层分工

| 层 | 职责 | 产出 | 不做 |
| --- | --- | --- | --- |
| 芯片 | 绝对可预测量度 + 预优化布线 | 常数延迟的原子操作 | 任何运行期决策 |
| 编译器 | 语义保持 | 汇编（基线载体） | 任何优化 |
| 调度器 | 解释上层代码，尝试各种运行方式 | 候选计划 | 不保证正确、不保证最优 |
| **验证器** | **判决** | **证书** | **不生成计划** |

验证器是本规格的对象。它的唯一输出是证书，证书的唯一用途是让调度器的选择变得可采信。

---

## 1. 职责与非职责

**职责**：给定（图 `G`、计划 `P`、代价模型 `oracle`、守卫域 `guard`），输出一份可机器检查的证书，
说明 `P` 的代价与理论下界的关系。

**非职责**：

- 不生成、不修改计划（调度器的事）
- 不证明编译器语义正确（由 IR 显式依赖 + 有界域枚举保证）
- 不追求一般图的最优性（白名单之外直接拒绝）

---

## 2. 三条公理

| 编号 | 公理 | 不成立时的后果 |
| --- | --- | --- |
| A1 | **代价模型即事实**：`oracle(G, P)` 与硅逐拍一致 | 全部判决作废，证书必须撤销 |
| A2 | 计划在守卫域内可行 | 上界失效，可能超时 |
| A3 | 最优性仅相对代价模型成立 | "最优"退化为"模型内最优"，必须写明 |

A1 是全栈的单点故障。现阶段通过 RTL 重放检查周期模型，仅对已声明的仿真条件给出证据。尚无硅上测量。

---

## 3. 记号

```
G            图：V 节点、E 边；节点有类型与规模参数
P            计划：时间表 + 参数（tile 大小、缓冲深度、bank 分配）
oracle(G,P)  精确代价，返回 (cycles, energy_pj)
UB           = oracle(G,P)     任何可行计划的代价都是最优值的上界
LB           下界，来自松弛或闭式，O(1) 或毫秒级
gap          = (UB - LB) / UB
guard        计划成立的条件集合（实测带宽、时钟、温度、容量）
```

**方向性**：搜索只能改善 `UB`；`LB` 只能由松弛或证明得到。这两件事不可互换。

---

## 4. 证书格式

以下 JSON 用于说明核心字段。实际文件还含计划参数、硬件标识与记录校验和，缺少必填字段时拒绝整组加载。示例时钟为测试台设置。

```json
{
  "schema": "mneme.verifier/v1",
  "plan_id": "sha256:...",
  "graph": {"class": "C2", "M": 64, "N": 64, "dtype": "int8"},
  "plan": {"resident": 1, "tile": 16, "depth": 2},
  "guard": {
    "tile_fetch_cycles": {"min": 5, "max": 8},
    "lanes": 1,
    "clock_mhz": {"min": 100, "max": 100}
  },
  "bounds": {
    "ub_cycles": 4641,
    "lb_cycles": 4641,
    "gap": 0.0,
    "ub_energy_pj": null
  },
  "witness": {
    "method": "closed_form",
    "expression": "1 + preload + N * (F + max(3 * F, 48) + 16)",
    "derivation": "pipeline: exposed_head + max(stream, compute) + exposed_tail"
  },
  "replay": {"sim_hash": "...", "rtl_hash": "...", "match": true},
  "verdict": "CERTIFIED_OPTIMAL",
  "epsilon": 0.02,
  "issued_at": "2026-12-25T00:00:00Z",
  "verifier_version": "0.3.0"
}
```

### 4.1 四个判决等级

| verdict | 含义 | 能否被硬实时调度器选中 |
| --- | --- | --- |
| `CERTIFIED_OPTIMAL` | `gap = 0`，计划取到下界 | 能 |
| `CERTIFIED_EPSILON` | `gap ≤ ε`，质量有界 | 能 |
| `UNCERTIFIED_QUALITY` | `gap > ε`，**仍然安全**，只是不声明质量 | 仅非实时模式 |
| `UNSAFE` | 守卫被打破，或 `replay.match = false` | **一律不能** |

关键区分：**`gap` 大只说明下界松，不说明计划慢，更不说明不安全。**
安全性只依赖 `UB`，而 `UB` 对任何可行计划立刻可得。这就是"工程上不用等最优证明"的根据。

### 4.2 运行时契约

调度器做选择时：

1. 只用 `bounds.ub_cycles` 做时序与截止期判断（**永不使用 `lb`**）
2. `lb` 只出现在对外的质量声明里
3. 采样 `guard` 中的可测量，落在区间外则排除该计划
4. `verdict = UNSAFE` 或 `replay.match = false` 的计划不得进入可选集合

---

## 5. 图类白名单

只支持能给出紧界的图类。白名单外**在编译期拒绝**（错误码 `E100`），不做"给个松界凑合"。

| 类 | 定义 | 规模参数 |
| --- | --- | --- |
| `C1` 归约 | 单条依赖链或树，全部算子汇入一个输出（点积、求和、范数） | `M` 元素数 |
| `C2` 广播-归约 | 一份广播输入 × `N` 份流式输入，各自归约后归约（召回扫描、FIR 批处理） | `M`, `N` |
| `C3` Top-1 | `N` 个标量中取最大/最小 | `N` |

Top-K（`K > 1`）不在白名单内：其下界需要信息论论证，先用 LP 松弛给出 `ε` 间隙，
在 `C3` 的紧界被验证后再纳入。

---

## 6. 下界

### 6.1 通用流水线下界

任何"分块流式 + 双缓冲"的计划满足：

```
LB = 暴露头 + max(余下搬迁, 余下计算) + 暴露尾
```

- **暴露头**：第一块的搬迁延迟，无法与计算重叠
- **余下搬迁**：除第一块外的搬迁总量
- **余下计算**：除最后一块外的计算总量
- **暴露尾**：最后一块的计算，无法与搬迁重叠

这个式子的证明只需两个观察：双缓冲最多隐藏一层；最后一段计算之后没有下一块可预取。
因此是**容量计数下界**，不是估计。

### 6.2 三类实例化

设每次搬入一个操作数的一块需 B 拍。v0 上 B 等于 `latency + 4`。下式假设两槽双缓冲、按整块交付、尾块补齐，并且两笔点积之间没有预取重叠。

```
T = ⌈M/tile⌉, C = ⌈tile/lanes⌉
D(F) = F + max((T-1)·F, (T-1)·C) + C
C1  LB = D(B)
C2  LB = 1 + preload + N·D(F)
    驻留时 preload = T·B, F = B
    分块时 preload = 0,   F = 2·B
C3  R(1) = 0, R(N) = 1 + R(N - min(p, ⌊N/2⌋))
```

C2 的首拍用于命令握手。C3 每轮最多同时比较 p 对互不重叠的候选。原式将比较轮数与树深直接相加，N=2、p=4 时给出 3 拍，实际只需 1 拍。

### 6.3 在 v0 引擎上的紧性

v0 引擎：`lanes = 1`、`tile = 16`、`M = 64`，于是 `C2` 化为

```
LB = 1 + preload + N·(F + max(3·F, 48) + 16)
```

而实测模型 [`bench/report.py::expected_counts`](../bench/report.py) 为

```
dot = fetch + 3·max(16, fetch) + 16
```

代码中的 `fetch` 是相应路径的 F。由于 `max(3·F, 48) = 3·max(16, F)`，两式相同。

因此在 `latency ∈ {4, 8, 12}`、`N ∈ {1..16, 32, 64}`、两种模式下共 **108 个实测点**上，
下界与实测**全部取等**（`gap = 0`）。这里固定了访存路径。允许两条路径竞争时，有 56 个点最快或并列最快。原稿对两条路径统一取 F=B 且均预装，只在 56 个点取等，另有 4 个点超过可行代价。

这是验证器的第一个已证实例，可复现：

```sh
make verify         # 运行 RTL，签发并回读 108 份证书
make verify-check   # 重放现有证书，漂移时拒绝整组加载
```

### 6.4 什么时候需要 LP 松弛

`6.1` 的下界只在**单资源瓶颈**时紧。以下情况必须用 LP 松弛（不分支，取根节点对偶）：

- 多个资源同时紧张（lanes 与 bank 带宽接近）
- bank 冲突（放置影响代价，闭式无法表达）
- 多个归约共享端口

此时用拉格朗日松弛的对偶，次梯度法求值，得到 `LB_dual ≤ LB_true`。若
`(UB - LB_dual)/UB > ε`，判决为 `UNCERTIFIED_QUALITY`，而不是伪造一个界。

---

## 7. 判决流程

```python
def certify(graph, plan, epsilon=0.02, budget_ms=1000):
    cls = classify(graph)                      # O(|V|)
    if cls is None:
        raise Reject("E100", "graph class not in whitelist")

    ub = oracle(graph, plan)                             # 先取得可行代价
    lb = closed_form_lb(cls, graph, plan.guard)          # O(1)
    if lb is None:
        lb = dual_lb(cls, graph, plan.guard, budget_ms)  # 毫秒级，不分支

    gap = 0.0 if ub == lb else (ub - lb) / ub
    if gap == 0.0:
        verdict = "CERTIFIED_OPTIMAL"
    elif gap <= epsilon:
        verdict = "CERTIFIED_EPSILON"
    else:
        verdict = "UNCERTIFIED_QUALITY"      # 仍安全，只是不声明质量

    if find_counterexample(plan, plan.guard):
        verdict = "UNSAFE"                   # E200：守卫域被打破

    return Certificate(..., ub=ub, lb=lb, gap=gap, verdict=verdict)
```

性质：

- **anytime**：`budget_ms` 耗尽时返回当前 `gap`，不阻塞
- **单调**：预算越多，`gap` 越小，判决等级只升不降
- **不阻塞安全**：`ub` 在第一步就能拿到，`lb` 只影响等级

---

## 8. 反例搜索（证伪）

方向与优化器相反：**目标是让代价变大**，用于打破上界或收窄守卫域。

| 项 | 内容 |
| --- | --- |
| 对象 | `guard` 内的参数组合（`fetch`、`N`、`lanes`、bank 映射） |
| 方法 | 随机采样 + 边界值 + 最坏优先 |
| 通过条件 | 在 `10^5` 次采样内无法找到 `cost > ub` 的组合 |
| 失败动作 | 收窄 `guard`，重签证书；不得直接采信原证书 |

这一步对应 WCET 工具的标准做法：静态分析给界，测量与模糊测试去打破它。找不到反例才采信。

---

## 9. 与现有仓库的映射

| 规格中的概念 | 现有实现 | 覆盖范围 |
| --- | --- | --- |
| `oracle` | [`bench/report.py::expected_counts`](../bench/report.py) | 只覆盖两种访存路径 |
| 有界域枚举 | [首版签发与回读](../bench/verify.py) | 108 份证书的 864 个恒定延迟组合 |
| 逐拍一致性 | `make verify`、`make verify-check` | 双仿真器的系统级回归另见 `make crosscheck` |
| 计划对象 | [ROM 生成器](../model/plans.py) 与[验证器](../model/verifier.py) | 证据在离线端保存，首版 ROM 只存决策位 |
| 图类 | [`classify` 与 `closed_form_lb`](../model/verifier.py) | C1、C2、C3，首版实测签发覆盖 C2 |
| 驻留对偶 | [检索扩展](../model/scan_bounds.py) | 支持预算中断，独立于 v1 白名单 |

---

## 10. 验收判据

| 编号 | 判据 | 门槛 |
| --- | --- | --- |
| V1 | `C2` 闭式下界在 v0 引擎上与实测一致性 | **108/108 取等**，`gap = 0` |
| V2 | 下界不越界 | 对任意随机实例，`LB ≤ 任一行解`，且 `LB ≤ 穷举最优` |
| V3 | 证书签发延迟 | 闭式路径 `p99 ≤ 1 ms`；LP 路径 `p99 ≤ 1 s` |
| V4 | 白名单外拒绝 | `100%` 编译期拒绝，无运行期兜底 |
| V5 | 反例搜索 | 通过证书在 `10^5` 次采样下未被打破 |
| V6 | 模型漂移检测 | RTL 改动导致 `sim_hash ≠ rtl_hash` 时，全部证书失效并报警 |

V6 是 A1 的运行时守卫：没有它，芯片一旦改动，所有旧证书都会静默失效。

---

## 10.5 v2 扩展（C4 已实现）

v2 把通道数 `N` 与每通道口宽 `W` 加入计划参数。C4（`scan`）已接入 `model/verifier.py`，
其余各项仍待实现：

| 项 | v1 | v2 |
| --- | --- | --- |
| 图类 | C1 / C2 / C3 | 增加通道维度；`guard` 增加 `N`、`W` |
| 下界 | C2 闭式 | 加扇出与归并项 `⌈log₂N⌉`，流水项按 `N·W` 折算 |
| 硬件指纹 | 单引擎 | 覆盖 `N` 个切片与归并树 |
| 准入 | 单通道守卫 | 逐通道守卫取交，最慢通道决定上界 |

`N = 1` 时 v2 的界退化为现有形式，因此 §6.3 的 108 点结论不受影响。

---

## 11. 明确不承诺

- 不承诺一般图的最优性
- 不承诺 `gap = 0`；典型产出是 `CERTIFIED_EPSILON`
- 不承诺下界在 `guard` 之外成立
- 不承诺 `UB` 之外的安全性论证（`UB` 失效即不安全，没有第二道防线）

最后一条是刻意的：留一个"软保险"会让 A1 变成可协商的，而 A1 一旦可协商，整套判决就没有意义。
