
import os
import torch
from torch.utils.data import Dataset

# ==============================================================================
# 1. 核心工具：坐标系转换 (Global -> Local)
#    为了同时转换 Label 控制点，我们将转换逻辑解耦为类方法或辅助函数
# ==============================================================================

def get_transform_params(start_state):
    """
    计算从全局到局部的变换参数：旋转矩阵 R_T 和 平移向量 p_origin
    局部系定义：原点在 p_s，X轴对齐 v_s 的水平投影
    """
    p_s = start_state[0:3]
    v_s = start_state[3:6]
    
    # 1. 计算偏航角 Yaw (仅在水平面旋转)
    yaw = torch.atan2(v_s[1], v_s[0])
    cy = torch.cos(yaw)
    sy = torch.sin(yaw)
    
    # 2. 构造旋转矩阵 R_global_to_local (即 R_body_to_global 的转置)
    # R = [[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]]
    # R^T = [[cy, sy, 0], [-sy, cy, 0], [0, 0, 1]]
    R_T = torch.tensor([
        [cy,  sy, 0],
        [-sy, cy, 0],
        [0,   0,  1]
    ], device=start_state.device)
    
    return R_T, p_s

def apply_transform(points, R_T, p_origin):
    """
    将全局点云/向量转换为局部坐标
    points: (..., 3)
    """
    # 1. 平移 (如果是向量如速度/加速度，p_origin 应传 0)
    points_centered = points - p_origin
    
    # 2. 旋转
    # (3, 3) @ (..., 3, 1) -> (..., 3, 1) -> squeeze
    # 为了处理不同维度的输入，使用 matmul 广播机制
    if points_centered.dim() == 1:
        return torch.matmul(R_T, points_centered.unsqueeze(1)).squeeze(1)
    else:
        # 假设 points 是 (N, 3)，我们需要 (3, 3) @ (N, 3)^T -> (3, N) -> T -> (N, 3)
        # 或者直接: points @ R_T.T (数学上: (R x)^T = x^T R^T)
        # 这里的 R_T 已经是转置过的矩阵，所以公式是: local = R_T * global
        # 对应 tensor 操作: (R_T @ vec.unsqueeze(-1)).squeeze(-1)
        return torch.matmul(R_T, points_centered.unsqueeze(-1)).squeeze(-1)

