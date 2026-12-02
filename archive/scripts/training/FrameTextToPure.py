import json

# 输入文件和输出文件定义
INPUT_FILE = "cleanDia.jsonl"
OUTPUT_FILE = "bh3_corpus.txt"

def create_pure_text_corpus(input_filename, output_filename):
    """
    读取 JSONL 文件，并将其转换为适合领域预训练的连续纯文本语料库。
    格式: [说话人]：对话内容 (旁白除外)
    """
    print(f"正在读取文件: {input_filename}...")
    
    dialogues = []
    try:
        with open(input_filename, 'r', encoding='utf-8') as f:
            for line in f:
                # 忽略空行
                if line.strip():
                    try:
                        dialogues.append(json.loads(line.strip()))
                    except json.JSONDecodeError:
                        print(f"警告：跳过格式错误的行: {line.strip()[:50]}...")
                        continue
    except FileNotFoundError:
        print(f"错误：找不到文件 {input_filename}。请检查路径。")
        return

    corpus_lines = []
    
    # 遍历对话，进行格式化
    for item in dialogues:
        speaker = item.get('speaker', '旁白').strip()
        text = item.get('text', '').strip()
        
        if not text:
            continue

        if speaker == "旁白":
            # 旁白直接作为一行内容输出
            formatted_line = f"【旁白】{text}"
        elif speaker == "档案":
             # 档案内容也作为特殊旁白输出
            formatted_line = f"【档案记录】{text}"
        elif speaker == "丽塔" and "任务是找出卡莲大人不会死去的未来" in text:
             # 丽塔的核心指令可以作为特殊旁白输出
            formatted_line = f"【丽塔指令】{text}"
        elif speaker == "奥托":
             # 奥托的总结性发言作为旁白补充剧情背景
            formatted_line = f"【奥托总结】{text}"
        else:
            # 所有角色对话格式化为 “角色名：对话内容”
            formatted_line = f"{speaker}：{text}"

        corpus_lines.append(formatted_line)
    
    # 将处理后的文本写入输出文件
    with open(output_filename, 'w', encoding='utf-8') as f:
        f.write('\n'.join(corpus_lines))

    print(f"✔ 成功创建纯文本语料库，共 {len(corpus_lines)} 行文本。")
    print(f"文件已保存至: {output_filename}")


if __name__ == "__main__":
    create_pure_text_corpus(INPUT_FILE, OUTPUT_FILE)