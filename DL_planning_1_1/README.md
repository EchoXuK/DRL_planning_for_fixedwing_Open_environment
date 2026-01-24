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

### 3.1. `dataprocess.py` (数据处理)

- **StateNormalizer**: 全局归一化管理器。负责处理所有的物理单位缩放，是保证 ABCL 系数正确和 Loss 计算稳定的基石。
- **FixedWingDataset**:
  - 读取 `data.txt` 和 `label` 文件夹。
  - **坐标系转换**: 使用 `get_transform_params` 构建旋转矩阵 $R_T$，将所有轨迹旋转到以“起点速度方向”为 X 轴的局部坐标系。这消除了绝对方向的影响，让模型更容易学习轨迹的相对形状。
  - 返回归一化后的状态向量和控制点标签。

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

### 3.4. `transformer_model.py` (核心模型)

- **NeuroSplineTransformer**:
  - **Encoder**: MLP 结构，将 18 维状态向量映射到高维特征。
  - **Decoder**: 标准 Transformer Decoder。
  - **Learnable Queries**: 使用一组可学习的向量 (`query_embed`) 查询轨迹特征，每个 Query 对应一个控制点。
  - **Output Heads**: 两个线性层分别预测“中间控制点”和“时间”。
  - **流程**: `State -> Encoder -> Decoder(Queries) -> Middle CPs + Time -> ABCL -> Final Trajectory`。

### 3.5. `loss_functions.py` (损失函数)

- **NeuroSplineLoss**:
  - **专家模仿 (Imitation)**: MSE Loss，让预测的控制点逼近标签（Dataset 中的真实轨迹）。
  - **物理约束 (Physics)**:
    - 代码先通过 `normalizer.denormalize` 将归一化输出还原为物理单位。
    - 使用 `bspline` 计算实际速度 $V$ 和加速度 $A$。
    - **Relu 惩罚**: `ReLU(|V| - V_max)`。只有违规部分产生 Loss。
    - **归一化技巧**: 将违规量除以限制值（如 `violation / v_max`），使其变为无量纲的相对误差，方便权重调节。

### 3.6. `train.py` (训练流程)

- **课程学习 (Curriculum Learning)**:
  - **Phase 1**: 仅模仿几何形状 (Expert Loss)。
  - **Phase 2**: 加入速度/加速度约束。
  - **Phase 3**: 全面物理优化。
- **混合精度训练**: 使用 `torch.cuda.amp` 加速。
- **可视化**: 集成 TensorBoard 监控各项 Loss。

## 4. 快速开始

### 环境依赖

```
pip install torch tensorboard
```

### 文件结构

请确保所有 `.py` 文件在同一目录下，并且数据放置在 `data/` 文件夹中。

```
project_root/
├── data/
│   ├── data.txt (输入状态)
│   └── label/ (轨迹标签 *.txt)
├── abcl_layer.py
├── bspline_torch.py
├── dataprocess.py
├── loss_functions.py
├── transformer_model.py
└── train.py
```

### 运行训练

```
python train.py
```

程序会自动加载数据，初始化 TensorBoard，并开始训练模型。生成的权重将保存在 `checkpoints/` 目录下。

## 5. 总结

该工程是一个结合了**深度学习**与**数值计算**的优异范例。

- Transformer 提供了强大的非线性拟合能力。
- B 样条提供了平滑且连续的数学先验。
- ABCL 层提供了严格的物理边界保证。
- 无量纲化处理解决了多尺度物理量的优化难题。

这种架构非常适合解决复杂的轨迹规划、机器人控制或制导问题。