# ==============================================================================
# 2. 工具类：状态归一化 (保持不变)
# ==============================================================================
class StateNormalizer:
    """
    全空间归一化器 (Total Space Normalizer)
    
    功能：
    1. 将所有物理量 (位置 P, 速度 V, 加速度 A, 时间 T) 映射到 [-1, 1] 或 [0, 1] 区间。
    2. 计算无量纲动力学耦合系数 (Kv, Ka)，用于修正 ABCL 层的物理公式。
    
    解决问题：
    - Magnitude Gap: 防止 Loss 出现 5e8 这种天文数字。
    - Unit Mismatch: 确保 ABCL 内部公式在无量纲空间下依然成立。
    """
    def __init__(self, 
                 pos_scale=110000.0,  # 空间尺度: 80km (覆盖大部分飞行任务)
                 vel_scale=500.0,    # 速度尺度: 400m/s
                 acc_scale=30.0,     # 加速度尺度: 20m/s^2
                 time_scale=600.0,   # 时间尺度: 500s
                 device='cpu'):
        
        self.device = device
        self.pos_scale = pos_scale
        self.vel_scale = vel_scale
        self.acc_scale = acc_scale
        self.time_scale = time_scale

        # 构造用于广播的缩放张量 (18维)
        # 顺序: [Ps(3), Vs(3), As(3), Pg(3), Vg(3), Ag(3)]
        scale_list = (
            [pos_scale] * 3 + [vel_scale] * 3 + [acc_scale] * 3 + 
            [pos_scale] * 3 + [vel_scale] * 3 + [acc_scale] * 3
        )
        self.scale_tensor = torch.tensor(scale_list, device=device, dtype=torch.float32)
        print(f"[Normalizer] Scales -> Pos:{pos_scale:.0f}, Vel:{vel_scale:.0f}, Time:{time_scale:.0f}")

    def update_scales(self, pos_scale=None, vel_scale=None, acc_scale=None, time_scale=None):
        """
        [BUG FIX] 动态更新尺度参数，同时重建 scale_tensor
        调用示例: normalizer.update_scales(pos_scale=110000.0, vel_scale=500.0)
        """
        if pos_scale is not None:
            self.pos_scale = pos_scale
        if vel_scale is not None:
            self.vel_scale = vel_scale
        if acc_scale is not None:
            self.acc_scale = acc_scale
        if time_scale is not None:
            self.time_scale = time_scale
        
        # 重建 scale_tensor
        scale_list = (
            [self.pos_scale] * 3 + [self.vel_scale] * 3 + [self.acc_scale] * 3 + 
            [self.pos_scale] * 3 + [self.vel_scale] * 3 + [self.acc_scale] * 3
        )
        self.scale_tensor = torch.tensor(scale_list, device=self.device, dtype=torch.float32)
        print(f"[Normalizer] Updated Scales -> Pos:{self.pos_scale:.0f}, Vel:{self.vel_scale:.0f}, Time:{self.time_scale:.0f}")
    def normalize_state(self, state_vector):
        """
        输入: 物理状态 (B, 18)
        输出: 归一化状态 (B, 18) \in [-1, 1]
        """
        return state_vector / self.scale_tensor

    def denormalize_state(self, norm_state):
        """
        输入: 归一化状态 (B, 18)
        输出: 物理状态 (B, 18)
        """
        return norm_state * self.scale_tensor

    def normalize_time(self, time_physical):
        """
        输入: 物理时间 T (秒)
        输出: 归一化时间 tau \in [0, 1]
        """
        return time_physical / self.time_scale

    def denormalize_time(self, time_norm):
        """
        输入: 归一化时间 tau
        输出: 物理时间 T (秒)
        """
        return time_norm * self.time_scale

    def denormalize_cps(self, cps_norm):
        """
        输入: 归一化控制点 (B, N, 3)
        输出: 物理控制点 (B, N, 3) (米)
        """
        return cps_norm * self.pos_scale

    def get_dimensionless_coefficients(self):
        """
        【核心修正】计算无量纲动力学耦合系数
        用于 ABCL 层修正公式: Q = P + (V*dt)*Kv + (A*dt^2)*Ka
        
        推导:
        Q_norm = P_norm + V_norm * dt_norm * (V_scale * T_scale / P_scale)
        """
        # Kv = V_scale * T_scale / P_scale
        # 例如: (300 * 500) / 100000 = 1.5
        # 意义: 1单位归一化速度 在 1单位归一化时间 内 产生的 归一化位移
        Kv = (self.vel_scale * self.time_scale) / self.pos_scale
        
        # Ka = (1/3) * A_scale * T_scale^2 / P_scale
        # 注意: ABCL 公式里的 1/3 系数最好在层内乘，这里只返回比例系数
        # Ka_raw = A_scale * T_scale^2 / P_scale
        Ka = (self.acc_scale * (self.time_scale ** 2)) / self.pos_scale
        
        return Kv, Ka

