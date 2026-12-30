"""P3「03 订单风险与客户干预」计算层。

严格约束：
- 风险预测仅使用 14 个业务变量，禁止评分/评论/评价时点状态进入模型特征；
- 评价时点状态仅用于售后 vs 主动回访分流，以及历史效果验证；
- 最终未评价订单不默认视为好评，单列结果可观测率；
- 按每日签收批次回放，同一候选池、同一回访容量比较四套策略；
- 所有数值由真实数据实时计算，不硬编码、不宣称历史识别的差评可被消除。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from analytics import risk_prediction
from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.diagnostics import FILTER_COLUMNS
from analytics.feature_engineering import ORDER_INPUT_FIELDS, derive_order_features, enrich_features
from analytics.prediction_timing import TIMING_TABLE

ROOT = Path(__file__).resolve().parent.parent
CALLBACK_ARTIFACT = ROOT / "models" / "artifacts" / "callback_risk_model.joblib"
CALLBACK_V12_ARTIFACT = ROOT / "models" / "artifacts" / "callback_risk_model_v12.joblib"
_CALLBACK_BUNDLE: Optional[Dict[str, Any]] = None
_CALLBACK_V12_BUNDLE: Optional[Dict[str, Any]] = None
DEFAULT_MODEL_VERSION = "v1.2"
STRICT_WINDOW_DAYS = 14

# P5.1.1：历史验证、当日批次名单与 CSV 导出共用同一策略排序定义
STRATEGY_LABELS = {
    "model_risk": "V1.2 模型风险优先",
    "delay_priority": "延迟优先",
    "duration_priority": "配送时长优先",
    "random": "随机回访（可复现种子）",
}
STRATEGY_SORT_BASIS = {
    "model_risk": "V1.2 风险分降序 → 随机序破平",
    "delay_priority": "延迟天数降序 → 随机序破平",
    "duration_priority": "实际配送时长降序 → 随机序破平",
    "random": "可复现随机种子抽样（单次执行名单，非 100 次回放均值）",
}


def rank_callback_strategy(pool: pd.DataFrame, strategy: str, seed: int = 42,
                           score_col: str = "v12_score",
                           extra_tiebreak: Optional[str] = None) -> pd.DataFrame:
    """统一策略排序：历史验证、当日执行名单与导出共用，避免出现策略与名单不一致。"""
    rng = np.random.default_rng(seed)
    ranked = pool.copy()
    ranked["_rand"] = rng.random(len(ranked))
    if strategy == "random":
        cols, asc = ["delivery_date", "_rand"], [True, True]
    elif strategy == "delay_priority":
        cols, asc = ["delivery_date", "delay_days", "_rand"], [True, False, True]
    elif strategy == "duration_priority":
        cols, asc = ["delivery_date", "total_days", "_rand"], [True, False, True]
    elif strategy in ("model_risk", "v1_model_risk", "v11_model_risk"):
        cols, asc = ["delivery_date", score_col, "_rand"], [True, False, True]
    else:
        raise ValueError(f"未知策略：{strategy}")
    if extra_tiebreak and extra_tiebreak in ranked.columns:
        cols.append(extra_tiebreak)
        asc.append(True)
    ranked = ranked.sort_values(cols, ascending=asc, kind="mergesort")
    ranked["_rk"] = ranked.groupby("delivery_date").cumcount() + 1
    return ranked

ACTION_LABELS = {
    "verify_all_items_received": "优先确认用户是否完整收到商品",
    "proactive_delivery_communication": "主动沟通配送延误并同步物流进度",
    "check_missing_or_damaged_items": "核实商品是否存在缺件、破损或错发",
    "review_fulfillment_handoff": "复核商家审批与物流交接耗时",
    "routine_monitoring": "常规观察，暂不占用回访名额",
}

RISK_FACTOR_LABELS = dict(risk_prediction.FEATURE_LABELS)
RISK_FACTOR_LABELS["delay_neg_z"] = "提前送达幅度（相对训练均值）"


def load_callback_bundle(artifact_path: Optional[Path] = None,
                         model_version: str = "v1.1") -> Dict[str, Any]:
    global _CALLBACK_BUNDLE, _CALLBACK_V12_BUNDLE
    if model_version == "v1.2":
        if artifact_path is not None or _CALLBACK_V12_BUNDLE is None:
            p = Path(artifact_path or CALLBACK_V12_ARTIFACT)
            if not p.exists():
                raise FileNotFoundError(f"V1.2 严格时间模型不存在：{p}，请先运行 python models/train_callback_v12.py")
            import joblib
            bundle = joblib.load(p)
            if artifact_path is None:
                _CALLBACK_V12_BUNDLE = bundle
            return bundle
        return _CALLBACK_V12_BUNDLE
    if artifact_path is not None or _CALLBACK_BUNDLE is None:
        p = Path(artifact_path or CALLBACK_ARTIFACT)
        if not p.exists():
            raise FileNotFoundError(f"主动回访模型不存在：{p}，请先运行 python models/train_callback.py")
        import joblib
        bundle = joblib.load(p)
        if artifact_path is None:
            _CALLBACK_BUNDLE = bundle
        return bundle
    return _CALLBACK_BUNDLE


def load_model_bundle(model_version: str = DEFAULT_MODEL_VERSION) -> Dict[str, Any]:
    if model_version == "v1.2":
        return load_callback_bundle(model_version="v1.2")
    if model_version == "v1.1":
        return load_callback_bundle(model_version="v1.1")
    if model_version == "v1.0":
        return risk_prediction.load_bundle()
    raise ValueError("model_version 仅支持 v1.2、v1.1 或 v1.0")


def _where(filters: Optional[Dict[str, Any]], alias: str = "o") -> tuple:
    clauses, params = [], []
    for key, (col, op) in FILTER_COLUMNS.items():
        val = (filters or {}).get(key)
        if val is not None and str(val).strip() != "":
            clauses.append(f'{alias}."{col}" {op} ?')
            params.append(str(val))
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def query_joined(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> pd.DataFrame:
    where, params = _where(filters)
    con = load_duckdb(db_path)
    try:
        sql = f"SELECT o.*, t.* EXCLUDE (order_id) FROM fact_orders o JOIN {TIMING_TABLE} t ON o.order_id = t.order_id{where}"
        return con.execute(sql, params).df()
    finally:
        con.close()


def _score_with_bundle(df: pd.DataFrame, bundle: Dict[str, Any], calibrated: bool = False) -> np.ndarray:
    base = df.drop(columns=[c for c in risk_prediction.FORBIDDEN_INPUT_FIELDS if c in df.columns], errors="ignore")
    X = bundle["preprocessor"].transform(enrich_features(base))
    p = bundle["model"].predict_proba(X)[:, 1]
    if calibrated and bundle.get("calibrator") is not None:
        lg = np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6)))
        p = bundle["calibrator"].predict_proba(lg.reshape(-1, 1))[:, 1]
    return p


def _percentile(prob: float, reference: np.ndarray) -> float:
    if reference is None or len(reference) == 0:
        return 0.0
    return round(float(np.searchsorted(np.sort(reference), prob) / len(reference)), 4)


def _risk_level(prob: float, high_threshold: float, medium_threshold: float) -> str:
    if prob >= high_threshold:
        return "high"
    if prob >= medium_threshold:
        return "medium"
    return "low"


def _contributions(model, features: List[str], row: pd.Series) -> List[Dict[str, Any]]:
    out = []
    for name, beta in zip(features, model.coef_[0]):
        if name == "const":
            continue
        x = float(row.get(name, 0.0))
        c = float(beta * x)
        if name in RISK_FACTOR_LABELS and abs(c) > 1e-6:
            out.append({"feature": name, "label": RISK_FACTOR_LABELS[name],
                        "value": round(x, 4), "log_odds_contribution": round(c, 4)})
    out.sort(key=lambda r: r["log_odds_contribution"], reverse=True)
    return out


def _actions(order: Dict[str, Any], factors: List[Dict[str, Any]], status: str = "unreviewed_at_delivery") -> List[Dict[str, str]]:
    if status == "negative_at_delivery":
        return [{"code": "after_sales", "text": "签收时已有可见差评：转入售后处理与问题复盘，不占用差评预防回访名额"}]
    if status == "other_review_at_delivery":
        return [{"code": "routine_service", "text": "签收时已有非差评评价：进入常规客户服务，暂不进入差评预警名单"}]
    by = {f["feature"]: f["log_odds_contribution"] for f in factors}
    codes = []
    if int(order.get("seller_count") or 1) >= 2:
        codes.append("verify_all_items_received")
    if by.get("delay_pos_z", 0) > 0.3:
        codes.append("proactive_delivery_communication")
    if by.get("item_n_z", 0) > 0.2:
        codes.append("check_missing_or_damaged_items")
    if by.get("approve_ship_hours_z", 0) > 0.2 or by.get("approve_ship_h_missing", 0) > 0:
        codes.append("review_fulfillment_handoff")
    if not codes:
        codes.append("routine_monitoring")
    return [{"code": c, "text": ACTION_LABELS[c]} for c in codes]


def assess_single_order(order: Dict[str, Any], model_version: str = "v1.1",
                        scope_tag: str = "手动模拟订单",
                        review_status_as_of: Optional[str] = None,
                        artifact_path: Optional[Path] = None) -> Dict[str, Any]:
    """单笔风险评估：14 个业务字段 → 风险评分、分位、正负因素、业务建议。"""
    if model_version not in ("v1.0", "v1.1", "v1.2"):
        raise ValueError("model_version 仅支持 v1.2、v1.1 或 v1.0")
    base, warnings = derive_order_features(order)
    bundle = load_model_bundle(model_version) if artifact_path is None else (
        load_callback_bundle(artifact_path, model_version="v1.2" if model_version == "v1.2" else "v1.1")
        if model_version != "v1.0" else risk_prediction.load_bundle(artifact_path))
    X = bundle["preprocessor"].transform(enrich_features(base))
    prob = float(bundle["model"].predict_proba(X)[:, 1][0])
    meta = bundle["metadata"]
    high_t = float(meta.get("metrics", {}).get("high_threshold", risk_prediction.HIGH_THRESHOLD))
    med_t = float(np.quantile(bundle["reference_scores"], 0.80)) if bundle.get("reference_scores") is not None else risk_prediction.MEDIUM_THRESHOLD
    factors = _contributions(bundle["model"], list(X.columns), X.iloc[0])
    status = review_status_as_of or "unreviewed_at_delivery"
    if status not in ("unreviewed_at_delivery", "negative_at_delivery", "other_review_at_delivery"):
        raise ValueError("review_status_as_of 取值不合法")
    level = "not_applicable" if status != "unreviewed_at_delivery" else _risk_level(prob, high_t, med_t)
    return {
        "model_version": meta["model_version"],
        "model_family": model_version,
        "scope_tag": scope_tag,
        "prediction_point": meta["prediction_point"],
        "review_status_as_of": status,
        "risk_probability": round(prob, 6),
        "risk_score_note": "模型风险评分（排序与分位用途），不是经过严格概率校准的真实差评概率",
        "risk_level": level,
        "risk_percentile": _percentile(prob, bundle.get("reference_scores")),
        "thresholds": {"high": round(high_t, 6), "medium": round(med_t, 6),
                       "basis": meta.get("metrics", {}).get("threshold_basis", "历史验证集风险分布与客服容量")},
        "positive_risk_factors": [f for f in factors if f["log_odds_contribution"] > 0][:6],
        "protective_factors": [f for f in factors if f["log_odds_contribution"] < 0][:6],
        "recommended_actions": _actions(order, factors, status),
        "data_quality_warnings": warnings,
        "hint": "Log-odds 贡献表示相对训练集参考基准的线性预测贡献，不是差评概率增加的百分点；用于风险排序，不构成因果证明",
    }


def sample_orders(db_path=DEFAULT_DB) -> List[Dict[str, Any]]:
    """从真实历史订单选取四类示例，严格隐藏评价结果与评论字段。"""
    d = query_joined(None, db_path)
    d = d[(d["eligible_for_callback"] == 1) & (d["label_observed"] == 1)]
    cases = [
        ("正常履约订单", (d["is_delayed"] == 0) & (d["total_days"] <= 8) & (d["seller_count"] == 1)),
        ("严重延迟订单", (d["delay_days"] >= 10)),
        ("多件跨卖家订单", (d["item_n"] >= 3) & (d["seller_count"] >= 2)),
        ("配送较长但未超承诺", (d["total_days"] >= 15) & (d["delay_days"] <= 0)),
    ]
    out = []
    for label, cond in cases:
        c = d[cond]
        if c.empty:
            continue
        row = c.sort_values("order_purchase_timestamp").iloc[0]
        item = {}
        for k in ORDER_INPUT_FIELDS:
            v = row[k]
            if pd.isna(v):
                item[k] = None
            elif k in ("item_n", "seller_count", "payment_installments"):
                item[k] = int(v)
            elif k in ("item_price", "freight_value", "weight_kg"):
                item[k] = float(v)
            else:
                item[k] = str(v)
        for ts in ["order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date", "order_delivered_customer_date"]:
            if item[ts] is not None:
                item[ts] = pd.to_datetime(item[ts]).strftime("%Y-%m-%d %H:%M:%S")
        if item["order_estimated_delivery_date"] is not None:
            item["order_estimated_delivery_date"] = pd.to_datetime(item["order_estimated_delivery_date"]).strftime("%Y-%m-%d")
        out.append({"label": label, "order_id": row["order_id"], "inputs": item})
    return out


def _main_factor(factors: List[Dict[str, Any]]) -> str:
    return factors[0]["label"] if factors else "无显著正向风险因素"


def available_dates(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    d = query_joined(filters, db_path)
    d["delivery_date"] = pd.to_datetime(d["prediction_as_of"]).dt.strftime("%Y-%m-%d")
    g = d.dropna(subset=["delivery_date"]).groupby("delivery_date").agg(
        n_delivered=("order_id", "size"),
        n_already_reviewed=("already_reviewed_at_delivery", "sum"),
        n_eligible=("eligible_for_callback", "sum"),
        n_eligible_at_batch=("eligible_at_batch", "sum"),
        n_negative_at_batch=("review_status_at_batch", lambda s: int((s == "negative_at_batch").sum())),
    ).reset_index().sort_values("delivery_date")
    return {"dates": g.to_dict("records"), "n_dates": len(g),
            "date_basis": "签收日期（批次生成时点为签收日 23:59:59）",
            "note": "按签收日结束后统一批次回放：名单生成前重新检查评价状态，排除截至批次时点已评价订单"}


def callback_batch(as_of_date: str, capacity: int = 100, filters: Optional[Dict[str, Any]] = None,
                   model_version: str = DEFAULT_MODEL_VERSION, db_path=DEFAULT_DB,
                   strategy: str = "model_risk", seed: int = 42) -> Dict[str, Any]:
    """按签收日 23:59:59 统一批次生成主动回访名单与已有差评售后名单。"""
    if capacity < 1:
        raise ValueError("capacity 必须 ≥ 1")
    try:
        pd.Timestamp(as_of_date)
    except Exception as e:
        raise ValueError(f"as_of_date 不是合法日期：{as_of_date}") from e
    bundle = load_model_bundle(model_version)
    strict = model_version == "v1.2"
    d = query_joined(filters, db_path)
    d["delivery_date"] = pd.to_datetime(d["prediction_as_of"]).dt.strftime("%Y-%m-%d")
    day = d[d["delivery_date"] == as_of_date].copy()
    elig_col = "eligible_at_batch" if strict else "eligible_for_callback"
    label_col = "label_observed_14d" if strict else "label_observed"
    neg_col = "observed_negative_14d" if strict else "observed_negative"
    after_status = "negative_at_batch" if strict else "negative_at_delivery"
    score_col = "visible_review_score_at_batch" if strict else "visible_review_score_at_delivery"
    elig = day[day[elig_col] == 1].copy()
    after = day[day["review_status_at_batch" if strict else "review_status_as_of"] == after_status].copy()

    high_t = float(bundle["metadata"].get("metrics", {}).get("high_threshold", risk_prediction.HIGH_THRESHOLD))
    med_t = float(np.quantile(bundle["reference_scores"], 0.80)) if bundle.get("reference_scores") is not None else risk_prediction.MEDIUM_THRESHOLD
    callback_rows: List[Dict[str, Any]] = []
    if len(elig):
        p = _score_with_bundle(elig, bundle)
        elig["_score"] = p
        elig = rank_callback_strategy(elig, strategy, seed, score_col="_score", extra_tiebreak="order_id")
        top = elig[elig["_rk"] <= capacity]
        X_top = bundle["preprocessor"].transform(enrich_features(top.drop(
            columns=[c for c in risk_prediction.FORBIDDEN_INPUT_FIELDS if c in top.columns], errors="ignore")))
        for rank, (_, r) in enumerate(top.iterrows(), start=1):
            fac = _contributions(bundle["model"], list(X_top.columns), X_top.loc[r.name])
            risk_lvl = _risk_level(float(r["_score"]), high_t, med_t)
            callback_rows.append({
                "priority": rank, "order_id": r["order_id"],
                "risk_score": round(float(r["_score"]), 6),
                "risk_level": risk_lvl,
                "risk_percentile": _percentile(float(r["_score"]), bundle.get("reference_scores")),
                "delay_days": int(r["delay_days"]) if pd.notna(r["delay_days"]) else None,
                "total_days": round(float(r["total_days"]), 2) if pd.notna(r["total_days"]) else None,
                "category": r["category"],
                "main_risk_factor": _main_factor(fac),
                "suggested_action": _actions({"seller_count": r["seller_count"]}, fac)[0]["text"],
                "label_observed": int(r[label_col]),
                "actual_negative": int(r[neg_col]) if r[label_col] == 1 else None,
                "batch_generated_at": str(r["batch_generated_at"]),
                "review_status_at_batch": r["review_status_at_batch"],
                "eligible_at_batch": int(r["eligible_at_batch"]),
                "callback_execution_status": r["callback_execution_status"],
                "strategy": strategy,
                "strategy_name": STRATEGY_LABELS.get(strategy, strategy),
                "rank": rank,
                "selection_reason": (
                    f"V1.2 风险分 {float(r['_score']):.4f}（{risk_lvl}）" if strategy == "model_risk" else
                    f"延迟 {int(r['delay_days'])} 天" if strategy == "delay_priority" and pd.notna(r["delay_days"]) else
                    f"配送耗时 {float(r['total_days']):.2f} 天" if strategy == "duration_priority" and pd.notna(r["total_days"]) else
                    f"可复现随机种子 {seed} 抽样"
                ),
                "business_date": as_of_date,
                "sort_basis": STRATEGY_SORT_BASIS.get(strategy, strategy),
                "random_seed": seed if strategy == "random" else None,
                "single_run_vs_replay": "单次执行名单" if strategy == "random" else None,
            })
    n_obs = int(elig[label_col].sum()) if len(elig) else 0
    after_rows = [{
        "order_id": r["order_id"],
        "visible_review_score_at_batch": int(r[score_col]),
        "delay_days": int(r["delay_days"]) if pd.notna(r["delay_days"]) else None,
        "total_days": round(float(r["total_days"]), 2) if pd.notna(r["total_days"]) else None,
        "category": r["category"],
        "action": "售后处理与问题复盘（批次生成时已可见差评）",
    } for _, r in after.sort_values(score_col).iterrows()]
    return {
        "as_of_date": as_of_date, "scope": filters or {}, "capacity": capacity,
        "strategy": strategy, "strategy_name": STRATEGY_LABELS.get(strategy, strategy),
        "sort_basis": STRATEGY_SORT_BASIS.get(strategy, strategy), "seed": seed,
        "model_version": bundle["metadata"]["model_version"],
        "model_family": model_version,
        "batch_generated_at": f"{as_of_date} 23:59:59",
        "date_basis": "签收日 23:59:59 批次口径；名单生成时重新检查评价状态",
        "label_basis": "首次提交评价 · 14 天观察窗口" if strict else "最终评价（V1.1 历史口径）",
        "high_threshold_pct": round(high_t * 100, 2),
        "kpi": {
            "n_delivered": int(len(day)),
            "n_already_reviewed": int(day["already_reviewed_at_delivery"].sum()) if len(day) else 0,
            "n_reviewed_at_batch": int((day["review_status_at_batch"] != "unreviewed_at_batch").sum()) if len(day) else 0,
            "n_eligible": int(len(elig)),
            "n_high_risk": int((elig["_score"] >= high_t).sum()) if len(elig) else 0,
            "capacity": capacity,
            "n_suggested": len(callback_rows),
            "n_after_sales": len(after_rows),
            "n_observed": n_obs,
            "observability_rate_pct": round(n_obs / len(elig) * 100, 2) if len(elig) else None,
            "n_list_observed": int(sum(r["label_observed"] for r in callback_rows)),
            "list_observability_rate_pct": round(sum(r["label_observed"] for r in callback_rows) / len(callback_rows) * 100, 2) if callback_rows else None,
        },
        "callback_list": callback_rows,
        "after_sales_list": after_rows,
        "note": "签收日 23:59:59 统一生成批次名单并重新检查评价状态：截至批次时点已评价订单已排除，其中已差评自动转入售后名单；14 天观察窗口内未评价订单不默认标为好评；回访名单仅代表历史风险排序，不宣称可消除差评",
    }


def import_csv_assessment(rows: List[Dict[str, Any]], model_version: str = DEFAULT_MODEL_VERSION) -> Dict[str, Any]:
    """标准模板 CSV 逐行校验与风险计算。"""
    results, n_ok = [], 0
    for i, row in enumerate(rows, start=1):
        try:
            res = assess_single_order(row, model_version=model_version, scope_tag="标准模板批量导入")
            results.append({"row": i, "valid": True, "risk_probability": res["risk_probability"],
                            "risk_level": res["risk_level"], "risk_percentile": res["risk_percentile"],
                            "main_risk_factor": _main_factor(res["positive_risk_factors"]),
                            "warnings": res["data_quality_warnings"]})
            n_ok += 1
        except Exception as e:
            results.append({"row": i, "valid": False, "error": str(e)})
    return {"n_total": len(rows), "n_valid": n_ok, "n_invalid": len(rows) - n_ok,
            "model_version": model_version, "rows": results}


def _metrics_at_k(pool: pd.DataFrame, score_col: str, capacity: int,
                  strategy: str, seed: int = 42,
                  label_col: str = "label_observed_14d",
                  neg_col: str = "observed_negative_14d") -> Dict[str, Any]:
    """同日同容量排序；无法计算的指标返回 None，不显示为 0。"""
    ranked = rank_callback_strategy(pool, strategy, seed, score_col)
    pool = ranked
    top = ranked[ranked["_rk"] <= capacity]
    n_obs = int((pool[label_col] == 1).sum())
    neg_total = int(pool.loc[pool[label_col] == 1, neg_col].sum())
    o = top[top[label_col] == 1]
    list_obs = len(o)
    hit = int(o[neg_col].sum())
    selected = len(top)
    base = neg_total / n_obs if n_obs else None
    prec = hit / list_obs if list_obs else None
    rec = hit / neg_total if neg_total else None
    return {
        "strategy": strategy, "capacity_per_day": capacity, "n_candidates": int(len(pool)),
        "n_selected": selected, "n_list_observed": list_obs,
        "n_list_unobserved": selected - list_obs,
        "list_observability_rate_pct": round(list_obs / selected * 100, 2) if selected else None,
        "n_pool_observed": n_obs,
        "pool_observability_rate_pct": round(n_obs / len(pool) * 100, 2) if len(pool) else None,
        "observed_base_rate_pct": round(base * 100, 2) if base is not None else None,
        "observed_negatives_in_pool": neg_total,
        "observed_negatives_in_list": hit,
        "precision_at_k_pct": round(prec * 100, 2) if prec is not None else None,
        "recall_at_k_pct": round(rec * 100, 2) if rec is not None else None,
        "lift_at_k": round(prec / base, 2) if (prec is not None and base) else None,
    }


def _coverage_curve(pool: pd.DataFrame, score_col: str, seed: int = 42,
                    label_col: str = "label_observed_14d",
                    neg_col: str = "observed_negative_14d") -> List[Dict[str, Any]]:
    rng = np.random.default_rng(seed)
    pool = pool.copy()
    pool["_rand"] = rng.random(len(pool))
    ks = [10, 20, 50, 100, 150, 200]
    n_obs_pool = int((pool[label_col] == 1).sum())
    neg_total = int(pool.loc[pool[label_col] == 1, neg_col].sum())
    base = neg_total / n_obs_pool if n_obs_pool else None
    ranked = {}
    for strategy, col, asc in [("model_risk", score_col, False), ("delay_priority", "delay_days", False),
                               ("duration_priority", "total_days", False), ("random", "_rand", True)]:
        df = pool.sort_values(["delivery_date", col, "_rand"], ascending=[True, asc, True], kind="mergesort").copy()
        df["_rk"] = df.groupby("delivery_date").cumcount() + 1
        df["_obs"] = (df[label_col] == 1).astype(int)
        df["_neg"] = ((df[label_col] == 1) & (df[neg_col] == 1)).astype(int)
        ranked[strategy] = df
    out = []
    for k in ks:
        row = {"capacity_per_day": k}
        for strategy, df in ranked.items():
            sel = df[df["_rk"] <= k]
            list_obs = int(sel["_obs"].sum())
            hit = int(sel["_neg"].sum())
            row[strategy] = {
                "precision_pct": round(hit / list_obs * 100, 2) if list_obs else None,
                "recall_pct": round(hit / neg_total * 100, 2) if neg_total else None,
                "lift": round((hit / list_obs) / base, 2) if list_obs and base else None,
                "n_list_observed": list_obs,
            }
        out.append(row)
    return out


def _calibration_curve(y: np.ndarray, p: np.ndarray, bins: int = 10) -> List[Dict[str, Any]]:
    if len(p) == 0 or len(np.unique(y)) < 2:
        return []
    q = pd.qcut(pd.Series(p), q=bins, duplicates="drop")
    rows = []
    for iv, idx in q.groupby(q, observed=True).groups.items():
        idx = list(idx)
        rows.append({"bin": str(iv), "n": len(idx),
                     "predicted_mean_pct": round(float(np.mean(p[idx]) * 100), 2),
                     "observed_negative_pct": round(float(np.mean(y[idx]) * 100), 2)})
    return rows


def _empty_validation(filters: Dict[str, Any], capacity: int, seed: int,
                      status: str, note: str, n_candidates: int = 0,
                      extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out = {
        "scope": filters, "capacity_per_day": capacity, "seed": seed,
        "data_status": status, "data_status_note": note, "business_conclusion": None,
        "n_candidates": n_candidates, "n_labeled": 0, "observability_rate_pct": None,
        "strategies": [], "model_metrics": [], "calibration": [], "coverage_curve": [],
        "random_replay_range": None, "high_threshold": None,
        "date_basis": "签收日 23:59:59 批次生成日期口径",
        "label_basis": "首次提交评价 · 14 天观察窗口",
        "note": "无法计算的统计指标返回 null，不以 0.00% 代替；未评价订单不默认视为好评",
    }
    if extra:
        out.update(extra)
    return out


def history_validation(filters: Optional[Dict[str, Any]] = None, capacity: int = 100,
                       seed: int = 42, db_path=DEFAULT_DB,
                       model_version: str = DEFAULT_MODEL_VERSION) -> Dict[str, Any]:
    """严格按签收批次时点同池同容量比较策略，并正确处理边界数据状态。"""
    if capacity < 1:
        raise ValueError("capacity 必须 ≥ 1")
    if model_version not in ("v1.2", "v1.1"):
        raise ValueError("model_version 仅支持 v1.2（严格）或 v1.1（历史口径）")
    strict = model_version == "v1.2"
    label_col = "label_observed_14d" if strict else "label_observed"
    neg_col = "observed_negative_14d" if strict else "observed_negative"
    applied = dict(filters or {})
    start_month = applied.pop("start_month", None)
    end_month = applied.pop("end_month", None)
    use_default_window = not start_month and not end_month
    if use_default_window:
        scope_note = "默认采用 2018 年 1–8 月实际签收批次（V1.2 严格时间外验证区间）"
    else:
        scope_note = "月份筛选沿用全局下单月份口径；回放按签收日 23:59:59 批次执行"
    d = query_joined(applied, db_path)
    d["delivery_date"] = pd.to_datetime(d["prediction_as_of"]).dt.strftime("%Y-%m-%d")
    batch_ts = pd.to_datetime(d["batch_generated_at"])
    if strict:
        if use_default_window:
            mask = (batch_ts >= "2018-01-01") & (batch_ts < "2018-09-01")
        else:
            mask = pd.Series(True, index=d.index)
            if start_month:
                mask &= d["month"] >= start_month
            if end_month:
                mask &= d["month"] <= end_month
        d = d[mask].copy()
        pool = d[d["eligible_at_batch"] == 1].copy()
        date_basis = ("默认 2018-01-01~2018-08-31 签收批次口径（未加月份筛选）"
                      if use_default_window else "全局下单月份筛选 + 签收日 23:59:59 批次回放")
        label_basis = "首次提交评价 · 14 天观察窗口"
    else:
        mask = pd.Series(True, index=d.index)
        if start_month:
            mask &= d["month"] >= start_month
        if end_month:
            mask &= d["month"] <= end_month
        d = d[mask].copy()
        pool = d[d["eligible_for_callback"] == 1].copy()
        date_basis = "下单月份口径（V1.1 历史回放）"
        label_basis = "最终评价（V1.1 历史口径）"

    applied_scope = {k: v for k, v in (filters or {}).items() if v is not None}
    if use_default_window:
        applied_scope["start_month"] = "2018-01"
        applied_scope["end_month"] = "2018-08"
        applied_scope["default_time_window"] = "2018-01-01~2018-08-31 签收批次"
    common = {
        "scope": applied_scope, "capacity_per_day": capacity, "seed": seed,
        "date_basis": date_basis, "label_basis": label_basis,
        "model_family": model_version,
    }
    if pool.empty:
        return _empty_validation(applied_scope, capacity, seed, "no_candidates",
                                 "当前筛选范围内没有符合条件的主动回访候选订单", extra=common)
    in_sample = int((pool["batch_ts" if "batch_ts" in pool else "month"] < "2018-01").sum()) if False else int(
        (pd.to_datetime(pool["batch_generated_at"]) < "2018-01-01").sum())
    if in_sample:
        scope_note += f"；注意：当前候选池含 {in_sample:,} 笔训练期订单（2018 年前），存在样本内高估风险"
    else:
        scope_note += "；当前候选池全部位于 2018 年严格时间外区间"

    v12 = load_model_bundle("v1.2") if strict else None
    v11 = load_callback_bundle(model_version="v1.1")
    v10 = risk_prediction.load_bundle()
    pool["v12_score"] = _score_with_bundle(pool, v12) if strict else np.nan
    pool["v11_score"] = _score_with_bundle(pool, v11)
    pool["v1_score"] = _score_with_bundle(pool, v10)
    pool["v1_model_risk"] = pool["v1_score"]
    label = pool[pool[label_col] == 1]
    y = label[neg_col].to_numpy()
    n_obs = int(len(label))
    neg_total = int(np.nansum(y))
    n_classes = len(np.unique(y)) if n_obs else 0

    # P3.6.2：随机基准统一 100 个固定种子，主指标列使用多次回放均值而非单次运行
    random_seeds = list(range(1, 101))
    random_rows = [_metrics_at_k(pool, "", capacity, "random", s, label_col, neg_col) for s in random_seeds]
    random_row = dict(random_rows[0])
    for k in ("n_selected", "n_list_observed", "n_list_unobserved", "n_pool_observed",
              "observed_negatives_in_pool", "observed_negatives_in_list",
              "list_observability_rate_pct", "pool_observability_rate_pct", "observed_base_rate_pct",
              "precision_at_k_pct", "recall_at_k_pct", "lift_at_k"):
        vals = [r[k] for r in random_rows if r.get(k) is not None]
        random_row[k] = round(float(np.mean(vals)), 4) if vals else None
    random_row["random_replay_count"] = len(random_seeds)
    random_row["single_run_seed"] = random_seeds[0]
    random_row["single_run_precision_pct"] = random_rows[0]["precision_at_k_pct"]
    strategies = [random_row] + [
        _metrics_at_k(pool, "v12_score" if strict else "v11_score", capacity, s, seed, label_col, neg_col)
        for s in ["delay_priority", "duration_priority", "model_risk"]
    ]
    strategies.append(_metrics_at_k(pool, "v1_score", capacity, "v1_model_risk", seed, label_col, neg_col))
    random_pp = np.asarray([r["precision_at_k_pct"] for r in random_rows
                            if r["precision_at_k_pct"] is not None], dtype=float)
    random_range = {"seeds": len(random_seeds),
                    "mean_pct": round(float(random_pp.mean()), 4) if len(random_pp) else None,
                    "std_pct": round(float(random_pp.std(ddof=1)), 4) if len(random_pp) > 1 else None,
                    "min_pct": round(float(random_pp.min()), 4) if len(random_pp) else None,
                    "max_pct": round(float(random_pp.max()), 4) if len(random_pp) else None,
                    "p2_5_pct": round(float(np.quantile(random_pp, 0.025)), 4) if len(random_pp) else None,
                    "p97_5_pct": round(float(np.quantile(random_pp, 0.975)), 4) if len(random_pp) else None}

    model_metrics = []
    pairs = ([("V1.2 严格时间模型", label["v12_score"].to_numpy())] if strict else []) + [
        ("V1.1 主动回访模型", label["v11_score"].to_numpy()),
        ("V1.0 历史解释模型", label["v1_score"].to_numpy()),
    ]
    for name, p in pairs:
        model_metrics.append({
            "model": name, "n": n_obs,
            "auc": round(float(roc_auc_score(y, p)), 4) if n_classes > 1 else None,
            "pr_auc": round(float(average_precision_score(y, p)), 4) if n_classes > 1 else None,
            "brier": round(float(brier_score_loss(y, p)), 4) if n_obs else None,
            "base_rate_pct": round(float(y.mean() * 100), 2) if n_obs else None,
        })

    if n_obs == 0:
        status = "no_observed_labels"
        note = (f"候选池存在 {len(pool):,} 笔订单，但在所选观察窗口内无评价结果；"
                "可展示名单与覆盖情况，AUC、PR-AUC、Brier、Precision@K 等统计指标不予计算（返回 null）。")
    elif n_classes < 2:
        status = "single_class"
        note = (f"候选池 {len(pool):,} 笔，可观测评价 {n_obs:,} 笔，但评分全部为同一类别；"
                "AUC、PR-AUC 等依赖正负两类的指标不可定义（返回 null）。")
    elif n_obs < 30:
        status = "low_sample"
        note = f"可观测评价仅 {n_obs:,} 笔，属于低样本区间，指标波动较大，请谨慎解读。"
    else:
        status, note = "ok", "指标由真实观测标签实时计算，未评价订单不默认视为好评。"

    by = {r["strategy"]: r for r in strategies}
    model_row, dur_row = by["model_risk"], by["duration_priority"]
    conclusion = None
    if status == "ok" and model_row["precision_at_k_pct"] is not None and dur_row["precision_at_k_pct"] is not None:
        delta = model_row["observed_negatives_in_list"] - dur_row["observed_negatives_in_list"]
        pp = round(model_row["precision_at_k_pct"] - dur_row["precision_at_k_pct"], 2)
        model_label = "V1.2 模型风险优先" if strict else "V1.1 模型风险优先"
        conclusion = (f"在每天最多 {capacity} 个回访名额下，{model_label} 共识别 "
                      f"{model_row['observed_negatives_in_list']:,} 条历史差评，"
                      f"比配送时长优先多识别 {delta:,} 条，命中率提高 {pp:.2f} 个百分点；"
                      f"入选名单结果可观测率 {model_row['list_observability_rate_pct']}%"
                      f"（{model_row['n_list_observed']:,}/{model_row['n_selected']:,} 笔），"
                      f"候选池结果可观测率 {model_row['pool_observability_rate_pct']}%，"
                      f"入选名单未观测 {model_row['n_list_unobserved']:,} 笔。"
                      "以上为历史识别效率，不等于实际可消除差评量。")
    return {
        **common, "scope_note": scope_note,
        "data_status": status, "data_status_note": note, "business_conclusion": conclusion,
        "n_candidates": len(pool), "n_labeled": n_obs,
        "observability_rate_pct": round(n_obs / len(pool) * 100, 2),
        "strategies": strategies, "model_metrics": model_metrics,
        "calibration": _calibration_curve(y, label["v12_score" if strict else "v11_score"].to_numpy()),
        "coverage_curve": _coverage_curve(pool, "v12_score" if strict else "v11_score", seed, label_col, neg_col),
        "random_replay_range": random_range,
        "high_threshold": float((v12 if strict else v11)["metadata"].get("metrics", {}).get("high_threshold")),
        "note": "按签收日 23:59:59 统一批次回放；批生成时已评价订单已排除；观察窗口内未评价不默认标为好评；历史识别效率不等于实际可消除差评量",
    }

