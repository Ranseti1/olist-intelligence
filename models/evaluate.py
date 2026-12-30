"""从导出的模型文件独立评估 2018 独立测试集表现。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.feature_engineering import enrich_features
from models.export_model import ARTIFACTS


def evaluate(db_path=DEFAULT_DB, artifact_path=None):
    p = Path(artifact_path or (ARTIFACTS / "review_risk_model.joblib"))
    if not p.exists():
        raise FileNotFoundError(f"模型文件不存在：{p}，请先运行 python models/export_model.py")
    bundle = joblib_load(p)
    model, prep = bundle["model"], bundle["preprocessor"]
    con = load_duckdb(db_path)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
    finally:
        con.close()
    te = fo[(fo["has_review"] == 1) & (fo["month"] >= "2018-01")].copy()
    X = prep.transform(enrich_features(te))
    y = te["is_negative"].to_numpy()
    pred = model.predict_proba(X)[:, 1]
    result = {
        "model_version": bundle["metadata"]["model_version"],
        "test_n": int(len(te)),
        "auc": round(float(roc_auc_score(y, pred)), 4),
        "pr_auc": round(float(average_precision_score(y, pred)), 4),
        "brier": round(float(brier_score_loss(y, pred)), 4),
        "predicted_mean_pct": round(float(pred.mean() * 100), 2),
        "actual_mean_pct": round(float(y.mean() * 100), 2),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def joblib_load(path):
    import joblib
    return joblib.load(path)


if __name__ == "__main__":
    evaluate()

