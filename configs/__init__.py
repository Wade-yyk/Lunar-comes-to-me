"""Shared paths and persona defaults; no ML dependencies."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = json.loads((ROOT / "configs/models.json").read_text(encoding="utf-8"))
ROLE_ANCHOR = "".join((ROOT / "configs/role_anchor.txt").read_text(encoding="utf-8").splitlines())
