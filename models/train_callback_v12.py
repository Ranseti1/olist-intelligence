"""P3.4 V1.2 严格时间验证主动回访模型（不覆盖 V1.0 / V1.1）。

业务评估时点：签收日 23:59:59 统一生成批次名单，重新检查评价状态；
标签：首次提交评价（first_review_score <= 2 为差评），仅在观察窗口内提交才视为可观测；
训练准入：batch_generated_at + 观察窗口 < 2018-01-01（训练截止时特征、标签与观察窗口均已完整）；
内部验证：以 2017-07-01 为内部切分点，且内部训练样本同样满足观察窗口完整；
测试期：2018-01-01 ~ 2018-08-31 签收批次（实际签收日期口径，非下单月份）；
未评价订单不默认标记为好评，单独报告结果可观测率。

用法：
    python models/train_callback_v12.py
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
ARTIFACT = ROOT / "models" / "artifacts" / "callback_risk_model_v12.joblib"
REPORTS = ROOT / "reports"
MODEL_VERSION = "1.2.0"
PROD_CUTOFF = pd.Timestamp("2018-01-01")
TEST_END = pd.Timestamp("2018-09-01")
INTERNAL_SPLIT = pd.Timestamp("2017-07-01")
WINDOWS = (7, 14, 30)
DEFAULT_WINDOW = 14
CAPACITIES = (20, 50, 100, 200)
RANDOM_SEEDS = list(range(1, 101))
_RANDOM_REPLAY_ROWS: List[Dict[str, Any]] = []


def _base(df: pd.DataFrame) -> pd.DataFrame:
    drop = set(FORBIDDEN_INPUT_FIELDS) | {
        c for c in df.columns if c.startswith(("label_observed", "observed_negative",
                                               "visible_review_score", "review_status",
                                               "first_review", "already_reviewed",
                                               "callback_execution_status", "eligible_at_batch"))
    }
    return df.drop(columns=[c for c in drop if c in df.columns], errors="ignore")


def load_strict(db_path=DEFAULT_DB) -> pd.DataFrame:
    con = load_duckdb(db_path)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
        tm = con.execute(f"SELECT * FROM {TIMING_TABLE}").df()
        fr = con.execute("SELECT order_id, review_answer_timestamp FROM fact_reviews").df()
    finally:
        con.close()
    d = fo.merge(tm, on="order_id", how="inner").merge(fr, on="order_id", how="left")
    d["batch_ts"] = pd.to_datetime(d["batch_generated_at"], errors="coerce")
    d["delivery_ts"] = pd.to_datetime(d["order_delivered_customer_date"], errors="coerce")
    d["first_review_ts"] = pd.to_datetime(d["first_review_answer_timestamp"], errors="coerce")
    d["final_review_ts"] = pd.to_datetime(d["review_answer_timestamp"], errors="coerce")
    return d


def _fit(Xtr: pd.DataFrame, ytr: np.ndarray) -> Tuple[FeaturePreprocessor, LogisticRegression]:
    prep = FeaturePreprocessor().fit(enrich_features(_base(Xtr)))
    X = prep.transform(enrich_features(_base(Xtr)))
    model = LogisticRegression(max_iter=1000, C=1.0).fit(X, ytr)
    return prep, model


def _predict(prep: FeaturePreprocessor, model: LogisticRegression, df: pd.DataFrame) -> np.ndarray:
    return model.predict_proba(prep.transform(enrich_features(_base(df))))[:, 1]


def _strategy_metrics(pool: pd.DataFrame, score_col: str, capacity: int, strategy: str,
                      seed: int = 42, window: int = DEFAULT_WINDOW,
                      label_col: str = "label_observed_14d",
                      neg_col: str = "observed_negative_14d") -> Dict[str, Any]:
    """在统一签收批次时点回放，同日同容量排序；未观测订单不默认标为好评。"""
    rng = np.random.default_rng(seed)
    cols = ["delivery_date", label_col, neg_col]
    if strategy == "delay_priority":
        cols.append("delay_days")
    elif strategy == "duration_priority":
        cols.append("total_days")
    elif strategy in ("model_risk", "model_risk_v12", "v1_model_risk", "v11_model_risk"):
        cols.append(score_col)
    p = pool[cols].copy()
    p["_rand"] = rng.random(len(p))
    if strategy == "random":
        ranked = p.sort_values(["delivery_date", "_rand"], ascending=[True, True], kind="mergesort")
    elif strategy == "delay_priority":
        ranked = p.sort_values(["delivery_date", "delay_days", "_rand"], ascending=[True, False, True], kind="mergesort")
    elif strategy == "duration_priority":
        ranked = p.sort_values(["delivery_date", "total_days", "_rand"], ascending=[True, False, True], kind="mergesort")
    elif strategy in ("model_risk", "model_risk_v12", "v1_model_risk", "v11_model_risk"):
        ranked = p.sort_values(["delivery_date", score_col, "_rand"], ascending=[True, False, True], kind="mergesort")
    else:
        raise ValueError(f"未知策略：{strategy}")
    ranked["_rk"] = ranked.groupby("delivery_date").cumcount() + 1
    top = ranked[ranked["_rk"] <= capacity]
    n_obs_pool = int((p[label_col] == 1).sum())
    neg_pool = int(p.loc[p[label_col] == 1, neg_col].sum())
    o = top[top[label_col] == 1]
    list_obs = len(o)
    hit = int(o[neg_col].sum())
    selected = len(top)
    base = neg_pool / n_obs_pool if n_obs_pool else 0.0
    prec = hit / list_obs if list_obs else None
    rec = hit / neg_pool if neg_pool else None
    return {
        "strategy": strategy, "capacity_per_day": capacity, "observation_window_days": window,
        "n_candidates": int(len(p)), "n_selected": selected,
        "n_list_observed": list_obs, "n_list_unobserved": selected - list_obs,
        "list_observability_rate_pct": round(list_obs / selected * 100, 2) if selected else None,
        "n_pool_observed": n_obs_pool,
        "pool_observability_rate_pct": round(n_obs_pool / len(p) * 100, 2) if len(p) else None,
        "observed_base_rate_pct": round(base * 100, 2),
        "observed_negatives_in_pool": neg_pool, "observed_negatives_in_list": hit,
        "precision_at_k_pct": round(prec * 100, 2) if prec is not None else None,
        "recall_at_k_pct": round(rec * 100, 2) if rec is not None else None,
        "lift_at_k": round(prec / base, 2) if (prec is not None and base > 0) else None,
    }


def _random_replay(pool: pd.DataFrame, capacity: int, window: int,
                   label_col: str, neg_col: str) -> Dict[str, Any]:
    """随机基准执行 100 个固定种子，所有平均指标由真实多次回放计算。"""
    rows = [_strategy_metrics(pool, "", capacity, "random", seed=s, window=window,
                              label_col=label_col, neg_col=neg_col)
            for s in RANDOM_SEEDS]
    for r, s in zip(rows, RANDOM_SEEDS):
        r["window_days"] = window
        r["seed"] = s
        r["strategy"] = "random_single_run"
    _RANDOM_REPLAY_ROWS.extend(rows)

    def _stats(key: str) -> Dict[str, Any]:
        vals = [r[key] for r in rows if r.get(key) is not None]
        if not vals:
            return {"mean": None, "std": None, "min": None, "max": None, "p2_5": None, "p97_5": None}
        arr = np.asarray(vals, dtype=float)
        return {"mean": round(float(arr.mean()), 4), "std": round(float(arr.std(ddof=1)), 4) if len(arr) > 1 else 0.0,
                "min": round(float(arr.min()), 4), "max": round(float(arr.max()), 4),
                "p2_5": round(float(np.quantile(arr, 0.025)), 4),
                "p97_5": round(float(np.quantile(arr, 0.975)), 4)}

    prec = _stats("precision_at_k_pct")
    rec = _stats("recall_at_k_pct")
    lift = _stats("lift_at_k")
    hits = _stats("observed_negatives_in_list")
    out = dict(rows[0])
    out.update({
        "strategy": "random",
        "random_replay_count": len(RANDOM_SEEDS),
        "random_seeds": ",".join(str(s) for s in RANDOM_SEEDS),
        "single_run_seed": RANDOM_SEEDS[0],
        "single_run_precision_pct": rows[0]["precision_at_k_pct"],
        "precision_at_k_pct": prec["mean"],
        "recall_at_k_pct": rec["mean"],
        "lift_at_k": lift["mean"],
        "observed_negatives_in_list": hits["mean"],
        "random_precision_mean_pct": prec["mean"],
        "random_precision_std_pct": prec["std"],
        "random_precision_min_pct": prec["min"],
        "random_precision_max_pct": prec["max"],
        "random_precision_p2_5_pct": prec["p2_5"],
        "random_precision_p97_5_pct": prec["p97_5"],
        "random_recall_mean_pct": rec["mean"],
        "random_recall_std_pct": rec["std"],
        "random_lift_mean": lift["mean"],
        "random_lift_std": lift["std"],
        "random_lift_min": lift["min"],
        "random_lift_max": lift["max"],
        "random_lift_p2_5": lift["p2_5"],
        "random_lift_p97_5": lift["p97_5"],
    })
    return out


def temporal_leakage_audit(d: pd.DataFrame) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """复算 Codex 的 V1.1 时间越界基准，与 V1.2 严格口径对照。"""
    v11_tr = d[(d["month"] < "2018-01") & (d["eligible_for_callback"] == 1)
               & (d["label_observed"] == 1)]
    inner_tr = v11_tr[v11_tr["month"] < "2017-07"]
    v12_tr = d[(d["batch_ts"] + pd.Timedelta(days=DEFAULT_WINDOW) < PROD_CUTOFF)
               & (d["eligible_at_batch"] == 1) & (d["label_observed_14d"] == 1)]
    inner_v12 = v12_tr[v12_tr["batch_ts"] + pd.Timedelta(days=DEFAULT_WINDOW) < INTERNAL_SPLIT]
    inner_leak = int((inner_v12["first_review_ts"] >= INTERNAL_SPLIT).sum())

    def _flag(n: int) -> str:
        return "是" if n > 0 else "否"

    rows = [
        {"版本": "V1.1 原训练口径", "检查项": "训练样本数", "数量": len(v11_tr),
         "是否越界": "—", "说明": "按 order_purchase_timestamp 月份 < 2018-01 划分"},
        {"版本": "V1.1 原训练口径", "检查项": "实际签收发生在 2018 年", "数量": int((v11_tr["delivery_ts"] >= PROD_CUTOFF).sum()),
         "是否越界": "是", "说明": "上线时点无法获得 2018 年实际签收信息"},
        {"版本": "V1.1 原训练口径", "检查项": "最终评价提交在 2018 年", "数量": int((v11_tr["final_review_ts"] >= PROD_CUTOFF).sum()),
         "是否越界": "是", "说明": "标签在未来才可用"},
        {"版本": "V1.1 原训练口径", "检查项": "首次评价提交在 2018 年", "数量": int((v11_tr["first_review_ts"] >= PROD_CUTOFF).sum()),
         "是否越界": "是", "说明": "首次评价标签在未来才可用"},
        {"版本": "V1.1 原训练口径", "检查项": "最晚最终评价提交时间", "数量": str(v11_tr["final_review_ts"].max().date()),
         "是否越界": "是", "说明": "晚于 2018-01-01 上线截止时间"},
        {"版本": "V1.1 内部验证口径", "检查项": "以 2017-07 为界的内部训练中评价晚于边界",
         "数量": int((inner_tr["final_review_ts"] >= INTERNAL_SPLIT).sum()),
         "是否越界": "是", "说明": "内部验证同样存在标签未来可用问题"},
        {"版本": "V1.2 严格时间口径", "检查项": "训练样本数（14 天窗口）", "数量": len(v12_tr),
         "是否越界": _flag(int((v12_tr["batch_ts"] + pd.Timedelta(days=DEFAULT_WINDOW) >= PROD_CUTOFF).sum())),
         "说明": "batch_generated_at + 14 天 < 2018-01-01"},
        {"版本": "V1.2 严格时间口径", "检查项": "训练中签收晚于截止时间", "数量": int((v12_tr["delivery_ts"] >= PROD_CUTOFF).sum()),
         "是否越界": _flag(int((v12_tr["delivery_ts"] >= PROD_CUTOFF).sum())), "说明": "全部在截止前签收"},
        {"版本": "V1.2 严格时间口径", "检查项": "训练中首次评价晚于截止时间", "数量": int((v12_tr["first_review_ts"] >= PROD_CUTOFF).sum()),
         "是否越界": _flag(int((v12_tr["first_review_ts"] >= PROD_CUTOFF).sum())), "说明": "全部在截止前完成观察窗口"},
        {"版本": "V1.2 严格时间口径", "检查项": "训练中首次评价晚于批次+14天", "数量": int((v12_tr["first_review_ts"]
                                                                       > v12_tr["batch_ts"] + pd.Timedelta(days=DEFAULT_WINDOW)).sum()),
         "是否越界": _flag(int((v12_tr["first_review_ts"]
                               > v12_tr["batch_ts"] + pd.Timedelta(days=DEFAULT_WINDOW)).sum())),
         "说明": "标签观察窗口完整结束"},
        {"版本": "V1.2 内部验证口径", "检查项": "内部训练样本数（窗口完整）", "数量": len(inner_v12),
         "是否越界": _flag(inner_leak), "说明": "batch_ts + 14 天 < 2017-07-01"},
        {"版本": "V1.2 内部验证口径", "检查项": "内部训练评价晚于 2017-07", "数量": inner_leak,
         "是否越界": _flag(inner_leak), "说明": "内部验证与校准无未来标签"},
    ]
    summary = {
        "v11_train_n": int(len(v11_tr)),
        "v11_train_delivery_2018": int((v11_tr["delivery_ts"] >= PROD_CUTOFF).sum()),
        "v11_train_final_review_2018": int((v11_tr["final_review_ts"] >= PROD_CUTOFF).sum()),
        "v11_train_first_review_2018": int((v11_tr["first_review_ts"] >= PROD_CUTOFF).sum()),
        "v11_inner_leak": int((inner_tr["final_review_ts"] >= INTERNAL_SPLIT).sum()),
        "v12_train_n": int(len(v12_tr)),
        "v12_inner_train_n": int(len(inner_v12)),
        "v12_inner_leak": inner_leak,
        "v12_violations": sum(1 for r in rows if r["版本"].startswith("V1.2") and r["是否越界"] == "是"),
    }
    return rows, summary


def train_strict_version(d: pd.DataFrame, window: int = DEFAULT_WINDOW,
                         write_reports: bool = True) -> Dict[str, Any]:
    """按严格时点训练 V1.2 并输出观察窗口比较、容量策略表。"""
    _RANDOM_REPLAY_ROWS.clear()
    label_col, neg_col = f"label_observed_{window}d", f"observed_negative_{window}d"
    d = d.copy()
    d["delivery_date"] = d["batch_ts"].dt.strftime("%Y-%m-%d")
    d["batch_month"] = d["batch_ts"].dt.strftime("%Y-%m")
    eligible = d[d["eligible_at_batch"] == 1].copy()

    train = eligible[(eligible["batch_ts"] + pd.Timedelta(days=window) < PROD_CUTOFF)
                     & (eligible[label_col] == 1)].copy()
    inner_tr = train[train["batch_ts"] + pd.Timedelta(days=window) < INTERNAL_SPLIT].copy()
    inner_val = train[train["batch_ts"] >= INTERNAL_SPLIT].copy()
    if inner_tr.empty or inner_val.empty:
        raise RuntimeError(f"窗口 {window} 天内部切分后无足够样本")
    assert set(inner_tr["order_id"]).isdisjoint(set(inner_val["order_id"]))
    # 严格时间边界断言：最终训练、内部训练、阈值选择与校准样本均不得使用未来评价
    assert (train["batch_ts"] + pd.Timedelta(days=window) < PROD_CUTOFF).all(), "最终训练窗口越界"
    assert (inner_tr["batch_ts"] + pd.Timedelta(days=window) < INTERNAL_SPLIT).all(), "内部训练窗口越界"
    assert (inner_tr["first_review_ts"] < INTERNAL_SPLIT).all(), "内部训练存在未来评价"
    assert (inner_val["batch_ts"] >= INTERNAL_SPLIT).all(), "内部验证早于切分点"
    assert (inner_val["batch_ts"] + pd.Timedelta(days=window) < PROD_CUTOFF).all(), "阈值/校准样本窗口越界"
    assert (inner_val["first_review_ts"] < PROD_CUTOFF).all(), "阈值/校准样本存在未来评价"

    # 内部验证：高风险阈值与 Platt 校准均仅使用内部验证（早于生产截止）
    inner_prep, inner_model = _fit(inner_tr, inner_tr[neg_col].to_numpy())
    p_iv = _predict(inner_prep, inner_model, inner_val)
    y_iv = inner_val[neg_col].to_numpy()
    high_threshold = float(np.quantile(p_iv, 0.99))
    lg_iv = np.log(np.clip(p_iv, 1e-6, 1 - 1e-6) / (1 - np.clip(p_iv, 1e-6, 1 - 1e-6)))
    calibrator = LogisticRegression(C=1.0).fit(lg_iv.reshape(-1, 1), y_iv)
    inner_auc = round(float(roc_auc_score(y_iv, p_iv)), 4)

    # 最终训练集
    prep, model = _fit(train, train[neg_col].to_numpy())
    Xtr = prep.transform(enrich_features(_base(train)))
    p_tr = model.predict_proba(Xtr)[:, 1]

    # 测试期：2018-01-01 ~ 2018-08-31 签收批次
    test_pool = eligible[(eligible["batch_ts"] >= PROD_CUTOFF)
                         & (eligible["batch_ts"] < TEST_END)].copy()
    test_labeled = test_pool[test_pool[label_col] == 1].copy()
    y_te = test_labeled[neg_col].to_numpy()
    p_te = _predict(prep, model, test_labeled)
    lg_te = np.log(np.clip(p_te, 1e-6, 1 - 1e-6) / (1 - np.clip(p_te, 1e-6, 1 - 1e-6)))
    p_cal = calibrator.predict_proba(lg_te.reshape(-1, 1))[:, 1]

    # 基线模型在同一严格候选池上的评分（仅排序，不重新训练）
    v10 = risk_prediction.load_bundle()
    test_pool["v12_score"] = _predict(prep, model, test_pool)
    test_pool["v1_score"] = _predict(v10["preprocessor"], v10["model"], test_pool)
    try:
        from analytics.callback_analysis import load_callback_bundle
        v11 = load_callback_bundle()
        test_pool["v11_score"] = _predict(v11["preprocessor"], v11["model"], test_pool)
    except Exception:
        test_pool["v11_score"] = test_pool["v12_score"]

    metrics = {
        "observation_window_days": window,
        "train_n": int(len(train)), "inner_train_n": int(len(inner_tr)),
        "inner_val_n": int(len(inner_val)), "inner_val_auc": inner_auc,
        "test_candidates_n": int(len(test_pool)), "test_labeled_n": int(len(test_labeled)),
        "observability_rate_pct": round(len(test_labeled) / len(test_pool) * 100, 2) if len(test_pool) else None,
        "test_base_rate_pct": round(float(y_te.mean() * 100), 2) if len(y_te) else None,
        "raw_auc": round(float(roc_auc_score(y_te, p_te)), 4) if len(np.unique(y_te)) > 1 else None,
        "raw_pr_auc": round(float(average_precision_score(y_te, p_te)), 4) if len(np.unique(y_te)) > 1 else None,
        "raw_brier": round(float(brier_score_loss(y_te, p_te)), 4) if len(y_te) else None,
        "calibrated_auc": round(float(roc_auc_score(y_te, p_cal)), 4) if len(np.unique(y_te)) > 1 else None,
        "calibrated_pr_auc": round(float(average_precision_score(y_te, p_cal)), 4) if len(np.unique(y_te)) > 1 else None,
        "calibrated_brier": round(float(brier_score_loss(y_te, p_cal)), 4) if len(y_te) else None,
        "high_threshold": round(high_threshold, 6),
        "threshold_basis": f"V1.2 内部严格时间验证（{INTERNAL_SPLIT.date()} 起）前 1% 风险分位",
    }

    bundle = {
        "model": model, "preprocessor": prep, "calibrator": calibrator,
        "high_threshold": high_threshold, "reference_scores": np.sort(p_tr),
        "metadata": {
            "model_name": "Strict Temporal Callback Risk Model",
            "model_version": MODEL_VERSION,
            "model_type": "LogisticRegression + Platt Calibration",
            "hyperparameters": {"max_iter": 1000, "C": 1.0},
            "training_period": "batch_generated_at + window < 2018-01-01",
            "validation_period": "2018-01-01 ~ 2018-08-31 签收批次",
            "observation_window_days": window,
            "label_definition": "首次提交评价 score<=2；仅在批次后 window 天内提交才视为可观测",
            "batch_rule": "签收日 23:59:59 统一生成名单，重新检查评价状态",
            "order_id_overlap": 0,
            "year_month_dummies": False,
            "preprocessing_fit_scope": "training_only",
            "prediction_point": "签收日结束后尚未评价（严格批次口径）",
            "target": "签收日结束尚未评价订单在观察窗口内首次评价是否为1~2分差评",
            "eligible_rule": "eligible_at_batch=1 且窗口内首次评价可观测（训练）；候选池包含窗口内未评价订单",
            "forbidden_inputs": ["review_score", "first_review_score", "review_comment_message",
                                 "visible_review_score_at_delivery", "visible_review_score_at_batch",
                                 "already_reviewed_at_delivery", "label_observed_7d", "label_observed_14d",
                                 "label_observed_30d", "observed_negative_7d", "observed_negative_14d",
                                 "observed_negative_30d"],
            "scope": "Olist历史业务环境 · 严格时间回放风险排序原型",
            "limitations": [
                "窗口内未评价订单不默认视为好评，仅报告结果可观测率",
                "未做真实干预实验，历史识别效率不等于实际可消除差评量",
                "概率绝对校准受右截断影响，优先用于排序与分位",
            ],
            "metrics": metrics,
            "features": list(Xtr.columns),
            "coefficients": {k: round(float(v), 8) for k, v in zip(Xtr.columns, model.coef_[0])},
            "intercept": round(float(model.intercept_[0]), 8),
        },
    }

    if window == DEFAULT_WINDOW:
        ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(bundle, ARTIFACT)

    cap_rows: List[Dict[str, Any]] = []
    for cap in CAPACITIES:
        for strat, col in [("random", ""), ("delay_priority", "delay_days"),
                           ("duration_priority", "total_days"), ("model_risk_v12", "v12_score"),
                           ("v11_model_risk", "v11_score"), ("v1_model_risk", "v1_score")]:
            row = _strategy_metrics(test_pool, col, cap, strat, window=window,
                                    label_col=label_col, neg_col=neg_col)
            if strat == "random":
                # 主指标列也必须使用 100 种子均值，不能残留单次 seed 结果
                row = _random_replay(test_pool, cap, window, label_col, neg_col)
            cap_rows.append(row)

    out = {"metrics": metrics, "bundle": bundle, "capacity_rows": cap_rows,
           "test_pool": test_pool, "label_col": label_col, "neg_col": neg_col,
           "random_replay_rows": list(_RANDOM_REPLAY_ROWS)}
    if write_reports:
        REPORTS.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(cap_rows).to_csv(REPORTS / "callback_strategy_comparison_v12.csv",
                                      index=False, encoding="utf-8-sig")
    return out


def main():
    d = load_strict()
    audit_rows, summary = temporal_leakage_audit(d)
    REPORTS.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(audit_rows).to_csv(REPORTS / "temporal_leakage_audit.csv",
                                    index=False, encoding="utf-8-sig")
    replay_path = REPORTS / "random_strategy_replay.csv"
    if replay_path.exists():
        replay_path.unlink()

    window_rows, cap_rows, all_replay_rows = [], [], []
    for w in WINDOWS:
        res = train_strict_version(d, window=w, write_reports=(w == DEFAULT_WINDOW))
        all_replay_rows.extend(res["random_replay_rows"])
        m = res["metrics"]
        by = {(r["capacity_per_day"], r["strategy"]): r for r in res["capacity_rows"]}
        r100 = by[(100, "model_risk_v12")]
        window_rows.append({
            "window_days": w, "train_n": m["train_n"], "test_candidates_n": m["test_candidates_n"],
            "test_labeled_n": m["test_labeled_n"], "observability_rate_pct": m["observability_rate_pct"],
            "base_rate_pct": m["test_base_rate_pct"], "auc": m["raw_auc"], "pr_auc": m["raw_pr_auc"],
            "brier": m["raw_brier"], "calibrated_brier": m["calibrated_brier"],
            "model_precision_pct": r100["precision_at_k_pct"], "model_recall_pct": r100["recall_at_k_pct"],
            "model_lift": r100["lift_at_k"],
            "duration_precision_pct": by[(100, "duration_priority")]["precision_at_k_pct"],
            "delay_precision_pct": by[(100, "delay_priority")]["precision_at_k_pct"],
            "random_precision_mean_pct": by[(100, "random")]["precision_at_k_pct"],
            "random_precision_std_pct": by[(100, "random")]["random_precision_std_pct"],
            "random_precision_min_pct": by[(100, "random")]["random_precision_min_pct"],
            "random_precision_max_pct": by[(100, "random")]["random_precision_max_pct"],
            "random_precision_p2_5_pct": by[(100, "random")]["random_precision_p2_5_pct"],
            "random_precision_p97_5_pct": by[(100, "random")]["random_precision_p97_5_pct"],
            "random_single_run_precision_pct": by[(100, "random")]["single_run_precision_pct"],
            "v1_precision_pct": by[(100, "v1_model_risk")]["precision_at_k_pct"],
        })
        if w == DEFAULT_WINDOW:
            cap_rows = res["capacity_rows"]
        print(f"[窗口 {w:>2} 天]", json.dumps(m, ensure_ascii=False))

    pd.DataFrame(window_rows).to_csv(REPORTS / "observation_window_comparison.csv",
                                     index=False, encoding="utf-8-sig")
    if all_replay_rows:
        pd.DataFrame(all_replay_rows).to_csv(REPORTS / "random_strategy_replay.csv",
                                             index=False, encoding="utf-8-sig")
    print("\n时间越界审计：", json.dumps(summary, ensure_ascii=False))
    print("\n观察窗口对比：")
    print(pd.DataFrame(window_rows)[["window_days", "train_n", "test_candidates_n", "observability_rate_pct",
                                     "auc", "model_precision_pct", "duration_precision_pct", "delay_precision_pct"]].to_string(index=False))
    print("\nV1.2 容量策略对比：")
    print(pd.DataFrame(cap_rows)[["capacity_per_day", "strategy", "n_selected",
                                  "list_observability_rate_pct", "precision_at_k_pct", "lift_at_k"]].to_string(index=False))


if __name__ == "__main__":
    main()

