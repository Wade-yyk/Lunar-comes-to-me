"""Compatibility entry point: python 14btrain.py [--resume] [--output-dir ...]."""
import sys

from training.__main__ import main


if __name__ == "__main__":
    main(["train", *sys.argv[1:]])