# ==============================================================================
# 3. 数据集：真实文件加载器 (Real File Dataset)
#    [重点更新] 实现 data.txt 和 label 文件夹的读取与对齐
# ==============================================================================
def get_transform_params(start_state):
    """
    计算从全局到局部的变换参数
    start_state: [px, py, pz, vx, vy, vz, ax, ay, az]
    """
    p_s = start_state[0:3]
    v_s = start_state[3:6]
    
    # 1. 计算偏航角 Yaw (仅在水平面旋转，保持Z轴垂直)
    # 加上 1e-6 防止 v_s 为 0 导致 atan2 异常
    yaw = torch.atan2(v_s[1], v_s[0] + 1e-6)
    cy = torch.cos(yaw)
    sy = torch.sin(yaw)
    
    # 2. 构造旋转矩阵 R_T (Global to Local)
    # R_T @ vec_global = vec_local
    R_T = torch.tensor([
        [cy,  sy, 0],
        [-sy, cy, 0],
        [0,   0,  1]
    ], device=start_state.device, dtype=torch.float32)
    
    return R_T, p_s

def apply_transform(points, R_T, p_origin):
    """
    points: (N, 3) or (3,)
    R_T: (3, 3)
    p_origin: (3,)
    """
    # 1. 平移
    points_centered = points - p_origin
    
    # 2. 旋转
    if points_centered.dim() == 1:
        # (3,) -> (3, 1) -> matmul -> (3,)
        return torch.matmul(R_T, points_centered.unsqueeze(1)).squeeze(1)
    else:
        # (N, 3) -> (3, 3) @ (N, 3).T -> (3, N) -> .T -> (N, 3)
        # 简化写法: points @ R_T.T
        return torch.matmul(points_centered, R_T.T)
