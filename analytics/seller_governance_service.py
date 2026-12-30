"""P4 商家治理服务层：基于 analytics.seller_governance 的 LOSO 基准与覆盖率能力。

设计原则：
1. 复用 seller_governance.seller_governance / wilson / coverage / minimal_sellers_for_coverage，
   不重新实现 LOSO 与 Beta-Binomial 平滑，保证研究基准 201 / 1,058.9 / 61.9% 完全一致。
2. 同行基准参照范围与候选筛选范围严格区分：基准 universe 固定为截止时点内全部合格商家，
   品类/卖家州/商家 ID 筛选仅作用于候选列表，避免筛选单个商家时同行基准失效。
3. 时间约束：历史排名只使用当时可见的订单与评价；评价可见性按 review_creation_date 与
   review_answer_timestamp 共同判定，禁止未来评价标签泄漏。
4. 调查线索与责任认定严格分离，不宣称调查行为能消除已验证数量的差评。
"""
from __future__ import annotations

import math
import os
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from analytics import seller_governance as SG
from analytics.data_pipeline import load_duckdb

ORDER_COLS = [
    "order_id", "month", "order_purchase_timestamp", "order_approved_at",
    "order_delivered_carrier_date", "order_delivered_customer_date",
    "order_estimated_delivery_date", "delay_days", "is_delayed",
    "purchase_approve_hours", "approve_ship_hours", "ship_deliver_days",
    "item_price", "freight_value", "payment_value", "item_n", "category",
    "seller_count", "is_cross_seller", "single_seller_id", "seller_state",
    "review_score", "is_negative", "has_comment", "has_review", "is_valid_delivered",
]
STRATEGIES = ("random", "rate", "bad", "excess", "excess_smooth")
STRATEGY_LABELS = {
    "random": "随机调查", "rate": "差评率优先", "bad": "差评数量优先",
    "excess": "正向超额差评量优先", "excess_smooth": "平滑超额差评量优先",
}
DEFAULT_MIN_N = 100
RANDOM_SEEDS = 100


def _clean_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _visible_reviews(db, as_of_date: Optional[str]) -> pd.DataFrame:
    """截止时点可见的评价记录；未指定截止时点返回全部评价。"""
    if not as_of_date:
        return db.execute("SELECT * FROM fact_reviews").df()
    ts = pd.Timestamp(as_of_date)
    end = ts + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
    return db.execute(
        "SELECT * FROM fact_reviews WHERE review_creation_date <= ? "
        "AND (review_answer_timestamp IS NULL OR review_answer_timestamp <= ?)",
        [str(end), str(end)],
    ).df()


def _strict_cutoff_ts(cutoff: str) -> pd.Timestamp:
    ts = pd.Timestamp(cutoff)
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts


def _visible_reviews_strict(db, cutoff: str) -> pd.DataFrame:
    """P4.1 严格历史快照：只用当前活动数据集的原始评价事件，先按时间筛选再去重。

    评价提交时间（review_creation_date）缺失时无法证明截止时点已提交，视为不可见；
    回答时间（review_answer_timestamp）缺失不排除，按提交时间可见即计入。
    去重规则与 data_pipeline 一致：按提交时间取当时最新，同时间取原始行序靠前者。
    """
    tables = {r[0] for r in db.execute("SHOW TABLES").fetchall()}
    src = "raw_review_events" if "raw_review_events" in tables else ("order_reviews" if "order_reviews" in tables else None)
    if src is None:
        raise ValueError("当前活动数据集缺少原始评价事件表 raw_review_events，无法构造严格历史快照；"
                         "禁止回退演示 CSV 或其他数据集补充评价")
    raw = db.execute(f'SELECT * FROM "{src}"').df()
    if raw.empty:
        return pd.DataFrame(columns=["review_id", "order_id", "review_score", "review_creation_date",
                                     "review_answer_timestamp", "comment_length", "has_comment", "is_negative", "_row"])
    cut = _strict_cutoff_ts(cutoff)
    created = pd.to_datetime(raw.get("review_creation_date"), errors="coerce")
    answered = pd.to_datetime(raw.get("review_answer_timestamp"), errors="coerce")
    raw = raw[created.notna() & (created < cut) & (answered.isna() | (answered < cut))].copy()
    raw["review_score"] = pd.to_numeric(raw.get("review_score"), errors="coerce")
    if "has_comment" not in raw.columns:
        raw["has_comment"] = (pd.to_numeric(raw.get("comment_length"), errors="coerce").fillna(0) > 0).astype(int)
    if "is_negative" not in raw.columns:
        raw["is_negative"] = (raw["review_score"] <= 2).astype(int)
    if "_row" not in raw.columns:
        raw["_row"] = range(len(raw))
    raw["_created"] = pd.to_datetime(raw["review_creation_date"], errors="coerce")
    return (raw.sort_values(["order_id", "_created", "_row"], ascending=[True, False, True])
               .drop_duplicates("order_id", keep="first"))


def _apply_visible_reviews(fo: pd.DataFrame, rev: pd.DataFrame) -> pd.DataFrame:
    if fo.empty:
        return fo.reset_index(drop=True)
    if rev.empty:
        fo["has_review"] = 0
        fo["is_negative"] = 0
        fo["review_score"] = np.nan
        fo["has_comment"] = 0
    else:
        vis = set(rev["order_id"].astype(str))
        neg = rev.set_index("order_id")["is_negative"].to_dict()
        score = rev.set_index("order_id")["review_score"].to_dict()
        comment = rev.set_index("order_id")["has_comment"].to_dict()
        visible = fo["order_id"].astype(str).isin(vis)
        fo["has_review"] = visible.astype(int)
        fo["is_negative"] = [float(neg.get(oid, 0) or 0) if ok else 0.0
                             for oid, ok in zip(fo["order_id"].astype(str), visible)]
        fo["review_score"] = [score.get(oid) if ok else np.nan
                              for oid, ok in zip(fo["order_id"].astype(str), visible)]
        fo["has_comment"] = [int(comment.get(oid, 0) or 0) if ok else 0
                             for oid, ok in zip(fo["order_id"].astype(str), visible)]
    return fo.reset_index(drop=True)


@lru_cache(maxsize=32)
def _load_orders_cached(db_key: str, mtime_ns: int, start_date: Optional[str],
                        end_date: Optional[str], as_of_date: Optional[str],
                        start_month: Optional[str], end_month: Optional[str],
                        as_of_cutoff: Optional[str]) -> pd.DataFrame:
    return _load_orders_uncached(db_key, start_date, end_date, as_of_date, start_month, end_month, as_of_cutoff)


def load_orders(db_path, start_date: Optional[str] = None, end_date: Optional[str] = None,
                as_of_date: Optional[str] = None,
                start_month: Optional[str] = None, end_month: Optional[str] = None,
                as_of_cutoff: Optional[str] = None) -> pd.DataFrame:
    """读取有效送达订单并应用时间窗口；评价标签仅保留截止时点可见记录。

    as_of_cutoff 为 P4.1 严格时点口径（左闭右开 `< cutoff`）：订单购买、有效签收、
    评价提交与回答均须早于 cutoff，评价先按 cutoff 筛选再用原始事件去重。
    """
    key = str(db_path)
    try:
        mtime = os.stat(key).st_mtime_ns
    except OSError:
        return _load_orders_uncached(key, start_date, end_date, as_of_date, start_month, end_month, as_of_cutoff)
    return _load_orders_cached(key, mtime, start_date, end_date, as_of_date, start_month, end_month, as_of_cutoff).copy()


