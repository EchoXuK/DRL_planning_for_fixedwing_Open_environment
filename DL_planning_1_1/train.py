import os
import time
import torch
import torch.optim as optim
from torch.utils.data import DataLoader
from torch.cuda.amp import GradScaler
from torch.utils.tensorboard import SummaryWriter

# === 引入我们编写的模块 ===
from transformer_model import NeuroSplineTransformer
from loss_functions import NeuroSplineLoss, LossConfig
from dataprocess import FixedWingDataset # 假设上一节的数据集保存为 fixed_wing_dataset.py

# ==============================================================================
# 0. 全局物理尺度配置 (Global Physics Configuration)
#    必须确保 Dataset, Model (ABCL), Loss 使用完全一致的尺度！
# =============================================================================
CONFIG = {
    'pos_scale': 110000.0,  # 110 km
    'vel_scale': 500.0,     # 500 m/s
    'acc_scale': 30.0,      # 30 m/s^2
    'time_scale': 600.0     # 600 s
}

# def update_curriculum(epoch,all_epoch, config: LossConfig):
#     """
#     课程学习调度器
#     """
#     """
#     修正方案一：渐进式物理渗透策略 (Progressive Physics Permeation)
    
#     Phase 1 (0-30): 几何锚定 + 时间热身 + 微量物理疫苗
#     Phase 2 (31-100): 动力学线性预热 (Linear Warm-up)
#     Phase 3 (101-200): 物理精修
#     """
    
#     # === 阶段 1: 几何锚定 (Geometric Anchoring) ===
#     if epoch <= all_epoch*0.3:
#         phase = "Phase 1: Geometric Anchor & Time Warmup"
        
#         # 强力几何与时间监督
#         config.w_expert_pos = 1.0
#         config.w_expert_time = 2.0  # [增强] 强迫网络在初期学会正确的时间量级
        
#         # [核心策略] 微量物理疫苗
#         # 即使在第一阶段，也给极小的物理权重。
#         # 作用：告诉网络 "速度/加速度不要变成无穷大"，防止 Phase 2 切换时梯度休克。
#         config.w_vel = 1e-6 
#         config.w_acc = 1e-6 
        
#         config.w_lat = 0.0
#         config.w_smooth = 0.0
#         config.w_time_reg = 0.01

#     # === 阶段 2: 动力学线性预热 (Dynamics Linear Warm-up) ===
#     elif epoch <= all_epoch*0.8:
#         phase = "Phase 2: Dynamics Linear Warm-up"
        
#         # 计算进度条 (0.0 -> 1.0)
#         start_epoch = all_epoch*0.3
#         end_epoch = all_epoch*0.6
#         progress = (epoch - start_epoch) / (end_epoch - start_epoch)
        
#         # 专家权重：缓慢下坡 (为物理约束让路)
#         # Pos: 1.0 -> 0.5
#         config.w_expert_pos = 1.0 
#         # Time: 2.0 -> 0.5
#         config.w_expert_time = 2.0 - (1.5 * progress)
        
#         # 物理权重：线性爬坡 (从微量到中等)
#         # Vel: 1e-6 -> 0.5
#         config.w_vel = 1e-6 + (0.2 - 1e-6) * progress
#         # Acc: 1e-6 -> 0.5
#         config.w_acc = 1e-6 + (0.1 - 1e-6) * progress
        
#         # 难学的约束：缓慢引入
#         # Lat: 0.0 -> 0.1
#         config.w_lat = 0.0 + (0.1 * progress)
#         # Smooth: 0.0 -> 0.05
#         config.w_smooth = 0.0 + (0.05 * progress)

#     # === 阶段 3: 物理精修 (Physics Refinement) ===
#     else:
#         phase = "Phase 3: Full Physics Refinement"
        
#         # 最终定型参数
#         config.w_expert_pos = 0.5
#         config.w_expert_time = 0.5
        
#         # 全力满足物理约束
#         config.w_vel = 1.0  # [增强]
#         config.w_acc = 1.0  # [增强]
#         config.w_lat = 0.2
#         config.w_smooth = 0.1 # 提高平滑度权重
        
