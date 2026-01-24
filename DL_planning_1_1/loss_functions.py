'''
Author: NEU-XuKuan
Date: 2025-12-30 12:00:00
Description: 损失函数 (无量纲/相对误差修正版)
'''
import torch
import torch.nn as nn
import torch.nn.functional as F
from dataclasses import dataclass

# 引入基础模块
from bspline_torch import CubicBSplineTorch
from dataprocess import StateNormalizer

@dataclass
class LossConfig:
    """
    损失函数配置
    所有物理限制均使用真实物理单位 (m, m/s, m/s^2)
    """
    # --- 权重 (Weights) ---
    w_expert_pos: float = 1.0   # 专家位置 (Normalized MSE)
    w_expert_time: float = 1.0  # 专家时间 (Normalized MSE)
    w_smooth: float = 0.05      # 平滑性 (Relative Jerk)
    w_vel: float = 0.5          # 速度约束 (Relative Violation)
    w_acc: float = 0.5          # 加速度约束 (Relative Violation)
    w_lat: float = 0.2          # 侧向过载 (Relative Violation)
    w_time_reg: float = 0.01    # 时间正则 (Normalized)

    # --- 物理限制 (Physical Limits) ---
    v_max: float = 500.0        # 最大速度 (m/s)
    v_min: float = 180.0         # 最小速度 (m/s) (防失速)
    a_max: float = 30.0         # 最大切向加速度 (m/s^2)
    a_lat_max: float = 9.8      # 最大侧向/法向加速度 (m/s^2)

    # --- 采样参数 ---
    num_samples: int = 100      # 积分采样点数

class NeuroSplineLoss(nn.Module):
    def __init__(self, config: LossConfig, device='cuda',
                 pos_scale=110000.0,
                 vel_scale=500.0,
                 acc_scale=30.0,
                 time_scale=600.0):
        super().__init__()
        self.config = config
        self.device = device
        self.bspline = CubicBSplineTorch(device=device)
        
        print(f"[loss] Scales -> Pos:{pos_scale:.0f}, Vel:{vel_scale:.0f}, Time:{time_scale:.0f}")
        # 实例化 Normalizer 用于内部反归一化 (参数需与 Dataset 保持一致)
        # 建议：这里的 scale 参数最好通过参数传入，目前使用默认值
        self.normalizer = StateNormalizer(
            pos_scale=pos_scale, 
            vel_scale=vel_scale, 
            acc_scale=acc_scale, 
            time_scale=time_scale,
            device=device
        )
    def forward(self, pred_cps_norm, pred_T_norm, gt_cps_norm=None, gt_T_norm=None):
        """
        Args:
            pred_cps_norm: (Batch, N, 3) [-1, 1] (可能是 FP16)
            pred_T_norm:   (Batch, 1)    [0, 1]  (可能是 FP16)
            gt_cps_norm:   (Batch, N, 3) [-1, 1]
            gt_T_norm:     (Batch, 1)    [0, 1]
        """
        loss_dict = {}
        # 初始化总损失为 Float32，确保后续累加精度
        total_loss = torch.tensor(0.0, device=self.device, dtype=torch.float32)

        # ====================================================
        # 1. 专家模仿损失 (Normalized Space)
        #    这部分数值范围小，理论上 FP16 也可以，但为了梯度流统一，
        #    建议也转为 FP32 计算，或者依赖 PyTorch 的自动类型提升。
        # ====================================================
        if gt_cps_norm is not None and self.config.w_expert_pos > 0:
            l_pos = F.mse_loss(pred_cps_norm.float(), gt_cps_norm.float())
            loss_dict['expert_pos'] = l_pos.item()
            total_loss += self.config.w_expert_pos * l_pos

        if gt_T_norm is not None and self.config.w_expert_time > 0:
            l_time = F.mse_loss(pred_T_norm.float(), gt_T_norm.float())
            loss_dict['expert_time'] = l_time.item()
            total_loss += self.config.w_expert_time * l_time

        # ====================================================
        # 2. 物理约束损失 (Physical Space - FP32 MANDATORY)
        #    [CRITICAL FIX]: 强制禁用 autocast，防止 100,000.0 溢出 FP16 (Max 65504)
        # ====================================================
        with torch.amp.autocast('cuda', enabled=False):
            # A. 类型转换: 强制转为 FP32
            pred_cps_norm_f32 = pred_cps_norm.float()
            pred_T_norm_f32 = pred_T_norm.float()
            
            # B. 反归一化 (FP32下安全: 1.0 * 100000.0 = 100000.0)
            # (Batch, N, 3) meters
            pred_cps_phys = self.normalizer.denormalize_cps(pred_cps_norm_f32)
            # (Batch, 1) seconds
            pred_T_phys = self.normalizer.denormalize_time(pred_T_norm_f32)
            
            # 防止时间过小导致除零
            pred_T_phys = torch.clamp(pred_T_phys, min=1.0) 

            # C. 计算 B-Spline 导数控制点 (FP32)
            # Vel Control Points (m/s)
            vel_cps_phys = self.bspline.get_velocity_control_points(pred_cps_phys, pred_T_phys)
            # Acc Control Points (m/s^2)
            acc_cps_phys = self.bspline.get_acceleration_control_points(pred_cps_phys, pred_T_phys)

            # --- D. 速度约束 (Relative Violation) ---
            v_norms = vel_cps_phys.norm(dim=-1) 
            
            # Max Velocity: ReLU(|v| - v_max) / v_max
            v_max_violation = F.relu(v_norms - self.config.v_max) / self.config.v_max
            l_v_max = (v_max_violation ** 2).mean()
            
            # Min Velocity: ReLU(v_min - |v|) / v_min
            v_min_violation = F.relu(self.config.v_min - v_norms) / self.config.v_min
            l_v_min = (v_min_violation ** 2).mean()
            
            l_vel = l_v_max + l_v_min
            loss_dict['vel'] = l_vel.item()
            total_loss += self.config.w_vel * l_vel

            # --- E. 加速度约束 (Relative Violation) ---
            a_norms = acc_cps_phys.norm(dim=-1)
            # Relative Error
            a_violation = F.relu(a_norms - self.config.a_max) / self.config.a_max
            l_acc = (a_violation ** 2).mean()
            
            loss_dict['acc'] = l_acc.item()
            total_loss += self.config.w_acc * l_acc

            # --- F. 平滑性 (Min-Jerk in Normalized Space) ---
            # 虽然是在归一化空间计算，但用 FP32 计算差分更精确，防止下溢
            diff1 = pred_cps_norm_f32[:, 1:] - pred_cps_norm_f32[:, :-1]
            diff2 = diff1[:, 1:] - diff1[:, :-1]
            diff3 = diff2[:, 1:] - diff2[:, :-1]
            l_smooth = (diff3.norm(dim=-1)**2).mean()
            
            loss_dict['smooth'] = l_smooth.item()
            total_loss += self.config.w_smooth * l_smooth

            # --- G. 侧向加速度 (Lateral Acc - Sampling) ---
            # 这一步包含矩阵乘法和 Cross Product，FP16下极易 NaN，必须 FP32
            if self.config.w_lat > 0:
                # 采样物理轨迹
                _, v_sample, a_sample, _ = self.bspline.evaluate(
                    pred_cps_phys, pred_T_phys, num_samples=50 # 降采样加速
                )
                
                # v x a
                cross_prod = torch.linalg.cross(v_sample, a_sample, dim=-1)
                cross_norm = cross_prod.norm(dim=-1) # ||v x a||
                v_norm_sample = v_sample.norm(dim=-1) + 1e-6 # 防止除零
                
                # Constraint: ||v x a|| <= a_lat_max * ||v||
                lhs = cross_norm
                rhs = self.config.a_lat_max * v_norm_sample
                
                violation = F.relu(lhs - rhs)
                
                # 归一化因子 (常数)
                scale_factor = self.config.a_lat_max * self.config.v_max
                l_lat = ((violation / scale_factor) ** 2).mean()
                
                loss_dict['lat'] = l_lat.item()
                total_loss += self.config.w_lat * l_lat

            # --- H. 时间正则 ---
            l_time_reg = (pred_T_norm_f32 ** 2).mean()
            loss_dict['time_reg'] = l_time_reg.item()
            total_loss += self.config.w_time_reg * l_time_reg

        return total_loss, loss_dict

