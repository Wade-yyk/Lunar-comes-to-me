# convert_mixed_to_sft_jsonl.py
import json
import argparse
from pathlib import Path


def extract_json_objects(raw: str):
    """
    尽量从文本中提取所有 JSON 顶层对象。
    兼容：
      - 顶层是 list
      - 多个 JSON 对象/数组拼接在一起
      - 中间夹杂空白/杂字符
    返回：list[dict]
    """
    dec = json.JSONDecoder()
    objs = []
    i, n = 0, len(raw)

    while i < n:
        while i < n and raw[i].isspace():
            i += 1
        if i >= n:
            break

        if raw[i] not in "{[":
            i += 1
            continue

        try:
            obj, consumed = dec.raw_decode(raw[i:])
            i += consumed

            if isinstance(obj, list):
                for x in obj:
                    if isinstance(x, dict):
                        objs.append(x)
            elif isinstance(obj, dict):
                objs.append(obj)

        except json.JSONDecodeError:
            i += 1

    return objs


def build_history_lines(scene: str, history, include_scene: bool):
    """
    把多轮历史 turns 变成一段 instruction 文本：
    可选第一行写 scene
    之后按 role 输出：人类：... / 月下：...
    """
    lines = []
    if include_scene and scene:
        lines.append(f"场景：{scene}")

    for t in history:
        role = t.get("role")
        content = (t.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            lines.append(f"人类：{content}")
        elif role == "assistant":
            lines.append(f"月下：{content}")

    return "\n".join(lines).strip()


def convert(input_path: str, output_path: str, max_history_msgs: int, include_scene: bool):
    raw = Path(input_path).read_text(encoding="utf-8", errors="ignore")
    items = extract_json_objects(raw)

    kept = 0
    with open(output_path, "w", encoding="utf-8") as f:
        for item in items:
            if not isinstance(item, dict):
                continue

            # ------------- A) 单轮：{"instruction":..., "output":...} -------------
            if "instruction" in item and "output" in item and "conversation" not in item:
                inst = item.get("instruction")
                out = item.get("output")
                if isinstance(inst, str) and isinstance(out, str):
                    inst = inst.strip()
                    out = out.strip()
                    if inst and out:
                        f.write(json.dumps({"instruction": inst, "output": out}, ensure_ascii=False) + "\n")
                        kept += 1
                continue

            # ------------- B) 多轮：{"scene":..., "conversation":[...]} -------------
            conv = item.get("conversation")
            if not isinstance(conv, list) or not conv:
                continue

            scene = (item.get("scene") or "").strip()

            # 清理 turns
            cleaned = []
            for t in conv:
                if not isinstance(t, dict):
                    continue
                role = t.get("role")
                content = t.get("content")
                if role not in ("user", "assistant"):
                    continue
                if not isinstance(content, str):
                    continue
                content = content.strip()
                if not content:
                    continue
                cleaned.append({"role": role, "content": content})

            if not cleaned:
                continue

            # 每个 assistant 回合生成一条样本（history 是它之前的所有 turns）
            for i, turn in enumerate(cleaned):
                if turn["role"] != "assistant":
                    continue

                history = cleaned[:i]
                if max_history_msgs > 0 and len(history) > max_history_msgs:
                    history = history[-max_history_msgs:]

                instruction = build_history_lines(scene, history, include_scene=include_scene)
                output = turn["content"].strip()

                if not instruction or not output:
                    continue

                f.write(json.dumps({"instruction": instruction, "output": output}, ensure_ascii=False) + "\n")
                kept += 1

    print(f"✅ 生成样本数: {kept}")
    print(f"➡️ 输出: {output_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", required=True, help="输入 txt/json 文件（可混合多轮/单轮）")
    ap.add_argument("--out", dest="out", required=True, help="输出 jsonl（每行一个 {instruction, output}）")
    ap.add_argument("--max_history", type=int, default=12, help="多轮时 instruction 里最多保留多少条历史消息（user/assistant都算）")
    ap.add_argument("--include_scene", action="store_true", help="把 scene 写进 instruction 第一行")
    args = ap.parse_args()

    convert(args.inp, args.out, args.max_history, args.include_scene)