def _load_orders_uncached(db_path, start_date: Optional[str] = None, end_date: Optional[str] = None,
                          as_of_date: Optional[str] = None,
                          start_month: Optional[str] = None, end_month: Optional[str] = None,
                          as_of_cutoff: Optional[str] = None) -> pd.DataFrame:
    db = load_duckdb(db_path)
    try:
        cols = [r[0] for r in db.execute("DESCRIBE fact_orders").fetchall()]
        use_cols = [c for c in ORDER_COLS if c in cols]
        fo = db.execute(f'SELECT {", ".join(use_cols)} FROM fact_orders WHERE is_valid_delivered=1').df()
        rev = _visible_reviews_strict(db, as_of_cutoff) if as_of_cutoff else _visible_reviews(db, as_of_date)
    finally:
        db.close()
    if fo.empty:
        return fo
    purchase = pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")
    if as_of_cutoff:
        cut = _strict_cutoff_ts(as_of_cutoff)
        delivered = pd.to_datetime(fo["order_delivered_customer_date"], errors="coerce")
        fo = fo[(purchase < cut) & (delivered.notna()) & (delivered < cut)].copy()
        purchase = pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")
    elif as_of_date:
        cutoff = pd.Timestamp(as_of_date) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
        fo = fo[purchase <= cutoff].copy()
        purchase = pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")
    if start_date:
        fo = fo[purchase >= pd.Timestamp(start_date)].copy()
        purchase = pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")
    if end_date:
        fo = fo[purchase <= pd.Timestamp(end_date) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)].copy()
    if start_month:
        fo = fo[fo["month"].astype(str) >= start_month].copy()
    if end_month:
        fo = fo[fo["month"].astype(str) <= end_month].copy()
    if not as_of_date and not as_of_cutoff:
        return fo.reset_index(drop=True)
    return _apply_visible_reviews(fo, rev)


def governance_frame(db_path, min_n: int = DEFAULT_MIN_N, as_of_date: Optional[str] = None,
                     start_date: Optional[str] = None, end_date: Optional[str] = None,
                     as_of_cutoff: Optional[str] = None) -> pd.DataFrame:
    """在基准 universe 上计算完整商家治理指标（不做品类/州候选筛选）。"""
    fo = load_orders(db_path, start_date=start_date, end_date=end_date,
                     as_of_date=as_of_date, as_of_cutoff=as_of_cutoff)
    return SG.seller_governance(fo, min_n)


def frame_audit(db_path, min_n: int = DEFAULT_MIN_N, as_of_date: Optional[str] = None,
                start_date: Optional[str] = None, end_date: Optional[str] = None,
                as_of_cutoff: Optional[str] = None) -> Dict[str, Any]:
    """审计各阶段样本量，保证时间外验证与当前口径透明可复核。"""
    fo = load_orders(db_path, start_date=start_date, end_date=end_date,
                     as_of_date=as_of_date, as_of_cutoff=as_of_cutoff)
    g = SG.seller_governance(fo, min_n)
    single = fo[(fo["has_review"] == 1) & (fo["seller_count"] == 1)]
    return {
        "as_of_date": as_of_date, "as_of_cutoff": as_of_cutoff,
        "start_date": start_date, "end_date": end_date, "min_n": min_n,
        "n_delivered_orders": int(len(fo)),
        "n_reviewed_orders": int(fo["has_review"].sum()) if "has_review" in fo.columns else 0,
        "n_single_seller_reviewed_orders": int(len(single)),
        "n_qualified_sellers": int(len(g)),
        "n_positive_sellers": int((g["_excess"] > 0).sum()) if not g.empty else 0,
        "positive_excess": round(float(g["_excess"].clip(lower=0).sum()), 1) if not g.empty else 0.0,
    }


def snapshot_audit(db_path, cutoff: str) -> Dict[str, Any]:
    """P4.1 严格时点快照审计：记录三类时间泄漏的排除量与评价时间缺失量。"""
    db = load_duckdb(db_path)
    try:
        tables = {r[0] for r in db.execute("SHOW TABLES").fetchall()}
        if "raw_review_events" not in tables:
            raise ValueError("当前活动数据集缺少 raw_review_events，无法审计严格历史快照")
        cut = _strict_cutoff_ts(cutoff)
        events = db.execute("SELECT order_id, review_score, review_creation_date, review_answer_timestamp, _row "
                            "FROM raw_review_events").df()
        fo = db.execute("SELECT order_id, order_purchase_timestamp, order_delivered_customer_date "
                        "FROM fact_orders WHERE is_valid_delivered=1").df()
    finally:
        db.close()
    created = pd.to_datetime(events["review_creation_date"], errors="coerce")
    answered = pd.to_datetime(events["review_answer_timestamp"], errors="coerce")
    delivered = pd.to_datetime(fo["order_delivered_customer_date"], errors="coerce")
    day_end = cut + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
    old_vis = (created <= day_end) & ((answered.isna()) | (answered <= day_end))
    strict_vis = (created < cut) & ((answered.isna()) | (answered < cut))
    # 问题一：旧口径纳入验证首日评价（含首日回答）且属于历史观察订单的数量
    purchase = pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")
    hist_orders = set(fo.loc[purchase < cut, "order_id"].astype(str))
    first_day = (old_vis & (~strict_vis)
                 & (((answered >= cut) & (answered <= day_end)) | ((created >= cut) & (created <= day_end)))
                 & events["order_id"].astype(str).isin(hist_orders))
    # 问题二：截止时尚未签收，但旧口径已有可见评价的订单数
    vis_old_ids = set(events.loc[old_vis, "order_id"].astype(str))
    undelivered = fo["order_id"].astype(str).isin(vis_old_ids) & ((delivered.isna()) | (delivered >= cut))
    # 问题三：先对全量评价去重再筛选会遗漏的历史评价订单数
    latest = (events.assign(_created=created)
                    .sort_values(["order_id", "_created", "_row"], ascending=[True, False, True])
                    .drop_duplicates("order_id", keep="first"))
    latest_created = pd.to_datetime(latest["review_creation_date"], errors="coerce")
    superseded = set(latest.loc[latest_created >= cut, "order_id"].astype(str)) & set(
        events.loc[strict_vis, "order_id"].astype(str))
    return {
        "cutoff": cutoff,
        "n_raw_review_events": int(len(events)),
        "n_missing_creation_date": int(created.isna().sum()),
        "n_missing_answer_timestamp": int(answered.isna().sum()),
        "n_valid_delivered_orders": int(len(fo)),
        "n_first_day_review_orders": int(events.loc[first_day, "order_id"].nunique()),
        "n_undelivered_with_visible_review": int(undelivered.sum()),
        "n_superseded_historical_reviews": len(superseded),
        "n_visible_orders_old": len(vis_old_ids),
        "n_visible_orders_strict": int(events.loc[strict_vis, "order_id"].nunique()),
    }


