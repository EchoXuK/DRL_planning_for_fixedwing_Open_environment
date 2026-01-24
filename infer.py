'''
Author: NEU-XuKuan
Date: 2025-12-30 14:00:00
Description: 模型推理与可视化脚本 (含性能基准测试与指定行可视化)
'''
import torch
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
import time
import os

# === 引入依赖模块 ===
from transformer_model import NeuroSplineTransformer
from bspline_torch import CubicBSplineTorch
from dataprocess import StateNormalizer
from config_loader import load_config

# ==============================================================================
# 1. 加载统一配置 (与 train.py 共享 config.yaml)
# ==============================================================================
_config = load_config()
SCALES = _config.scales.to_dict()

# ==============================================================================
# 2. 坐标转换工具 (Global <-> Local)
# ==============================================================================
def get_rotation_matrix(v_start):
    """根据初速度方向构建旋转矩阵 R (Global to Local)"""
    yaw = torch.atan2(v_start[1], v_start[0] + 1e-6)
    cy = torch.cos(yaw)
    sy = torch.sin(yaw)
    
    R_T = torch.tensor([
        [cy,  sy, 0],
        [-sy, cy, 0],
        [0,   0,  1]
    ], device=v_start.device, dtype=torch.float32)
    
    R_inv = R_T.T
    return R_T, R_inv

