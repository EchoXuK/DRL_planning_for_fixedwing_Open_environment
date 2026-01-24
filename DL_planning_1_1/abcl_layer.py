'''
Author: NEU-XuKuan
Date: 2025-12-30 11:00:00
Description: 解析边界约束层 (Dimensionless Corrected)
'''
import torch
import torch.nn as nn

class AnalyticBoundaryConstraintLayer(nn.Module):
    """
    解析边界约束层 (ABCL) - 无量纲修正版
    
    功能:
    接收网络预测的 [归一化] 中间控制点和时间，利用 [无量纲修正] 的逆运动学公式，
    计算出能精确满足起终点物理约束的边界控制点。
    
    数学修正:
    Q_norm = P_norm + (V_norm * dt_norm) * Kv + (A_norm * dt_norm^2) * Ka
    """
    def __init__(self, 
                 num_total_points=40, 
                 degree=3,
                 # 必须与 Dataset/Normalizer 中的尺度保持一致
                 pos_scale=110000.0,
                 vel_scale=500.0,
                 acc_scale=30.0,
                 time_scale=600.0):
        super().__init__()
        self.N = num_total_points
        self.p = degree
        self.num_segments = self.N - self.p
        self.MIN_TIME_NORM = 0.04
        # --- 计算无量纲动力学耦合系数 ---
        # Kv: Velocity Coeff = (V_scale * T_scale) / P_scale
        # Ka: Accel Coeff    = (A_scale * T_scale^2) / P_scale
        
        # 为什么这样做？
        # 归一化公式: Disp_norm = V_norm * T_norm * Kv
        # 例子: V=1.0, T=1.0 -> 物理 Disp=150,000m -> 归一化 Disp = 1.5
        self.Kv = (vel_scale * time_scale) / pos_scale
        self.Ka = (acc_scale * (time_scale ** 2)) / pos_scale
        print(f"[ABCL Init] Scales -> Pos:{pos_scale:.0f}, Vel:{vel_scale:.0f}, Time:{time_scale:.0f}")
        print(f"[ABCL Init] Coefficients -> Kv={self.Kv:.4f}, Ka={self.Ka:.4f}")
        print(f"[ABCL] Initialized with Dimensionless Coeffs: Kv={self.Kv:.4f}, Ka={self.Ka:.4f}")

    def forward(self, middle_cps_norm, total_time_norm, start_state_norm, end_state_norm):
        """
        Args:
            middle_cps_norm: 网络预测的中间控制点 (B, N-6, 3) [归一化]
            total_time_norm: 网络预测的总时间 (B, 1) [归一化]
            start_state_norm: 起始状态 (B, 9) [归一化]
            end_state_norm:   终止状态 (B, 9) [归一化]
            
        Returns:
            final_cps_norm: 完整的控制点序列 (B, N, 3) [归一化]
        """
        # 1. 拆解状态 (全部为归一化量)
        p_s, v_s, a_s = start_state_norm[:, 0:3], start_state_norm[:, 3:6], start_state_norm[:, 6:9]
        p_g, v_g, a_g = end_state_norm[:, 0:3],   end_state_norm[:, 3:6],   end_state_norm[:, 6:9]
        total_time_safe = torch.clamp(total_time_norm, min=self.MIN_TIME_NORM)
        # 2. 计算归一化的 Knot Span (dt)
        # 注意: total_time_norm 是归一化的，所以 dt 也是归一化的
        # dt_norm \in [0, 1] (通常很小, 如 0.01)
        dt = total_time_safe / self.num_segments + 1e-8
        dt_sq = dt ** 2
        
        # 3. 应用无量纲修正因子
        # 原始公式: V * dt
        # 修正公式: V * dt * Kv
        v_term_s = v_s * dt * self.Kv
        a_term_s = a_s * dt_sq * self.Ka
        
        v_term_g = v_g * dt * self.Kv
        a_term_g = a_g * dt_sq * self.Ka

        # ==========================================
        # 4. 计算起始端 3 个控制点 (Start Boundary)
        # ==========================================
        # Inverse Kinematics for Uniform B-spline at u=0
        # Q0 = P - V' + 1/3 A'
        # Q1 = P - 1/6 A'
        # Q2 = P + V' + 1/3 A'
        # 其中 V' = V*dt*Kv, A' = A*dt^2*Ka
        
        q0 = p_s - v_term_s + (1.0 / 3.0) * a_term_s
        q1 = p_s - (1.0 / 6.0) * a_term_s
        q2 = p_s + v_term_s + (1.0 / 3.0) * a_term_s
        
        # ==========================================
        # 5. 计算终止端 3 个控制点 (End Boundary)
        # ==========================================
        # 对称逻辑，注意速度方向
        
        q_last = p_g + v_term_g + (1.0 / 3.0) * a_term_g
        q_second_last = p_g - (1.0 / 6.0) * a_term_g
        q_third_last = p_g - v_term_g + (1.0 / 3.0) * a_term_g

        # 6. 组装
        start_group = torch.stack([q0, q1, q2], dim=1)
        end_group = torch.stack([q_third_last, q_second_last, q_last], dim=1)
        
        final_cps_norm = torch.cat([start_group, middle_cps_norm, end_group], dim=1)
        
        return final_cps_norm

