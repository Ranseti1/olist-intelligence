"""经营诊断计算层：基于 DuckDB 数据层与统一口径实时计算工作台与诊断指标。

所有数值由程序计算，不硬编码；筛选条件通过 DuckDB SQL 下推。
无数据、无有效样本、指标为 0 是三种不同业务状态，比率类无分母一律返回 None。
"""
from __future__ import annotations

import calendar
import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.seller_governance import seller_governance, wilson

FILTER_COLUMNS = {
    "start_month": ("month", ">="),
    "end_month": ("month", "<="),
    "category": ("category", "="),
    "customer_state": ("customer_state", "="),
    "seller_state": ("seller_state", "="),
}

# 配送承诺偏差分箱（right=True）：边界值严格对应标签语义
DEVIATION_BINS = [-np.inf, -8, -1, 0, 3, 7, np.inf]
DEVIATION_LABELS = [
    "提前8天及以上", "提前1-7天", "承诺当日送达",
    "延迟1-3天", "延迟4-7天", "延迟8天及以上",
]
# 发货时长分箱（right=False）：0 小时归入 0-12h，负值单独归入异常
APPROVE_SHIP_BINS = [-np.inf, 0, 12, 24, 48, 96, np.inf]
APPROVE_SHIP_LABELS = ["负值(异常)", "0-12h", "12-24h", "24-48h", "48-96h", "96h以上"]


def _where(filters: Optional[Dict[str, Any]]) -> tuple:
    clauses, params = [], []
    for key, (col, op) in FILTER_COLUMNS.items():
        val = (filters or {}).get(key)
        if val is not None and str(val).strip() != "":
            clauses.append(f'"{col}" {op} ?')
            params.append(str(val))
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def query_orders(filters: Optional[Dict[str, Any]] = None, scored_only: bool = False,
                 db_path=DEFAULT_DB) -> pd.DataFrame:
    where, params = _where(filters)
    if scored_only:
        where += " AND" if where else " WHERE"
        where += " has_review = 1"
    con = load_duckdb(db_path)
    try:
        return con.execute(f"SELECT * FROM fact_orders{where}", params).df()
    finally:
        con.close()


