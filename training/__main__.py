import argparse
import os
import sys

from .config import load_settings


def main(argv=None):
    if sys.platform == "win32" and not os.environ.get("PYTHONIOENCODING"):
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="月下本地 QLoRA 训练")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("build", help="从 v12 编辑稿重建数据与台账")
    verify = sub.add_parser("verify", help="校验 v12 数据、台账与独立评测隔离")
    verify.add_argument("--tokenize", action="store_true", help="用本地训练分词器逐条验证监督回复")
    for name, help_text in [("check", "预检配置、数据和分词，不加载权重"), ("train", "开始 4-bit LoRA 训练")]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--config", help="覆盖 configs/training.json 的配置文件")
        p.add_argument("--model", help="本地基座目录")
        p.add_argument("--dataset", help="JSONL 训练文件")
        p.add_argument("--output-dir", help="新的 adapter 输出目录")
        if name == "train":
            p.add_argument("--resume", action="store_true", help="从相同配置的最近 checkpoint 继续")
    args = parser.parse_args(argv)
    try:
        if args.action == "build":
            from .curation.build import main as build
            build()
        elif args.action == "verify":
            from .curation.verify import verify
            verify(args.tokenize)
        else:
            from . import runner
            settings = load_settings(args.config, {k: getattr(args, k) for k in ("model", "dataset", "output_dir")})
            if args.action == "check":
                runner.describe(settings, runner.prepare(settings)[-1])
            else:
                runner.train_model(settings, args.resume)
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(1, f"训练工具: {exc}\n")


if __name__ == "__main__":
    main(sys.argv[1:])
