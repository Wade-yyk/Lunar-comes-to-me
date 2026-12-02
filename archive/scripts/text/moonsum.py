import os

# 要合并的文件列表（按顺序）
files_to_merge = [
    1, 10, 11,
    21, 22, 23, 24, 25, 26, 27
]

output_path = "moon.txt"
all_parts = []

first = True

for i in files_to_merge:
    filename = f"{i}.txt"

    if not os.path.exists(filename):
        print(f"未找到文件：{filename}（跳过）")
        continue

    with open(filename, "r", encoding="utf-8") as f:
        content = f.read().rstrip()

    # 在文件之间插入空行
    if not first:
        all_parts.append("")
    first = False

    # 分割标记
    all_parts.append(f"===== {filename} =====")
    all_parts.append(content)

    print(f"已读取：{filename}")

# 写合并结果
with open(output_path, "w", encoding="utf-8") as f:
    f.write("\n".join(all_parts) + "\n")

print(f"\n合并完成！已生成文件：{output_path}")