def _scope_text(min_n: int, as_of_date: Optional[str], start_date: Optional[str] = None,
                end_date: Optional[str] = None) -> str:
    parts = ["有效送达订单", "有评价订单", "单卖家订单"]
    if start_date:
        parts.append(f"下单≥{start_date}")
    if end_date:
        parts.append(f"下单≤{end_date}")
    if as_of_date:
        parts.append(f"评价可见≤{as_of_date}")
    parts.append(f"最低有效订单量 {min_n}")
    return " · ".join(parts)


def _candidate_filter(g: pd.DataFrame, category: Optional[str] = None,
                      seller_state: Optional[str] = None,
                      seller_id_query: Optional[str] = None) -> pd.DataFrame:
    out = g.copy()
    if not out.empty:
        if category:
            out = out[out["main_category"].astype(str) == category]
        if seller_state:
            out = out[out["seller_state"].astype(str) == seller_state]
        if seller_id_query:
            q = str(seller_id_query).strip().lower()
            out = out[out["single_seller_id"].astype(str).str.lower().str.contains(q, regex=False)]
    return out.reset_index(drop=True)


def _cumulative_curve(g: pd.DataFrame, sort_by: str = "excess") -> List[Dict[str, Any]]:
    if g.empty:
        return []
    ranked = SG.rank_by_strategy(g, sort_by)
    ex = ranked["_excess"].astype(float)
    tot = float(ex.clip(lower=0).sum())
    cum = ex.clip(lower=0).cumsum()
    ratio = cum / tot if tot else cum * 0.0
    return [
        {"top_n": k, "coverage_pct": round(float(ratio.iloc[k - 1]) * 100, 2),
         "cumulative_excess": round(float(cum.iloc[k - 1]), 1),
         "marginal_excess": round(float(ex.iloc[k - 1]), 2)}
        for k in range(1, len(ranked) + 1)
    ]


def _rank(g: pd.DataFrame, sort_by: str, seed: int = 42) -> pd.DataFrame:
    if g.empty:
        return g
    if sort_by == "random":
        return g.sample(frac=1.0, random_state=seed).reset_index(drop=True)
    return SG.rank_by_strategy(g, sort_by)


def _row_dict(r: pd.Series) -> Dict[str, Any]:
    return {
        "single_seller_id": str(r["single_seller_id"]),
        "seller_state": r["seller_state"],
        "main_category": r["main_category"],
        "n": int(r["n"]), "bad": int(r["bad"]),
        "rate": round(float(r["rate"]), 2), "ci_lo": round(float(r["ci_lo"]), 2),
        "ci_hi": round(float(r["ci_hi"]), 2),
        "benchmark": round(float(r["benchmark"]), 2),
        "benchmark_level": r["benchmark_level"],
        "expected": round(float(r["expected"]), 2),
        "excess": round(float(r["_excess"]), 2),
        "excess_smooth": round(float(r["excess_smooth"]), 2),
        "rate_smooth": round(float(r["rate_smooth"]), 2),
        "fallback_cells": int(r["fallback_cells"]), "n_cells": int(r["n_cells"]),
    }


def seller_overview(db_path, min_n: int = DEFAULT_MIN_N, as_of_date: Optional[str] = None,
                    category: Optional[str] = None, seller_state: Optional[str] = None) -> Dict[str, Any]:
    """P4.1 商家概览：指标卡、风险气泡图、累计覆盖曲线、洞察与 Top10。"""
    g = governance_frame(db_path, min_n, as_of_date)
    audit = frame_audit(db_path, min_n, as_of_date)
    cand = _candidate_filter(g, category, seller_state)
    tot = float(g["_excess"].clip(lower=0).sum()) if not g.empty else 0.0
    cov_table = SG.coverage(g, [5, 10, 20, 50])
    top10 = cand.head(10)
    bubble = cand.head(150)
    # 风险分布分桶（实际差评率）
    buckets = [(0, 5), (5, 10), (10, 15), (15, 20), (20, 25), (25, 101)]
    dist = [{"label": f"{lo}-{hi}%" if hi < 101 else "≥25%",
             "n_sellers": int(((cand["rate"] >= lo) & (cand["rate"] < hi)).sum())}
            for lo, hi in buckets] if not cand.empty else []
    insights: List[str] = []
    if not g.empty:
        c5, c20, c50 = (float(cov_table.loc[cov_table["top_k"] == k, "excess_coverage_pct"].iloc[0])
                        if (cov_table["top_k"] == k).any() else 0.0 for k in (5, 20, 50))
        insights.append(f"历史正向超额差评总量 {tot:.1f}，Top 5 / 20 / 50 商家分别覆盖 {c5:.2f}% / {c20:.2f}% / {c50:.2f}%，问题高度集中。")
        above = int((g["rate"] > g["benchmark"]).sum())
        insights.append(f"{above}/{len(g)} 家合格商家实际差评率高于同行基准；其中 {int((g['_excess'] > 0).sum())} 家存在正向超额差评。")
        if not cand.empty:
            top = cand.iloc[0]
            insights.append(f"当前候选范围内排名第一为 {top['single_seller_id']}，实际差评率 {top['rate']:.1f}%（同行基准 {top['benchmark']:.1f}%），正向超额差评 {top['_excess']:.1f}。")
    return {
        "as_of_date": as_of_date, "min_n": min_n,
        "benchmark_scope": _scope_text(min_n, as_of_date),
        "candidate_scope": "基准 universe 固定为全部合格商家；品类/卖家州筛选仅作用于气泡图与优先名单展示",
        "audit": audit,
        "kpis": {
            "n_qualified_sellers": int(len(g)),
            "n_positive_sellers": int((g["_excess"] > 0).sum()) if not g.empty else 0,
            "positive_excess": round(tot, 1),
            "smooth_positive_excess": round(float(g.loc[g["_excess"] > 0, "excess_smooth"].sum()), 1) if not g.empty else 0.0,
            "top1_excess": round(float(g["_excess"].iloc[0]), 1) if not g.empty else 0.0,
            "top20_excess": round(float(g["_excess"].head(20).clip(lower=0).sum()), 1) if not g.empty else 0.0,
            "top20_coverage_pct": float(cov_table.loc[cov_table["top_k"] == 20, "excess_coverage_pct"].iloc[0]) if (cov_table["top_k"] == 20).any() else 0.0,
            "candidate_sellers": int(len(cand)),
        },
        "bubble": [{**_row_dict(r), "above_benchmark": bool(r["_excess"] > 0)} for _, r in bubble.iterrows()],
        "coverage_curve": _cumulative_curve(g, "excess"),
        "coverage_points": cov_table.to_dict("records"),
        "risk_distribution": dist,
        "top10": [_row_dict(r) for _, r in top10.iterrows()],
        "insights": insights,
        "caveat": "历史正向超额差评表示问题历史集中程度，不等于调查后可实际消除的差评数量。",
    }


def _why_ranked(r: pd.Series, rate_rank: int, excess_rank: int) -> str:
    diff = float(r["rate"] - r["benchmark"])
    parts = []
    if diff > 0:
        parts.append(f"实际差评率 {r['rate']:.1f}% 高于同行基准 {r['benchmark']:.1f}%（+{diff:.1f} pp）")
    else:
        parts.append(f"实际差评率 {r['rate']:.1f}% 不高于同行基准 {r['benchmark']:.1f}%")
    parts.append(f"订单规模 {int(r['n'])}，正向超额差评量 {r['_excess']:.1f}")
    if rate_rank > excess_rank:
        parts.append("虽然差评率未居首位，但较大的订单规模带来更高的累计超额差评量，在调查容量有限时优先核查")
    return "；".join(parts) + "。"


