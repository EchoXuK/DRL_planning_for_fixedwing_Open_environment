# Neuro-Spline Transformer 轨迹生成系统详解文档

## 1. 项目概述

本项目实现了一个基于 Transformer 的神经网络模型，用于生成满足特定物理约束（如速度、加速度、起终点位置）的固定翼飞行器轨迹。

**核心思想：**

1. **数学表征**：使用 3阶均匀 B 样条 (Cubic Uniform B-Spline) 连续表征轨迹。
2. **生成模型**：使用 Transformer Decoder 预测 B 样条的“中间控制点”和“总时间”。
3. **物理嵌入**：通过解析边界约束层 (ABCL) 将起终点状态（位置、速度、加速度）强制转化为边界控制点，通过硬约束保证物理正确性。
4. **无量纲化学习**：为了解决物理量级差异巨大（距离100km vs 时间100s）导致的梯度问题，系统在全归一化空间内训练，并推导了无量纲修正系数。

## 2. 理论推导与数学原理

### 2.1. 3阶均匀 B 样条 (Cubic Uniform B-Spline)

**代码文件**: `bspline_torch.py`

B 样条曲线 $P(u)$ 由基函数 $B_{i,3}(u)$ 和控制点 $Q_i$ 定义。对于均匀 B 样条，在任意时间段 $u \in [0, 1)$ 内，轨迹点由相邻的 4 个控制点决定。

**矩阵形式推导：** 给定 4 个连续控制点 $\mathbf{Q} = [Q_{i}, Q_{i+1}, Q_{i+2}, Q_{i+3}]^T$，位置 $P(u)$ 计算公式为：

$$P(u) = [1, u, u^2, u^3] \cdot M_3 \cdot \begin{bmatrix} Q_i \\ Q_{i+1} \\ Q_{i+2} \\ Q_{i+3} \end{bmatrix}$$

其中 $M_3$ 是常数基矩阵（代码中 `self.M3`）：

$$M_3 = \frac{1}{6} \begin{bmatrix}  1 & 4 & 1 & 0 \\ -3 & 0 & 3 & 0 \\ 3 & -6 & 3 & 0 \\ -1 & 3 & -3 & 1  \end{bmatrix}$$

**速度与加速度推导：** 速度是对时间 $t$ 的导数。令总时间为 $T$，控制点数为 $N$，则段数 $M = N-3$。 单个时间段长度 $\Delta t = T / M$。

$$\frac{du}{dt} = \frac{1}{\Delta t}$$

速度 $V(u)$：

$$V(u) = \frac{dP}{du} \cdot \frac{du}{dt} = \frac{1}{\Delta t} [0, 1, 2u, 3u^2] \cdot M_3 \cdot \mathbf{Q}$$

加速度 $A(u)$：

$$A(u) = \frac{d^2P}{du^2} \cdot (\frac{du}{dt})^2 = \frac{1}{\Delta t^2} [0, 0, 2, 6u] \cdot M_3 \cdot \mathbf{Q}$$

### 2.2. 无量纲动力学修正 (Dimensionless Physics)

**代码文件**: `abcl_layer.py`, `dataprocess.py`

由于物理单位差异极大（例如位移 $10^5$ m，加速度 $10^1$ m/s²），直接训练会导致数值不稳定。我们将所有变量归一化到 $[-1, 1]$ 或 $[0, 1]$。

**定义变量：**

- 物理量：$P_{phys}, V_{phys}, A_{phys}, T_{phys}$
- 归一化量：$P_{norm}, V_{norm}, A_{norm}, T_{norm}$
- 缩放因子：$S_p, S_v, S_a, S_t$ (例如 $S_p=100000$)

关系式：$X_{phys} = X_{norm} \cdot S_x$

**修正系数** $K_v, K_a$ **推导：** 在物理世界中，位移增量近似为 $\Delta P \approx V \cdot \Delta t$。 代入归一化公式：

$$P_{norm} \cdot S_p \approx (V_{norm} \cdot S_v) \cdot (T_{norm} \cdot S_t)$$

