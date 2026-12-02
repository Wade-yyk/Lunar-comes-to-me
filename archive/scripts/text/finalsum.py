import os

# 要合并的文件范围
start = 1
end = 27

# 要跳过的文件序号
skip = {2, 15}

# 输出文件名
output_path = "merged.txt"

all_parts = []
first = True

for i in range(start, end + 1):
    if i in skip:
        continue

    filename = f"{i}.txt"

    if not os.path.exists(filename):
        print(f"未找到文件：{filename}（跳过）")
        continue

    with open(filename, "r", encoding="utf-8") as f:
        content = f.read().rstrip()

    # 在两个文件之间插入分割（避免开头多一个空分隔）
    if not first:
        all_parts.append("")  # 空行分隔一下
    first = False

    # 用文件名作为分割标记
    all_parts.append(f"===== {filename} =====")
    all_parts.append(content)

    print(f"已读取：{filename}")

# 合并写入一个文件
with open(output_path, "w", encoding="utf-8") as f:
    f.write("\n".join(all_parts) + "\n")

print(f"\n全部完成！已生成合并文件：{output_path}")
