'''
Author: NEU-XuKuan
Date: 2025-12-31 22:12:00
LastEditors: NEU-XuKuan
LastEditTime: 2026-01-13 14:30:00
Description: 数据清理工具 - 优化版 (读取config.yaml配置)

功能:
    1. 读取 dirty_data.txt 中的文件列表
    2. 删除对应的 label/*.txt 文件
    3. 清空 data.txt 中对应行 (保留空白行)
'''
import os
import sys

# 引入配置加载器
try:
    from config_loader import load_config
except ImportError:
    print("错误: 无法导入 config_loader。请确保 config_loader.py 在当前目录下。")
    sys.exit(1)


def clean_dataset():
    """
    根据 dirty_data.txt 清理数据集
    
    操作:
        1. 删除 label/*.txt 文件
        2. 将 data.txt 对应行替换为空行 (保留行号对齐)
    """
    # =========================================
    # 1. 加载配置
    # =========================================
    print("=" * 60)
    print("数据清理工具 (Dirty Data Cleaner)")
    print("=" * 60)
    
    config = load_config()
    
    data_file_path = config.data.data_file
    label_dir_path = config.data.label_dir
    dirty_data_path = "dirty_data.txt"  # 由 check_scale.py 生成
    
    print(f"\n数据文件: {data_file_path}")
    print(f"标签目录: {label_dir_path}")
    print(f"脏数据列表: {dirty_data_path}")
    print("=" * 60)
    
    # =========================================
    # 2. 检查文件是否存在
    # =========================================
    if not os.path.exists(dirty_data_path):
        print(f"\n[错误] 找不到文件: {dirty_data_path}")
        print("请先运行 check_scale.py 生成 dirty_data.txt")
        return
    
    if not os.path.exists(data_file_path):
        print(f"\n[错误] 找不到数据文件: {data_file_path}")
        return
    
    # =========================================
    # 3. 读取 dirty_data.txt
    # =========================================
    with open(dirty_data_path, 'r', encoding='utf-8') as f:
        dirty_files = [line.strip() for line in f if line.strip()]
    
    if len(dirty_files) == 0:
        print("\n[信息] dirty_data.txt 为空，无需清理。")
        return
    
    print(f"\n发现 {len(dirty_files)} 个脏数据文件需要清理...")
    
    # 提示用户确认
    print("\n[警告] 此操作将:")
    print(f"  - 删除 {len(dirty_files)} 个 label 文件")
    print(f"  - 清空 data.txt 中对应的 {len(dirty_files)} 行")
    print("\n建议在运行前备份数据!")
    
    user_input = input("\n是否继续? (y/n): ").strip().lower()
    if user_input != 'y':
        print("已取消操作。")
        return
    
    # =========================================
    # 4. 解析索引并删除 label 文件
    # =========================================
    indices_to_clear = []
    deleted_count = 0
    skipped_count = 0
    
    print("\n开始删除 label 文件...")
    
    for file_path in dirty_files:
        # 规范化路径 (处理 / 和 \ 混用问题)
        full_path = os.path.normpath(file_path)
        
        # 尝试删除文件
        if os.path.exists(full_path):
            try:
                os.remove(full_path)
                deleted_count += 1
            except OSError as e:
                print(f"  [删除失败] {full_path}: {e}")
        else:
            skipped_count += 1
        
        # 解析文件名获取索引
        # 例如: F:\...\label\60.txt -> 60
        try:
            basename = os.path.basename(full_path)  # 60.txt
            name_without_ext = os.path.splitext(basename)[0]  # 60
            index = int(name_without_ext)
            indices_to_clear.append(index)
        except ValueError:
            print(f"  [警告] 无法解析索引: {file_path}")
    
    print(f"\n  已删除: {deleted_count} 个文件")
    print(f"  跳过 (不存在): {skipped_count} 个文件")
    
    # =========================================
    # 5. 修改 data.txt
    # =========================================
    print(f"\n正在修改 data.txt...")
    
    with open(data_file_path, 'r', encoding='utf-8') as f:
        lines = f.readlines()
    
    original_line_count = len(lines)
    cleared_count = 0
    out_of_range_count = 0
    
    for idx in indices_to_clear:
        if 0 <= idx < len(lines):
            # 保留换行符，清空内容
            lines[idx] = '\n'
            cleared_count += 1
        else:
            out_of_range_count += 1
    
    # 回写文件
    with open(data_file_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    
    print(f"  原始行数: {original_line_count}")
    print(f"  已清空: {cleared_count} 行")
    if out_of_range_count > 0:
        print(f"  [警告] 索引越界: {out_of_range_count} 个")
    
    # =========================================
    # 6. 完成报告
    # =========================================
    print("\n" + "=" * 60)
    print("清理完成!")
    print(f"  - 删除 label 文件: {deleted_count}")
    print(f"  - 清空 data.txt 行: {cleared_count}")
    print("=" * 60)


if __name__ == "__main__":
    clean_dataset()