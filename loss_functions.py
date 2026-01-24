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




# ==============================================================================
# Curriculum Gated Loss (Phase-Based Strong → Weak → Self Supervision)
# 课程门控损失 - 实现阶段性解耦的渐进式学习
# ==============================================================================

class CurriculumGatedLoss(nn.Module):
    """
    课程门控损失函数
    
    通过时间门控 (Time Gating) 实现 强监督 → 弱监督 → 自监督 的渐进式学习。
    
    阶段设计:
        Phase 1 (τ ∈ [0, phase1_end]): 强监督模仿
            - L_geometry: ON (主导) - 学习专家轨迹的形状
            - L_dynamics: ON (微弱) - 轻度正则化防止过拟合
            - L_smooth: OFF - 不干扰专家模仿
            
        Phase 2 (τ ∈ [phase1_end, phase2_end]): 弱监督约束
            - L_geometry: 衰减 (1.0 → 0.1) - 逐渐"放开手"
            - L_dynamics: 增强 - 模型学习自主满足物理约束
            - L_smooth: 微弱引入 - 开始能量优化
            
        Phase 3 (τ ∈ [phase2_end, 1.0]): 自监督能量优化
            - L_geometry: 极微弱 (~0.02) - 锚定防发散
            - L_dynamics: 严格 - 硬约束
            - L_smooth: 主导 - 能量最优化
    
    理论优势:
        1. 解决目标冲突: 不同阶段优化不同目标，避免梯度冲突
        2. 课程涌现: 被动(Uncertainty) → 主动(Curriculum) 控制
        3. 可解释性: 阶段明确，易于调试
    """
    
    def __init__(self, config: LossConfig, device='cuda',
                 pos_scale=110000.0, vel_scale=500.0, 
                 acc_scale=30.0, time_scale=600.0,
                 # Curriculum parameters
                 phase1_end=0.3, phase2_end=0.7, transition_k=20.0,
                 use_uncertainty_within_phase=True):
        super().__init__()
        self.config = config
        self.device = device
        self.bspline = CubicBSplineTorch(device=device)
        
        # Normalizer for physical space calculations
        self.normalizer = StateNormalizer(
            pos_scale=pos_scale, vel_scale=vel_scale, 
            acc_scale=acc_scale, time_scale=time_scale, device=device
        )
        
        # Curriculum parameters
        self.phase1_end = phase1_end
        self.phase2_end = phase2_end
        self.transition_k = transition_k
        self.use_uncertainty_within_phase = use_uncertainty_within_phase
        
        # 用于 Dynamics 组内的不确定性加权 (可选)
        if use_uncertainty_within_phase:
            # 只对 vel, acc, lat 三个子任务使用不确定性加权
            self.log_var_vel = nn.Parameter(torch.zeros(1, device=device))
            self.log_var_acc = nn.Parameter(torch.zeros(1, device=device))
            self.log_var_lat = nn.Parameter(torch.zeros(1, device=device))
        
        print(f"[CurriculumGatedLoss] Phase boundaries: "
              f"Phase1=[0, {phase1_end}], Phase2=[{phase1_end}, {phase2_end}], "
              f"Phase3=[{phase2_end}, 1.0]")
        print(f"[CurriculumGatedLoss] Transition smoothness k={transition_k}")
        print(f"[CurriculumGatedLoss] Uncertainty within Dynamics: {use_uncertainty_within_phase}")
    
    def _sigmoid_gate(self, tau, center):
        """Sigmoid 平滑门控函数"""
        # Returns ~0 when tau << center, ~1 when tau >> center
        return torch.sigmoid(torch.tensor(self.transition_k * (tau - center)))
    
    def get_phase_weights(self, tau):
        """
        根据训练进度 τ 计算各任务组的权重 (优化版)
        
        基于 DL_planning_1_1 成功经验的优化:
        1. 强化初期几何锚定: 1.0 → 3.0 (对齐1_1的pos:2.0+time:5.0)
        2. 延迟物理约束引入: 0.1 → 1e-5 (对齐1_1的微量疫苗策略)
        3. 增强平滑度优化: 0.5 → 0.8 (Phase3更强的能量优化)
        
        Args:
            tau: 训练进度 = current_epoch / total_epochs, ∈ [0, 1]
            
        Returns:
            w_geo, w_dyn, w_smooth: 三组任务的权重
            
        权重演化:
            Phase 1 (τ∈[0, 0.2]): w_geo=3.0, w_dyn=1e-5, w_smooth=0.0
            Phase 2 (τ∈[0.2, 0.6]): w_geo→0.5, w_dyn→1.5, w_smooth=0.0
            Phase 3 (τ∈[0.6, 1.0]): w_geo→0.05, w_dyn=1.5, w_smooth→0.8
        """
        # Gate functions for phase transitions
        gate_phase1 = self._sigmoid_gate(tau, self.phase1_end)   # 0→1 around phase1_end
        gate_phase2 = self._sigmoid_gate(tau, self.phase2_end)   # 0→1 around phase2_end
        
        # --- Geometry (Expert Imitation) ---
        # [优化] 强化初期监督: 3.0 → 0.5 → 0.05
        # Phase1: 3.0 (强监督，锁定几何和时间)
        # Phase2: 3.0 → 0.5 (线性衰减，保持指导)
        # Phase3: 0.5 → 0.05 (微弱锚定，防发散)
        w_geo_base = 3.0  # 提升到3.0，对齐1_1版本的强监督强度
        w_geo = w_geo_base * (1.0 - 0.833 * gate_phase1)  # 3.0 → 0.5
        w_geo = w_geo * (1.0 - 0.90 * gate_phase2)        # 0.5 → 0.05
        
        # --- Dynamics (Physical Constraints) ---
        # [优化] 延迟引入: 1e-5 → 1.5
        # Phase1: 1e-5 (极微量"物理疫苗"，仅保持梯度通路，不干扰几何学习)
        # Phase2: 1e-5 → 1.5 (线性爬坡到主导地位)
        # Phase3: 1.5 (保持强约束)
        w_dyn_min = 1e-5  # 对齐1_1的微量策略 (原0.1造成梯度冲突)
        w_dyn_max = 1.5   # 提升到1.5，Phase3更强的物理约束
        w_dyn = w_dyn_min + (w_dyn_max - w_dyn_min) * gate_phase1
        
        # --- Smooth (Energy/Jerk) ---
        # [优化] 增强能量优化: 0.5 → 0.8
        # Phase1+2: 0.0 (完全不干扰)
        # Phase3: 0.0 → 0.8 (更强的平滑度优化)
        w_smooth_max = 0.8  # 提升到0.8
        w_smooth = w_smooth_max * gate_phase2
        
        return w_geo.item(), w_dyn.item(), w_smooth.item()
    
    def get_current_phase(self, tau):
        """返回当前阶段名称 (用于日志)"""
        if tau < self.phase1_end:
            return "Phase1_StrongSupervision"
        elif tau < self.phase2_end:
            return "Phase2_WeakSupervision"
        else:
            return "Phase3_SelfSupervision"
    
    def forward(self, pred_cps_norm, pred_T_norm, gt_cps_norm=None, gt_T_norm=None, tau=0.0):
        """
        前向计算
        
        Args:
            pred_cps_norm: (Batch, N, 3) 预测控制点 [归一化]
            pred_T_norm:   (Batch, 1) 预测时间 [归一化]
            gt_cps_norm:   (Batch, N, 3) 真实控制点 [归一化]
            gt_T_norm:     (Batch, 1) 真实时间 [归一化]
            tau:           训练进度 = epoch / total_epochs
            
        Returns:
            total_loss: 标量
            loss_dict: 包含各项损失和权重的字典
        """
        loss_dict = {}
        
        # 获取当前阶段权重
        w_geo, w_dyn, w_smooth = self.get_phase_weights(tau)
        loss_dict['w_geometry'] = w_geo
        loss_dict['w_dynamics'] = w_dyn
        loss_dict['w_smooth'] = w_smooth
        loss_dict['phase'] = 1 if tau < self.phase1_end else (2 if tau < self.phase2_end else 3)
        
        # ====================================================
        # 1. Geometry Loss (专家模仿)
        # ====================================================
        l_geo = torch.tensor(0.0, device=self.device, dtype=torch.float32)
        
        if gt_cps_norm is not None:
            l_pos = F.mse_loss(pred_cps_norm.float(), gt_cps_norm.float())
            loss_dict['expert_pos'] = l_pos.item()
            l_geo = l_geo + l_pos
        
        if gt_T_norm is not None:
            l_time = F.mse_loss(pred_T_norm.float(), gt_T_norm.float())
            loss_dict['expert_time'] = l_time.item()
            l_geo = l_geo + l_time
        
        loss_dict['group_geometry'] = l_geo.item()
        
        # ====================================================
        # 2. Dynamics Loss (物理约束)
        # ====================================================
        l_dyn = torch.tensor(0.0, device=self.device, dtype=torch.float32)
        
        with torch.amp.autocast('cuda', enabled=False):
            pred_cps_norm_f32 = pred_cps_norm.float()
            pred_T_norm_f32 = pred_T_norm.float()
            
            # 反归一化到物理空间
            pred_cps_phys = self.normalizer.denormalize_cps(pred_cps_norm_f32)
            pred_T_phys = torch.clamp(self.normalizer.denormalize_time(pred_T_norm_f32), min=1.0)
            
            # 计算导数控制点
            vel_cps = self.bspline.get_velocity_control_points(pred_cps_phys, pred_T_phys)
            acc_cps = self.bspline.get_acceleration_control_points(pred_cps_phys, pred_T_phys)
            
            # --- 速度约束 ---
            v_norms = vel_cps.norm(dim=-1)
            v_max_viol = F.relu(v_norms - self.config.v_max) / self.config.v_max
            v_min_viol = F.relu(self.config.v_min - v_norms) / self.config.v_min
            l_vel = (v_max_viol ** 2).mean() + (v_min_viol ** 2).mean()
            loss_dict['vel'] = l_vel.item()
            
            # --- 加速度约束 ---
            a_norms = acc_cps.norm(dim=-1)
            a_viol = F.relu(a_norms - self.config.a_max) / self.config.a_max
            l_acc = (a_viol ** 2).mean()
            loss_dict['acc'] = l_acc.item()
            
            # --- 侧向加速度约束 ---
            _, v_sample, a_sample, _ = self.bspline.evaluate(pred_cps_phys, pred_T_phys, num_samples=50)
            cross_prod = torch.linalg.cross(v_sample, a_sample, dim=-1)
            cross_norm = cross_prod.norm(dim=-1)
            v_norm_sample = v_sample.norm(dim=-1) + 1e-6
            lat_viol = F.relu(cross_norm - self.config.a_lat_max * v_norm_sample)
            scale_factor = self.config.a_lat_max * self.config.v_max
            l_lat = ((lat_viol / scale_factor) ** 2).mean()
            loss_dict['lat'] = l_lat.item()
            
            # 组合 Dynamics 损失
            if self.use_uncertainty_within_phase:
                # 使用不确定性加权组合 vel, acc, lat
                w_vel = 0.5 * torch.exp(-self.log_var_vel)
                w_acc = 0.5 * torch.exp(-self.log_var_acc)
                w_lat = 0.5 * torch.exp(-self.log_var_lat)
                
                l_dyn = (w_vel * l_vel + 0.5 * self.log_var_vel +
                         w_acc * l_acc + 0.5 * self.log_var_acc +
                         w_lat * l_lat + 0.5 * self.log_var_lat)
                
                loss_dict['sigma_vel'] = torch.exp(0.5 * self.log_var_vel).item()
                loss_dict['sigma_acc'] = torch.exp(0.5 * self.log_var_acc).item()
                loss_dict['sigma_lat'] = torch.exp(0.5 * self.log_var_lat).item()
            else:
                l_dyn = l_vel + l_acc + l_lat
        
        loss_dict['group_dynamics'] = l_dyn.item() if isinstance(l_dyn, torch.Tensor) else l_dyn
        
        # ====================================================
        # 3. Smooth Loss (能量优化)
        # ====================================================
        l_smooth_group = torch.tensor(0.0, device=self.device, dtype=torch.float32)
        
        with torch.amp.autocast('cuda', enabled=False):
            # Jerk 最小化 (三阶差分)
            diff1 = pred_cps_norm_f32[:, 1:] - pred_cps_norm_f32[:, :-1]
            diff2 = diff1[:, 1:] - diff1[:, :-1]
            diff3 = diff2[:, 1:] - diff2[:, :-1]
            l_smooth = (diff3.norm(dim=-1) ** 2).mean()
            loss_dict['smooth'] = l_smooth.item()
            l_smooth_group = l_smooth_group + l_smooth
            
            # 时间正则
            l_time_reg = (pred_T_norm_f32 ** 2).mean()
            loss_dict['time_reg'] = l_time_reg.item()
            l_smooth_group = l_smooth_group + 0.1 * l_time_reg
        
        loss_dict['group_smooth'] = l_smooth_group.item()
        
        # ====================================================
        # 4. 组合总损失 (应用门控权重)
        # ====================================================
        total_loss = w_geo * l_geo + w_dyn * l_dyn + w_smooth * l_smooth_group
        
        return total_loss.squeeze() if isinstance(total_loss, torch.Tensor) else total_loss, loss_dict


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