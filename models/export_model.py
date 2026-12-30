"""导出完整可部署的预测 Pipeline 与元数据。

产物：
- models/artifacts/review_risk_model.joblib：包含 sklearn 模型、FeaturePreprocessor、
  元数据与 2018 独立测试集预测分布（用于风险百分位）
- models/artifacts/model_metadata.json：模型卡数据源
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
import joblib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from models.train import ROOT, train_out_of_time_model

ARTIFACTS = ROOT / "models" / "artifacts"


def export_model():
    model, prep, meta, te_scores = train_out_of_time_model()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    bundle = {
        "model": model,
        "preprocessor": prep,
        "metadata": meta,
        "reference_scores": te_scores["p"].to_numpy(dtype=float),
    }
    joblib_path = ARTIFACTS / "review_risk_model.joblib"
    joblib.dump(bundle, joblib_path)
    meta_path = ARTIFACTS / "model_metadata.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已导出 {joblib_path}")
    print(f"已导出 {meta_path}")
    print(f"时间外 AUC = {meta['metrics']['test_auc']}")
    return joblib_path, meta_path


if __name__ == "__main__":
    export_model()