def seller_priority(db_path, capacity: int = 20, min_n: int = DEFAULT_MIN_N,
                    sort_by: str = "excess", category: Optional[str] = None,
                    seller_state: Optional[str] = None, seller_id_query: Optional[str] = None,
                    as_of_date: Optional[str] = None) -> Dict[str, Any]:
    """P4.2 调查优先级：基准 universe 固定，候选筛选后按策略排序并生成解释。"""
    if sort_by not in STRATEGIES:
        raise ValueError(f"未知排序策略：{sort_by}")
    g = governance_frame(db_path, min_n, as_of_date)
    cand = _candidate_filter(g, category, seller_state, seller_id_query)
    ranked = _rank(cand, sort_by)
    rate_order = {str(s): i + 1 for i, s in enumerate(cand.sort_values("rate", ascending=False)["single_seller_id"])}
    excess_order = {str(s): i + 1 for i, s in enumerate(cand.sort_values("_excess", ascending=False)["single_seller_id"])}
    rows = []
    for i, (_, r) in enumerate(ranked.iterrows(), start=1):
        sid = str(r["single_seller_id"])
        rows.append({**_row_dict(r), "rank": i, "selected": int(i <= capacity),
                     "reason": _why_ranked(r, rate_order.get(sid, i), excess_order.get(sid, i))})
    tot = float(g["_excess"].clip(lower=0).sum()) if not g.empty else 0.0
    sel = ranked.head(capacity)
    cov = float(sel["_excess"].clip(lower=0).sum()) if not sel.empty else 0.0
    return {
        "capacity": capacity, "sort_by": sort_by, "strategy_label": STRATEGY_LABELS[sort_by],
        "min_n": min_n, "as_of_date": as_of_date,
        "benchmark_scope": _scope_text(min_n, as_of_date),
        "candidate_scope": "品类/卖家州/商家 ID 筛选只作用于候选名单；同行基准仍基于全部合格商家",
        "n_candidates": int(len(cand)),
        "selected_coverage_pct": round(cov / tot * 100, 2) if tot else 0.0,
        "selected_excess": round(cov, 1),
        "rows": rows,
        "export_rows": [{k: v for k, v in r.items() if k != "reason"} for r in rows if r["selected"]],
        "caveat": "名单为调查优先级，不构成商家责任认定，也不代表可消除同等数量差评。",
    }


def _quantile(s: pd.Series, q: float) -> Optional[float]:
    v = pd.to_numeric(s, errors="coerce").dropna()
    return round(float(v.quantile(q)), 2) if not v.empty else None


def _topics_frame(db_path, as_of_date: Optional[str]) -> pd.DataFrame:
    db = load_duckdb(db_path)
    try:
        t = db.execute("SELECT * FROM fact_review_topics").df()
        rev = _visible_reviews(db, as_of_date)
    finally:
        db.close()
    if t.empty:
        return t
    if as_of_date:
        vis = set(rev["review_id"].astype(str)) if not rev.empty else set()
        t = t[t["review_id"].astype(str).isin(vis)]
    return t.reset_index(drop=True)


TOPIC_COLS = ("logistics", "missing_items", "quality", "mismatch", "service", "price")
TOPIC_LABELS = {
    "logistics": "物流与配送", "missing_items": "缺件/少件", "quality": "商品质量",
    "mismatch": "描述不符", "service": "服务响应", "price": "价格问题",
}


def _loso_cells(fo: pd.DataFrame, sid: str, min_n: int) -> List[Dict[str, Any]]:
    """复现 seller_governance.seller_governance 的逐格 LOSO 回退并记录明细。"""
    s = fo[(fo["has_review"] == 1) & (fo["seller_count"] == 1)].copy()
    s["category"] = s["category"].fillna("unknown")
    s["seller_state"] = s["seller_state"].fillna("unknown")
    cs_tot = s.groupby(["category", "seller_state"])["is_negative"].agg(["sum", "size"])
    cat_tot = s.groupby("category")["is_negative"].agg(["sum", "size"])
    cell_tot = s.groupby(["single_seller_id", "category", "seller_state"])["is_negative"].agg(["sum", "size"])
    own_cat = s.groupby(["single_seller_id", "category"])["is_negative"].agg(["sum", "size"])
    seller_tot = s.groupby("single_seller_id")["is_negative"].agg(["sum", "size"])
    all_n, all_b = float(len(s)), float(s["is_negative"].sum())
    cs_d = {k: (float(v["sum"]), float(v["size"])) for k, v in cs_tot.iterrows()}
    cat_d = {k: (float(v["sum"]), float(v["size"])) for k, v in cat_tot.iterrows()}
    cell_d = {k: (float(v["sum"]), float(v["size"])) for k, v in cell_tot.iterrows()}
    own_cat_d = {k: (float(v["sum"]), float(v["size"])) for k, v in own_cat.iterrows()}
    seller_d = {k: (float(v["sum"]), float(v["size"])) for k, v in seller_tot.iterrows()}

    def _loso(tb, tn, ob, on):
        rem = tn - on
        return (tb - ob) / rem if (rem >= min_n and rem > 0) else None

    grp = s[s["single_seller_id"] == sid]
    out = []
    for (c, st), cg in grp.groupby(["category", "seller_state"]):
        n_ics = float(len(cg))
        ob, on = cell_d.get((sid, c, st), (0.0, 0.0))
        tb, tn = cs_d.get((c, st), (0.0, 0.0))
        p, level, fallback = _loso(tb, tn, ob, on), "同品类×同州LOSO", False
        if p is None:
            ob, on = own_cat_d.get((sid, c), (0.0, 0.0))
            tb, tn = cat_d.get(c, (0.0, 0.0))
            p, level, fallback = _loso(tb, tn, ob, on), "同品类LOSO回退", True
        if p is None:
            ob, on = seller_d.get(sid, (0.0, 0.0))
            p, level, fallback = _loso(all_b, all_n, ob, on), "全局LOSO回退", True
        if p is None:
            rem = all_n - on
            p, level, fallback = ((all_b - ob) / rem if rem > 0 else all_b / all_n), "全局兜底", True
        out.append({"category": c, "seller_state": st, "n_orders": int(n_ics),
                    "benchmark_pct": round(p * 100, 3), "level": level,
                    "fallback": fallback, "expected_bad": round(n_ics * p, 3)})
    return out