# ==============================================================================
# 3. 推理引擎类
# ==============================================================================
class TrajectoryPlanner:
    def __init__(self, model_path, device='cuda', config=None):
        self.device = device
        # 使用传入的 config 或全局配置
        self._config = config if config is not None else _config
        self.scales = self._config.scales
        self.physics = self._config.physics  # [新增] 保存物理约束配置
        
        print(f"Loading model from {model_path}...")
        
        self.model = NeuroSplineTransformer(
            input_dim=self._config.model.input_dim, 
            num_total_points=self._config.model.num_points, 
            device=device,
            **self.scales.to_dict()  # 使用统一的 scales 配置
        ).to(device)
        
        if os.path.exists(model_path):
            checkpoint = torch.load(model_path, map_location=device)
            self.model.load_state_dict(checkpoint)
        else:
            print(f"Warning: Model path {model_path} not found. Using random weights.")
            
        self.model.eval()
        
        self.normalizer = StateNormalizer(
            pos_scale=self.scales.pos_scale,
            vel_scale=self.scales.vel_scale,
            acc_scale=self.scales.acc_scale,
            time_scale=self.scales.time_scale,
            device=device
        )
        self.bspline = CubicBSplineTorch(device=device)
        print("Planner initialized successfully.")

    @torch.no_grad()
    def plan(self, start_state, end_state):
        # ... (保持原有的 plan 方法不变) ...
        # --- A. 数据预处理 ---
        s_vec = torch.tensor(start_state, dtype=torch.float32, device=self.device)
        e_vec = torch.tensor(end_state, dtype=torch.float32, device=self.device)
        
        p_s, v_s, a_s = s_vec[0:3], s_vec[3:6], s_vec[6:9]
        p_g, v_g, a_g = e_vec[0:3], e_vec[3:6], e_vec[6:9]
        
        R_T, R_inv = get_rotation_matrix(v_s)
        p_origin = p_s.clone()
        
        def to_local(vec, is_pos=False):
            if is_pos: vec = vec - p_origin
            return torch.matmul(R_T, vec.unsqueeze(1)).squeeze(1)

        state_local = torch.cat([
            to_local(p_s, True), to_local(v_s), to_local(a_s),
            to_local(p_g, True), to_local(v_g), to_local(a_g)
        ]).unsqueeze(0)
        
        state_norm = self.normalizer.normalize_state(state_local)
        
        # --- B. 模型推理 ---
        pred_cps_norm, pred_T_norm = self.model(state_norm)
        
        # --- C. 后处理 ---
        cps_local = self.normalizer.denormalize_cps(pred_cps_norm)
        T_phys = self.normalizer.denormalize_time(pred_T_norm)
        
        pos_local, vel_local, acc_local, times = self.bspline.evaluate(cps_local, T_phys, num_samples=100)
        
        def to_global(batch_vecs, is_pos=False):
            res = torch.matmul(batch_vecs, R_inv.T) 
            if is_pos:
                res = res + p_origin.view(1, 1, 3)
            return res

        pos_global = to_global(pos_local, is_pos=True).squeeze(0).cpu().numpy()
        vel_global = to_global(vel_local).squeeze(0).cpu().numpy()
        acc_global = to_global(acc_local).squeeze(0).cpu().numpy()
        t_seq = times.squeeze(0).cpu().numpy()
        cps_global = to_global(cps_local, is_pos=True).squeeze(0).cpu().numpy()
        
        return {
            'pos': pos_global,
            'vel': vel_global,
            'acc': acc_global,
            'time': t_seq,
            'cps': cps_global,
            'total_time': T_phys.item()
        }

    def benchmark_inference(self, data_file="data/data.txt", num_samples=100):
        # ... (保持 benchmark_inference 不变) ...
        print(f"\n>>> Starting Benchmark: Reading {num_samples} samples from {data_file}...")
        if not os.path.exists(data_file):
            print(f"Error: Data file {data_file} not found.")
            return

        tasks = []
        with open(data_file, 'r') as f:
            lines = f.readlines()
            for line in lines:
                if len(tasks) >= num_samples:
                    break
                line = line.replace("0.00000.000000", "0.00000 0.000000")
                parts = line.strip().split()
                if len(parts) >= 18:
                    try:
                        vals = [float(x) for x in parts[:18]]
                        tasks.append(vals)
                    except ValueError:
                        continue
        
        real_count = len(tasks)
        print(f"Loaded {real_count} valid tasks. Starting warm-up...")

        if real_count > 0:
            self.plan(tasks[0][:9], tasks[0][9:18])
        torch.cuda.synchronize() if self.device == 'cuda' else None

        print("Running Inference Loop...")
        start_time = time.time()
        for task in tasks:
            _ = self.plan(task[:9], task[9:18])
            
        torch.cuda.synchronize() if self.device == 'cuda' else None
        end_time = time.time()
        
        total_time = end_time - start_time
        fps = real_count / total_time
        latency_ms = (total_time / real_count) * 1000

        print("-" * 40)
        print(f"Total Time : {total_time:.4f} s")
        print(f"Sample Cnt : {real_count}")
        print(f"Throughput : {fps:.2f} FPS")
        print(f"Avg Latency: {latency_ms:.2f} ms")
        print("-" * 40 + "\n")

    def visualize_from_file_lines(self, data_file, line_indices):
        """
        [新增] 读取 data.txt 中指定的行号进行推理并可视化
        Args:
            data_file: 数据文件路径
            line_indices: 需要可视化的行号列表 (从0开始), 例如 [0, 5, 10]
        """
        print(f"\n>>> Visualizing specific lines {line_indices} from {data_file}...")
        
        if not os.path.exists(data_file):
            print(f"Error: File {data_file} not found.")
            return

        target_indices = set(line_indices)
        
        with open(data_file, 'r') as f:
            # 使用 enumerate 仅遍历一次文件
            for i, line in enumerate(f):
                if i in target_indices:
                    print(f"Processing Line [{i}]...")
                    
                    # 1. 解析数据
                    line = line.replace("0.00000.000000", "0.00000 0.000000") # 修复数据粘连
                    parts = line.strip().split()
                    
                    if len(parts) < 18:
                        print(f"  Warning: Line {i} format error (len={len(parts)}). Skipping.")
                        continue
                        
                    try:
                        vals = [float(x) for x in parts[:18]]
                        start_state = vals[:9]
                        end_state = vals[9:18]
                        
                        # 2. 推理
                        traj_data = self.plan(start_state, end_state)
                        
                        # 3. 可视化
                        print(f"  Inference done. T_pred={traj_data['total_time']:.2f}s. Showing plot...")
                        visualize_trajectory(traj_data, start_state, end_state, self.physics)
                        
                    except ValueError:
                        print(f"  Error: Could not parse floats in line {i}.")
                        continue

