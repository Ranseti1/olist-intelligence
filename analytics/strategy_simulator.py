"""策略实验室底层计算：商家治理资源分配、配送承诺模拟、客服回访容量模拟。

所有结果基于真实数据与导出的模型实时计算，禁止硬编码与随机生成风险值；
模拟结果明确标注为假设情景，不包装成已实现的经营收益。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.diagnostics import query_orders
from analytics.feature_engineering import enrich_features
from analytics.risk_prediction import load_bundle
from analytics.seller_governance import (
    minimal_sellers_for_coverage, rank_by_strategy, seller_governance, strategy_comparison,
)


def seller_allocation(capacity: int = 20, sort_by: str = "excess",
                      target_coverage: Optional[float] = 0.8,
                      filters: Optional[Dict[str, Any]] = None,
                      db_path=DEFAULT_DB) -> Dict[str, Any]:
    """商家治理资源分配模拟：四种排序策略对比 + 目标覆盖率反推 + 推荐名单。

    与经营概览、商家排名共用同一套全局筛选条件；LOSO 基准基于当前筛选范围内的
    单卖家有评分订单重新估计，不混用全平台基准。
    """
    fo = query_orders(filters, db_path=db_path)
    g = seller_governance(fo)
    comp = strategy_comparison(g, capacity=capacity)
    ranked = rank_by_strategy(g, sort_by)
    top = ranked.head(capacity).copy()
    for c in ["_excess", "benchmark", "expected", "rate", "rate_smooth", "excess_smooth", "ci_lo", "ci_hi"]:
        top[c] = top[c].round(2)
    top = top.rename(columns={"_excess": "excess"})
    display_cols = ["rank", "single_seller_id", "seller_state", "main_category", "n", "bad",
                    "rate", "ci_lo", "ci_hi", "benchmark", "expected", "excess",
                    "rate_smooth", "excess_smooth"]
    best = comp.sort_values("excess", ascending=False).iloc[0] if len(comp) else None
    comp_out = comp.to_dict("records")
    comparison_text = (
        f"在相同的 {capacity} 家调查容量下，{best['strategy']}覆盖正向超额差评 "
        f"{best['excess']}（历史风险覆盖率 {best['coverage_pct']}%）。"
        if best is not None else
        "当前筛选范围内没有达到 100 笔有效评分门槛的合格商家，无法生成商家治理建议。"
    )
    return {
        "scope": filters or {},
        "reference_basis": "当前筛选范围内 LOSO 同业基准（与全平台历史基准区分）",
        "qualified_sellers": int(len(g)),
        "capacity": capacity,
        "sort_by": sort_by,
        "strategy_comparison": comp_out,
        "comparison_text": comparison_text,
        "recommended_sellers": top[display_cols].to_dict("records"),
        "target_coverage_analysis": (minimal_sellers_for_coverage(g, target_coverage, sort_by)
                                     if target_coverage else None),
        "note": "历史风险覆盖，不等于治理后实际可消除差评量",
    }


def delivery_promise_simulation(transport_days_saved: float = 0.0,
                                approve_ship_reduction: float = 0.0,
                                promised_days_adjustment: float = 0.0,
                                category: Optional[str] = None,
                                customer_state: Optional[str] = None,
                                db_path=DEFAULT_DB) -> Dict[str, Any]:
    """配送承诺 What-if 模拟：基于 2018 独立测试集与产品预测模型重新计算估计风险。"""
    bundle = load_bundle()
    model, prep, meta = bundle["model"], bundle["preprocessor"], bundle["metadata"]
    con = load_duckdb(db_path)
    try:
        te = con.execute("SELECT * FROM fact_orders WHERE has_review = 1 AND month >= '2018-01'").df()
    finally:
        con.close()
    if category:
        te = te[te["category"] == category]
    if customer_state:
        te = te[te["customer_state"] == customer_state]
    if te.empty:
        raise ValueError("当前筛选条件下无 2018 独立测试集订单")

    base = te.copy()
    sim = te.copy()
    for d in (base, sim):
        for c in ["order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
                  "order_delivered_customer_date", "order_estimated_delivery_date"]:
            d[c] = pd.to_datetime(d[c])

    def _time_invalid(d):
        return (
            (d["order_delivered_customer_date"] < d["order_purchase_timestamp"])
            | (d["order_delivered_customer_date"] < d["order_delivered_carrier_date"])
            | (d["order_delivered_carrier_date"] < d["order_purchase_timestamp"])
            | (d["order_delivered_carrier_date"] < d["order_approved_at"])
        )

    base_invalid = _time_invalid(base)

    # 情景调整 1：批准→物流交接耗时按比例缩短（不会早于批准时间）
    sim["order_delivered_carrier_date"] -= pd.to_timedelta(
        sim["approve_ship_hours"].clip(lower=0) * approve_ship_reduction, unit="h")

    # 情景调整 2：物流在途时长缩短 transport_days_saved 天（最多缩短原在途的 80%，避免签收早于交接）
    ship_hours = (sim["order_delivered_customer_date"] - sim["order_delivered_carrier_date"]).dt.total_seconds() / 3600
    target_reduction = transport_days_saved * 24
    capped = (ship_hours < target_reduction) & ~base_invalid
    if capped.mean() > 0.5:
        raise ValueError(f"调整参数导致 {int(capped.sum())} 笔订单出现不合理时间关系或超出可行调整幅度，请缩小调整幅度")
    actual_reduction = np.minimum(target_reduction, ship_hours.clip(lower=0) * 0.8)
    sim["order_delivered_customer_date"] = sim["order_delivered_carrier_date"] + pd.to_timedelta(
        (ship_hours - actual_reduction).clip(lower=0), unit="h")

    # 情景调整 3：预计送达承诺日期偏移
    sim["order_estimated_delivery_date"] += pd.to_timedelta(promised_days_adjustment, unit="D")

    # 同步更新所有衍生特征（禁止时间逻辑倒置）
    for d in (base, sim):
        d["delay_days"] = (d["order_delivered_customer_date"].dt.normalize()
                           - d["order_estimated_delivery_date"].dt.normalize()).dt.days
        d["approve_ship_hours"] = (
            d["order_delivered_carrier_date"] - d["order_approved_at"]
        ).dt.total_seconds() / 3600
        d["total_days"] = (
            d["order_delivered_customer_date"] - d["order_purchase_timestamp"]
        ).dt.total_seconds() / 86400
        d["ship_deliver_days"] = (
            d["order_delivered_customer_date"] - d["order_delivered_carrier_date"]
        ).dt.total_seconds() / 86400

    invalid = _time_invalid(sim) & ~base_invalid
    if invalid.any():
        raise ValueError(f"调整参数导致 {int(invalid.sum())} 笔订单出现不合理时间关系，请缩小调整幅度")

    p_base = model.predict_proba(prep.transform(enrich_features(base)))[:, 1]
    p_sim = model.predict_proba(prep.transform(enrich_features(sim)))[:, 1]
    warnings = []
    if int(capped.sum()) > 0:
        warnings.append(f"{int(capped.sum())} 笔订单在途时长不足 {transport_days_saved} 天，已按最多缩短 80% 封顶处理")
    if transport_days_saved > float(base["total_days"].quantile(0.95)):
        warnings.append("物流提速幅度超出训练数据 95 分位，属于外推，请谨慎解读")
    if promised_days_adjustment > 0:
        warnings.append("延长承诺配送时间可能影响下单转化率，本模型未包含转化率反馈")
    return {
        "model_used": f"{meta['model_name']} {meta['model_version']}（严格时间外模型）",
        "scenario": {
            "transport_days_saved": transport_days_saved,
            "approve_ship_reduction": approve_ship_reduction,
            "promised_days_adjustment": promised_days_adjustment,
            "category": category, "customer_state": customer_state,
        },
        "n_orders": int(len(sim)),
        "baseline_estimated_negative_rate_pct": round(float(p_base.mean() * 100), 2),
        "simulated_estimated_negative_rate_pct": round(float(p_sim.mean() * 100), 2),
        "delta_percentage_points": round(float((p_sim.mean() - p_base.mean()) * 100), 2),
        "estimated_high_risk_orders": int((p_sim >= 0.35).sum()),
        "warnings": warnings,
        "note": "模型估计变化，不表示真实经营收益；承诺时间调整可能影响下单转化",
    }


def callback_capacity_simulation(capacity: int = 150, sort_by: str = "model_risk",
                                 seed: int = 42, db_path=DEFAULT_DB) -> Dict[str, Any]:
    """客服回访容量模拟：2018 独立测试集历史回放，比较不同优先级策略的差评捕获率。"""
    if capacity < 1:
        raise ValueError("回访容量必须 ≥ 1")
    bundle = load_bundle()
    model, prep = bundle["model"], bundle["preprocessor"]
    con = load_duckdb(db_path)
    try:
        te = con.execute("SELECT * FROM fact_orders WHERE has_review = 1 AND month >= '2018-01'").df()
    finally:
        con.close()
    te = te.reset_index(drop=True)
    te["p"] = model.predict_proba(prep.transform(enrich_features(te)))[:, 1]
    n = min(capacity, len(te))
    y = te["is_negative"].to_numpy()
    total_neg = int(y.sum())

    if sort_by == "model_risk":
        idx = te.sort_values("p", ascending=False).head(n).index.to_numpy()
    elif sort_by == "delay_days":
        idx = te.sort_values("delay_days", ascending=False).head(n).index.to_numpy()
    elif sort_by == "item_n":
        idx = te.sort_values("item_n", ascending=False).head(n).index.to_numpy()
    elif sort_by == "random":
        idx = np.random.default_rng(seed).choice(len(te), size=n, replace=False)
    else:
        raise ValueError(f"未知排序策略：{sort_by}")

    captured = int(y[idx].sum())
    return {
        "capacity": n,
        "sort_by": sort_by,
        "test_set_orders": int(len(te)),
        "test_set_actual_negatives": total_neg,
        "captured_negatives": captured,
        "capture_rate_pct": round(captured / total_neg * 100, 2) if total_neg else 0.0,
        "precision_pct": round(captured / n * 100, 2),
        "coverage_of_orders_pct": round(n / len(te) * 100, 2),
        "note": "2018 独立测试集历史回放；随机基线仅用于策略对照，不生成预测风险值",
    }

