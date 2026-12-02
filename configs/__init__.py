"""Shared paths and persona defaults; no ML dependencies."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_local_models = ROOT / "configs/models.json"
MODELS = json.loads((_local_models if _local_models.is_file() else ROOT / "configs/models.example.json").read_text(encoding="utf-8-sig"))
ROLE_ANCHOR = "".join((ROOT / "configs/role_anchor.txt").read_text(encoding="utf-8").splitlines())
