'''
Author: NEU-XuKuan
Date: 2025-12-29 15:58:56
LastEditors: NEU-XuKuan
LastEditTime: 2025-12-29 15:58:57
Description: 东北大学-XuKuan

'''
import torch
import torch.nn as nn

class CubicBSplineTorch(nn.Module):
    """
    3阶均匀B样条的PyTorch实现，支持Batch并行计算和自动微分。
    完全对应设计文档中的数学模型 [cite: 24, 27]。
    """
    def __init__(self, device='cpu'):
        super().__init__()
        self.device = device
        
        # 3阶均匀B样条的基矩阵 M3 (常数矩阵)
        # 来源于设计文档公式 
        self.M3 = torch.tensor([
            [ 1,  4,  1,  0],
            [-3,  0,  3,  0],
            [ 3, -6,  3,  0],
            [-1,  3, -3,  1]
        ], dtype=torch.float32, device=device) / 6.0

    def get_velocity_control_points(self, cps, total_time):
        """
        计算速度曲线的控制点。
        基于文档公式[cite: 34]: V_i = (q_{i+1} - q_i) / dt
        
        Args:
            cps: 位置控制点 (Batch, N, 3)
            total_time: 总时间 (Batch, 1)
        Returns:
            vel_cps: 速度控制点 (Batch, N-1, 3)
        """
        B, N, D = cps.shape
        # 对于3阶B样条，有 N 个控制点，对应 N-3 个时间段
        # 每个时间段长度 dt = Total_Time / (N - 3)
        num_segments = N - 3
        # [BUG FIX] 防止除零：确保 dt 有最小值
        dt = torch.clamp(total_time / num_segments, min=1e-6)  # (Batch, 1)
        
        # 扩展维度以便广播: (Batch, 1, 1)
        dt = dt.unsqueeze(-1) 
        
        # 差分计算
        # q_{i+1} - q_i
        diff = cps[:, 1:, :] - cps[:, :-1, :]
        
        return diff / dt

    def get_acceleration_control_points(self, cps, total_time):
        """
        计算加速度曲线的控制点。
        基于文档公式[cite: 35]: A_i = (q_{i+2} - 2q_{i+1} + q_i) / dt^2
        返回的是有限差分值,如果需要用这些点构建一个新的 B 样条对象来表示加速度曲线，需要乘上系数
        注意：这利用了B样条的线性性质，加速度控制点构成的也是B样条（阶数降低）。
        
        Args:
            cps: 位置控制点 (Batch, N, 3)
            total_time: 总时间 (Batch, 1)
        Returns:
            acc_cps: 加速度控制点 (Batch, N-2, 3)
        """
        B, N, D = cps.shape
        num_segments = N - 3
        # [BUG FIX] 防止除零：确保 dt 有最小值
        dt = torch.clamp(total_time / num_segments, min=1e-6)
        dt_sq = (dt ** 2).unsqueeze(-1) # (Batch, 1, 1)
        
        # 二阶差分
        # q_{i+2} - 2q_{i+1} + q_i
        diff2 = cps[:, 2:, :] - 2 * cps[:, 1:-1, :] + cps[:, :-2, :]
        
        return diff2 / dt_sq

    def evaluate(self, cps, total_time, num_samples=100):
        """
        在轨迹上均匀采样，计算P, V, A。
        这是前向推理和计算平滑性Loss的核心函数。
        
        Args:
            cps: 控制点 (Batch, N, 3)
            total_time: 每条轨迹的总时间 (Batch, 1)
            num_samples: 采样点数量 M
            
        Returns:
            positions: (Batch, M, 3)
            velocities: (Batch, M, 3)
            accelerations: (Batch, M, 3)
            times: (Batch, M) 实际时间戳
        """
        B, N, D = cps.shape
        num_segments = N - 3
        
        # 1. 生成归一化时间 u_global: [0, num_segments]
        # 注意：这里我们统一在所有Batch上使用相同的归一化采样比例
        u_global = torch.linspace(0, num_segments, num_samples, device=self.device) # (M,)
        
        # 防止浮点误差导致越界，稍微减去一点点
        u_global = torch.clamp(u_global, max=num_segments - 1e-5)
        
        # 2. 确定每个采样点属于哪个时间段 (Span Index)
        # indices 对应公式  中的 i
        indices = torch.floor(u_global).long() # (M,)
        
        # 3. 计算局部归一化时间 u \in [0, 1)
        u_local = u_global - indices.float() # (M,)
        
        # 4. 构建 u 的幂次向量 U = [1, u, u^2, u^3]
        # 形状: (M, 4)
        u_pow = torch.stack([
            torch.ones_like(u_local),
            u_local,
            u_local**2,
            u_local**3
        ], dim=1)
        
        # U_vel = [0, 1, 2u, 3u^2] (对 u 求导)
        u_vel = torch.stack([
            torch.zeros_like(u_local),
            torch.ones_like(u_local),
            2 * u_local,
            3 * u_local**2
        ], dim=1)
        
        # U_acc = [0, 0, 2, 6u] (对 u 求二阶导)
        u_acc = torch.stack([
            torch.zeros_like(u_local),
            torch.zeros_like(u_local),
            2 * torch.ones_like(u_local),
            6 * u_local
        ], dim=1)

        # 5. 批量提取控制点 (Sliding Window)
        # 对于每个采样点，我们需要索引为 [idx, idx+1, idx+2, idx+3] 的4个控制点
        # 形状变换: (B, N, 3) -> (B, M, 4, 3)
        
        # 这是一个高效的 gather 操作
        idx_base = indices.view(1, -1, 1).expand(B, -1, 4) # (B, M, 4)
        offsets = torch.arange(0, 4, device=self.device).view(1, 1, 4) # (0,1,2,3)
        gather_idx = idx_base + offsets # (B, M, 4)
        
        # 扩展 control_points 以便 gather
        # cps: (B, N, 3) -> (B, N, 1, 3) -> (B, N, 3) ... gather need matching dims
        # 实际上直接用 gather 更方便
        # gather_idx 需要扩展最后一维: (B, M, 4, 3)
        gather_idx = gather_idx.unsqueeze(-1).expand(-1, -1, -1, 3)
        
        current_cps = torch.gather(cps.unsqueeze(1).expand(-1, num_samples, -1, -1), 
                                   2, gather_idx) # (B, M, 4, 3)
        
        # 6. 矩阵乘法计算位置
        # Formula: P(u) = U * M3 * Q
        # U: (M, 4) -> (1, M, 1, 4)
        # M3: (4, 4) -> (1, 1, 4, 4)
        # Q (current_cps): (B, M, 4, 3)
        
        # 先计算 U * M3 (基函数权重)
        # weight: (1, M, 4) = (1, M, 4) x (4, 4)
        basis_p = torch.matmul(u_pow, self.M3) # (M, 4)
        basis_v = torch.matmul(u_vel, self.M3) # (M, 4)
        basis_a = torch.matmul(u_acc, self.M3) # (M, 4)
        
        # 再计算 权重 * 控制点
        # (B, M, 4, 3) * (M, 4).unsqueeze -> sum over dim 2
        
        positions = torch.einsum('mk,bmkd->bmd', basis_p, current_cps)
        
        # 7. 处理时间导数关系
        # du/dt = 1 / dt_segment = (N-3) / T
        dt_segment = total_time / num_segments # (B, 1)
        dt_inv = 1.0 / dt_segment.unsqueeze(1) # (B, 1, 1)
        
        velocities = torch.einsum('mk,bmkd->bmd', basis_v, current_cps) * dt_inv
        accelerations = torch.einsum('mk,bmkd->bmd', basis_a, current_cps) * (dt_inv ** 2)
        
        # 8. 计算实际时间戳 (用于Debug或可视化)
        times = u_global.unsqueeze(0) * dt_segment # (B, M)
        
        return positions, velocities, accelerations, times

