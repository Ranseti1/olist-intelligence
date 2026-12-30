"""订单风险预测服务：加载可信本地模型，提供单笔与批量预测、风险因素贡献。

严格约束：
- 预测时点为履约完成后；禁止使用真实评分与评论文本作为输入；
- 风险因素贡献基于该笔订单相对参考值的 log-odds 拆解，不使用全局 OR 冒充单笔贡献；
- 模型文件缺失时明确报错，禁止随机生成风险值。
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
import pandas as pd

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.feature_engineering import FORBIDDEN_INPUT_FIELDS, derive_order_features, enrich_features

ARTIFACT = Path(__file__).resolve().parent.parent / "models" / "artifacts" / "review_risk_model.joblib"
_LOCK = threading.Lock()
_BUNDLE: Optional[Dict[str, Any]] = None

HIGH_THRESHOLD = 0.35
MEDIUM_THRESHOLD = 0.15

FEATURE_LABELS = {
    "delay_pos_z": "超过承诺日期",
    "delay_neg_z": "提前送达幅度（相对训练均值）",
    "approve_ship_hours_z": "批准至发货时长",
    "log_price_z": "商品金额",
    "freight_ratio_z": "运费占比",
    "log_weight_kg_z": "商品重量",
    "item_n_z": "商品件数",
    "payment_installments_z": "支付分期数",
    "approve_ship_h_missing": "发货时长异常/缺失",
    "is_cross_seller": "跨卖家购买",
    "const": "模型截距",
}


def load_bundle(artifact_path: Optional[Path] = None) -> Dict[str, Any]:
    global _BUNDLE
    p = Path(artifact_path or ARTIFACT)
    if _BUNDLE is None or artifact_path is not None:
        if not p.exists():
            raise FileNotFoundError(f"模型文件不存在：{p}，请先运行 python models/export_model.py")
        with _LOCK:
            bundle = joblib.load(p)
            if artifact_path is None:
                _BUNDLE = bundle
            return bundle
    return _BUNDLE


def model_info(artifact_path: Optional[Path] = None) -> Dict[str, Any]:
    return load_bundle(artifact_path)["metadata"]


def _percentile(prob: float, reference_scores: np.ndarray) -> float:
    if reference_scores is None or len(reference_scores) == 0:
        return 0.0
    return round(float(np.searchsorted(np.sort(reference_scores), prob) / len(reference_scores)), 4)


def _risk_level(prob: float) -> str:
    if prob >= HIGH_THRESHOLD:
        return "high"
    if prob >= MEDIUM_THRESHOLD:
        return "medium"
    return "low"


def _contributions(coef: np.ndarray, features: List[str], row: pd.Series) -> List[Dict[str, Any]]:
    """逐特征 log-odds 贡献（相对训练集参考值：连续特征 z=0、类别指示=0）。"""
    out = []
    for name, beta in zip(features, coef):
        if name == "const":
            continue
        x = float(row.get(name, 0.0))
        contrib = float(beta * x)
        if name in FEATURE_LABELS and abs(contrib) > 1e-6:
            out.append({"feature": name, "label": FEATURE_LABELS[name],
                        "value": round(x, 4), "log_odds_contribution": round(contrib, 4)})
    out.sort(key=lambda r: r["log_odds_contribution"], reverse=True)
    return out


def _recommended_actions(order: Dict[str, Any], factors: List[Dict[str, Any]]) -> List[str]:
    actions = []
    by_name = {f["feature"]: f["log_odds_contribution"] for f in factors}
    if int(order.get("seller_count") or 1) >= 2:
        actions.append("verify_all_items_received")
    if by_name.get("delay_pos_z", 0) > 0.3:
        actions.append("proactive_delivery_communication")
    if by_name.get("item_n_z", 0) > 0.2:
        actions.append("check_missing_or_damaged_items")
    if by_name.get("approve_ship_hours_z", 0) > 0.2 or by_name.get("approve_ship_h_missing", 0) > 0:
        actions.append("review_fulfillment_handoff")
    if not actions:
        actions.append("routine_monitoring")
    return actions


def predict_order(order: Dict[str, Any], artifact_path: Optional[Path] = None) -> Dict[str, Any]:
    """单笔订单风险预测（输入为 14 个业务变量，不含评分与评论）。"""
    bundle = load_bundle(artifact_path)
    model, prep, meta = bundle["model"], bundle["preprocessor"], bundle["metadata"]
    base, warnings = derive_order_features(order)
    X = prep.transform(enrich_features(base))
    prob = float(model.predict_proba(X)[:, 1][0])
    coef = model.coef_[0]
    factors = _contributions(coef, list(X.columns), X.iloc[0])
    return {
        "model_version": meta["model_version"],
        "prediction_point": meta["prediction_point"],
        "risk_probability": round(prob, 6),
        "risk_level": _risk_level(prob),
        "risk_percentile": _percentile(prob, bundle.get("reference_scores")),
        "risk_factors": [f for f in factors if f["log_odds_contribution"] > 0][:6],
        "recommended_actions": _recommended_actions(order, factors),
        "data_quality_warnings": warnings,
        "hint": "模型估计差评概率，用于风险排序与回访优先级，不构成差评原因的因果证明",
    }


def _records_from_orders(orders: List[Dict[str, Any]], db_path=DEFAULT_DB) -> pd.DataFrame:
    """从历史订单号列表读取业务字段（严格排除标签与评论字段）。"""
    if not orders:
        return pd.DataFrame()
    con = load_duckdb(db_path)
    try:
        q = ",".join("?" * len(orders))
        df = con.execute(f"SELECT * FROM fact_orders WHERE order_id IN ({q})", list(orders)).df()
    finally:
        con.close()
    found = set(df["order_id"])
    missing = [o for o in orders if o not in found]
    if missing:
        raise ValueError(f"未找到订单号：{missing[:5]}")
    # 标签字段只保留用于历史回放评估，绝不进入模型输入
    return df


def predict_orders(order_ids: Optional[List[str]] = None,
                   orders: Optional[List[Dict[str, Any]]] = None,
                   db_path=DEFAULT_DB,
                   artifact_path: Optional[Path] = None) -> Dict[str, Any]:
    """批量预测：按 order_ids 历史回放，或直接传业务变量数组 orders。"""
    bundle = load_bundle(artifact_path)
    model, prep, meta = bundle["model"], bundle["preprocessor"], bundle["metadata"]
    if order_ids and orders:
        raise ValueError("order_ids 与 orders 二选一")

    if order_ids:
        df = _records_from_orders(order_ids, db_path)
        base = df.drop(columns=[c for c in FORBIDDEN_INPUT_FIELDS if c in df.columns], errors="ignore")
        X = prep.transform(enrich_features(base))
        p = model.predict_proba(X)[:, 1]
        rows = []
        for i, oid in enumerate(df["order_id"]):
            rows.append({
                "order_id": oid,
                "risk_probability": round(float(p[i]), 6),
                "risk_level": _risk_level(float(p[i])),
                "risk_percentile": _percentile(float(p[i]), bundle.get("reference_scores")),
                "actual_negative": int(df["is_negative"].iloc[i]) if "is_negative" in df.columns else None,
            })
        rows.sort(key=lambda r: r["risk_probability"], reverse=True)
    elif orders:
        rows = []
        for i, od in enumerate(orders):
            single = predict_order(od, artifact_path)
            single["row_index"] = i
            rows.append(single)
        rows.sort(key=lambda r: r["risk_probability"], reverse=True)
    else:
        raise ValueError("必须提供 order_ids 或 orders")

    return {
        "model_version": meta["model_version"],
        "prediction_point": meta["prediction_point"],
        "n": len(rows),
        "high_risk_count": sum(1 for r in rows if r["risk_level"] == "high"),
        "mean_probability": round(float(np.mean([r["risk_probability"] for r in rows])), 6) if rows else 0.0,
        "predictions": rows,
    }

