"""训练 Olist 产品预测模型（严格时间外切分）。

与 Notebook Cell 23「移除年月」方案完全一致：
- 2016–2017 训练，2018 验证，order_id 交集为 0；
- 不使用具体年月哑变量；
- 预处理参数（中位数、均值、标准差、类别水平与基准组）仅在训练集拟合；
- LogisticRegression(max_iter=1000, C=1.0)；
- 预测时点为履约完成后，禁止使用评分与评论文本作为输入。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.feature_engineering import FeaturePreprocessor, enrich_features

ROOT = Path(__file__).resolve().parent.parent
MODEL_VERSION = "1.0.0"


def train_out_of_time_model(db_path=DEFAULT_DB) -> Tuple[LogisticRegression, FeaturePreprocessor, Dict[str, Any], pd.DataFrame]:
    con = load_duckdb(db_path)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
    finally:
        con.close()

    scored = fo[fo["has_review"] == 1].copy()
    tr = scored[scored["month"] < "2018-01"].copy()
    te = scored[scored["month"] >= "2018-01"].copy()
    assert len(set(tr["order_id"]) & set(te["order_id"])) == 0, "时间切分存在订单重叠"

    tr_e = enrich_features(tr)
    te_e = enrich_features(te)
    prep = FeaturePreprocessor().fit(tr_e)
    Xtr, Xte = prep.transform(tr_e), prep.transform(te_e)
    ytr, yte = tr["is_negative"].to_numpy(), te["is_negative"].to_numpy()

    model = LogisticRegression(max_iter=1000, C=1.0).fit(Xtr, ytr)
    p_tr = model.predict_proba(Xtr)[:, 1]
    p_te = model.predict_proba(Xte)[:, 1]
    metrics = {
        "train_n": int(len(tr)),
        "test_n": int(len(te)),
        "train_base_rate_pct": round(float(ytr.mean() * 100), 4),
        "test_base_rate_pct": round(float(yte.mean() * 100), 4),
        "train_auc": round(float(roc_auc_score(ytr, p_tr)), 4),
        "test_auc": round(float(roc_auc_score(yte, p_te)), 4),
        "test_pr_auc": round(float(average_precision_score(yte, p_te)), 4),
        "test_brier": round(float(brier_score_loss(yte, p_te)), 4),
        "test_predicted_mean_pct": round(float(p_te.mean() * 100), 2),
        "feature_count": int(Xtr.shape[1]),
    }
    meta = {
        "model_name": "Review Risk Model",
        "model_version": MODEL_VERSION,
        "model_type": "LogisticRegression",
        "hyperparameters": {"max_iter": 1000, "C": 1.0},
        "training_period": "2016-2017",
        "validation_period": "2018",
        "order_id_overlap": 0,
        "year_month_dummies": False,
        "preprocessing_fit_scope": "training_only",
        "prediction_point": "履约完成后",
        "target": "用户是否给出1~2分差评",
        "forbidden_inputs": ["review_score", "review_comment_message", "has_comment", "topic_flags"],
        "scope": "Olist历史业务环境",
        "limitations": [
            "使用实际送达时间与延迟天数，不能用于发货前实时预警",
            "观察性历史数据，仅表示统计关联，不构成因果证明",
            "尾部概率存在低估，适合风险排序而非绝对概率校准",
        ],
        "metrics": metrics,
        "features": list(Xtr.columns),
        "coefficients": {k: round(float(v), 8) for k, v in zip(Xtr.columns, model.coef_[0])},
        "intercept": round(float(model.intercept_[0]), 8),
    }
    return model, prep, meta, pd.DataFrame({"order_id": te["order_id"].to_numpy(), "y": yte, "p": p_te})


def main():
    model, prep, meta, te_scores = train_out_of_time_model()
    print(json.dumps(meta["metrics"], ensure_ascii=False, indent=2))
    print(f"时间外 AUC={meta['metrics']['test_auc']}（基准约 0.7416）")
    return model, prep, meta, te_scores


if __name__ == "__main__":
    main()