# --------------------------------------------------------
# 验证代码
# --------------------------------------------------------
if __name__ == "__main__":
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Testing NeuroSplineLoss on {device}...")
    
    # 1. 模拟网络输出 (归一化空间)
    # Batch=2, N=40
    # 假设预测点都在 [0, 0.5] 范围内 (对应 0-50km)
    pred_cps_norm = torch.linspace(0, 0.5, 40, device=device).view(1, 40, 1).expand(2, -1, 3).clone()
    pred_cps_norm.requires_grad = True
    
    # 假设预测时间 Norm=0.2 (对应 100s)
    pred_T_norm = torch.tensor([[0.2], [0.2]], device=device, requires_grad=True)
    
    # 2. 模拟 GT (归一化空间)
    gt_cps_norm = pred_cps_norm.detach().clone()
    gt_T_norm = pred_T_norm.detach().clone()
    
    # 3. 初始化 Loss
    config = LossConfig()
    loss_fn = NeuroSplineLoss(config, device=device)
    
    # 4. 前向计算
    loss, loss_dict = loss_fn(pred_cps_norm, pred_T_norm, gt_cps_norm, gt_T_norm)
    
    print("\n--- Loss Breakdown (Should be small) ---")
    for k, v in loss_dict.items():
        print(f"{k:<15}: {v:.6f}")
    
    print(f"Total Loss     : {loss.item():.6f}")
    
    # 5. 测试梯度爆炸情况
    loss.backward()
    print(f"\n--- Gradient Check ---")
    g_norm = pred_cps_norm.grad.norm().item()
    print(f"Grad Norm      : {g_norm:.6f}")
    
    if g_norm < 10.0:
        print("[SUCCESS] Gradients are stable (not exploding).")
    else:
        print("[WARNING] Gradients might be too large.")
        
    # 6. 测试物理违规捕获
    print("\n--- Testing Physics Violation ---")
    # 构造一个极速飞行的情况: Norm=1.0 (100km), Time=0.01 (5s) -> V = 20000 m/s
    # 这应该触发巨大的 Vel Loss
    fast_cps = torch.linspace(0, 1.0, 40, device=device).view(1, 40, 1).expand(1, -1, 3)
    fast_time = torch.tensor([[0.01]], device=device) # very fast
    
    _, d_fast = loss_fn(fast_cps, fast_time)
    print(f"Fast Traj Vel Loss: {d_fast['vel']:.6f} (Should be > 0)")