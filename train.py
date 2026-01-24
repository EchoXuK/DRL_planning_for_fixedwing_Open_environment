import os
import time
import torch
import torch.optim as optim
from torch.utils.data import DataLoader
from torch.cuda.amp import GradScaler
from torch.utils.tensorboard import SummaryWriter

# === 引入我们编写的模块 ===
from transformer_model import NeuroSplineTransformer
from loss_functions import NeuroSplineLoss, CurriculumGatedLoss, LossConfig
from dataprocess import FixedWingDataset
from config_loader import load_config

# ==============================================================================
# 课程学习调度器 (Curriculum Learning Scheduler) - 从 DL_planning_1_1 移植
# 已验证可收敛的成功方法
# ==============================================================================
def update_curriculum(epoch, total_epochs, config: LossConfig, curriculum_config):
    """
    课程学习调度器 (Curriculum Learning Scheduler)
    策略：几何锚定 -> 动力学注入 -> 物理精修
    
    参数从 config.yaml 的 curriculum.phase1/phase2_target/phase3 读取
    """
    
    # 从配置读取阶段边界
    phase1_end = int(total_epochs * curriculum_config.phase1_end)
    phase2_end = int(total_epochs * curriculum_config.phase2_end)
    
    phase_name = ""
    
    # === 阶段 1: 几何锚定与时间校准 (Geometric Anchoring) ===
    if epoch <= phase1_end:
        phase_name = "Phase 1: Geometric Anchor (Strong Supervision)"
        
        # 从配置加载权重
        p1 = curriculum_config.phase1
        config.w_expert_pos = p1.w_expert_pos
        config.w_expert_time = p1.w_expert_time
        config.w_vel = p1.w_vel
        config.w_acc = p1.w_acc
        config.w_lat = p1.w_lat
        config.w_smooth = p1.w_smooth
        config.w_time_reg = p1.w_time_reg

    # === 阶段 2: 动力学线性注入 (Dynamics Injection) ===
    elif epoch <= phase2_end:
        phase_name = "Phase 2: Dynamics Injection (Linear Transition)"
        
        # 计算当前阶段的进度 [0.0, 1.0]
        progress = (epoch - phase1_end) / (phase2_end - phase1_end)
        
        # 从配置读取起点和终点
        p1 = curriculum_config.phase1
        p2_target = curriculum_config.phase2_target
        
        # 线性插值
        config.w_expert_pos = p1.w_expert_pos + (p2_target.w_expert_pos - p1.w_expert_pos) * progress
        config.w_expert_time = p1.w_expert_time + (p2_target.w_expert_time - p1.w_expert_time) * progress
        config.w_vel = p1.w_vel + (p2_target.w_vel - p1.w_vel) * progress
        config.w_acc = p1.w_acc + (p2_target.w_acc - p1.w_acc) * progress
        config.w_lat = p1.w_lat + (p2_target.w_lat - p1.w_lat) * progress
        config.w_smooth = p1.w_smooth + (p2_target.w_smooth - p1.w_smooth) * progress

    # === 阶段 3: 物理精修与平滑优化 (Physics Refinement) ===
    else:
        phase_name = "Phase 3: Physics Refinement (Optimization)"
        
        # 从配置加载权重
        p3 = curriculum_config.phase3
        config.w_expert_pos = p3.w_expert_pos
        config.w_expert_time = p3.w_expert_time
        config.w_vel = p3.w_vel
        config.w_acc = p3.w_acc
        config.w_lat = p3.w_lat
        config.w_smooth = p3.w_smooth
        config.w_time_reg = p3.w_time_reg

    return phase_name


# ==============================================================================
# 0. 加载统一配置 (从 config.yaml)
# ==============================================================================
_config = load_config()
SCALES = _config.scales.to_dict()  # 转换为字典，方便 **kwargs 传参

# ==============================================================================
# 课程学习配置: 支持 CurriculumGatedLoss 和 UncertaintyWeightedLoss 两种模式
# 通过 config.yaml 中的 curriculum.enabled 控制
# ==============================================================================