def seller_diagnosis(db_path, seller_id: str, min_n: int = DEFAULT_MIN_N,
                     as_of_date: Optional[str] = None) -> Dict[str, Any]:
    """P4.3 商家诊断：基本面、客户体验、LOSO 明细、履约、反馈主题、趋势与调查线索。"""
    sid = _clean_str(seller_id)
    if not sid:
        raise ValueError("请提供商家 ID")
    fo = load_orders(db_path, as_of_date=as_of_date)
    g = SG.seller_governance(fo, min_n)
    hit = g[g["single_seller_id"].astype(str) == sid]
    own = fo[(fo["single_seller_id"].astype(str) == sid) & (fo["has_review"] == 1) & (fo["seller_count"] == 1)]
    if hit.empty:
        n_own = int(len(own))
        return {
            "seller_id": sid, "sample_insufficient": True, "n_orders": n_own, "min_n": min_n,
            "message": (f"该商家当前有 {n_own} 笔单卖家有评价有效送达订单，未达到最低有效订单量 {min_n}，"
                        "无法计算可靠的同行基准与超额差评，请谨慎人工核查。"),
            "as_of_date": as_of_date, "benchmark_scope": _scope_text(min_n, as_of_date),
        }
    r = hit.iloc[0]
    own_all = fo[(fo["single_seller_id"].astype(str) == sid) & (fo["seller_count"] == 1)]
    plat_ship = fo["approve_ship_hours"] if "approve_ship_hours" in fo.columns else pd.Series(dtype=float)
    own_ship = own_all["approve_ship_hours"] if "approve_ship_hours" in own_all.columns else pd.Series(dtype=float)
    plat_delay = float(fo["is_delayed"].mean()) if "is_delayed" in fo.columns else 0.0
    own_delay = float(own_all["is_delayed"].mean()) if "is_delayed" in own_all.columns else 0.0
    plat_ship_p90 = _quantile(plat_ship, 0.9)
    own_ship_p50 = _quantile(own_ship, 0.5)
    own_ship_p90 = _quantile(own_ship, 0.9)

    # 评价主题命中率（与平台同期基线对比）
    topics = _topics_frame(db_path, as_of_date)
    own_topic = topics[topics["order_id"].astype(str).isin(set(own["order_id"].astype(str)))] if not topics.empty else pd.DataFrame()
    all_topic = topics[topics["order_id"].astype(str).isin(set(fo["order_id"].astype(str)))] if not topics.empty else pd.DataFrame()
    topic_rates = []
    for col in TOPIC_COLS:
        if col not in topics.columns:
            continue
        own_rate = float(pd.to_numeric(own_topic[col], errors="coerce").fillna(0).mean()) if not own_topic.empty else 0.0
        plat_rate = float(pd.to_numeric(all_topic[col], errors="coerce").fillna(0).mean()) if not all_topic.empty else 0.0
        topic_rates.append({"topic": col, "label": TOPIC_LABELS[col],
                            "own_rate_pct": round(own_rate * 100, 2),
                            "platform_rate_pct": round(plat_rate * 100, 2),
                            "diff_pp": round((own_rate - plat_rate) * 100, 2),
                            "n_hits": int(pd.to_numeric(own_topic[col], errors="coerce").fillna(0).sum()) if not own_topic.empty else 0})

    # 月度表现
    monthly = []
    for m, mg in own.groupby("month", sort=True):
        monthly.append({"month": str(m), "n": int(len(mg)), "bad": int(mg["is_negative"].sum()),
                        "rate": round(float(mg["is_negative"].mean()) * 100, 2),
                        "delay_rate": round(float(mg["is_delayed"].mean()) * 100, 2) if "is_delayed" in mg.columns else None})

    # 品类构成与逐格 LOSO
    db = load_duckdb(db_path)
    try:
        items = db.execute(
            "SELECT i.order_id, i.product_id, i.category_en, i.price FROM fact_order_items i "
            "JOIN (SELECT DISTINCT order_id FROM fact_orders WHERE is_valid_delivered=1 AND single_seller_id=?) o "
            "ON i.order_id=o.order_id WHERE i.seller_id=?",
            [sid, sid],
        ).df()
    finally:
        db.close()
    if items.empty:
        categories = []
    else:
        cg = items.groupby("category_en").agg(n_items=("price", "size"), revenue=("price", "sum")).reset_index()
        categories = [{"category": str(x["category_en"]), "n_items": int(x["n_items"]),
                       "revenue": round(float(x["revenue"]), 2)}
                      for _, x in cg.sort_values("revenue", ascending=False).head(12).iterrows()]
    cells = _loso_cells(fo, sid, min_n)

    # 规则生成调查线索与建议核查事项（不认定责任）
    clues = []
    checks = []
    if own_ship_p90 is not None and plat_ship_p90 is not None and own_ship_p90 > plat_ship_p90:
        clues.append({"dimension": "发货处理", "title": "批准至物流交接耗时偏高",
                      "evidence": f"本商家 P90={own_ship_p90:.1f}h，平台 P90={plat_ship_p90:.1f}h，P50={own_ship_p50:.1f}h"})
        checks.append("核查仓库出库与物流交接流程及高峰期排班")
    if own_delay > plat_delay and len(own_all) >= 10:
        clues.append({"dimension": "配送履约", "title": "配送延迟订单占比较高",
                      "evidence": f"本商家延迟率 {own_delay * 100:.1f}%，平台 {plat_delay * 100:.1f}%"})
        checks.append("核查承诺时效设置、包装交接与高频异常线路")
    for tr in sorted(topic_rates, key=lambda x: -x["diff_pp"])[:2]:
        if tr["diff_pp"] > 1.0 and tr["n_hits"] >= 3:
            clues.append({"dimension": "用户反馈", "title": f"{tr['label']}主题命中率偏高",
                          "evidence": f"本商家 {tr['own_rate_pct']:.1f}%，平台 {tr['platform_rate_pct']:.1f}%（+{tr['diff_pp']:.1f} pp）"})
            checks.append(f"抽检{tr['label']}相关评价原文与对应订单")
    if r["fallback_cells"] > 0:
        clues.append({"dimension": "基准质量", "title": "部分品类×州格使用 LOSO 回退基准",
                      "evidence": f"{int(r['fallback_cells'])}/{int(r['n_cells'])} 个组合样本不足，已回退至同品类或全局基准"})
    if not clues:
        clues.append({"dimension": "综合异常", "title": "实际差评率高于同行基准",
                      "evidence": f"实际 {r['rate']:.1f}% vs 同行 {r['benchmark']:.1f}%，超额差评 {r['_excess']:.1f}，建议结合评价原文人工核查"})
        checks.append("抽检近月差评订单与售后处理记录")
    checks.append("核查高频异常商品与多件商品打包流程")

    return {
        "seller_id": sid, "sample_insufficient": False,
        "as_of_date": as_of_date, "min_n": min_n,
        "benchmark_scope": _scope_text(min_n, as_of_date),
        "priority_excess": round(float(r["_excess"]), 2),
        "basic": {"seller_state": r["seller_state"], "main_category": r["main_category"],
                  "n": int(r["n"]), "bad": int(r["bad"]), "n_cells": int(r["n_cells"]),
                  "benchmark_level": r["benchmark_level"], "fallback_cells": int(r["fallback_cells"])},
        "experience": {"rate": round(float(r["rate"]), 2), "ci_lo": round(float(r["ci_lo"]), 2),
                       "ci_hi": round(float(r["ci_hi"]), 2),
                       "benchmark": round(float(r["benchmark"]), 2),
                       "diff_pp": round(float(r["rate"] - r["benchmark"]), 2),
                       "expected": round(float(r["expected"]), 2),
                       "excess": round(float(r["_excess"]), 2),
                       "excess_smooth": round(float(r["excess_smooth"]), 2),
                       "rate_smooth": round(float(r["rate_smooth"]), 2)},
        "fulfillment": {"approve_ship_hours_p50": own_ship_p50, "approve_ship_hours_p90": own_ship_p90,
                        "platform_approve_ship_hours_p90": plat_ship_p90,
                        "ship_deliver_days_p50": _quantile(own_all["ship_deliver_days"], 0.5)
                        if "ship_deliver_days" in own_all.columns else None,
                        "delay_rate_pct": round(own_delay * 100, 2),
                        "platform_delay_rate_pct": round(plat_delay * 100, 2),
                        "delay_days_mean": round(float(own_all["delay_days"].dropna().mean()), 2)
                        if "delay_days" in own_all.columns and own_all["delay_days"].notna().any() else None},
        "topics": topic_rates,
        "monthly": monthly,
        "categories": categories,
        "loso_cells": cells,
        "clues": clues,
        "suggested_checks": checks,
        "disclaimer": "以上为基于实际指标的排查线索与建议核查方向，相关性不代表已认定商家责任；物流问题也可能与平台承诺或物流服务商相关。",
    }


