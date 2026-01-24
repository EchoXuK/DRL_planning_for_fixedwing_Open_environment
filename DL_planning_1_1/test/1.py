import os

def keep_first_n_lines(file_path, n):
    """
    保留文件的前 n 行，删除之后的所有内容。
    """
    if not os.path.exists(file_path):
        print(f"错误：找不到文件 {file_path}")
        return

    # 1. 读取文件内容
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
    except Exception as e:
        print(f"读取文件出错: {e}")
        return

    original_count = len(lines)
    
    # 如果文件行数本来就少于或等于 n，则不需要处理
    if original_count <= n:
        print(f"文件行数 ({original_count}) 小于等于 {n}，无需删除。")
        return

    # 2. 截取前 n 行
    kept_lines = lines[:n]

    # 3. 覆盖写入原文件
    try:
        with open(file_path, 'w', encoding='utf-8') as f:
            f.writelines(kept_lines)
        print(f"处理完成。")
        print(f"原行数: {original_count}")
        print(f"现行数: {len(kept_lines)}")
        print(f"已删除第 {n} 行之后的内容。")
    except Exception as e:
        print(f"写入文件出错: {e}")

if __name__ == "__main__":
    # --- 配置区域 ---
    target_file = 'data/data.txt'  # 修改为你的文件名
    n = 212                        # 修改为你想要保留的行数
    # ----------------
    
    keep_first_n_lines(target_file, n)