$$P_{norm} \approx V_{norm} \cdot T_{norm} \cdot \underbrace{\left( \frac{S_v \cdot S_t}{S_p} \right)}_{K_v}$$

同理，对于加速度项 $\Delta P \approx \frac{1}{2} A \cdot \Delta t^2$：

$$P_{norm} \cdot S_p \approx (A_{norm} \cdot S_a) \cdot (T_{norm} \cdot S_t)^2$$

$$P_{norm} \approx A_{norm} \cdot T_{norm}^2 \cdot \underbrace{\left( \frac{S_a \cdot S_t^2}{S_p} \right)}_{K_a}$$

这就是 `abcl_layer.py` 中 `self.Kv` 和 `self.Ka` 的由来。**如果在网络层内直接使用归一化的速度和时间相乘，必须乘上这个系数，才能在数学上等价于物理世界的运动学公式。**

### 2.3. 解析边界约束 (ABCL) 的逆运动学推导

**代码文件**: `abcl_layer.py`

为了让 B 样条精确穿过起点 $P_s$，并满足起始速度 $V_s$ 和加速度 $A_s$，我们需要反求前 3 个控制点 $Q_0, Q_1, Q_2$。

**条件建立 (在** $u=0$ **处)：** 利用 $2.1$ 节的矩阵公式，当 $u=0$ 时，向量 $[1, 0, 0, 0]$ 与 $M_3$ 第一列作用：

1. **位置** $P(0) = \frac{1}{6}(Q_0 + 4Q_1 + Q_2)$
2. **一阶导** $P'(0) = \frac{1}{2}(Q_2 - Q_0)$  (注意：$V = P'(0) / \Delta t$)
3. **二阶导** $P''(0) = Q_0 - 2Q_1 + Q_2$ (注意：$A = P''(0) / \Delta t^2$)

**方程组求解：** 令 $P_{target} = P_s$, $D_1 = V_s \cdot \Delta t$ (一阶增量), $D_2 = A_s \cdot \Delta t^2$ (二阶增量)。 方程组如下：

$$\begin{cases} Q_0 + 4Q_1 + Q_2 = 6 P_s \\ -Q_0 + Q_2 = 2 D_1 \\ Q_0 - 2Q_1 + Q_2 = D_2 \end{cases}$$

**求解过程：**

1. 由 (2) 得 $Q_2 = Q_0 + 2D_1$。
2. 将 (2) 代入 (3): $Q_0 - 2Q_1 + (Q_0 + 2D_1) = D_2 \Rightarrow 2Q_0 - 2Q_1 = D_2 - 2D_1 \Rightarrow Q_1 = Q_0 - \frac{1}{2}D_2 + D_1$。
3. 将 $Q_1, Q_2$ 全部代回 (1): $Q_0 + 4(Q_0 + D_1 - \frac{1}{2}D_2) + (Q_0 + 2D_1) = 6P_s$ $6Q_0 + 6D_1 - 2D_2 = 6P_s$ $Q_0 = P_s - D_1 + \frac{1}{3}D_2$

**最终解 (对应代码逻辑)：**

$$\begin{aligned} Q_0 &= P_s - D_1 + \frac{1}{3}D_2 \\ Q_1 &= P_s - \frac{1}{6}D_2 \\ Q_2 &= P_s + D_1 + \frac{1}{3}D_2 \end{aligned}$$

在 `abcl_layer.py` 中，`v_term_s` 即为 $D_1$ (含 $K_v$ 修正)，`a_term_s` 即为 $D_2$ (含 $K_a$ 修正)。这证明了代码完美实现了物理约束的逆解。

## 3. 代码模块功能详解

### 3.1. `dataprocess.py` (数据处理与坐标转换)

#### A. **StateNormalizer** (全局归一化管理器)

负责所有物理量的尺度变换，包括:
- **normalize_state**: 18维状态向量 → [-1, 1]
- **normalize_time**: 物理时间 [s] → [0, 1]
- **denormalize_cps**: 归一化控制点 → 物理坐标 [m]
- **get_dimensionless_coefficients**: 计算 Kv、Ka 系数