def train():
    # 1. 硬件与超参配置 (从统一配置加载)
    DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
    BATCH_SIZE = _config.training.batch_size
    LR = _config.training.lr
    EPOCHS = _config.training.epochs
    NUM_POINTS = _config.model.num_points
    
    # 开启 TF32 加速 (NVIDIA Ampere+)
    torch.set_float32_matmul_precision('high')

    # 初始化 TensorBoard
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    curriculum_strategy = _config.curriculum.strategy
    writer = SummaryWriter(log_dir=f"runs/{curriculum_strategy}_{timestamp}")
    print(f"TensorBoard initialized at 'runs/{curriculum_strategy}_{timestamp}'")
    print(f"Using Device: {DEVICE} | Batch Size: {BATCH_SIZE}")
    print(f"Curriculum Strategy: {curriculum_strategy}")

    # 2. 准备数据 (从统一配置加载路径)
    DATA_FILE = _config.data.data_file
    LABEL_DIR = _config.data.label_dir
    
    if not os.path.exists(DATA_FILE):
        print("Error: Data file not found.")
        return

    # 实例化 Dataset (使用统一 SCALES 配置)
    dataset = FixedWingDataset(
        DATA_FILE, LABEL_DIR, 
        num_points=NUM_POINTS, 
        device="cpu",
        **SCALES  # 从 config.yaml 加载的尺度参数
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
        input_dim=_config.model.input_dim, 
        num_total_points=NUM_POINTS, 
        device=DEVICE,
        **SCALES  # 从 config.yaml 加载的尺度参数
    ).to(DEVICE)

    # 4. 损失函数与优化器
    loss_config = LossConfig(
        v_max=_config.physics.v_max,
        v_min=_config.physics.v_min,
        a_max=_config.physics.a_max,
        a_lat_max=_config.physics.a_lat_max
    )
    
    # 根据配置选择损失函数和课程学习策略
    if curriculum_strategy == "gated_loss":
        # [实验性] 使用 CurriculumGatedLoss 实现 强监督→弱监督→自监督
        loss_fn = CurriculumGatedLoss(
            loss_config, device=DEVICE, **SCALES,
            phase1_end=_config.curriculum.phase1_end,
            phase2_end=_config.curriculum.phase2_end,
            transition_k=_config.curriculum.gated.transition_k,
            use_uncertainty_within_phase=_config.curriculum.gated.use_uncertainty_within_phase
        )
        print(f"[Train] Using CurriculumGatedLoss with phase-based gating")
        
        # CurriculumGatedLoss 有可学习参数，需要加入优化器
        optimizer = optim.AdamW(
            list(model.parameters()) + list(loss_fn.parameters()),
            lr=LR, 
            weight_decay=_config.training.weight_decay
        )
    
    elif curriculum_strategy == "update_curriculum":
        # [已验证] 使用 NeuroSplineLoss + update_curriculum 函数式课程学习
        loss_fn = NeuroSplineLoss(loss_config, device=DEVICE, **SCALES)
        print(f"[Train] Using NeuroSplineLoss with update_curriculum scheduler (DL_planning_1_1 proven method)")
        
        # 基础损失函数无可学习参数
        optimizer = optim.AdamW(
            model.parameters(),
            lr=LR, 
            weight_decay=_config.training.weight_decay
        )
    
    else:  # "none" or invalid
        # 不使用课程学习，使用固定权重
        loss_fn = NeuroSplineLoss(loss_config, device=DEVICE, **SCALES)
        print(f"[Train] Using NeuroSplineLoss with fixed weights (no curriculum)")
        
        optimizer = optim.AdamW(
            model.parameters(),
            lr=LR, 
            weight_decay=_config.training.weight_decay
        )
    
    scheduler = optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS)
    scaler = torch.amp.GradScaler('cuda')
    global_step = 0

    # 5. 训练循环
    for epoch in range(EPOCHS):
        start_time = time.time()
        
        # 计算训练进度 tau ∈ [0, 1]
        tau = epoch / EPOCHS
        
        # 根据策略更新课程学习权重
        if curriculum_strategy == "update_curriculum":
            phase_name = update_curriculum(epoch, EPOCHS, loss_config, _config.curriculum)
            loss_fn.config = loss_config  # 更新损失函数的权重配置
        elif curriculum_strategy == "gated_loss":
            phase_name = loss_fn.get_current_phase(tau)
        else:
            phase_name = "Fixed Weights"
        
        model.train()
        # loss_fn 不应该调用 .train()，它内部的 bspline/normalizer 不需要梯度
        # 调用 .train() 会导致这些对象的中间计算被追踪，造成 GPU 内存溢出
        epoch_loss = 0.0
        
        for batch_idx, batch_data in enumerate(dataloader):
            state_in = batch_data['state_norm'].to(DEVICE, non_blocking=True)
            gt_cps = batch_data['gt_cps_norm'].to(DEVICE, non_blocking=True)
            gt_T = batch_data['gt_T_norm'].to(DEVICE, non_blocking=True)
            valid_mask = batch_data.get('valid', torch.ones(BATCH_SIZE, 1)).to(DEVICE)

            optimizer.zero_grad(set_to_none=True)

            with torch.amp.autocast('cuda'):
                pred_cps, pred_T = model(state_in)
                
                # Loss 计算 - 根据策略传递不同参数
                if curriculum_strategy == "gated_loss":
                    loss, loss_dict = loss_fn(pred_cps, pred_T, gt_cps, gt_T, tau=tau)
                else:
                    loss, loss_dict = loss_fn(pred_cps, pred_T, gt_cps, gt_T) 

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