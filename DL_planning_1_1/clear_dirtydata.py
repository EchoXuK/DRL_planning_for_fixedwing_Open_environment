'''
Author: NEU-XuKuan
Date: 2025-12-31 22:12:00
LastEditors: NEU-XuKuan
LastEditTime: 2025-12-31 22:30:49
Description: 东北大学-XuKuan
'''
import os

def clean_dataset():
    # 定义文件路径
    report_path = 'dirty_data_report.txt'
    data_txt_path = os.path.join('data', 'data.txt')
    
    # 检查报告文件是否存在
    if not os.path.exists(report_path):
        print(f"错误: 找不到文件 {report_path}")
        return

    # 1. 读取 dirty_data_report.txt 并收集要删除的索引
    indices_to_clear = []
    
    with open(report_path, 'r', encoding='utf-8') as f:
        # 读取非空行
        dirty_files = [line.strip() for line in f if line.strip()]

    print(f"开始处理，共发现 {len(dirty_files)} 个脏数据记录...")

    # 2. 删除 label 下的文件并解析索引
    for file_path in dirty_files:
        # 处理路径分隔符以适配不同操作系统
        full_path = os.path.normpath(file_path)
        
        # 尝试删除文件
        if os.path.exists(full_path):
            try:
                os.remove(full_path)
                print(f"[已删除] 文件: {full_path}")
            except OSError as e:
                print(f"[删除失败] {full_path}: {e}")
        else:
            print(f"[跳过] 文件不存在: {full_path}")

        # 解析文件名以获取 data.txt 的对应行索引
        # 例如: data/label/60.txt -> 文件名 60.txt -> 索引 60
        try:
            basename = os.path.basename(full_path) # 拿到 60.txt
            name_without_ext = os.path.splitext(basename)[0] # 拿到 60
            index = int(name_without_ext)
            indices_to_clear.append(index)
        except ValueError:
            print(f"[警告] 无法从路径解析索引: {file_path}")

    # 3. 修改 data.txt 内容
    if os.path.exists(data_txt_path):
        print(f"正在修改 {data_txt_path} ...")
        
        with open(data_txt_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        
        cleared_count = 0
        for idx in indices_to_clear:
            if 0 <= idx < len(lines):
                # 将该行替换为仅包含换行符，保留空白行
                lines[idx] = '\n' 
                cleared_count += 1
            else:
                print(f"[越界] 索引 {idx} 超出 data.txt 行数范围")
        
        # 回写文件
        with open(data_txt_path, 'w', encoding='utf-8') as f:
            f.writelines(lines)
            
        print(f"处理完成。已清空 data.txt 中的 {cleared_count} 行内容。")
    else:
        print(f"错误: 找不到数据文件 {data_txt_path}")

if __name__ == "__main__":
    # 建议在运行前备份 data/data.txt
    clean_dataset()