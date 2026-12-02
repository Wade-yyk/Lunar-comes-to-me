import re
import os

def normalize_speaker_tag(text):
    """
    将【名字】转换成 名字：
    但保留【旁白】不变
    """
    def repl(match):
        name = match.group(1)
        if name == "旁白":
            return "【旁白】"
        else:
            return f"{name}："   # 转换成名字加冒号格式

    # 处理【xxxx】
    text = re.sub(r"【([^】]+)】", repl, text)
    return text


def split_and_overwrite(path):
    """对单个 txt 文件执行分行并覆盖写回"""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read().strip()

    # 先转换角色标签
    text = normalize_speaker_tag(text)

    # 分行规则：
    # ✔ 旁白依旧是【旁白】
    # ✔ 角色名：格式正常识别
    pattern = r"(【旁白】|[\u4e00-\u9fa5A-Za-z]+：)"

    parts = re.split(pattern, text)
    lines = []
    current = ""

    for part in parts:
        if not part.strip():
            continue

        # 如果是新的说话人/旁白
        if re.match(pattern, part):
            if current:
                lines.append(current.strip())
            current = part
        else:
            current += part

    if current:
        lines.append(current.strip())

    # 覆盖写回原文件
    with open(path, "w", encoding="utf-8") as f:
        for line in lines:
            f.write(line + "\n")

    print(f"已处理并覆盖：{path}")


# 批量处理 3~27.txt（跳过 15）
for i in range(3, 28):
    if i == 15:
        continue  # 跳过 15
    filename = f"{i}.txt"
    if os.path.exists(filename):
        split_and_overwrite(filename)
    else:
        print(f"未找到文件：{filename}（跳过）")