# --------------------------------------------------------
# 简单测试代码 (Sanity Check)
# --------------------------------------------------------
if __name__ == "__main__":
    device = "cuda" if torch.cuda.is_available() else "cpu"
    bspline = CubicBSplineTorch(device=device)
    
    # 模拟数据: Batch=2, N=10个控制点 (对应 N-3=7段), 3维
    # 轨迹1: 直线运动
    # 轨迹2: 简单曲线
    B, N = 2, 10
    cps = torch.zeros(B, N, 3, device=device)
    
    # 填充轨迹1 (0到9的直线)
    cps[0, :, 0] = torch.arange(N, dtype=torch.float32) 
    
    # 填充轨迹2
    cps[1, :, 0] = torch.arange(N, dtype=torch.float32)
    cps[1, :, 1] = torch.sin(torch.arange(N, dtype=torch.float32))
    
    total_time = torch.tensor([[10.0], [20.0]], device=device) # T1=10s, T2=20s
    
    print("--- 1. Testing Evaluation ---")
    pos, vel, acc, t = bspline.evaluate(cps, total_time, num_samples=5)
    print(f"Positions shape: {pos.shape}") # Should be (2, 5, 3)
    print(f"Sample point 0 pos (Traj 1): {pos[0, 0]}") # Should be close to cps[0,0]
    
    print("\n--- 2. Testing Derivative Control Points ---")
    vel_cps = bspline.get_velocity_control_points(cps, total_time)
    print(f"Vel Cps shape: {vel_cps.shape}") # Should be (2, 9, 3)
    
    print("\n--- 3. Testing Gradients (Crucial for Learning) ---")
    cps.requires_grad = True
    pos, _, _, _ = bspline.evaluate(cps, total_time)
    loss = pos.sum()
    loss.backward()
    print(f"Gradients on control points exists: {cps.grad is not None}")