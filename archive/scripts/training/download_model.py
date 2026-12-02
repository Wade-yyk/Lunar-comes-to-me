from huggingface_hub import snapshot_download
import os

# ================= 配置 =================
repo_id = "Qwen/Qwen2.5-14B-Instruct"  # 模型在 HF 上的 ID
local_dir = "models/base/Qwen-14B"  # 你想存放的本地绝对路径
# =======================================

print(f"🚀 开始下载模型: {repo_id}")
print(f"📂 目标路径: {local_dir}")
print("☕ 这可能需要一段时间，取决于你的网速...")

# 自动创建目录
os.makedirs(local_dir, exist_ok=True)

# 开始下载
# local_dir_use_symlinks=False 表示直接下载真实文件，而不是快捷方式
snapshot_download(
    repo_id=repo_id,
    local_dir=local_dir,
    local_dir_use_symlinks=False, 
    resume_download=True,  # 支持断点续传
    # max_workers=8        # 如果网速够快，可以开启多线程加速
)

print(f"\n✅ 下载完成！模型文件已保存在: {local_dir}")
print("现在的你可以在断网情况下使用这个模型了。")