def capacity_comparison(db_path, capacity: int = 20, min_n: int = DEFAULT_MIN_N,
                        target_coverage: float = 0.8, random_seeds: int = RANDOM_SEEDS,
                        as_of_date: Optional[str] = None,
                        sort_by: str = "excess") -> Dict[str, Any]:
    """P4.4 资源配置：五策略同容量比较、累计曲线、目标反推、边际收益与典型场景。"""
    if capacity < 1:
        raise ValueError("调查容量必须 ≥ 1")
    if not (0 < target_coverage <= 1):
        raise ValueError("目标覆盖率应在 (0, 1] 之间")
    g = governance_frame(db_path, min_n, as_of_date)
    ex = g["_excess"].astype(float) if not g.empty else pd.Series(dtype=float)
    tot = float(ex.clip(lower=0).sum())
    seeds = list(range(42, 42 + max(100, int(random_seeds))))

    def _cov(ranked: pd.DataFrame, k: int) -> float:
        s = ranked.head(k)["_excess"].clip(lower=0).sum() if not ranked.empty else 0.0
        return float(s) / tot * 100 if tot else 0.0

    strategies = []
    curves = {}
    for st in STRATEGIES:
        if st == "random":
            covs = [_cov(_rank(g, "random", seed), capacity) for seed in seeds]
            arr = np.array(covs, dtype=float)
            mean_cov = float(arr.mean())
            row = {
                "strategy": st, "label": STRATEGY_LABELS[st], "capacity": capacity,
                "coverage_pct": round(mean_cov, 2),
                "random_mean_pct": round(mean_cov, 2),
                "random_p5_pct": round(float(np.percentile(arr, 5)), 2),
                "random_p95_pct": round(float(np.percentile(arr, 95)), 2),
                "random_min_pct": round(float(arr.min()), 2),
                "random_max_pct": round(float(arr.max()), 2),
                "n_seeds": len(seeds),
                "excess": round(mean_cov / 100 * tot, 1),
            }
            # 随机策略累计曲线取 100 个固定种子的均值（逐种子一次 cumsum，避免重复排序）
            if g.empty:
                curves[st] = []
            else:
                vals = np.array([
                    (_rank(g, "random", seed)["_excess"].clip(lower=0).cumsum().to_numpy(dtype=float) / tot * 100)
                    if tot else np.zeros(len(g))
                    for seed in seeds
                ])
                mean_curve = vals.mean(axis=0)
                curves[st] = [{"top_n": k, "coverage_pct": round(float(mean_curve[k - 1]), 2)}
                              for k in range(1, len(g) + 1)]
        else:
            ranked = _rank(g, st)
            cov = _cov(ranked, capacity)
            row = {"strategy": st, "label": STRATEGY_LABELS[st], "capacity": capacity,
                   "coverage_pct": round(cov, 2), "excess": round(float(ranked.head(capacity)["_excess"].clip(lower=0).sum()), 1)}
            curves[st] = [
                {"top_n": k, "coverage_pct": round(_cov(ranked, k), 2)}
                for k in range(1, len(ranked) + 1)
            ]
        sel = ranked if st != "random" else _rank(g, "random", seeds[0])
        row["orders"] = int(sel.head(capacity)["n"].sum()) if not sel.empty else 0
        row["bad"] = int(sel.head(capacity)["bad"].sum()) if not sel.empty else 0
        strategies.append(row)

    # P5.1.2：边际收益、目标反推与当前覆盖率/名单统一使用所选策略，不得混用 excess
    if sort_by not in STRATEGIES:
        raise ValueError(f"未知排序策略：{sort_by}")
    active_curve = curves[sort_by]
    marginal_10 = None
    if active_curve:
        cov_by_k = {int(c["top_n"]): float(c["coverage_pct"]) for c in active_curve}
        c0 = cov_by_k.get(capacity, active_curve[-1]["coverage_pct"])
        c1 = cov_by_k.get(capacity + 10, active_curve[-1]["coverage_pct"])
        marginal_10 = {"from_capacity": capacity, "to_capacity": capacity + 10,
                       "coverage_before_pct": round(c0, 2), "coverage_after_pct": round(c1, 2),
                       "marginal_coverage_pp": round(c1 - c0, 2),
                       "marginal_excess": round((c1 - c0) / 100 * tot, 1),
                       "strategy": sort_by}
    target_pct = target_coverage * 100
    reached = [c for c in active_curve if c["coverage_pct"] >= target_pct]
    min_res = {"target_coverage_pct": round(target_pct, 1),
               "min_sellers": int(reached[0]["top_n"]) if reached else len(active_curve),
               "achieved_coverage_pct": round(reached[0]["coverage_pct"], 2) if reached
               else (round(active_curve[-1]["coverage_pct"], 2) if active_curve else None),
               "strategy": sort_by}
    scenarios = []
    for k in (5, 10, 20, 50):
        scenarios.append({
            "capacity": k,
            "strategy_coverage": [{"strategy": s["strategy"], "label": s["label"],
                                   "coverage_pct": round(_cov(_rank(g, s["strategy"], seeds[0]) if s["strategy"] == "random"
                                                              else _rank(g, s["strategy"]), k), 2)}
                                  for s in strategies],
        })
    return {
        "capacity": capacity, "min_n": min_n, "as_of_date": as_of_date, "sort_by": sort_by,
        "strategy_label": STRATEGY_LABELS[sort_by],
        "target_coverage_pct": round(target_coverage * 100, 1),
        "n_qualified": int(len(g)), "positive_excess": round(tot, 1),
        "benchmark_scope": _scope_text(min_n, as_of_date),
        "strategies": strategies,
        "primary_curve": active_curve,
        "curves": curves,
        "minimal_sellers_for_target": {
            "target_coverage_pct": min_res["target_coverage_pct"],
            "min_sellers": min_res["min_sellers"],
            "achieved_coverage_pct": min_res["achieved_coverage_pct"],
        },
        "marginal_plus_10": marginal_10,
        "scenarios": scenarios,
        "caveat": "覆盖率为历史正向超额差评的集中程度，不代表调查行为能够消除同等数量差评；随机策略给出固定种子的均值与波动区间。",
    }


