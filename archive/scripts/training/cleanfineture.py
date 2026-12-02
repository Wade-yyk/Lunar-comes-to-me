import json

src = "theresa_finetuning_full.jsonl"              # 原文件
dst = "theresa_finetuning_full_clean.jsonl"        # 清洗后的新文件

with open(src, "r", encoding="utf-8") as fin, open(dst, "w", encoding="utf-8") as fout:
    for i, line in enumerate(fin):
        line = line.strip()
        if not line:
            continue  # 跳过空行

        # 如果这一行是以 [cite_start] 开头，就把这个前缀去掉
        if line.startswith("[cite_start]"):
            line = line[len("[cite_start]"):]

        # 这里顺便检查一下是不是合法 JSON（如果有问题会直接报错）
        obj = json.loads(line)

        # 如果你不在意 [cite: 1] 这种标记，可以顺手留下；不影响训练
        # 如果想去掉也可以在这里做字符串替换（可选）

        json.dump(obj, fout, ensure_ascii=False)
        fout.write("\n")

print("✅ 已经生成干净的 jsonl 文件：", dst)