#     return phase
def update_curriculum(epoch, total_epochs, config: LossConfig):
    """
    课程学习调度器 (Curriculum Learning Scheduler)
    策略：几何锚定 -> 动力学注入 -> 物理精修
    """
    
    # 定义阶段边界 (基于 200 Epochs)
    # Phase 1: 0 - 40  (20%)
    # Phase 2: 41 - 120 (40%)
    # Phase 3: 121 - 200 (40%)
    
    phase1_end = int(total_epochs * 0.2)
    phase2_end = int(total_epochs * 0.6)
    
    phase_name = ""
    
    # === 阶段 1: 几何锚定与时间校准 (Geometric Anchoring) ===
    # 目标：无视物理约束，强行学会从起点连到终点，并锁死正确的时间量级
    if epoch <= phase1_end:
        phase_name = "Phase 1: Geometric Anchor (Strong Supervision)"
        
        config.w_expert_pos = 2.0   # 强监督：先学会走对路
        config.w_expert_time = 5.0  # 超强监督：防止初期时间预测偏差导致物理量爆炸
        
        # 物理权重设为微量 (非0)，保持梯度通路，但暂不影响优化方向
        config.w_vel = 1e-6
        config.w_acc = 1e-6
        config.w_lat = 0.0
        config.w_smooth = 0.0       # 初期允许抖动
        config.w_time_reg = 0.0

    # === 阶段 2: 动力学线性注入 (Dynamics Injection) ===
    # 目标：线性地引入物理约束，同时降低对次优数据的盲目模仿
    elif epoch <= phase2_end:
        phase_name = "Phase 2: Dynamics Injection (Linear Transition)"
        
        # 计算当前阶段的进度 [0.0, 1.0]
        progress = (epoch - phase1_end) / (phase2_end - phase1_end)
        
        # 专家权重：线性衰减 (给物理优化腾出空间)
        # Pos: 2.0 -> 0.5
        config.w_expert_pos = 2.0 + (0.5 - 2.0) * progress
        # Time: 5.0 -> 1.0 (时间已稳定，降低权重)
        config.w_expert_time = 5.0 + (1.0 - 5.0) * progress
        
        # 物理权重：线性爬坡
        # Vel/Acc: 1e-6 -> 1.0
        config.w_vel = 1e-6 + (1.0 - 1e-6) * progress
        config.w_acc = 1e-6 + (1.0 - 1e-6) * progress
        config.w_lat = 0.0 + (0.5 - 0.0) * progress
        
        # 平滑项：轻微引入
        config.w_smooth = 0.0 + (0.1 - 0.0) * progress

    # === 阶段 3: 物理精修与平滑优化 (Physics Refinement) ===
    # 目标：弱化模仿，强制物理合规。允许模型修改时间以换取更平滑的轨迹。
    else:
        phase_name = "Phase 3: Physics Refinement (Optimization)"
        
        # 最终定型参数
        config.w_expert_pos = 0.1   # 仅作为“走廊约束”，允许偏离原轨迹以获得更优解
        config.w_expert_time = 0.1  # 允许模型自主调整时间 ("以时间换空间")
        
        # 强力物理约束
        config.w_vel = 2.0          # 严防超速/失速
        config.w_acc = 2.0          # 严防过载
        config.w_lat = 1.0          # 严防侧向过载
        
        # 最大化平滑度 (这是次优变最优的关键)
        config.w_smooth = 0.5       
        config.w_time_reg = 0.05

    return phase_name
