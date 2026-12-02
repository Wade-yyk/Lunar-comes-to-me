import cv2
import sys
import json
import re
import easyocr
import glob
import os

print("Initializing EasyOCR...")
reader = easyocr.Reader(['ch_sim', 'en'])
print("EasyOCR ready.")

# 无意义字符过滤
JUNK_CHARS = set(["凸", ">", "<", "|", "~"])


def clean_line(s):
    s = s.strip()
    for c in JUNK_CHARS:
        s = s.replace(c, "")
    return s.strip()


def classify_text(lines):
    lines = [clean_line(x) for x in lines if clean_line(x)]
    if not lines:
        return None, None

    if len(lines) >= 2 and len(lines[0]) <= 4 and not re.search(r"[。！？…，]", lines[0]):
        speaker = lines[0]
        text = "".join(lines[1:])
        return speaker, text

    return "旁白", "".join(lines)


def extract_from_video(video_path, output_path, frame_interval=5, stable_frames=5):
    print(f"\n📹 Opening video: {video_path}")
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        print("❌ 无法打开视频:", video_path)
        return

    results = []
    last_text = ""
    seen_text = ""
    seen_lines = []
    stable_count = 0
    frame_idx = 0

    print(f"Start processing -> 输出文件: {output_path}")

    while True:
        ret, frame = cap.read()
        if not ret:
            print("\nNo more frames.")
            break

        if frame_idx % frame_interval != 0:
            frame_idx += 1
            continue

        if frame_idx % 50 == 0:
            print(f"\rProcessing frame {frame_idx}...", end="")

        h, w, _ = frame.shape

        # 裁剪字幕区域
        roi = frame[int(h * 0.70):h - 20, int(w * 0.05):int(w * 0.95)]

        try:
            lines = reader.readtext(roi, detail=False)
        except Exception as e:
            print(f"\n⚠️ frame {frame_idx} OCR 失败，跳过，错误：{repr(e)}")
            frame_idx += 1
            continue

        lines = [clean_line(l) for l in lines if clean_line(l)]

        if not lines:
            frame_idx += 1
            continue

        merged = "".join(lines)

        # 稳定字幕识别
        if merged != seen_text:
            seen_text = merged
            seen_lines = lines
            stable_count = 1
        else:
            stable_count += 1

        if stable_count >= stable_frames and merged != last_text:
            speaker, text = classify_text(seen_lines)
            if text:
                print(f"\n[{frame_idx}] {speaker}: {text}")
                results.append({
                    "frame": frame_idx,
                    "speaker": speaker,
                    "text": text
                })
                last_text = merged

        frame_idx += 1

    cap.release()

    # 写入 jsonl
    with open(output_path, "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"✔ 完成！已保存到 {output_path}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python VideoToText_easy.py .\\videos\\*.mp4")
        sys.exit(1)

    # 创建统一输出目录
    OUTPUT_DIR = "./output_dialogues"
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    raw_args = sys.argv[1:]
    video_files = []

    # 展开 *.mp4
    for arg in raw_args:
        if '*' in arg or '?' in arg:
            expanded = glob.glob(arg)
            if not expanded:
                print(f"⚠️ 找不到匹配 '{arg}' 的文件")
            video_files.extend(expanded)
        else:
            video_files.append(arg)

    video_files = sorted(list(set(video_files)))

    if not video_files:
        print("❌ 未找到任何视频文件！")
        sys.exit(1)

    print(f"共找到 {len(video_files)} 个视频：")
    for v in video_files:
        print(" -", v)

    for video_path in video_files:
        base = os.path.basename(video_path)     # 例如 3.mp4
        stem, _ = os.path.splitext(base)        # 例如 3

        output_path = os.path.join(OUTPUT_DIR, f"{stem}_dialogues.jsonl")

        extract_from_video(video_path, output_path)
