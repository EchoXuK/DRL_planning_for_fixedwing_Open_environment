import torch
from torch.utils.data import DataLoader
from tqdm import tqdm
import sys
import os

# === 引入项目模块 ===
try:
    from dataprocess import FixedWingDataset
    from bspline_torch import CubicBSplineTorch
except ImportError:
    print("错误: 未找到 dataprocess.py 或 bspline_torch.py。")
    sys.exit(1)

def check_outliers(data_file, label_dir, output_file="dirty_data_report.txt"):
    print(f"正在扫描异常数据 (Outlier Scanning)...")
    print(f"规则定义:")
    print(f"  - Vel  : [180, 500] m/s (Norm)")
    print(f"  - Acc  : [-30, 30] m/s^2 (Component-wise)")
    print(f"  - Pos  : [10000, 100000] m (Max Range)")
    print(f"  - Time : [40, 700] s")

    # 1. 加载数据集 (物理单位)
    dataset = FixedWingDataset(
        data_file_path=data_file,
        label_dir_path=label_dir,
        num_points=40,
        pos_scale=1.0, vel_scale=1.0, acc_scale=1.0, time_scale=1.0,
        device='cpu'
    )
    
    if len(dataset) == 0:
        print("数据集为空。")
        return

    dataloader = DataLoader(dataset, batch_size=1024, shuffle=False, num_workers=4)
    bspline = CubicBSplineTorch(device='cpu')

    # 2. 初始化记录列表 (存储 tuple: (index, value_info))
    viol_vel = []
    viol_acc = []
    viol_pos = []
    viol_time = []
    
    global_offset = 0

    print("开始计算物理量并筛选...")
    
    for batch in tqdm(dataloader):
        # A. 获取数据
        cps_phys = batch['gt_cps_norm'] # (B, N, 3)
        T_phys = batch['gt_T_norm']     # (B, 1)
        valid = batch.get('valid', torch.ones(cps_phys.shape[0], 1))
        
        batch_len = cps_phys.shape[0]
        current_indices = torch.arange(global_offset, global_offset + batch_len, dtype=torch.long)
        
        # 过滤无效标记的数据
        mask = valid.squeeze() > 0.5
        if not mask.any():
            global_offset += batch_len
            continue
            
        cps_batch = cps_phys[mask]
        T_batch = T_phys[mask]
        idx_batch = current_indices[mask]
        
        # 防止计算导数除零
        T_safe = torch.clamp(T_batch, min=0.01)

        # =========================
        # 1. 检查 Time <40~500>
        # =========================
        # T_batch shape: (B, 1)
        t_vals = T_batch.squeeze(1)
        # 找出违规索引
        t_violation_mask = (t_vals < 25.0) | (t_vals > 600.0)
        
        if t_violation_mask.any():
            bad_indices = idx_batch[t_violation_mask]
            bad_values = t_vals[t_violation_mask]
            for idx, val in zip(bad_indices, bad_values):
                viol_time.append((idx.item(), f"{val.item():.2f} s"))

        # =========================
        # 2. 检查 Pos <10000~100000>
        # =========================
        # 计算最大距离 (Max Range from start)
        dists = cps_batch.norm(dim=-1) # (B, N)
        max_dist_per_traj, _ = dists.max(dim=1) # (B,)
        
        p_violation_mask = (max_dist_per_traj < 10000.0) | (max_dist_per_traj > 110000.0)
        
        if p_violation_mask.any():
            bad_indices = idx_batch[p_violation_mask]
            bad_values = max_dist_per_traj[p_violation_mask]
            for idx, val in zip(bad_indices, bad_values):
                viol_pos.append((idx.item(), f"MaxRange={val.item():.0f} m"))

        # =========================
        # 3. 检查 Vel <180-500>
        # =========================
        # 计算速度控制点
        vel_cps = bspline.get_velocity_control_points(cps_batch, T_safe) # (B, N-1, 3)
        v_norms = vel_cps.norm(dim=-1) # (B, N-1)
        
        # 检查每条轨迹的 Min 和 Max
        v_min_vals, _ = v_norms.min(dim=1)
        v_max_vals, _ = v_norms.max(dim=1)
        
        # 违规：最小值小于180 或 最大值大于500
        v_violation_mask = (v_min_vals < 180.0) | (v_max_vals > 500.0)
        
        if v_violation_mask.any():
            bad_indices = idx_batch[v_violation_mask]
            v_min_bad = v_min_vals[v_violation_mask]
            v_max_bad = v_max_vals[v_violation_mask]
            
            for idx, v_min, v_max in zip(bad_indices, v_min_bad, v_max_bad):
                info = []
                if v_min < 180: info.append(f"Min={v_min:.1f}")
                if v_max > 500: info.append(f"Max={v_max:.1f}")
                viol_vel.append((idx.item(), ", ".join(info)))

        # =========================
        # 4. 检查 Acc <-30~30>
        # =========================
        acc_cps = bspline.get_acceleration_control_points(cps_batch, T_safe) # (B, N-2, 3)
        
        # 检查分量 (Component-wise)
        # 只要任意一个点的任意分量超出 [-30, 30]
        # max_val: 整个(N-2, 3)里的最大值
        # min_val: 整个(N-2, 3)里的最小值
        # 展平以便通过 mask 查找
        flat_acc = acc_cps.view(acc_cps.shape[0], -1) # (B, (N-2)*3)
        
        a_max_vals, _ = flat_acc.max(dim=1)
        a_min_vals, _ = flat_acc.min(dim=1)
        
        a_violation_mask = (a_min_vals < -30.0) | (a_max_vals > 30.0)
        
        if a_violation_mask.any():
            bad_indices = idx_batch[a_violation_mask]
            a_min_bad = a_min_vals[a_violation_mask]
            a_max_bad = a_max_vals[a_violation_mask]
            
            for idx, a_min, a_max in zip(bad_indices, a_min_bad, a_max_bad):
                info = []
                if a_min < -30: info.append(f"MinComp={a_min:.1f}")
                if a_max > 30: info.append(f"MaxComp={a_max:.1f}")
                viol_acc.append((idx.item(), ", ".join(info)))

        global_offset += batch_len

    # 3. 写入文件
    print(f"正在写入报告: {output_file} ...")
    
    all_bad_indices = set()
    
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(f"Dataset Outlier Report\n")
        f.write(f"==================================================\n")
        
        # --- Helper Function ---
        def write_section(title, data_list):
            f.write(f"\n>>> LABEL: {title} ({len(data_list)} files)\n")
            f.write("-" * 50 + "\n")
            if len(data_list) == 0:
                f.write("None\n")
            else:
                for idx, info in data_list:
                    filename = f"data/label/{idx}.txt"
                    f.write(f"[{idx}] {filename:<25} | Reason: {info}\n")
                    all_bad_indices.add(filename)
            f.write("=" * 50 + "\n")

        # --- Write Sections ---
        write_section("VELOCITY VIOLATION (Not in 180-500 m/s)", viol_vel)
        write_section("ACCELERATION VIOLATION (Not in -30~30 m/s^2)", viol_acc)
        write_section("POSITION VIOLATION (Range Not in 10k-110k m)", viol_pos)
        write_section("TIME VIOLATION (Not in 25-600 s)", viol_time)
        
        # --- Final Deduplicated List ---
        f.write(f"\n\n##################################################\n")
        f.write(f"FINAL DEDUPLICATED LIST OF BAD FILES (Total: {len(all_bad_indices)})\n")
        f.write(f"##################################################\n")
        
        sorted_files = sorted(list(all_bad_indices), key=lambda x: int(os.path.basename(x).split('.')[0]))
        
        for file_path in sorted_files:
            f.write(f"{file_path}\n")

    print(f"完成！共发现 {len(all_bad_indices)} 个问题文件。详情请查看 {output_file}")

if __name__ == "__main__":
    # 路径配置
    DATA_PATH = "data/data.txt"
    LABEL_PATH = "data/label"
    
    if os.path.exists(DATA_PATH):
        check_outliers(DATA_PATH, LABEL_PATH)
    else:
        print(f"找不到文件: {DATA_PATH}")