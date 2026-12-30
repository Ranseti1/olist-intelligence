"""P3.0 主动回访场景重训与评估（V1.1 模型）。

与 V1.0 的区别：
- 训练人群：仅「签收时尚未评价 + 最终有可观测标签」的订单；
- 标签：只使用真实观测到的评分，最终未评价订单不默认为好评；
- 训练时点与验证时点严格时间外（2016–2017 训练，2018 验证，无年月哑变量）；
- 使用训练期内部时间切分（2017-07 前 / 2017-07 后）确定风险阈值与 Platt 校准；
- 每日按签收批次回放，候选池包含最终未评价订单，报告结果可观测率；
- 不覆盖原 V1.0 模型文件，单独保存 V1.1 模型与评估报告。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import joblib
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.feature_engineering import FORBIDDEN_INPUT_FIELDS, FeaturePreprocessor, enrich_features
from analytics.prediction_timing import TIMING_TABLE
from analytics import risk_prediction

ROOT = Path(__file__).resolve().parent.parent
ARTIFACT = ROOT / "models" / "artifacts" / "callback_risk_model.joblib"
REPORTS = ROOT / "reports"
MODEL_VERSION = "1.1.0"
DAILY_CAPACITY = 100
INTERNAL_SPLIT_MONTH = "2017-07"


def _load_joined(db_path=DEFAULT_DB) -> pd.DataFrame:
    con = load_duckdb(db_path)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
        tm = con.execute(f"SELECT * FROM {TIMING_TABLE}").df()
    finally:
        con.close()
    return fo.merge(tm, on="order_id", how="inner")


def _eligible_labeled(d: pd.DataFrame) -> pd.DataFrame:
    return d[(d["eligible_for_callback"] == 1) & (d["label_observed"] == 1)].copy()


def _fit(Xtr: pd.DataFrame, ytr: np.ndarray) -> Tuple[FeaturePreprocessor, LogisticRegression]:
    prep = FeaturePreprocessor().fit(enrich_features(_base(Xtr)))
    X = prep.transform(enrich_features(_base(Xtr)))
    model = LogisticRegression(max_iter=1000, C=1.0).fit(X, ytr)
    return prep, model


def _base(df: pd.DataFrame) -> pd.DataFrame:
    return df.drop(columns=[c for c in FORBIDDEN_INPUT_FIELDS if c in df.columns], errors="ignore")


def _predict(prep: FeaturePreprocessor, model: LogisticRegression, df: pd.DataFrame) -> np.ndarray:
    return model.predict_proba(prep.transform(enrich_features(_base(df))))[:, 1]


def _calibration_table(y: np.ndarray, p: np.ndarray, bins: int = 10) -> List[Dict[str, Any]]:
    q = pd.qcut(pd.Series(p), q=bins, duplicates="drop")
    rows = []
    for iv, idx in q.groupby(q, observed=True).groups.items():
        idx = list(idx)
        rows.append({
            "bin": str(iv), "n": len(idx),
            "predicted_mean_pct": round(float(np.mean(p[idx]) * 100), 2),
            "observed_negative_pct": round(float(np.mean(y[idx]) * 100), 2),
            "negative_count": int(np.sum(y[idx])),
        })
    return rows


def _daily_strategy_metrics(pool: pd.DataFrame, score_col: str, capacity: int = DAILY_CAPACITY,
                            seed: int = 42, strategy: str = "model_risk") -> Dict[str, Any]:
    """按每日签收批次回放，同日同容量内排序；候选池含最终未评价订单。"""
    total_candidates = len(pool)
    obs = pool[pool["label_observed"] == 1]
    n_observed = len(obs)
    all_observed_neg = int(obs["is_negative"].sum())
    rng = np.random.default_rng(seed)
    pool = pool.copy()
    pool["_rand"] = rng.random(len(pool))
    hit, list_obs, selected, days = 0, 0, 0, 0
    for _, g in pool.groupby("delivery_date", sort=True):
        days += 1
        if strategy == "random":
            top = g.sort_values("_rand", ascending=True).head(capacity)
        elif strategy == "delay_priority":
            top = g.sort_values(["delay_days", "_rand"], ascending=[False, True]).head(capacity)
        elif strategy == "duration_priority":
            top = g.sort_values(["total_days", "_rand"], ascending=[False, True]).head(capacity)
        elif strategy in ("model_risk", "v1_model_risk"):
            top = g.sort_values([score_col, "_rand"], ascending=[False, True]).head(capacity)
        else:
            raise ValueError(f"未知策略：{strategy}")
        selected += len(top)
        o = top[top["label_observed"] == 1]
        list_obs += len(o)
        hit += int(o["is_negative"].sum())
    base_rate = all_observed_neg / n_observed if n_observed else 0.0
    precision = hit / list_obs if list_obs else None
    recall = hit / all_observed_neg if all_observed_neg else None
    return {
        "strategy": strategy, "capacity_per_day": capacity, "replay_days": days,
        "n_candidates": total_candidates, "n_selected": selected,
        "n_list_observed": list_obs, "n_pool_observed": n_observed,
        "observability_rate_pct": round(n_observed / total_candidates * 100, 2) if total_candidates else None,
        "observed_base_rate_pct": round(base_rate * 100, 2),
        "observed_negatives_in_pool": all_observed_neg,
        "observed_negatives_in_list": hit,
        "precision_at_k_pct": round(precision * 100, 2) if precision is not None else None,
        "recall_at_k_pct": round(recall * 100, 2) if recall is not None else None,
        "lift_at_k": round(precision / base_rate, 2) if (precision is not None and base_rate > 0) else None,
        "note": "仅按签收批次排序，不宣称历史识别的差评能被实际消除；未评价订单不默认标为好评",
    }


def train_and_evaluate(db_path=DEFAULT_DB, write_reports: bool = True) -> Dict[str, Any]:
    d = _load_joined(db_path)
    d["delivery_date"] = pd.to_datetime(d["prediction_as_of"]).dt.strftime("%Y-%m-%d")

    tr_all = _eligible_labeled(d[d["month"] < "2018-01"])
    inner_tr = tr_all[tr_all["month"] < INTERNAL_SPLIT_MONTH]
    inner_val = tr_all[tr_all["month"] >= INTERNAL_SPLIT_MONTH]
    assert len(set(inner_tr["order_id"]) & set(inner_val["order_id"])) == 0

    # 1) 内部训练期验证：确定风险阈值与 Platt 校准
    inner_prep, inner_model = _fit(inner_tr, inner_tr["is_negative"].to_numpy())
    p_iv = _predict(inner_prep, inner_model, inner_val)
    y_iv = inner_val["is_negative"].to_numpy()
    cap_inner = max(1, int(round(len(inner_val) * 0.01)))
    high_threshold = float(np.sort(p_iv)[-cap_inner])
    logit = np.log(np.clip(p_iv, 1e-6, 1 - 1e-6) / (1 - np.clip(p_iv, 1e-6, 1 - 1e-6)))
    calibrator = LogisticRegression(C=1.0).fit(logit.reshape(-1, 1), y_iv)
    inner_auc = round(float(roc_auc_score(y_iv, p_iv)), 4)

    # 2) 最终 V1.1 模型：2016-2017 全部可观测的未评价候选订单
    prep, model = _fit(tr_all, tr_all["is_negative"].to_numpy())
    Xtr = prep.transform(enrich_features(_base(tr_all)))
    p_tr = model.predict_proba(Xtr)[:, 1]

    # 3) 2018 时间外候选池（包含最终未评价订单）
    te_pool = d[(d["month"] >= "2018-01") & (d["eligible_for_callback"] == 1)].copy()
    te_labeled = te_pool[te_pool["label_observed"] == 1].copy()
    p_raw = _predict(prep, model, te_labeled)
    lg = np.log(np.clip(p_raw, 1e-6, 1 - 1e-6) / (1 - np.clip(p_raw, 1e-6, 1 - 1e-6)))
    p_cal = calibrator.predict_proba(lg.reshape(-1, 1))[:, 1]
    y_te = te_labeled["is_negative"].to_numpy()
    metrics_v11 = {
        "train_n": int(len(tr_all)), "inner_val_n": int(len(inner_val)),
        "inner_val_auc": inner_auc,
        "test_candidates_n": int(len(te_pool)),
        "test_labeled_n": int(len(te_labeled)),
        "observability_rate_pct": round(len(te_labeled) / len(te_pool) * 100, 2),
        "test_base_rate_pct": round(float(y_te.mean() * 100), 2),
        "raw_auc": round(float(roc_auc_score(y_te, p_raw)), 4),
        "calibrated_auc": round(float(roc_auc_score(y_te, p_cal)), 4),
        "raw_pr_auc": round(float(average_precision_score(y_te, p_raw)), 4),
        "calibrated_pr_auc": round(float(average_precision_score(y_te, p_cal)), 4),
        "raw_brier": round(float(brier_score_loss(y_te, p_raw)), 4),
        "calibrated_brier": round(float(brier_score_loss(y_te, p_cal)), 4),
        "high_threshold": round(high_threshold, 6),
        "threshold_basis": f"训练期内部时间验证（{INTERNAL_SPLIT_MONTH} 起）前 1% 风险分位",
    }

    bundle = {
        "model": model, "preprocessor": prep, "calibrator": calibrator,
        "high_threshold": high_threshold,
        "reference_scores": np.sort(p_tr),
        "metadata": {
            "model_name": "Active Callback Risk Model",
            "model_version": MODEL_VERSION,
            "model_type": "LogisticRegression + Platt Calibration",
            "hyperparameters": {"max_iter": 1000, "C": 1.0},
            "training_period": "2016-2017",
            "validation_period": "2018",
            "order_id_overlap": 0,
            "year_month_dummies": False,
            "preprocessing_fit_scope": "training_only",
            "prediction_point": "签收后尚未评价",
            "target": "签收时尚未评价订单最终是否给出1~2分差评",
            "eligible_rule": "eligible_for_callback=1 且 label_observed=1（训练）；候选池包含最终未评价订单",
            "forbidden_inputs": ["review_score", "review_score_at_delivery", "visible_review_score_at_delivery",
                                 "review_comment_message", "already_reviewed_at_delivery"],
            "scope": "Olist历史业务环境 · 历史风险排序原型",
            "limitations": [
                "结果可观测率不足 100%，最终未评价订单不默认视为好评",
                "未做真实干预实验，历史识别效率不等于实际可消除差评量",
                "尾部概率校准仍受数据末端截断影响，优先用于排序与分位",
            ],
            "metrics": metrics_v11,
            "features": list(Xtr.columns),
            "coefficients": {k: round(float(v), 8) for k, v in zip(Xtr.columns, model.coef_[0])},
            "intercept": round(float(model.intercept_[0]), 8),
        },
    }
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, ARTIFACT)

    # 4) 模型对比与每日策略回放
    v1 = risk_prediction.load_bundle()
    v1_model, v1_prep = v1["model"], v1["preprocessor"]
    te_all = d[(d["month"] >= "2018-01") & (d["has_review"] == 1)].copy()
    p_v1_all = _predict(v1_prep, v1_model, te_all)
    te_unrev = te_all[te_all["already_reviewed_at_delivery"] == 1 - 1]  # unreviewed_at_delivery
    p_v1_unrev = _predict(v1_prep, v1_model, te_unrev)
    y_unrev = te_unrev["is_negative"].to_numpy()
    te_pool = te_pool.copy()
    p_v1_pool = _predict(v1_prep, v1_model, te_pool)
    te_pool["v1_score"] = p_v1_pool
    te_pool["v11_score"] = _predict(prep, model, te_pool)
    lg_pool = np.log(np.clip(te_pool["v11_score"].to_numpy(), 1e-6, 1 - 1e-6) /
                     (1 - np.clip(te_pool["v11_score"].to_numpy(), 1e-6, 1 - 1e-6)))
    te_pool["v11_calibrated"] = calibrator.predict_proba(lg_pool.reshape(-1, 1))[:, 1]

    comparison = [
        {"model": "V1.0 原模型", "population": "2018 全部有评分测试集", "n": len(te_all),
         "base_rate_pct": round(float(te_all["is_negative"].mean() * 100), 2),
         "auc": round(float(roc_auc_score(te_all["is_negative"], p_v1_all)), 4),
         "pr_auc": round(float(average_precision_score(te_all["is_negative"], p_v1_all)), 4),
         "brier": round(float(brier_score_loss(te_all["is_negative"], p_v1_all)), 4)},
        {"model": "V1.0 原模型", "population": "2018 签收时尚未评价子集", "n": len(te_unrev),
         "base_rate_pct": round(float(y_unrev.mean() * 100), 2),
         "auc": round(float(roc_auc_score(y_unrev, p_v1_unrev)), 4),
         "pr_auc": round(float(average_precision_score(y_unrev, p_v1_unrev)), 4),
         "brier": round(float(brier_score_loss(y_unrev, p_v1_unrev)), 4)},
        {"model": "V1.1 重训模型(原始)", "population": "2018 可主动回访且有观测标签", "n": len(te_labeled),
         "base_rate_pct": metrics_v11["test_base_rate_pct"],
         "auc": metrics_v11["raw_auc"], "pr_auc": metrics_v11["raw_pr_auc"], "brier": metrics_v11["raw_brier"]},
        {"model": "V1.1 重训模型(Platt校准)", "population": "2018 可主动回访且有观测标签", "n": len(te_labeled),
         "base_rate_pct": metrics_v11["test_base_rate_pct"],
         "auc": metrics_v11["calibrated_auc"], "pr_auc": metrics_v11["calibrated_pr_auc"],
         "brier": metrics_v11["calibrated_brier"]},
    ]
    strategies = [
        _daily_strategy_metrics(te_pool, "v11_calibrated", strategy=s)
        for s in ["random", "delay_priority", "duration_priority", "model_risk"]
    ]
    strategies.append(_daily_strategy_metrics(te_pool, "v1_score", strategy="v1_model_risk"))

    cal_rows = []
    for r in _calibration_table(y_unrev, p_v1_unrev):
        cal_rows.append({"model": "V1.0 原模型", **r})
    for r in _calibration_table(y_te, p_cal):
        cal_rows.append({"model": "V1.1 校准模型", **r})

    if write_reports:
        REPORTS.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(comparison).to_csv(REPORTS / "model_comparison.csv", index=False, encoding="utf-8-sig")
        pd.DataFrame(strategies).to_csv(REPORTS / "callback_strategy_comparison.csv", index=False, encoding="utf-8-sig")
        pd.DataFrame(cal_rows).to_csv(REPORTS / "calibration_results.csv", index=False, encoding="utf-8-sig")

    return {"metrics": metrics_v11, "comparison": comparison, "strategies": strategies,
            "calibration": cal_rows}


def main():
    out = train_and_evaluate()
    print(json.dumps(out["metrics"], ensure_ascii=False, indent=2))
    print("\n模型对比:")
    print(pd.DataFrame(out["comparison"]).to_string(index=False))
    print("\n每日策略回放（容量 100/天）:")
    print(pd.DataFrame(out["strategies"])[
        ["strategy", "precision_at_k_pct", "recall_at_k_pct", "lift_at_k", "observability_rate_pct"]
    ].to_string(index=False))


if __name__ == "__main__":
    main()

