from pathlib import Path
import runpy


SCRIPT = Path(__file__).resolve().parent / "scripts" / "training" / "14btrain.py"
runpy.run_path(str(SCRIPT), run_name="__main__")