class FixedWingDataset(Dataset):
    def __init__(self, 
                 data_file_path, 
                 label_dir_path, 
                 num_points=40, 
                 device='cpu',
                 # [修正] 显式添加这些参数以匹配 train.py 的调用
                 pos_scale=110000.0,
                 vel_scale=500.0,
                 acc_scale=30.0,
                 time_scale=600.0):
        
        self.data_file_path = data_file_path
        self.label_dir_path = label_dir_path
        self.N = num_points
        self.device = device
        
        # 初始化归一化器 (参数与 state_normalizer.py 中保持一致或根据任务调整)
        # 建议与训练脚本中使用同一个配置
        self.normalizer = StateNormalizer(
            pos_scale=pos_scale, 
            vel_scale=vel_scale, 
            acc_scale=acc_scale, 
            time_scale=time_scale,
            device=device
        )
        
        print(f"[Dataset] Scales -> Pos:{pos_scale:.0f}, Vel:{vel_scale:.0f}, Time:{time_scale:.0f}")
        # 预加载 Input Data (data.txt)
        self.samples = [] # 改名，不再只存 state，而是存 (state, file_id)

        print(f"Loading input data from {data_file_path} ...")
        try:
            with open(data_file_path, 'r') as f:
                lines = f.readlines()
                # 使用 enumerate 获取原始行号 i
                for i, line in enumerate(lines):
                    # 1. 处理数据粘连 (参考之前的修复)
                    line = line.replace("0.00000.000000", "0.00000 0.000000")
                    
                    parts = line.strip().split()
                    if len(parts) >= 18:
                        try:
                            state = [float(x) for x in parts[:18]]
                            state_tensor = torch.tensor(state, dtype=torch.float32)
                            
                            # 【核心修改】同时存储 数据 和 原始行号(ID)
                            # i 就是该行在文件中的行号，对应 label/i.txt
                            self.samples.append({
                                'data': state_tensor,
                                'id': i 
                            })
                        except ValueError:
                            continue
        except FileNotFoundError:
            print(f"Error: Data file {data_file_path} not found!")

        self.num_samples = len(self.samples)
        print(f"Dataset loaded. Valid samples: {self.num_samples}")
    def __len__(self):
        return self.num_samples

    def __getitem__(self, idx):
        # ---------------------------------------------------
        # 1. 获取原始数据 (Global Frame, Physical Units)
        # ---------------------------------------------------
        sample = self.samples[idx]
        global_state = sample['data'].to(self.device)
        file_id = sample['id'] # 用于找 label 文件
        # global_state = self.global_states[idx].to(self.device) # (18,)
        
        label_filename = f"{file_id}.txt"
        label_path = os.path.join(self.label_dir_path, label_filename)
        
        # 默认值 (防止文件读取失败导致崩溃)
        gt_cps_global = torch.zeros(self.N, 3, device=self.device)
        gt_T_val = 10.0
        
        valid_label = False
        try:
            if os.path.exists(label_path):
                with open(label_path, 'r') as f:
                    lines = f.readlines()
                
                # 读取控制点
                if len(lines) >= self.N:
                    cps_list = []
                    for i in range(self.N):
                        vals = [float(x) for x in lines[i].strip().split()]
                        # [BUG FIX] 验证每个控制点必须有3个坐标
                        if len(vals) < 3:
                            raise ValueError(f"Line {i} has {len(vals)} values, expected 3")
                        cps_list.append(vals[:3])  # 只取前3个，防止多余数据
                    gt_cps_global = torch.tensor(cps_list, dtype=torch.float32, device=self.device)
                    
                    # 读取时间 (第41行)
                    if len(lines) > self.N:
                        last_line = lines[self.N].strip().split()
                        delta_t = float(last_line[0])
                        # 假设文件里存的是 dt (span interval)
                        gt_T_val = delta_t * (self.N - 3)
                        # 如果文件存的是 Total Time，直接用 gt_T_val = delta_t
                        
                    valid_label = True
        except Exception as e:
            print(f"Error reading label {idx}: {e}")

        gt_T = torch.tensor([gt_T_val], dtype=torch.float32, device=self.device)

        # ---------------------------------------------------
        # 2. 坐标系转换 (Global -> Local)
        #    注意：只变换空间位置和向量方向，不改变物理量级
        # ---------------------------------------------------
        start_state_global = global_state[0:9]
        end_state_global = global_state[9:18]
        
        R_T, p_origin = get_transform_params(start_state_global)
        
        # A. 转换 Input State
        # 起点 P (应变为0)
        p_s_local = apply_transform(start_state_global[0:3], R_T, p_origin) 
        v_s_local = apply_transform(start_state_global[3:6], R_T, torch.zeros(3, device=self.device))
        a_s_local = apply_transform(start_state_global[6:9], R_T, torch.zeros(3, device=self.device))
        
        # 终点 P
        p_g_local = apply_transform(end_state_global[0:3], R_T, p_origin)
        v_g_local = apply_transform(end_state_global[3:6], R_T, torch.zeros(3, device=self.device))
        a_g_local = apply_transform(end_state_global[6:9], R_T, torch.zeros(3, device=self.device))
        
        state_local_phys = torch.cat([p_s_local, v_s_local, a_s_local, p_g_local, v_g_local, a_g_local])
        
        # B. 转换 Label CPS
        gt_cps_local_phys = apply_transform(gt_cps_global, R_T, p_origin)
        
        # ---------------------------------------------------
        # 3. 数据归一化 (Physical -> Normalized)
        #    这是解决 Gradient Explosion 的关键步骤
        # ---------------------------------------------------
        
        # 归一化 Input State
        state_norm = self.normalizer.normalize_state(state_local_phys)
        
        # 归一化 Label CPS (位置除以 pos_scale)
        # state_normalizer 没有专门的 normalize_cps 函数，但可以利用 normalize_state 的部分逻辑
        # 或者直接除以 pos_scale
        gt_cps_norm = gt_cps_local_phys / self.normalizer.pos_scale
        
        # 归一化 Label Time (时间除以 time_scale)
        gt_T_norm = self.normalizer.normalize_time(gt_T)

        return {
            'state_norm': state_norm,      # (18,)  [-1, 1]
            'gt_cps_norm': gt_cps_norm,    # (N, 3) [-1, 1]
            'gt_T_norm': gt_T_norm,        # (1,)   [0, 1]
            'valid': torch.tensor([1.0 if valid_label else 0.0], device=self.device) # 标记数据是否有效
        }