def query_review_topics(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> pd.DataFrame:
    where, params = _where(filters)
    con = load_duckdb(db_path)
    try:
        sql = f"""
        SELECT t.* FROM fact_review_topics t
        JOIN fact_orders o ON t.order_id = o.order_id
        {where.replace('"month"', 'o."month"').replace('"category"', 'o."category"')
          .replace('"customer_state"', 'o."customer_state"').replace('"seller_state"', 'o."seller_state"')}
        """
        return con.execute(sql, params).df()
    finally:
        con.close()


def _pct(num: float, den: float) -> Optional[float]:
    """无有效分母返回 None，禁止把无数据误报为 0.00%。"""
    return round(num / den * 100, 2) if den else None


def _r2(value: Any, nd: int = 2) -> Optional[float]:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else round(f, nd)


def _ci(k: int, n: int) -> tuple:
    if not n:
        return (None, None)
    lo, hi = wilson(k, n)
    return (round(lo * 100, 2), round(hi * 100, 2))


def _data_status(fo: pd.DataFrame, sellers: pd.DataFrame) -> str:
    if len(fo) == 0:
        return "empty"
    if int(fo["has_review"].sum()) == 0:
        return "no_scored"
    if len(sellers) == 0:
        return "no_qualified_sellers"
    return "ok"


def overview(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    fo = query_orders(filters, db_path=db_path)
    s = fo[fo["has_review"] == 1]
    neg = int(s["is_negative"].sum())
    late_n = int((s["is_delayed"] == 1).sum())
    ontime_n = int((s["is_delayed"] == 0).sum())
    n_delayed_neg = int(s.loc[s["is_delayed"] == 1, "is_negative"].sum())
    n_ontime_neg = neg - n_delayed_neg
    sellers = seller_governance(fo)
    high_risk = int((sellers["_excess"] > 0).sum()) if len(sellers) else 0
    pos_excess = float(sellers.loc[sellers["_excess"] > 0, "_excess"].sum()) if len(sellers) else 0.0
    top20 = sellers.head(20)
    top20_cov = (float(top20["_excess"].clip(lower=0).sum()) / pos_excess
                 if pos_excess > 0 else None)
    months = sorted(fo["month"].dropna().unique().tolist())
    n_unique_orders = int(fo["order_id"].nunique())
    dq_anomaly = int(s["dq_any_time_anomaly"].sum()) if len(s) else 0
    data = {
        "scope": filters or {},
        "data_status": _data_status(fo, sellers),
        "data_range": {"start_month": months[0] if months else None,
                       "end_month": months[-1] if months else None,
                       "is_historical_replay": True},
        "n_orders": int(len(fo)),
        "n_scored": int(len(s)),
        "n_negative": neg,
        "n_delayed_negative": n_delayed_neg,
        "n_ontime_negative": n_ontime_neg,
        "n_delayed_scored": late_n,
        "n_ontime_scored": ontime_n,
        "negative_rate_pct": _pct(neg, len(s)),
        "delayed_rate_pct": _pct(int(fo["is_delayed"].sum()), len(fo)),
        "delayed_negative_rate_pct": _pct(n_delayed_neg, late_n),
        "ontime_negative_rate_pct": _pct(n_ontime_neg, ontime_n),
        "delayed_negative_share_pct": _pct(n_delayed_neg, neg),
        "ontime_negative_share_pct": _pct(n_ontime_neg, neg),
        "avg_fulfillment_days": _r2(fo["total_days"].mean()) if len(fo) else None,
        "avg_item_price_brl": _r2(fo["item_price"].mean()) if len(fo) else None,
        "item_sales_brl": _r2(fo["item_price"].sum()) if len(fo) else None,
        "avg_order_payment_brl": _r2(fo["payment_value"].sum() / n_unique_orders)
        if n_unique_orders else None,
        "qualified_sellers": int(len(sellers)),
        "high_risk_sellers": high_risk,
        "positive_excess_total": round(pos_excess, 1) if len(sellers) else None,
        "top20_coverage_pct": round(top20_cov * 100, 2) if top20_cov is not None else None,
        "dq_time_anomaly_orders": dq_anomaly,
    }
    data["data_quality_scope"] = (
        f"有评分有效订单，任意时间异常 {dq_anomaly:,} 笔（与原研究仓库口径一致）"
    )
    data["auto_insights"] = build_insights(data)
    return data


def build_insights(d: Dict[str, Any]) -> List[Dict[str, Any]]:
    """规则引擎 + 动态文本模板生成经营洞察（不调用大模型）。

    触发条件均要求有效分母与足够样本；差评数量一律使用原始计数，不从舍入比例反推。
    """
    insights = []
    min_group = 30
    share = d.get("ontime_negative_share_pct")
    d_rate = d.get("delayed_negative_rate_pct")
    o_rate = d.get("ontime_negative_rate_pct")
    if (share is not None and share >= 50 and d_rate is not None and o_rate is not None
            and d.get("n_delayed_scored", 0) >= min_group
            and d.get("n_ontime_scored", 0) >= min_group):
        multiple = round(d_rate / max(o_rate, 0.01), 1)
        insights.append({
            "id": "ontime_share",
            "title": f"未延迟订单贡献了 {share}% 的差评",
            "evidence": f"延迟单差评率 {d_rate}%，未延迟单 {o_rate}%；"
                        f"未延迟差评 {d['n_ontime_negative']:,} 条 / 共 {d['n_negative']:,} 条",
            "baseline": f"延迟单差评率是未延迟订单的 {multiple} 倍",
            "scope": f"有评分有效订单 {d['n_scored']:,} 笔",
            "action": "同步排查多件商品、缺件、商品质量与描述不符问题，不要只治理物流",
            "link": "/diagnostics?tab=bad_reviews",
        })

    qs = d.get("qualified_sellers", 0)
    cov = d.get("top20_coverage_pct")
    # 只有合格商家明显超过 Top 20 且覆盖率显著高于商家占比时，才提示风险集中
    if (qs > 20 and cov is not None and cov >= 50
            and cov > (20 / qs * 100) * 1.5):
        insights.append({
            "id": "seller_concentration",
            "title": f"商家治理风险高度集中（Top 20 覆盖 {cov}%）",
            "evidence": f"{qs} 家合格商家正向超额差评合计 {d['positive_excess_total']}",
            "baseline": f"前 20 家覆盖 {cov}% 历史正向超额差评，占合格商家 {round(20 / qs * 100, 1)}%",
            "scope": "单卖家有评分订单且订单数 ≥100",
            "action": "按超额差评量排序生成优先调查名单",
            "link": "/seller-management",
        })

    if d.get("dq_time_anomaly_orders", 0) > 0 and d.get("n_scored", 0) > 0:
        insights.append({
            "id": "time_anomaly",
            "title": f"检测到 {d['dq_time_anomaly_orders']:,} 笔时间先后异常订单",
            "evidence": "批准至物流交接负时长或签收早于物流交接等",
            "baseline": f"占有评分有效订单 {_pct(d['dq_time_anomaly_orders'], d['n_scored'])}%",
            "scope": f"有评分有效订单 {d['n_scored']:,} 笔",
            "action": "进入数据管理页查看数据质量报告，模型已按方案 B 置缺失并标记",
            "link": "/data-management",
        })
    return insights


BAD_REVIEW_DIMENSIONS = {
    "is_delayed": ("is_delayed", {1: "延迟", 0: "未延迟"}),
    "category": ("category", None),
    "customer_state": ("customer_state", None),
    "item_n": ("item_n", None),
    "seller_count": ("seller_count", None),
    "approve_ship_h_bin": ("approve_ship_hours", "bin"),
}


def bad_review_breakdown(filters: Optional[Dict[str, Any]] = None,
                         dimension: str = "is_delayed", db_path=DEFAULT_DB) -> List[Dict[str, Any]]:
    if dimension not in BAD_REVIEW_DIMENSIONS:
        raise ValueError(f"未知分析维度：{dimension}，可选 {list(BAD_REVIEW_DIMENSIONS)}")
    s = query_orders(filters, scored_only=True, db_path=db_path)
    col, mapping = BAD_REVIEW_DIMENSIONS[dimension]
    if mapping == "bin":
        cut = pd.cut(s[col], bins=APPROVE_SHIP_BINS, labels=APPROVE_SHIP_LABELS, right=False)
        cut = cut.cat.add_categories(["时间缺失"])
        s["dim_label"] = cut.fillna("时间缺失").astype(str)
    else:
        s["dim_label"] = s[col].map(mapping) if mapping else s[col].fillna("未知").astype(str)
    neg_total = int(s["is_negative"].sum())
    g = s.groupby("dim_label", observed=True)["is_negative"].agg(["size", "sum"]).reset_index()
    g = g.sort_values("sum", ascending=False)
    out = []
    for r in g.itertuples(index=False):
        k, n = int(r.sum), int(r.size)
        lo, hi = _ci(k, n)
        out.append({
            "label": str(r.dim_label), "n": n, "bad": k,
            "rate_pct": _pct(k, n), "share_pct": _pct(k, neg_total),
            "ci_lo_pct": lo, "ci_hi_pct": hi,
        })
    return out


def fulfillment_chain(filters: Optional[Dict[str, Any]] = None,
                      order_type: str = "all", db_path=DEFAULT_DB) -> Dict[str, Any]:
    if order_type not in ("all", "normal", "delayed", "negative"):
        raise ValueError("order_type 可选 all / normal / delayed / negative")
    fo = query_orders(filters, db_path=db_path)
    if order_type == "normal":
        fo = fo[fo["is_delayed"] == 0]
    elif order_type == "delayed":
        fo = fo[fo["is_delayed"] == 1]
    elif order_type == "negative":
        fo = fo[fo["is_negative"] == 1]
    stages = [
        {"name": "下单→批准", "col": "purchase_approve_hours", "unit": "小时"},
        {"name": "批准→物流交接", "col": "approve_ship_hours", "unit": "小时"},
        {"name": "物流交接→签收", "col": "ship_deliver_days", "unit": "天"},
        {"name": "下单→签收(总体)", "col": "total_days", "unit": "天"},
    ]
    out = []
    for st in stages:
        v = fo[st["col"]].dropna()
        out.append({
            "stage": st["name"], "unit": st["unit"], "n": int(len(v)),
            "p50": _r2(v.quantile(0.50)) if len(v) else None,
            "p90": _r2(v.quantile(0.90)) if len(v) else None,
            "p95": _r2(v.quantile(0.95)) if len(v) else None,
            "anomaly_count": int((v < 0).sum()),
            "missing_count": int(fo[st["col"]].isna().sum()),
        })
    return {
        "order_type": order_type,
        "n_orders": int(len(fo)),
        "stages": out,
        "note": "各阶段中位数不能直接相加得到总体中位数；负值时长单独计数并从分位数中排除",
    }


def promise_diagnostics(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    s = query_orders(filters, scored_only=True, db_path=db_path)
    s["actual_days"] = np.ceil(s["total_days"]).astype(int)
    cross = []
    for span, cond_span in [("≤15天", s["actual_days"] <= 15), (">15天", s["actual_days"] > 15)]:
        for label, cond_dev in [("未超过承诺", s["delay_days"] <= 0), ("超过承诺", s["delay_days"] > 0)]:
            sub = s[cond_span & cond_dev]
            k, n = int(sub["is_negative"].sum()), len(sub)
            lo, hi = _ci(k, n)
            cross.append({
                "actual_span": span, "promise_status": label,
                "n": n, "bad": k, "rate_pct": _pct(k, n),
                "ci_lo_pct": lo, "ci_hi_pct": hi,
            })

    a_bins = [0, 3, 7, 15, 20, 30, 10 ** 6]
    a_lab = ["0-3天", "4-7天", "8-15天", "16-20天", "21-30天", "30天以上"]
    s["a_bin"] = pd.cut(s["actual_days"], bins=a_bins, labels=a_lab, right=True)
    s["d_bin"] = pd.cut(s["delay_days"], bins=DEVIATION_BINS, labels=DEVIATION_LABELS, right=True)
    heat = []
    for a in a_lab:
        for d in DEVIATION_LABELS:
            sub = s[(s["a_bin"] == a) & (s["d_bin"] == d)]
            k, n = int(sub["is_negative"].sum()), len(sub)
            lo, hi = _ci(k, n)
            heat.append({
                "actual_span": a, "deviation_bin": d, "n": n, "bad": k,
                "rate_pct": _pct(k, n), "ci_lo_pct": lo, "ci_hi_pct": hi,
            })
    lookup = {(r["actual_span"], r["promise_status"]): r for r in cross}
    a, b = lookup[("≤15天", "未超过承诺")], lookup[("≤15天", "超过承诺")]
    n_total, diff = a["n"] + b["n"], None
    if a["rate_pct"] is not None and b["rate_pct"] is not None:
        diff = round(b["rate_pct"] - a["rate_pct"], 2)
    if min(a["n"], b["n"]) < 30 or a["rate_pct"] is None or b["rate_pct"] is None:
        strength, text = "样本不足", "当前筛选范围内 ≤15 天送达的两组样本不足，尚不足以比较承诺偏差对差评率的影响。"
    else:
        strength = "强" if min(a["n"], b["n"]) >= 100 else "弱"
        qualifier = "" if strength == "强" else "（样本偏少，结论仅供参考）"
        text = (
            f"即使商品在 15 天内送达，超过承诺日期的订单差评率仍达到 {b['rate_pct']}%，"
            f"比未超过承诺的订单高 {diff} 个百分点{qualifier}。"
            f"建议同时关注配送速度与时效承诺的准确性。"
        )
    return {
        "cross": cross, "heatmap": heat,
        "n_scored": int(len(s)), "n_negative": int(s["is_negative"].sum()),
        "deviation_bins": {"bins": ["-inf", "-8", "-1", "0", "3", "7", "inf"],
                           "labels": DEVIATION_LABELS, "right": True},
        "business_insight": {
            "text": text, "diff_pp": diff, "n": n_total,
            "n_late": b["n"], "n_ontime": a["n"],
            "strength": strength, "scope": "≤15天实际送达的有评分订单",
        },
        "note": "承诺当日送达对应 delay_days=0；延迟1天对应 delay_days=1，两者严格区分",
    }


TOPICS = ["logistics", "missing_items", "quality", "mismatch", "service", "price"]
TOPIC_LABELS = {
    "logistics": "物流相关", "missing_items": "未收到或缺件", "quality": "商品质量",
    "mismatch": "描述不符", "service": "客服服务", "price": "价格或费用",
}


def topic_diagnostics(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    t = query_review_topics(filters, db_path=db_path)
    neg = t[t["review_score"] <= 2]
    n_late = int((neg["is_delayed"] == 1).sum())
    n_ontime = int((neg["is_delayed"] == 0).sum())
    rows = []
    for topic in TOPICS:
        sub = neg[neg[topic] == 1]
        late = sub[sub["is_delayed"] == 1]
        ontime = sub[sub["is_delayed"] == 0]
        l_rate = _pct(int(late[topic].sum()), n_late)
        o_rate = _pct(int(ontime[topic].sum()), n_ontime)
        rows.append({
            "topic": topic, "label": TOPIC_LABELS[topic], "n": int(len(sub)),
            "hit_rate_pct": _pct(len(sub), len(neg)),
            "delayed_hit_rate_pct": l_rate,
            "ontime_hit_rate_pct": o_rate,
            "diff_pp": round(l_rate - o_rate, 2) if (l_rate is not None and o_rate is not None) else None,
        })
    return {
        "n_negative_texts": int(len(neg)),
        "n_delayed_negative_texts": n_late,
        "n_ontime_negative_texts": n_ontime,
        "topics": rows,
        "note": "主题为多标签关键词命中，百分比之和可超过 100%；命中不等同于用户投诉原因，未经人工校验",
    }


# ---------------------------------------------------------------------------
# P2.0 前端所需新增接口
# ---------------------------------------------------------------------------

def metadata_filters(db_path=DEFAULT_DB) -> Dict[str, Any]:
    """返回全局筛选器可选项与数据时间范围。"""
    con = load_duckdb(db_path)
    try:
        months = [r[0] for r in con.execute(
            "SELECT DISTINCT month FROM fact_orders WHERE month IS NOT NULL ORDER BY month").fetchall()]
        categories = [r[0] for r in con.execute(
            "SELECT DISTINCT category FROM fact_orders WHERE category IS NOT NULL ORDER BY category").fetchall()]
        customer_states = [r[0] for r in con.execute(
            "SELECT DISTINCT customer_state FROM fact_orders WHERE customer_state IS NOT NULL ORDER BY customer_state").fetchall()]
        seller_states = [r[0] for r in con.execute(
            "SELECT DISTINCT seller_state FROM fact_orders WHERE seller_state IS NOT NULL ORDER BY seller_state").fetchall()]
        n_orders, min_m, max_m = con.execute(
            "SELECT count(*), min(month), max(month) FROM fact_orders").fetchone()
        model_version = "1.1.0"
    finally:
        con.close()
    return {
        "months": months, "categories": categories,
        "customer_states": customer_states, "seller_states": seller_states,
        "data_range": {"start_month": min_m, "end_month": max_m},
        "total_orders": int(n_orders), "model_version": model_version,
        "explanation_model_version": "1.0.0",
        "is_historical_replay": True,
    }


def metrics_trends(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    """月度经营趋势：分离「全平台数据覆盖」「当前业务活跃天数」「小样本提示」三个概念。

    数据覆盖完整性只看全平台采集范围与已知截断（与当前筛选无关）；
    当前筛选范围内的活跃天数少，不代表数据缺失，只提示业务活跃度或样本量。
    """
    all_orders = query_orders(None, db_path=db_path)
    if all_orders.empty:
        return {"scope": filters or {}, "rows": [], "note": "当前筛选范围内无订单"}
    all_orders = all_orders.copy()
    all_orders["_purchase_date"] = pd.to_datetime(all_orders["order_purchase_timestamp"], errors="coerce")
    platform_coverage: Dict[str, bool] = {}
    platform_days: Dict[str, tuple] = {}
    for m, g in all_orders.groupby("month", sort=True):
        year, mon = int(m[:4]), int(m[5:7])
        days_in_month = calendar.monthrange(year, mon)[1]
        covered = int(g["_purchase_date"].dt.day.nunique())
        platform_coverage[m] = covered >= math.ceil(days_in_month * 0.9)
        platform_days[m] = (covered, days_in_month)

    fo = query_orders(filters, db_path=db_path)
    if fo.empty:
        return {"scope": filters or {}, "rows": [], "note": "当前筛选范围内无订单"}
    fo = fo.copy()
    fo["_purchase_date"] = pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")
    rows = []
    for m, g in fo.groupby("month", sort=True):
        s = g[g["has_review"] == 1]
        neg = int(s["is_negative"].sum())
        year, mon = int(m[:4]), int(m[5:7])
        days_in_month = calendar.monthrange(year, mon)[1]
        covered = int(g["_purchase_date"].dt.day.nunique())
        span = int((g["_purchase_date"].max() - g["_purchase_date"].min()).days) + 1 if covered > 1 else covered
        full_coverage = platform_coverage.get(m, False)
        low_sample = len(g) < 30 or len(s) < 30
        rows.append({
            "month": m,
            "n_orders": int(len(g)),
            "n_scored": int(len(s)),
            "n_negative": neg,
            "negative_rate_pct": _pct(neg, len(s)),
            "delayed_rate_pct": _pct(int(g["is_delayed"].sum()), len(g)),
            "item_sales_brl": _r2(g["item_price"].sum()),
            "avg_fulfillment_days": _r2(g["total_days"].mean()),
            "avg_order_payment_brl": _r2(g["payment_value"].sum() / max(g["order_id"].nunique(), 1)),
            "covered_days": covered, "days_in_month": days_in_month,
            "date_span_days": span,
            "is_complete_month": full_coverage,
            "coverage_status": "完整覆盖" if full_coverage else "疑似截断",
            "active_days": covered,
            "sample_status": "小样本" if low_sample else "样本充足",
            "is_low_sample": low_sample,
            "completeness_note": None if full_coverage else (
                f"全平台该月仅覆盖 {platform_days[m][0]}/{platform_days[m][1]} 个下单日，疑似数据起止截断"),
        })
    return {
        "scope": filters or {}, "rows": rows,
        "note": "数据覆盖完整性依据全平台采集范围判断，与当前筛选无关；业务活跃天数与小样本提示单独标注，稀疏地区或低销量品类不会被误判为数据缺失",
    }


def daily_curve(filters: Optional[Dict[str, Any]] = None,
                threshold_days: int = 15, db_path=DEFAULT_DB) -> Dict[str, Any]:
    """逐日送达时长的差评率与 Wilson 95% 置信区间。"""
    if threshold_days < 1:
        raise ValueError("threshold_days 必须 ≥ 1")
    s = query_orders(filters, scored_only=True, db_path=db_path).copy()
    s["actual_days"] = np.ceil(s["total_days"]).astype(int)
    series = []
    for d, g in s.groupby("actual_days", sort=True):
        k, n = int(g["is_negative"].sum()), len(g)
        lo, hi = _ci(k, n)
        series.append({
            "actual_days": int(d), "n": n, "bad": k,
            "rate_pct": _pct(k, n), "ci_lo_pct": lo, "ci_hi_pct": hi,
        })
    return {
        "scope": filters or {}, "ref_threshold_days": threshold_days,
        "n_scored": int(len(s)), "series": series,
        "note": "探索性业务分析；15 天为研究阶段的参考分界，非用户可调后即成立的统计拐点",
    }


def threshold_analysis(filters: Optional[Dict[str, Any]] = None,
                       threshold_days: int = 15, db_path=DEFAULT_DB) -> Dict[str, Any]:
    """用户自定义送达天数阈值的两组对比。"""
    if threshold_days < 1:
        raise ValueError("threshold_days 必须 ≥ 1")
    s = query_orders(filters, scored_only=True, db_path=db_path).copy()
    s["actual_days"] = np.ceil(s["total_days"]).astype(int)
    neg = int(s["is_negative"].sum())
    groups = []
    for label, cond in [("阈值以内", s["actual_days"] <= threshold_days),
                        ("超过阈值", s["actual_days"] > threshold_days)]:
        g = s[cond]
        k, n = int(g["is_negative"].sum()), len(g)
        lo, hi = _ci(k, n)
        groups.append({
            "group": label, "n": n, "bad": k,
            "rate_pct": _pct(k, n), "share_pct": _pct(k, neg),
            "ci_lo_pct": lo, "ci_hi_pct": hi,
        })
    diff = (round(groups[1]["rate_pct"] - groups[0]["rate_pct"], 2)
            if groups[0]["rate_pct"] is not None and groups[1]["rate_pct"] is not None else None)
    return {
        "scope": filters or {}, "threshold_days": threshold_days,
        "groups": groups, "diff_pp": diff,
        "note": "用户自行设定的探索性阈值，不构成统计检验验证的真实拐点",
    }


def data_quality(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    """当前筛选范围内的数据质量异常明细计数。"""
    fo = query_orders(filters, db_path=db_path)
    s = fo[fo["has_review"] == 1] if len(fo) else fo
    checks = [
        ("dq_negative_approve_ship", "批准→物流交接负时长"),
        ("dq_approve_before_purchase", "批准早于下单"),
        ("dq_carrier_before_approve", "交接早于批准"),
        ("dq_deliver_before_carrier", "签收早于物流交接"),
        ("dq_deliver_before_purchase", "签收早于下单"),
        ("dq_any_time_anomaly", "任意时间先后异常"),
    ]
    items = [{"code": c, "label": lab, "n": int(s[c].sum()) if len(s) else 0,
              "scope": "有评分有效订单"} for c, lab in checks]
    items.append({
        "code": "missing_approve_ship_hours", "label": "发货处理时长缺失",
        "n": int(fo["approve_ship_hours"].isna().sum()) if len(fo) else 0, "scope": "有效订单",
    })
    items.append({
        "code": "missing_review", "label": "无有效评分",
        "n": int((fo["has_review"] == 0).sum()) if len(fo) else 0, "scope": "有效订单",
    })
    items.append({
        "code": "missing_comment", "label": "有评分但评论文本为空",
        "n": int(((s["has_review"] == 1) & (s["has_comment"] == 0)).sum()) if len(s) else 0,
        "scope": "有评分有效订单",
    })
    items.append({
        "code": "multi_payment", "label": "一单多笔支付记录",
        "n": int((fo["payment_count"] > 1).sum()) if len(fo) else 0, "scope": "有效订单",
    })
    return {
        "scope": filters or {},
        "n_orders": int(len(fo)), "n_scored": int(len(s)),
        "items": items,
        "note": "异常时间记录已在特征工程中按方案 B 置缺失并标记，未直接删单",
    }

