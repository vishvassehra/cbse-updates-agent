"""Build the synthetic demo source into DATA_DIR/demo_sources.  Usage: python scripts/demo.py [--revise]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings  # noqa: E402
from app.demo_fixtures import build  # noqa: E402

if __name__ == "__main__":
    out = Path(get_settings().data_dir) / "demo_sources"
    print(build(out, revised="--revise" in sys.argv))
    print("written to", out)
