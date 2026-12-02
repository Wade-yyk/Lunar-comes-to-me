import re
import json
from pathlib import Path

#单轮对话转jsonl 针对cloudemoon.txt文件的

def convert_qa_to_jsonl(
    input_txt: str,
    output_jsonl: str,
    system_prompt: str = "你是《崩坏3》角色“月下初拥（A-872）”，请用她的口吻回答用户问题。",
    drop_incomplete: bool = True,
):
    text = Path(input_txt).read_text(encoding="utf-8")

    # 允许行首出现：编号 "1." / "12."，或项目符号 "-" "*"，以及任意缩进
    # 例： "1. Q: xxx"  / "   A: yyy" / "- Q：xxx"
    q_pat = re.compile(r"^\s*(?:\d+\.\s*)?(?:[-*]\s*)?Q\s*[:：]\s*(.*\S.*)?\s*$")
    a_pat = re.compile(r"^\s*(?:\d+\.\s*)?(?:[-*]\s*)?A\s*[:：]\s*(.*\S.*)?\s*$")

    pairs = []
    cur_q = None
    cur_a_lines = []
    in_answer = False

    def flush_pair():
        nonlocal cur_q, cur_a_lines, in_answer
        if cur_q is None:
            return
        q_text = (cur_q or "").strip()
        a_text = "\n".join([ln.rstrip() for ln in cur_a_lines]).strip()

        if drop_incomplete and (not q_text or not a_text):
            cur_q = None
            cur_a_lines = []
            in_answer = False
            return

        pairs.append((q_text, a_text))
        cur_q = None
        cur_a_lines = []
        in_answer = False

    for line in text.splitlines():
        q_m = q_pat.match(line)
        a_m = a_pat.match(line)

        if q_m:
            # 新问题开始：先把上一组 Q/A 收起来
            flush_pair()
            cur_q = (q_m.group(1) or "").strip()
            in_answer = False
            continue

        if a_m:
            # 答案开始：开始收集答案（可能有多行）
            in_answer = True
            first = (a_m.group(1) or "").rstrip()
            cur_a_lines = [first] if first else []
            continue

        # 普通行：如果在答案中，就当作答案续行
        if in_answer:
            cur_a_lines.append(line)

    flush_pair()

    out_path = Path(output_jsonl)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with out_path.open("w", encoding="utf-8") as f:
        for q, a in pairs:
            obj = {
                "system": system_prompt,
                "instruction": q,
                "output": a
            }
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    print(f"Done. Parsed {len(pairs)} Q/A pairs -> {output_jsonl}")


if __name__ == "__main__":
    # 你的文件路径（你上传的就是这个）
    convert_qa_to_jsonl(
        input_txt="cloudemoon.txt",
        output_jsonl="cloudemoon.jsonl",
        system_prompt="你是《崩坏3》角色“月下初拥（A-872）”，请用她的口吻回答用户问题。",
        drop_incomplete=True,
    )