DEFAULT_TEMPORAL_WINDOWS = [
    {"id": "W1", "label": "2017-07 ~ 2017-12 → 2018-01 ~ 2018-03",
     "obs_start": "2017-07-01", "obs_end": "2017-12-31",
     "rank_date": "2018-01-01", "val_start": "2018-01-01", "val_end": "2018-03-31"},
    {"id": "W2", "label": "2017-09 ~ 2018-02 → 2018-03 ~ 2018-05",
     "obs_start": "2017-09-01", "obs_end": "2018-02-28",
     "rank_date": "2018-03-01", "val_start": "2018-03-01", "val_end": "2018-05-31"},
    {"id": "W3", "label": "2017-10 ~ 2018-03 → 2018-04 ~ 2018-06",
     "obs_start": "2017-10-01", "obs_end": "2018-03-31",
     "rank_date": "2018-04-01", "val_start": "2018-04-01", "val_end": "2018-06-30"},
]


def _pct(num: float, den: float) -> Optional[float]:
    """分母为 0 返回 None，由页面显示「暂无有效样本」。"""
    return round(num / den * 100, 2) if den > 0 else None


def _future_metrics(selected_ids: Iterable[str], future_g: pd.DataFrame,
                    hist_ids: set, future_fo: pd.DataFrame,
                    min_n: int = DEFAULT_MIN_N) -> Dict[str, Any]:
    """P4.1.2 候选池内/全体未来覆盖率与候选池覆盖上限分解。"""
    sids = set(str(x) for x in selected_ids)
    fg = future_g.copy()
    fg["single_seller_id"] = fg["single_seller_id"].astype(str)
    tot_all = float(fg["_excess"].clip(lower=0).sum()) if not fg.empty else 0.0
    cohort = fg[fg["single_seller_id"].isin(hist_ids)]
    tot_cohort = float(cohort["_excess"].clip(lower=0).sum()) if not cohort.empty else 0.0
    sel = fg[fg["single_seller_id"].isin(sids)]
    cov_all = float(sel["_excess"].clip(lower=0).sum()) if not sel.empty else 0.0
    n_future = len(sel)
    future_ids = set(fg["single_seller_id"]) if not fg.empty else set()
    f_orders = (future_fo[(future_fo["seller_count"] == 1) & (future_fo["single_seller_id"].astype(str).isin(sids))]
                if not future_fo.empty else pd.DataFrame())
    order_counts = (f_orders.groupby(f_orders["single_seller_id"].astype(str)).size().to_dict()
                    if not f_orders.empty else {})
    status = {"active": 0, "insufficient_sample": 0, "no_observed_orders": 0}
    for sid in sids:
        n = int(order_counts.get(sid, 0))
        if sid in future_ids:
            status["active"] += 1
        elif n >= min_n:
            # 有足够有效订单但未达合格商家门槛（同行基准回退或零超额），仍属可观察
            status["active"] += 1
        elif n > 0:
            status["insufficient_sample"] += 1
        else:
            status["no_observed_orders"] += 1
    return {
        "n_selected": len(sids), "n_with_future_benchmark": n_future,
        "candidate_pool_ceiling_pct": _pct(tot_cohort, tot_all),
        "future_coverage_cohort_pct": _pct(cov_all, tot_cohort),
        "future_coverage_all_pct": _pct(cov_all, tot_all),
        "future_excess": round(cov_all, 1),
        "future_excess_outside_pool": round(max(tot_all - tot_cohort, 0.0), 1),
        "future_total_excess_all": round(tot_all, 1),
        "future_total_excess_cohort": round(tot_cohort, 1),
        "still_above_benchmark_ratio_pct": _pct(float((sel["_excess"] > 0).sum()), n_future),
        "future_bad": int(sel["bad"].sum()) if n_future else 0,
        "future_orders": int(sel["n"].sum()) if n_future else 0,
        "future_rate_pct": _pct(float(sel["bad"].sum()), float(sel["n"].sum())) if n_future else None,
        "status": status,
        "n_no_observed_orders": status["no_observed_orders"],
        "n_insufficient_sample": status["insufficient_sample"],
    }


