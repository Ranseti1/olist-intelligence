"""Build the local DuckDB database, event store and model bundles."""
from pathlib import Path
import sys, subprocess
root = Path(__file__).resolve().parent
def run(*args):
    subprocess.run([sys.executable, "-X", "utf8", *args], cwd=root, check=True)
if __name__ == "__main__":
    from analytics.data_pipeline import RAW_FILES
    missing = [x for x in RAW_FILES if not (root / "data/raw" / x).is_file()]
    if missing:
        sys.exit("Missing files in data/raw/\n" + "\n".join(missing))
    for folder in ["models/artifacts", "data/processed", "reports", "docs"]:
        (root / folder).mkdir(parents=True, exist_ok=True)
    run("-m", "analytics.data_pipeline", "--raw", "data/raw")
    run("-c", "from backend.app.core.dataset_builder import build_demo_events_db; build_demo_events_db()")
    for module in ["models.export_model", "analytics.prediction_timing", "models.train_callback", "models.train_callback_v12"]:
        run("-m", module)