#### B. **坐标系转换机制** (Global → Local)

**为什么需要转换**: 消除绝对方向影响，让模型学习**相对轨迹形状**而非绝对航向。

**转换流程**:
1. **计算旋转矩阵** (`get_transform_params`):
   - 基于起点速度水平投影计算偏航角: `yaw = atan2(v_y, v_x)`
   - 构造Z轴垂直的旋转矩阵:
   $$R_T = \begin{bmatrix} \cos\theta & \sin\theta & 0 \\ -\sin\theta & \cos\theta & 0 \\ 0 & 0 & 1 \end{bmatrix}$$
   - 平移原点到起点位置: `p_origin = p_start`

2. **应用转换** (`apply_transform`):
   $$\mathbf{x}_{local} = R_T \cdot (\mathbf{x}_{global} - \mathbf{p}_{origin})$$
   - 转换对象: 起终点 PVA (Position/Velocity/Acceleration) + Label 控制点
   - 注意: 速度和加速度是矢量，不需要平移项 (p_origin = 0)

#### C. **FixedWingDataset** (数据加载器)

**完整流程**:
1. **文件索引对齐**: `data.txt` 行号 i → `label/i.txt`
2. **数据粘连修复**: 自动修复格式错误 (`"0.00000.000000"` → `"0.00000 0.000000"`)
3. **坐标转换**: Global Frame → Local Frame (以起点为原点，X轴对齐初速度)
4. **归一化**: Local Physical → Normalized Space
5. **有效性标记**: `valid=1.0` 表示label文件存在且格式正确

**返回数据**:
- `state_norm`: (18,) 归一化状态 [-1, 1]
- `gt_cps_norm`: (N, 3) 归一化控制点 [-1, 1]
- `gt_T_norm`: (1,) 归一化时间 [0, 1]
- `valid`: (1,) 数据有效性标志

### 3.2. `bspline_torch.py` (数学引擎)

- **CubicBSplineTorch**:
  - 存储常数矩阵 $M_3$。
  - **evaluate**: 利用爱因斯坦求和 (`torch.einsum`) 高效计算批量轨迹的 $P, V, A$。实现了并行化的 De Boor 算法矩阵形式。
  - **get_velocity_control_points**: 计算差分控制点，用于凸包性质约束（虽然 B 样条本身的 $V, A$ 也是样条，但控制点可以通过差分近似计算以简化约束）。

### 3.3. `abcl_layer.py` (物理约束层)

- **AnalyticBoundaryConstraintLayer**:
  - 这是一个无参数的计算层。
  - 输入：网络预测的中间点 (Middle CPs)、总时间 $T$、起终点状态。
  - 操作：根据 2.3 节推导的公式，计算头尾各 3 个控制点。
  - 输出：拼接完整的 $N$ 个控制点。
  - **关键点**：该层使得端点误差理论上为 0（仅受限于浮点精度），实现了“硬约束”。

### 3.4. `transformer_model.py` (Transformer 核心模型)

- **NeuroSplineTransformer** (Query-based 生成架构):
  - **核心设计**: 网络仅预测**中间 N-6 个自由点**，边界6个点由ABCL层解析计算
  - **Encoder**: 3层MLP (18 → 256 → 256 → 256) + GELU激活
  - **Decoder**: 标准 Transformer Decoder (Pre-LN, 4层, 8头注意力)
  - **Learnable Queries**: `(1, N-5, 256)` 可学习向量 (N-6个空间点 + 1个时间Token)
  - **Output Heads**: 
    - `ctrl_point_head`: Linear(256, 3) 预测中间控制点
    - `time_head`: Linear(256, 1) + Softplus(+0.1) 预测时间
  - **梯度优化**: 解决了原设计中 padding 导致的梯度断流问题
  - **流程**: `State → Encoder → Decoder(Queries) → [Middle CPs | Time Token] → ABCL → Final Trajectory`