def temporal_validation(db_path, min_n: int = DEFAULT_MIN_N, capacity: int = 20,
                        random_seeds: int = RANDOM_SEEDS,
                        windows: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """P4.1 严格时间口径时间外验证。

    历史排名截止 = 验证期起点，严格 `< validation_start`；订单购买、有效签收、评价提交与回答
    均须早于截止时点；评价先按截止时点筛选，再用当前活动数据集原始事件去重。
    验证期同样要求订单在验证截止前完成有效签收，并独立重算同行基准。
    """
    seeds = list(range(42, 42 + max(100, int(random_seeds))))
    out = []
    for w in (windows or DEFAULT_TEMPORAL_WINDOWS):
        hist_cut = w["val_start"]
        future_cut = (pd.Timestamp(w["val_end"]) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        hist_audit = frame_audit(db_path, min_n, as_of_cutoff=hist_cut,
                                 start_date=w["obs_start"], end_date=w["obs_end"])
        future_audit = frame_audit(db_path, min_n, as_of_cutoff=future_cut,
                                   start_date=w["val_start"], end_date=w["val_end"])
        hist_g = governance_frame(db_path, min_n, as_of_cutoff=hist_cut,
                                  start_date=w["obs_start"], end_date=w["obs_end"])
        future_g = governance_frame(db_path, min_n, as_of_cutoff=future_cut,
                                    start_date=w["val_start"], end_date=w["val_end"])
        future_fo = load_orders(db_path, start_date=w["val_start"], end_date=w["val_end"],
                                as_of_cutoff=future_cut)
        hist_ids = set(hist_g["single_seller_id"].astype(str)) if not hist_g.empty else set()
        future_ids = set(future_g["single_seller_id"].astype(str)) if not future_g.empty else set()
        top_excess = list(_rank(hist_g, "excess").head(capacity)["single_seller_id"].astype(str))
        tot_all_future = float(future_g["_excess"].clip(lower=0).sum()) if not future_g.empty else 0.0
        tot_cohort_future = float(future_g[future_g["single_seller_id"].isin(hist_ids)]["_excess"].clip(lower=0).sum()) if not future_g.empty else 0.0
        hist_tot = float(hist_g["_excess"].clip(lower=0).sum()) if not hist_g.empty else 0.0
        hist_top20 = float(_rank(hist_g, "excess").head(20)["_excess"].clip(lower=0).sum()) if not hist_g.empty else 0.0
        hist_top20_pct = _pct(hist_top20, hist_tot)
        strategies = []
        for st in STRATEGIES:
            ranked = _rank(hist_g, st, seeds[0]) if st == "random" else _rank(hist_g, st)
            hist_cov = _pct(float(ranked.head(capacity)["_excess"].clip(lower=0).sum()), hist_tot)
            if st == "random":
                vals = [_future_metrics(_rank(hist_g, "random", seed).head(capacity)["single_seller_id"].astype(str),
                                        future_g, hist_ids, future_fo, min_n) for seed in seeds]
                arr_cohort = np.array([v["future_coverage_cohort_pct"] or 0.0 for v in vals], dtype=float)
                arr_all = np.array([v["future_coverage_all_pct"] or 0.0 for v in vals], dtype=float)
                arr_overlap = np.array([len(set(_rank(hist_g, "random", seed).head(capacity)["single_seller_id"].astype(str))
                                            & set(top_excess)) / max(len(top_excess), 1) * 100 for seed in seeds], dtype=float)
                row = {"strategy": st, "label": STRATEGY_LABELS[st],
                       "candidate_pool_ceiling_pct": _pct(float(future_g[future_g["single_seller_id"].isin(hist_ids)]["_excess"].clip(lower=0).sum())
                                                          if not future_g.empty else 0.0,
                                                          float(future_g["_excess"].clip(lower=0).sum()) if not future_g.empty else 0.0),
                       "future_coverage_cohort_pct": round(float(arr_cohort.mean()), 2) if tot_cohort_future > 0 else None,
                       "future_coverage_all_pct": round(float(arr_all.mean()), 2) if tot_all_future > 0 else None,
                       "future_excess": round(float(np.mean([v["future_excess"] for v in vals])), 1) if vals else 0.0,
                       "future_excess_outside_pool": round(float(np.mean([v["future_excess_outside_pool"] for v in vals])), 1) if vals else 0.0,
                       "random_p5_cohort_pct": round(float(np.percentile(arr_cohort, 5)), 2) if len(arr_cohort) else None,
                       "random_p95_cohort_pct": round(float(np.percentile(arr_cohort, 95)), 2) if len(arr_cohort) else None,
                       "overlap_with_excess_pct": round(float(arr_overlap.mean()), 2) if len(arr_overlap) else None,
                       "n_seeds": len(seeds),
                       "n_no_observed_orders": round(float(np.mean([v["n_no_observed_orders"] for v in vals])), 1),
                       "n_insufficient_sample": round(float(np.mean([v["n_insufficient_sample"] for v in vals])), 1),
                       "status": {"active": round(float(np.mean([v["status"]["active"] for v in vals])), 1),
                                  "insufficient_sample": round(float(np.mean([v["status"]["insufficient_sample"] for v in vals])), 1),
                                  "no_observed_orders": round(float(np.mean([v["status"]["no_observed_orders"] for v in vals])), 1)}}
            else:
                sel_ids = set(ranked.head(capacity)["single_seller_id"].astype(str))
                row = {"strategy": st, "label": STRATEGY_LABELS[st],
                       **_future_metrics(sel_ids, future_g, hist_ids, future_fo, min_n),
                       "overlap_with_excess_pct": round(len(sel_ids & set(top_excess)) / max(len(top_excess), 1) * 100, 2)}
            row["historical_coverage_pct"] = hist_cov
            strategies.append(row)
        ceiling = _pct(float(future_g[future_g["single_seller_id"].isin(hist_ids)]["_excess"].clip(lower=0).sum())
                       if not future_g.empty else 0.0,
                       float(future_g["_excess"].clip(lower=0).sum()) if not future_g.empty else 0.0)
        sugg = []
        if ceiling is not None and ceiling < 60:
            sugg.append(f"历史候选池仅覆盖约 {ceiling:.1f}% 的未来正向超额差评，"
                        f"候选池外约 {round(max(float(future_g['_excess'].clip(lower=0).sum()) - float(future_g[future_g['single_seller_id'].isin(hist_ids)]['_excess'].clip(lower=0).sum()), 0), 1)}，"
                        "建议优先检查新进入合格范围的商家及历史样本不足商家，评估现有准入门槛；"
                        "新进入合格范围不等于新开业，也可能是过去销量不足、后来达到样本门槛。")
        if not future_g.empty:
            best = max([s for s in strategies if s["strategy"] != "random"],
                       key=lambda s: (s["future_coverage_cohort_pct"] or 0.0))
            sugg.append(f"在候选池内，{best['label']}的未来覆盖率为 {best['future_coverage_cohort_pct']}%；"
                        "历史集中度优势不自动等于未来识别优势，窗口之间也存在重叠，不能据此断言在所有经营时期稳定领先。")
        f_single = (future_fo[(future_fo["seller_count"] == 1) & (future_fo["single_seller_id"].astype(str).isin(hist_ids))]
                    if not future_fo.empty else pd.DataFrame())
        f_counts = (f_single.groupby(f_single["single_seller_id"].astype(str)).size().to_dict()
                    if not f_single.empty else {})
        pool_no_obs = sum(int(f_counts.get(sid, 0)) == 0 for sid in hist_ids)
        pool_insuff = sum(0 < int(f_counts.get(sid, 0)) < min_n and sid not in future_ids for sid in hist_ids)
        if pool_no_obs or pool_insuff:
            sugg.append(f"历史候选池中 {pool_no_obs} 家在验证期内未观察到有效订单、{pool_insuff} 家样本不足；"
                        "「未观察到有效订单」与「样本不足」分开统计，不直接判定为退出经营。")
        out.append({
            "window": w, "capacity": capacity, "min_n": min_n,
            "ranking_cutoff": hist_cut, "future_cutoff": future_cut,
            "historical_audit": hist_audit, "future_audit": future_audit,
            "snapshot_audit": snapshot_audit(db_path, hist_cut),
            "historical_top20_coverage_pct": hist_top20_pct,
            "historical_strategy_coverage": {s["strategy"]: s["historical_coverage_pct"] for s in strategies},
            "candidate_pool_ceiling_pct": ceiling,
            "n_future_newly_qualified": len(future_ids - hist_ids),
            "n_no_observed_orders": pool_no_obs,
            "n_insufficient_sample": pool_insuff,
            "future_excess_outside_pool": round(max(float(future_g["_excess"].clip(lower=0).sum())
                                                    - float(future_g[future_g["single_seller_id"].isin(hist_ids)]["_excess"].clip(lower=0).sum()), 0.0), 1)
                                               if not future_g.empty else 0.0,
            "cohort": {"n_historical_sellers": len(hist_ids), "n_future_sellers": len(future_ids),
                       "n_new_sellers": len(future_ids - hist_ids),
                       "n_historical_without_future_benchmark": len(hist_ids - future_ids),
                       "n_future_newly_qualified": len(future_ids - hist_ids),
                       "n_no_observed_orders": pool_no_obs,
                       "n_insufficient_sample": pool_insuff},
            "strategies": strategies,
            "top_excess_ids": top_excess[:20],
            "business_suggestions": sugg,
        })
    return {
        "capacity": capacity, "min_n": min_n, "windows": out,
        "strict_rule": "排名截止 = 验证期起点，严格 < validation_start；购买、有效签收、评价提交与回答均早于截止；原始评价事件先筛选再去重",
        "windows_overlap_note": "三个滚动验证窗口（W1/W2/W3）存在时间重叠，非独立样本，不能将单一策略在三个窗口的表现解释为全时期稳定优势。",
        "note": ("历史集中度与未来识别能力分开展示：全体覆盖率 = 候选池覆盖上限 × 候选池内覆盖率。"
                 "排名时点仅使用当时可见且已有效签收的订单与评价，验证期独立重算同行基准；"
                 "无后续有效订单的商家使用「未观察到有效订单」，不直接判定退出经营。"
                 "若超额差评排序在未来识别上没有优势，按实际结果如实展示。"),
    }