# --------------------------------------------------------
# 验证代码 (Verification)
# --------------------------------------------------------
if __name__ == "__main__":
    import sys
    # 为了验证物理正确性，我们需要 state_normalizer 和 bspline_torch
    # 假设这些文件都在同一目录下
    try:
        from bspline_torch import CubicBSplineTorch
        from dataprocess import StateNormalizer
    except ImportError:
        print("Error: Dependency files missing for verification.")
        sys.exit(1)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"--- Testing Dimensionless ABCL on {device} ---")
    
    # 1. 配置参数 (与 Dataset 一致)
    POS_SCALE = 100000.0
    VEL_SCALE = 450.0
    ACC_SCALE = 20.0
    TIME_SCALE = 500.0
    
    abcl = AnalyticBoundaryConstraintLayer(
        num_total_points=40,
        pos_scale=POS_SCALE, vel_scale=VEL_SCALE, acc_scale=ACC_SCALE, time_scale=TIME_SCALE
    ).to(device)
    
    normalizer = StateNormalizer(
        pos_scale=POS_SCALE, vel_scale=VEL_SCALE, acc_scale=ACC_SCALE, time_scale=TIME_SCALE,
        device=device
    )
    
    bspline = CubicBSplineTorch(device=device)

    # 2. 构造物理测试用例 (Physical Space)
    # 起点: 原点, 速度 150m/s (X轴), 加速度 5m/s^2 (X轴)
    # 物理数值
    start_phys = torch.tensor([[0., 0., 0.,  150., 0., 0.,  5., 0., 0.]], device=device)
    # 终点: 50km处
    end_phys = torch.tensor([[50000., 10000., 0.,  0., 0., 0.,  0., 0., 0.]], device=device)
    # 总时间: 200秒
    T_phys = torch.tensor([[200.0]], device=device)
    
    # 3. 归一化输入 (模拟网络输入)
    start_norm = normalizer.normalize_state(torch.cat([start_phys, end_phys], dim=1))[:, 0:9]
    end_norm = normalizer.normalize_state(torch.cat([start_phys, end_phys], dim=1))[:, 9:18]
    T_norm = normalizer.normalize_time(T_phys)
    
    # 模拟网络预测的中间点 (全0，即在原点附近)
    middle_cps_norm = torch.zeros(1, 34, 3, device=device)
    
    # 4. ABCL 前向计算
    final_cps_norm = abcl(middle_cps_norm, T_norm, start_norm, end_norm)
    
    print(f"ABCL Output Shape: {final_cps_norm.shape}")
    print(f"Start Point Norm (Calc): {final_cps_norm[0,0].tolist()}")
    
    # 5. 反归一化并验证物理属性
    final_cps_phys = normalizer.denormalize_cps(final_cps_norm)
    
    # 使用 B-Spline 工具在物理空间求值
    # 注意: bspline.evaluate 需要物理的 control points 和 物理的 total time
    # 取 t=0 的点 (num_samples=2, 第0个即为起点)
    pos_eval, vel_eval, acc_eval, _ = bspline.evaluate(final_cps_phys, T_phys, num_samples=2)
    
    p0 = pos_eval[0, 0]
    v0 = vel_eval[0, 0]
    a0 = acc_eval[0, 0]
    
    print("\n--- Physical Validation Results ---")
    print(f"Target Pos: {start_phys[0, 0:3].tolist()}")
    print(f"Actual Pos: {p0.tolist()}")
    
    print(f"\nTarget Vel: {start_phys[0, 3:6].tolist()}")
    print(f"Actual Vel: {v0.tolist()}")
    
    print(f"\nTarget Acc: {start_phys[0, 6:9].tolist()}")
    print(f"Actual Acc: {a0.tolist()}")
    
    # 误差判定
    err_v = (v0 - start_phys[0, 3:6]).norm().item()
    err_a = (a0 - start_phys[0, 6:9]).norm().item()
    
    print(f"\nVelocity Error: {err_v:.6f}")
    print(f"Accel Error:    {err_a:.6f}")
    
    if err_v < 1e-3 and err_a < 1e-3:
        print("\n[SUCCESS] Dimensionless ABCL perfectly restores physical kinematics!")
    else:
        print("\n[FAILURE] High error detected. Coefficients might be wrong.")