### 3.5. `loss_functions.py` (损失函数 - 三种实现)

项目提供三种损失函数，对应不同的训练策略：

#### A. **NeuroSplineLoss** (基础版本 - 手动权重)
- **专家模仿**: MSE Loss 逼近标签控制点
- **物理约束**: 
  - 速度约束: `ReLU(|V| - V_max) / V_max` (相对误差)
  - 加速度约束: `ReLU(|A| - A_max) / A_max`
  - 侧向加速度: 通过叉积 `||v × a|| ≤ a_lat_max * ||v||` 约束转弯半径
- **平滑性**: 三阶差分最小化 (Jerk)
- **关键实现**: 物理空间计算强制使用 FP32 (见 3.5.1)

#### B. **UncertaintyWeightedLoss** (被动式课程学习)
基于 Kendall et al. (CVPR 2018) 的不确定性加权，实现自动多任务权重学习：
$$\mathcal{L}_{total} = \sum_{i} \left( \frac{1}{2} e^{-s_i} \mathcal{L}_i + \frac{1}{2} s_i \right)$$
其中 $s_i = \log(\sigma_i^2)$ 是可学习参数。

**任务分组**:
| 组名 | 任务 | 自动权重参数 |
|------|------|------------|
| Geometry | 位置 + 时间 | `log_var_geometry` |
| Dynamics | 速度 + 加速度 + 侧向加速度 | `log_var_dynamics` |
| Smooth | 平滑性 + 时间正则 | `log_var_smooth` |

**自动课程涌现**: 任务越难 → σ越大 → 权重自动降低

#### C. **CurriculumGatedLoss** (主动式课程学习 - 三阶段门控)
通过时间门控实现 **强监督 → 弱监督 → 自监督** 渐进式学习：

| 阶段 | 进度 τ | w_geometry | w_dynamics | w_smooth | 学习目标 |
|------|--------|------------|------------|----------|----------|
| Phase 1 | [0, 0.3] | **1.0** | 0.1 | 0.0 | 强监督模仿专家轨迹 |
| Phase 2 | [0.3, 0.7] | 0.1 ↓ | **1.0** ↑ | 0.1 | 弱监督学习物理约束 |
| Phase 3 | [0.7, 1.0] | 0.02 | **1.0** | **0.5** | 自监督能量优化 |

**平滑过渡函数**: `w(τ) = sigmoid(k * (τ - τ_center))` (k=20 控制陡峭度)

**两阶段解耦设计**:
- Phase 1: 专心学习轨迹形状，动力学仅作轻度正则
- Phase 2: 逐渐放开专家约束，让模型学习自主满足物理限制
- Phase 3: 锚定在可行域内，优化能量/平滑性

**可选特性**: 在 Dynamics 组内部仍可使用不确定性加权 (`use_uncertainty_within_phase=True`)

### 3.6. `train.py` (训练流程)

- **自动多任务权重学习**: 使用 `UncertaintyWeightedLoss` 自动学习任务权重，取代手动课程学习。
- **混合精度训练**: 使用 `torch.cuda.amp` 加速。
- **可视化**: 集成 TensorBoard 监控各项 Loss 和权重变化。

### 3.5.1. 混合精度训练的 FP32 强制区域

**关键问题**: `pos_scale=110000` 超过 FP16 最大值 65504，导致反归一化时数值溢出。

**解决方案**: 在物理空间计算时强制禁用 autocast:
```python
with torch.amp.autocast('cuda', enabled=False):
    pred_cps_phys = normalizer.denormalize_cps(pred_cps_norm.float())
    pred_T_phys = normalizer.denormalize_time(pred_T_norm.float())
    # 所有 B-spline 导数计算、物理约束检查都在此区域内
```

**影响范围**: 反归一化、B样条求值、速度/加速度控制点计算、约束检查

### 3.5.2. 损失函数选择指南