def train():
    # 1. 硬件与超参配置
    DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
    BATCH_SIZE = 2048
    LR = 4e-4
    EPOCHS = 200
    NUM_POINTS = 40
    
    # 开启 TF32 加速 (NVIDIA Ampere+)
    torch.set_float32_matmul_precision('high')

    # 初始化 TensorBoard
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    writer = SummaryWriter(log_dir=f"runs/opt_{timestamp}")
    print(f"TensorBoard initialized at 'runs/opt_{timestamp}'")
    print(f"Using Device: {DEVICE} | Batch Size: {BATCH_SIZE}")

    # 2. 准备数据
    DATA_FILE = "data/data.txt"
    LABEL_DIR = "data/label"
    
    if not os.path.exists(DATA_FILE):
        print("Error: Data file not found.")
        return

    # 实例化 Dataset (注意传入 CONFIG)
    dataset = FixedWingDataset(
        DATA_FILE, LABEL_DIR, 
        num_points=NUM_POINTS, 
        device="cpu", # 数据加载在CPU进行，getitem里不需要立即转cuda，交给DataLoader的pin_memory
        **CONFIG      # 传入 pos_scale 等参数 (需修改 Dataset __init__ 接收 kwargs 或直接传参)
    )
    print(f"DEBUG: Dataset length: {len(dataset)}")
    expected_steps = (len(dataset) // BATCH_SIZE) * EPOCHS
    print(f"DEBUG: Expected Total Steps: {expected_steps}")
    dataloader = DataLoader(
        dataset,
        batch_size=BATCH_SIZE,
        shuffle=True,
        drop_last=True,
        num_workers=8,      # 根据 CPU 核数调整
        pin_memory=True,    # 加速 Host -> Device 传输
        persistent_workers=True
    )

    # 3. 初始化模型
    # 注意：为了让 ABCL 层获得正确的尺度，建议修改 transformer_model.py 的 __init__
    # 或者确保 transformer_model.py 中实例化的 ABCL 使用了正确的默认值
    model = NeuroSplineTransformer(
        input_dim=18, 
        num_total_points=NUM_POINTS, 
        device=DEVICE,
        **CONFIG
    ).to(DEVICE)

    # 4. 损失函数与优化器
    loss_config = LossConfig()
    loss_fn = NeuroSplineLoss(loss_config, device=DEVICE,**CONFIG)
    # 确保 Loss 内部的 Normalizer 使用相同的尺度 (如果 Loss 类支持传参最好，否则依赖默认值)
    loss_fn.normalizer.pos_scale = CONFIG['pos_scale']
    loss_fn.normalizer.vel_scale = CONFIG['vel_scale']
    loss_fn.normalizer.acc_scale = CONFIG['acc_scale']
    loss_fn.normalizer.time_scale = CONFIG['time_scale']
    
    optimizer = optim.AdamW(model.parameters(), lr=LR, weight_decay=1e-2)
    scheduler = optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS)
    scaler = torch.amp.GradScaler('cuda')

    global_step = 0

    # 5. 训练循环
    for epoch in range(EPOCHS):
        start_time = time.time()
        phase_name = update_curriculum(epoch,EPOCHS, loss_config)
        loss_fn.config = loss_config # 更新 Loss 权重
        
        model.train()
        epoch_loss = 0.0
        
        for batch_idx, batch_data in enumerate(dataloader):
            # 获取数据 (直接就是归一化好的)
            # state_norm: (B, 18) \in [-1, 1]
            state_in = batch_data['state_norm'].to(DEVICE, non_blocking=True)
            gt_cps = batch_data['gt_cps_norm'].to(DEVICE, non_blocking=True)
            gt_T = batch_data['gt_T_norm'].to(DEVICE, non_blocking=True)
            
            # 标记无效数据 (如果有 valid 字段)
            valid_mask = batch_data.get('valid', torch.ones(BATCH_SIZE, 1)).to(DEVICE)

            optimizer.zero_grad(set_to_none=True)

            with torch.amp.autocast('cuda'):
                # 前向传播 (输出也是归一化的)
                pred_cps, pred_T = model(state_in)
                
                # Loss 计算
                loss, loss_dict = loss_fn(pred_cps, pred_T, gt_cps, gt_T)
                
                # 如果有无效数据，可以在这里 mask 掉 loss (可选)
                # loss = (loss * valid_mask).mean() 

            # 反向传播
            scaler.scale(loss).backward()
            
            # 梯度裁剪 (关键: 防止初期梯度震荡)
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
            
            scaler.step(optimizer)
            scaler.update()

            epoch_loss += loss.item()

            # 日志记录
            if global_step % 10 == 0:
                writer.add_scalar('Train/Total_Loss', loss.item(), global_step)
                writer.add_scalar('Train/LR', optimizer.param_groups[0]['lr'], global_step)
                for k, v in loss_dict.items():
                    writer.add_scalar(f'Details/{k}', v, global_step)
                    
            global_step += 1

        scheduler.step()
        
        # Epoch 统计
        avg_loss = epoch_loss / len(dataloader)
        throughput = len(dataset) / (time.time() - start_time)
        print(f"Epoch [{epoch+1}/{EPOCHS}] | {phase_name}")
        print(f"  Loss: {avg_loss:.6f} | Speed: {throughput:.0f} samples/sec | LR: {optimizer.param_groups[0]['lr']:.2e}")
        
        # 定期保存
        if (epoch + 1) % 50 == 0:
            save_path = f"checkpoints/model_epoch_{epoch+1}.pth"
            os.makedirs("checkpoints", exist_ok=True)
            torch.save(model.state_dict(), save_path)
            print(f"  Model saved to {save_path}")

    writer.close()
    torch.save(model.state_dict(), "neuro_spline_final.pth")
    print("Training complete.")

if __name__ == "__main__":
    train()