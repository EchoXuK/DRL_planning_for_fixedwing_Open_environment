'''
Author: NEU-XuKuan
Date: 2026-01-12
Description: 数据质量检查工具 - 优化版
功能:
    1. 统计各数据的最大值最小值 -> data_ana.txt
    2. 按类记录违规数据 -> dirty_data_report.txt
    3. 纯列表记录所有违规数据 -> dirty_data.txt
'''
import torch
from torch.utils.data import DataLoader
from tqdm import tqdm
import sys
import os
from datetime import datetime

# === 引入项目模块 ===
try:
    from dataprocess import FixedWingDataset
    from bspline_torch import CubicBSplineTorch
    from config_loader import load_config
except ImportError as e:
    print(f"错误: 模块导入失败 - {e}")
    sys.exit(1)


def analyze_dataset(config):
    """
    数据集分析与异常检测主函数
    
    Args:
        config: 从 config.yaml 加载的配置对象
    """
    # 从配置加载路径和阈值
    data_file = config.data.data_file
    label_dir = config.data.label_dir
    
    # 物理约束阈值
    v_max = config.physics.v_max
    v_min = config.physics.v_min
    a_max = config.physics.a_max
    
    # 位置和时间的合理范围 (可以考虑加入 config.yaml)
    pos_min = 10000.0    # 10 km
    pos_max = config.scales.pos_scale  # 110 km
    time_min = 25.0      # 25 s
    time_max = config.scales.time_scale  # 600 s
    
    print("=" * 60)
    print("数据质量检查工具 (Data Quality Checker)")
    print("=" * 60)
    print(f"数据文件: {data_file}")
    print(f"标签目录: {label_dir}")
    print(f"\n约束阈值 (从 config.yaml 加载):")
    print(f"  - 速度: [{v_min:.0f}, {v_max:.0f}] m/s")
    print(f"  - 加速度: [-{a_max:.0f}, {a_max:.0f}] m/s²")
    print(f"  - 位置范围: [{pos_min/1000:.0f}k, {pos_max/1000:.0f}k] m")
    print(f"  - 时间范围: [{time_min:.0f}, {time_max:.0f}] s")
    print("=" * 60)

    # 检查文件是否存在
    if not os.path.exists(data_file):
        print(f"错误: 找不到数据文件 {data_file}")
        return
    
    # 加载数据集 (使用 scale=1.0 获取原始物理单位)
    dataset = FixedWingDataset(
        data_file_path=data_file,
        label_dir_path=label_dir,
        num_points=config.model.num_points,
        pos_scale=1.0, vel_scale=1.0, acc_scale=1.0, time_scale=1.0,
        device='cpu'
    )
    
    if len(dataset) == 0:
        print("数据集为空。")
        return
    
    print(f"\n加载数据集: {len(dataset)} 条样本")
    
    dataloader = DataLoader(dataset, batch_size=1024, shuffle=False, num_workers=4)
    bspline = CubicBSplineTorch(device='cpu')
    
    # ========================================
    # 初始化统计变量
    # ========================================
    
    # 全局统计 (用于 data_ana.txt)
    stats = {
        'vel_min': float('inf'),
        'vel_max': float('-inf'),
        'acc_min': float('inf'),
        'acc_max': float('-inf'),
        'pos_max': float('-inf'),
        'pos_min': float('inf'),
        'time_min': float('inf'),
        'time_max': float('-inf'),
        'total_valid': 0,
    }
    
    # 分布统计 (收集所有值用于计算百分位数)
    distributions = {
        'vel_min_per_traj': [],   # 每条轨迹的最小速度
        'vel_max_per_traj': [],   # 每条轨迹的最大速度
        'acc_min_per_traj': [],   # 每条轨迹的最小加速度
        'acc_max_per_traj': [],   # 每条轨迹的最大加速度
        'pos_max_per_traj': [],   # 每条轨迹的最大位移
        'time_per_traj': [],      # 每条轨迹的时间
    }
    
    # 违规记录 (用于 dirty_data_report.txt)
    violations = {
        'velocity': [],    # (idx, info)
        'acceleration': [],
        'position': [],
        'time': [],
    }
    
    global_offset = 0
    
    # ========================================
    # 遍历数据集
    # ========================================
    print("\n开始分析数据...")
    
    for batch in tqdm(dataloader, desc="Processing"):
        cps_phys = batch['gt_cps_norm']  # (B, N, 3) - 物理单位
        T_phys = batch['gt_T_norm']       # (B, 1) - 物理单位
        valid = batch.get('valid', torch.ones(cps_phys.shape[0], 1))
        
        batch_len = cps_phys.shape[0]
        current_indices = torch.arange(global_offset, global_offset + batch_len, dtype=torch.long)
        
        # 过滤无效数据
        mask = valid.squeeze() > 0.5
        if not mask.any():
            global_offset += batch_len
            continue
        
        cps_batch = cps_phys[mask]
        T_batch = T_phys[mask]
        idx_batch = current_indices[mask]
        stats['total_valid'] += mask.sum().item()
        
        # 防止除零
        T_safe = torch.clamp(T_batch, min=0.01)
        
        # ---- 1. 时间统计与检查 ----
        t_vals = T_batch.squeeze(1)
        stats['time_min'] = min(stats['time_min'], t_vals.min().item())
        stats['time_max'] = max(stats['time_max'], t_vals.max().item())
        distributions['time_per_traj'].extend(t_vals.tolist())  # 收集分布
        
        t_violation_mask = (t_vals < time_min) | (t_vals > time_max)
        if t_violation_mask.any():
            for idx, val in zip(idx_batch[t_violation_mask], t_vals[t_violation_mask]):
                violations['time'].append((idx.item(), f"{val.item():.2f} s"))
        
        # ---- 2. 位置统计与检查 ----
        dists = cps_batch.norm(dim=-1)  # (B, N)
        max_dist_per_traj, _ = dists.max(dim=1)
        min_dist_per_traj, _ = dists.min(dim=1)
        
        stats['pos_max'] = max(stats['pos_max'], max_dist_per_traj.max().item())
        stats['pos_min'] = min(stats['pos_min'], min_dist_per_traj.min().item())
        distributions['pos_max_per_traj'].extend(max_dist_per_traj.tolist())  # 收集分布
        
        p_violation_mask = (max_dist_per_traj < pos_min) | (max_dist_per_traj > pos_max)
        if p_violation_mask.any():
            for idx, val in zip(idx_batch[p_violation_mask], max_dist_per_traj[p_violation_mask]):
                violations['position'].append((idx.item(), f"MaxRange={val.item():.0f} m"))
        
        # ---- 3. 速度统计与检查 ----
        vel_cps = bspline.get_velocity_control_points(cps_batch, T_safe)
        v_norms = vel_cps.norm(dim=-1)
        
        v_min_vals, _ = v_norms.min(dim=1)
        v_max_vals, _ = v_norms.max(dim=1)
        
        stats['vel_min'] = min(stats['vel_min'], v_min_vals.min().item())
        stats['vel_max'] = max(stats['vel_max'], v_max_vals.max().item())
        distributions['vel_min_per_traj'].extend(v_min_vals.tolist())  # 收集分布
        distributions['vel_max_per_traj'].extend(v_max_vals.tolist())
        
        v_violation_mask = (v_min_vals < v_min) | (v_max_vals > v_max)
        if v_violation_mask.any():
            for idx, v_lo, v_hi in zip(idx_batch[v_violation_mask], 
                                        v_min_vals[v_violation_mask], 
                                        v_max_vals[v_violation_mask]):
                info = []
                if v_lo < v_min: info.append(f"Min={v_lo.item():.1f}")
                if v_hi > v_max: info.append(f"Max={v_hi.item():.1f}")
                violations['velocity'].append((idx.item(), ", ".join(info)))
        
        # ---- 4. 加速度统计与检查 ----
        acc_cps = bspline.get_acceleration_control_points(cps_batch, T_safe)
        flat_acc = acc_cps.view(acc_cps.shape[0], -1)
        
        a_max_vals, _ = flat_acc.max(dim=1)
        a_min_vals, _ = flat_acc.min(dim=1)
        
        stats['acc_max'] = max(stats['acc_max'], a_max_vals.max().item())
        stats['acc_min'] = min(stats['acc_min'], a_min_vals.min().item())
        distributions['acc_min_per_traj'].extend(a_min_vals.tolist())  # 收集分布
        distributions['acc_max_per_traj'].extend(a_max_vals.tolist())
        
        a_violation_mask = (a_min_vals < -a_max) | (a_max_vals > a_max)
        if a_violation_mask.any():
            for idx, a_lo, a_hi in zip(idx_batch[a_violation_mask], 
                                        a_min_vals[a_violation_mask], 
                                        a_max_vals[a_violation_mask]):
                info = []
                if a_lo < -a_max: info.append(f"Min={a_lo.item():.1f}")
                if a_hi > a_max: info.append(f"Max={a_hi.item():.1f}")
                violations['acceleration'].append((idx.item(), ", ".join(info)))
        
        global_offset += batch_len
    
    # ========================================
    # 写入报告文件
    # ========================================
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    # 转换为 numpy 用于计算百分位数
    import numpy as np
    
    def compute_percentiles(data):
        """计算关键百分位数"""
        if len(data) == 0:
            return {'p1': 0, 'p5': 0, 'p25': 0, 'p50': 0, 'p75': 0, 'p95': 0, 'p99': 0, 'mean': 0, 'std': 0}
        arr = np.array(data)
        return {
            'p1': np.percentile(arr, 1),
            'p5': np.percentile(arr, 5),
            'p25': np.percentile(arr, 25),
            'p50': np.percentile(arr, 50),
            'p75': np.percentile(arr, 75),
            'p95': np.percentile(arr, 95),
            'p99': np.percentile(arr, 99),
            'mean': np.mean(arr),
            'std': np.std(arr),
        }
    
    def compute_histogram(data, bins=10, width=40):
        """计算并生成 ASCII 直方图"""
        if len(data) == 0:
            return "  (No data)\n"
        arr = np.array(data)
        counts, edges = np.histogram(arr, bins=bins)
        max_count = max(counts) if max(counts) > 0 else 1
        lines = []
        for i, count in enumerate(counts):
            bar_len = int((count / max_count) * width)
            bar = '█' * bar_len
            lines.append(f"  [{edges[i]:>10.1f} - {edges[i+1]:>10.1f}] {bar} ({count})")
        return "\n".join(lines)
    
    # --- 1. data_ana.txt: 数据统计报告 ---
    with open("data_ana.txt", 'w', encoding='utf-8') as f:
        f.write(f"Dataset Analysis Report\n")
        f.write(f"Generated: {timestamp}\n")
        f.write("=" * 70 + "\n\n")
        
        f.write(f"Total Valid Samples: {stats['total_valid']}\n\n")
        
        # === 基础统计 ===
        f.write("=" * 70 + "\n")
        f.write("BASIC STATISTICS (Min/Max)\n")
        f.write("=" * 70 + "\n")
        f.write(f"{'Quantity':<25} {'Min':>15} {'Max':>15}\n")
        f.write("-" * 70 + "\n")
        f.write(f"{'Velocity (m/s)':<25} {stats['vel_min']:>15.2f} {stats['vel_max']:>15.2f}\n")
        f.write(f"{'Acceleration (m/s²)':<25} {stats['acc_min']:>15.2f} {stats['acc_max']:>15.2f}\n")
        f.write(f"{'Position (m)':<25} {stats['pos_min']:>15.2f} {stats['pos_max']:>15.2f}\n")
        f.write(f"{'Time (s)':<25} {stats['time_min']:>15.2f} {stats['time_max']:>15.2f}\n")
        f.write("-" * 70 + "\n\n")
        
        # === 分布统计 (百分位数) ===
        f.write("=" * 70 + "\n")
        f.write("DISTRIBUTION STATISTICS (Percentiles)\n")
        f.write("=" * 70 + "\n")
        
        def write_percentile_section(name, data, unit=""):
            p = compute_percentiles(data)
            f.write(f"\n>>> {name} ({len(data)} samples) {unit}\n")
            f.write("-" * 50 + "\n")
            f.write(f"  Mean ± Std:  {p['mean']:.2f} ± {p['std']:.2f}\n")
            f.write(f"  P1:  {p['p1']:>10.2f}   P5:  {p['p5']:>10.2f}\n")
            f.write(f"  P25: {p['p25']:>10.2f}   P50: {p['p50']:>10.2f} (Median)\n")
            f.write(f"  P75: {p['p75']:>10.2f}   P95: {p['p95']:>10.2f}\n")
            f.write(f"  P99: {p['p99']:>10.2f}\n")
        
        write_percentile_section("Time per Trajectory", distributions['time_per_traj'], "(seconds)")
        write_percentile_section("Max Position per Trajectory", distributions['pos_max_per_traj'], "(meters)")
        write_percentile_section("Min Velocity per Trajectory", distributions['vel_min_per_traj'], "(m/s)")
        write_percentile_section("Max Velocity per Trajectory", distributions['vel_max_per_traj'], "(m/s)")
        write_percentile_section("Min Acceleration per Trajectory", distributions['acc_min_per_traj'], "(m/s²)")
        write_percentile_section("Max Acceleration per Trajectory", distributions['acc_max_per_traj'], "(m/s²)")
        
        # === 直方图 ===
        f.write("\n\n" + "=" * 70 + "\n")
        f.write("HISTOGRAMS\n")
        f.write("=" * 70 + "\n")
        
        f.write("\n>>> Time Distribution (seconds)\n")
        f.write(compute_histogram(distributions['time_per_traj']) + "\n")
        
        f.write("\n>>> Max Position Distribution (meters)\n")
        f.write(compute_histogram(distributions['pos_max_per_traj']) + "\n")
        
        f.write("\n>>> Max Velocity Distribution (m/s)\n")
        f.write(compute_histogram(distributions['vel_max_per_traj']) + "\n")
        
        f.write("\n>>> Max Acceleration Distribution (m/s²)\n")
        f.write(compute_histogram(distributions['acc_max_per_traj']) + "\n")
        
        # === 约束阈值 ===
        f.write("\n\n" + "=" * 70 + "\n")
        f.write("CONSTRAINT THRESHOLDS (from config.yaml)\n")
        f.write("=" * 70 + "\n")
        f.write(f"  Velocity: [{v_min:.0f}, {v_max:.0f}] m/s\n")
        f.write(f"  Acceleration: [-{a_max:.0f}, {a_max:.0f}] m/s²\n")
        f.write(f"  Position: [{pos_min/1000:.0f}k, {pos_max/1000:.0f}k] m\n")
        f.write(f"  Time: [{time_min:.0f}, {time_max:.0f}] s\n")
    
    print(f"\n[✓] 统计报告已保存: data_ana.txt (含分布与直方图)")
    
    # --- 2. dirty_data_report.txt: 分类违规报告 ---
    all_bad_files = set()
    
    with open("dirty_data_report.txt", 'w', encoding='utf-8') as f:
        f.write(f"Dataset Outlier Report (By Category)\n")
        f.write(f"Generated: {timestamp}\n")
        f.write("=" * 60 + "\n")
        
        def write_section(title, data_list, threshold_info):
            f.write(f"\n>>> {title}\n")
            f.write(f"    Threshold: {threshold_info}\n")
            f.write(f"    Violations: {len(data_list)}\n")
            f.write("-" * 60 + "\n")
            
            if len(data_list) == 0:
                f.write("    None\n")
            else:
                for idx, info in data_list:
                    filepath = f"{label_dir}/{idx}.txt"
                    f.write(f"    [{idx:>6}] {filepath:<30} | {info}\n")
                    all_bad_files.add(filepath)
            f.write("=" * 60 + "\n")
        
        write_section("VELOCITY VIOLATION", violations['velocity'], f"[{v_min:.0f}, {v_max:.0f}] m/s")
        write_section("ACCELERATION VIOLATION", violations['acceleration'], f"[-{a_max:.0f}, {a_max:.0f}] m/s²")
        write_section("POSITION VIOLATION", violations['position'], f"[{pos_min/1000:.0f}k, {pos_max/1000:.0f}k] m")
        write_section("TIME VIOLATION", violations['time'], f"[{time_min:.0f}, {time_max:.0f}] s")
        
        # 汇总
        f.write(f"\n{'#' * 60}\n")
        f.write(f"SUMMARY: {len(all_bad_files)} unique bad files detected\n")
        f.write(f"{'#' * 60}\n")
    
    print(f"[✓] 分类报告已保存: dirty_data_report.txt")
    
    # --- 3. dirty_data.txt: 纯列表 ---
    sorted_files = sorted(list(all_bad_files), key=lambda x: int(os.path.basename(x).split('.')[0]))
    
    with open("dirty_data.txt", 'w', encoding='utf-8') as f:
        for filepath in sorted_files:
            f.write(f"{filepath}\n")
    
    print(f"[✓] 违规文件列表已保存: dirty_data.txt ({len(sorted_files)} files)")
    
    # 打印摘要
    print("\n" + "=" * 60)
    print("分析完成!")
    print(f"  - 有效样本数: {stats['total_valid']}")
    print(f"  - 速度违规: {len(violations['velocity'])}")
    print(f"  - 加速度违规: {len(violations['acceleration'])}")
    print(f"  - 位置违规: {len(violations['position'])}")
    print(f"  - 时间违规: {len(violations['time'])}")
    print(f"  - 去重后总违规文件: {len(all_bad_files)}")
    print("=" * 60)


if __name__ == "__main__":
    # 从 config.yaml 加载配置
    config = load_config()
    analyze_dataset(config)