| 场景 | 推荐损失函数 | 原因 |
|------|--------------|------|
| 初次训练/不确定权重 | `UncertaintyWeightedLoss` | 自动权重，无需手动调参 |
| 目标冲突严重/需要阶段解耦 | `CurriculumGatedLoss` | 主动控制学习进程 |
| 权重已知/快速实验 | `NeuroSplineLoss` | 最简单，收敛快 |

**配置方法**: 在 `config.yaml` 中设置 `curriculum.enabled`:
```yaml
curriculum:
  enabled: true  # true=CurriculumGatedLoss, false=UncertaintyWeightedLoss
  phase1_end: 0.3
  phase2_end: 0.7
```

### 3.8. `config.yaml` + `config_loader.py` (统一配置系统)

所有模块共享同一份 `config.yaml`，确保训练与推理的尺度参数一致。

```yaml
scales:
  pos_scale: 110000.0   # 位置尺度 (m)
  vel_scale: 500.0      # 速度尺度 (m/s)
  acc_scale: 30.0       # 加速度尺度 (m/s^2)
  time_scale: 600.0     # 时间尺度 (s)

physics:
  v_max: 500.0
  v_min: 180.0
  a_max: 30.0
  a_lat_max: 9.8
```

使用方法：
```python
from config_loader import load_config

config = load_config()
scales_dict = config.scales.to_dict()  # 用于 **kwargs 传参
```

### 3.9. `check_scale.py` (数据质量检查工具)

提供完整的数据集分析与异常检测功能。

**生成三个报告文件：**

| 文件 | 内容 |
|------|------|
| `data_ana.txt` | Min/Max 统计 + 百分位数 (P1-P99) + ASCII 直方图 |
| `dirty_data_report.txt` | 按类别分组的违规记录（速度/加速度/位置/时间） |
| `dirty_data.txt` | 纯文件路径列表（供 `clear_dirtydata.py` 使用） |

**示例输出 (data_ana.txt)：**
```
>>> Max Velocity per Trajectory (95598 samples) (m/s)
--------------------------------------------------
  Mean ± Std:  342.15 ± 85.32
  P1:      195.20   P5:      215.40
  P25:     275.30   P50:     335.80 (Median)
  P75:     405.60   P95:     478.90
  P99:     498.20
```

运行：
```bash
python check_scale.py
```

## 4. 快速开始

### 环境依赖

```
pip install torch tensorboard pyyaml
```

### 文件结构

请确保所有 `.py` 文件在同一目录下，并且数据放置在 `data/` 文件夹中。

```
project_root/
├── data/
│   ├── data.txt (输入状态)
│   └── label/ (轨迹标签 *.txt)
├── config.yaml           # [新] 统一配置文件
├── config_loader.py      # [新] 配置加载器
├── abcl_layer.py
├── bspline_torch.py
├── dataprocess.py
├── loss_functions.py     # [新增] UncertaintyWeightedLoss
├── transformer_model.py
├── train.py
├── infer.py
├── check_scale.py        # [新] 数据质量检查
├── clear_dirtydata.py
└── viz_tool.py
```

### 运行训练

```
python train.py
```

程序会自动加载数据，初始化 TensorBoard，并开始训练模型。生成的权重将保存在 `checkpoints/` 目录下。

### 运行数据检查

```
python check_scale.py
```

生成 `data_ana.txt`、`dirty_data_report.txt`、`dirty_data.txt` 三个报告。

## 5. 总结

该工程是一个结合了**深度学习**与**数值计算**的优异范例。

- Transformer 提供了强大的非线性拟合能力。
- B 样条提供了平滑且连续的数学先验。
- ABCL 层提供了严格的物理边界保证。
- 无量纲化处理解决了多尺度物理量的优化难题。
- **[新] 不确定性加权实现了自动化的多任务权重学习，取代手动课程学习。**
- **[新] 统一配置系统确保训练与推理的参数一致性。**
- **[新] 数据质量检查工具提供完整的分布分析与异常检测。**

这种架构非常适合解决复杂的轨迹规划、机器人控制或制导问题。