# ==============================================================================
# 4. 可视化工具 (保持不变)
# ==============================================================================
def visualize_trajectory(traj_data, start_state, end_state, physics_config=None):
    """可视化轨迹
    
    Args:
        traj_data: 轨迹数据字典
        start_state: 起点状态
        end_state: 终点状态
        physics_config: 物理约束配置（可选，用于显示约束线）
    """
    pos = traj_data['pos']
    vel = traj_data['vel']
    acc = traj_data['acc']
    cps = traj_data['cps']
    t = traj_data['time']
    
    # 使用传入的物理配置或默认值
    if physics_config is None:
        physics_config = _config.physics
    
    v_norm = np.linalg.norm(vel, axis=1)
    a_norm = np.linalg.norm(acc, axis=1)
    
    fig = plt.figure(figsize=(18, 6))
    
    # 3D 轨迹
    ax1 = fig.add_subplot(131, projection='3d')
    ax1.plot(pos[:,0], pos[:,1], pos[:,2], 'b-', label='Trajectory', linewidth=2)
    ax1.plot(cps[:,0], cps[:,1], cps[:,2], 'r.--', label='Control Points', alpha=0.3)
    ax1.scatter(start_state[0], start_state[1], start_state[2], c='g', s=100, marker='^', label='Start')
    ax1.scatter(end_state[0], end_state[1], end_state[2], c='r', s=100, marker='*', label='Goal')
    ax1.set_title(f'3D Trajectory (T={traj_data["total_time"]:.2f}s)')
    ax1.set_xlabel('X (m)')
    ax1.set_ylabel('Y (m)')
    ax1.set_zlabel('Z (m)')
    ax1.legend()
    
    # 速度
    ax2 = fig.add_subplot(132)
    ax2.plot(t, v_norm, 'g-', linewidth=2)
    ax2.axhline(y=physics_config.v_max, color='r', linestyle='--', label=f'V_max={physics_config.v_max}')
    ax2.axhline(y=physics_config.v_min, color='orange', linestyle='--', label=f'V_min={physics_config.v_min}')
    ax2.set_title('Velocity Profile')
    ax2.set_xlabel('Time (s)')
    ax2.set_ylabel('Speed (m/s)')
    ax2.grid(True)
    ax2.legend()
    
    # 加速度
    ax3 = fig.add_subplot(133)
    ax3.plot(t, a_norm, 'm-', linewidth=2)
    ax3.axhline(y=physics_config.a_max, color='r', linestyle='--', label=f'A_max={physics_config.a_max}')
    ax3.set_title('Acceleration Profile')
    ax3.set_xlabel('Time (s)')
    ax3.set_ylabel('Accel (m/s^2)')
    ax3.grid(True)
    ax3.legend()
    
    plt.tight_layout()
    plt.show()

# ==============================================================================
# 5. 主程序入口
# ==============================================================================
if __name__ == "__main__":
    # 从 config 读取所有路径和参数
    MODEL_PATH = "checkpoints\model_epoch_300.pth"
    DATA_FILE = _config.data.data_file  # 从 config 读取数据路径
    
    planner = TrajectoryPlanner(MODEL_PATH)
    
    # 1. 运行性能基准测试 (前100条)
    planner.benchmark_inference(DATA_FILE, num_samples=100)

    # 2. [新增] 读取 data.txt 的特定行进行可视化 (例如: 第0行, 第10行, 第50行)
    #    你可以修改列表中的数字来查看不同的样本
    planner.visualize_from_file_lines(DATA_FILE, line_indices=[4000, 10000, 20000, 30000, 40000, 47000,47600])

    # 3. 手动定义任务测试 (保持不变)
    start_1 = [0, 0, 0,   0, 300, 0,   0, 0, 0]
    end_1   = [50000, 0, 0, 400, 0, 0, 0, 0, 0]
    
    start_2 = [0, 0, 0,     0, 350, 0,    0, 0, 0]
    end_2   = [30000, 30000, 3000, 350, 0, 0, 0, 0, 0]
    
    print("\n--- Running Manual Task 1 ---")
    traj1 = planner.plan(start_1, end_1)
    visualize_trajectory(traj1, start_1, end_1)
    
    print("\n--- Running Manual Task 2 ---")
    traj2 = planner.plan(start_2, end_2)
    visualize_trajectory(traj2, start_2, end_2)