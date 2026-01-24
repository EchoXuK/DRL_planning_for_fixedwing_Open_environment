import os
import sys
import glob
import torch
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec

# 引入你的 B-Spline 模块
try:
    from bspline_torch import CubicBSplineTorch
except ImportError:
    print("错误：请确保 'bspline_torch.py' 在当前目录下。")
    sys.exit(1)

# 配置路径
DATA_FILE = "data/data.txt"
LABEL_DIR = "data/label"

class TrajectoryVisualizer:
    def __init__(self):
        self.device = 'cpu' # 可视化通常不需要GPU
        self.bspline = CubicBSplineTorch(device=self.device)
        
        # 1. 获取所有有效的 Label 文件
        # 假设文件名格式为 "0.txt", "1.txt", ...
        self.label_files = sorted(
            glob.glob(os.path.join(LABEL_DIR, "*.txt")),
            key=lambda x: int(os.path.basename(x).split('.')[0])
        )
        
        if not self.label_files:
            print(f"在 {LABEL_DIR} 中未找到 .txt 文件")
            sys.exit(0)

        # 2. 读取 data.txt 的所有行（缓存到内存，方便修改）
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, 'r') as f:
                self.data_lines = f.readlines()
        else:
            print(f"未找到 {DATA_FILE}")
            self.data_lines = []

        self.current_idx = 0
        self.total_files = len(self.label_files)
        
        # 初始化绘图
        self.fig = plt.figure(figsize=(16, 9))
        self.setup_plot()
        
        # 绑定按键事件
        self.fig.canvas.mpl_connect('key_press_event', self.on_key)
        
        print(f"初始化完成。共加载 {self.total_files} 个样本。")
        print("按 'D' -> 下一个, 'A' -> 上一个")
        print("按 'R' -> 删除当前 Label 文件并清空 data.txt 对应行")
        
        self.refresh_view()
        plt.show()

    def setup_plot(self):
        """配置画布布局"""
        gs = GridSpec(2, 2, figure=self.fig)
        self.ax_3d = self.fig.add_subplot(gs[:, 0], projection='3d') # 左侧大图显示轨迹
        self.ax_vel = self.fig.add_subplot(gs[0, 1]) # 右上显示速度
        self.ax_acc = self.fig.add_subplot(gs[1, 1]) # 右下显示加速度

    def get_file_index(self, filepath):
        """从文件名 'path/to/25.txt' 提取索引 25"""
        basename = os.path.basename(filepath)
        return int(basename.split('.')[0])

    def load_sample(self, filepath):
        """读取单个 Label txt 并计算曲线"""
        try:
            with open(filepath, 'r') as f:
                lines = f.readlines()
            
            # 过滤空行
            lines = [l.strip() for l in lines if l.strip()]
            
            if len(lines) < 4: return None, None, None, "文件行数不足"

            # 解析控制点 (前 N 行)
            # 最后一行通常是 时间步长 dt
            raw_cps = []
            for line in lines[:-1]:
                parts = line.split()
                if len(parts) >= 3:
                    raw_cps.append([float(parts[0]), float(parts[1]), float(parts[2])])
            
            # 解析最后一行的时间
            last_line = lines[-1].split()
            dt_val = float(last_line[0])
            
            # 转换为 Tensor (Batch size = 1)
            cps_tensor = torch.tensor([raw_cps], dtype=torch.float32, device=self.device) # (1, N, 3)
            
            # 计算总时间 T = dt * (N - 3)
            # 注意：bspline_torch 的 evaluate 需要的是 Total Time
            num_points = len(raw_cps)
            total_time_val = dt_val * (num_points - 3)
            time_tensor = torch.tensor([[total_time_val]], dtype=torch.float32, device=self.device)

            # 使用 B-Spline 模块计算稠密点
            # evaluate 返回: pos, vel, acc, times
            pos, vel, acc, t_samples = self.bspline.evaluate(cps_tensor, time_tensor, num_samples=200)
            
            return pos[0], vel[0], acc[0], f"dt={dt_val:.4f}, T={total_time_val:.2f}s"

        except Exception as e:
            print(f"读取错误: {e}")
            return None, None, None, str(e)

    def refresh_view(self):
        """刷新当前界面"""
        if not self.label_files:
            print("所有文件已处理完毕。")
            plt.close()
            return

        # 确保索引安全
        self.current_idx = self.current_idx % len(self.label_files)
        current_file = self.label_files[self.current_idx]
        file_idx_num = self.get_file_index(current_file)
        
        # 清除旧图
        self.ax_3d.clear()
        self.ax_vel.clear()
        self.ax_acc.clear()

        # 加载数据
        pos, vel, acc, info_str = self.load_sample(current_file)

        # 设置标题
        self.fig.suptitle(f"File: {os.path.basename(current_file)} | Index: {file_idx_num} | {info_str}", fontsize=14)

        if pos is not None:
            # 1. 绘制 3D 轨迹
            pos_np = pos.numpy()
            self.ax_3d.plot(pos_np[:, 0], pos_np[:, 1], pos_np[:, 2], label='Trajectory', color='blue')
            # 绘制控制点连线（虚线）
            # 需要重新读取 raw cps 来画控制多边形，这里简略直接用 evaluate 结果
            # 也可以画起点终点
            self.ax_3d.scatter(pos_np[0,0], pos_np[0,1], pos_np[0,2], c='g', marker='^', s=100, label='Start')
            self.ax_3d.scatter(pos_np[-1,0], pos_np[-1,1], pos_np[-1,2], c='r', marker='x', s=100, label='Goal')
            self.ax_3d.legend()
            self.ax_3d.set_xlabel('X')
            self.ax_3d.set_ylabel('Y')
            self.ax_3d.set_zlabel('Z')

            # 2. 绘制速度 (Norm)
            vel_norm = vel.norm(dim=-1).numpy()
            t_axis = np.linspace(0, 1, len(vel_norm)) # 简化 x 轴为比例
            self.ax_vel.plot(t_axis, vel_norm, color='orange')
            self.ax_vel.set_title(f"Velocity Norm (Max: {np.max(vel_norm):.1f} m/s)")
            self.ax_vel.grid(True)
            # 画阈值线
            self.ax_vel.axhline(y=450, color='r', linestyle='--', alpha=0.5)

            # 3. 绘制加速度 (Norm)
            acc_norm = acc.norm(dim=-1).numpy()
            self.ax_acc.plot(t_axis, acc_norm, color='purple')
            self.ax_acc.set_title(f"Acceleration Norm (Max: {np.max(acc_norm):.1f} m/s²)")
            self.ax_acc.grid(True)
        else:
            self.ax_3d.text(0.5, 0.5, 0.5, "Invalid Data", transform=self.ax_3d.transAxes)

        self.fig.canvas.draw()

    def delete_current_data(self):
        """执行删除操作"""
        if not self.label_files: return

        current_file_path = self.label_files[self.current_idx]
        file_idx_num = self.get_file_index(current_file_path)

        print(f"\n>>> 正在删除 ID {file_idx_num} ...")

        # 1. 删除 Label 文件
        try:
            os.remove(current_file_path)
            print(f"  [Deleted] {current_file_path}")
        except OSError as e:
            print(f"  [Error] 删除文件失败: {e}")

        # 2. 修改 data.txt (保留空行)
        if file_idx_num < len(self.data_lines):
            # 将对应行替换为纯换行符，或者注释掉
            # 这里根据你的要求：保留空白行
            self.data_lines[file_idx_num] = "\n" 
            
            # 立即写回 data.txt
            with open(DATA_FILE, 'w') as f:
                f.writelines(self.data_lines)
            print(f"  [Cleaned] data.txt line {file_idx_num} blanked out.")
        else:
            print(f"  [Warning] data.txt 行数不足 (Idx {file_idx_num} >= Lines {len(self.data_lines)})")

        # 3. 从列表中移除当前文件
        self.label_files.pop(self.current_idx)
        
        # 4. 刷新视图 (保持当前 index，自动指向下一个)
        # 如果是最后一个，index 会自动归零（在 refresh_view 处理）
        self.refresh_view()

    def on_key(self, event):
        """按键回调"""
        if event.key == 'd':
            self.current_idx += 1
            self.refresh_view()
        elif event.key == 'a':
            self.current_idx -= 1
            self.refresh_view()
        elif event.key == 'r':
            self.delete_current_data()

if __name__ == "__main__":
    viz = TrajectoryVisualizer()