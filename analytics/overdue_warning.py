"""P3.5 / P3.6 签收前逾期订单预警与客服资源分配策略（规则版，不训练新模型）。

严格时间约束：
- 每日固定时点（as_of_date 23:59:59）构建订单快照；
- 已签收订单进入签收后流程，不进入签收前逾期预警；
- 未签收订单只使用快照时点前可见的事件：下单、审批、物流交接、承诺送达日期、商品/地区/卖家属性；
- 禁止将最终签收时间、最终配送总时长、最终延迟天数、未来评价分数与评论输入判断；
- 历史模拟允许用最终签收日期判断某回放时点之前是否已经签收，并明确披露可回放范围；
- 首次评价仅用于「当时是否已评价」的分流与后续验证，不进入预警规则评分。

P3.6 统计口径：
- 观察截止时间统一为 snapshot_ts + 14 天（快照时刻为当日 23:59:59，不再 normalize）；
- 订单级覆盖率分母 = 首次进入候选池后完整 14 天内首次评价为差评的独立订单；
- 分子 = 上述目标订单中在首次评价之前至少获得一次预警联系的独立订单（分子严格包含于分母）；
- 任务级（可观测 / 全量）与订单级分别报告，随机策略执行 100 个固定种子并输出分布统计。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.diagnostics import FILTER_COLUMNS
from analytics.order_lifecycle import LIFECYCLE_TABLE, build_order_lifecycle, review_events_from_dataset
from analytics.prediction_timing import TIMING_TABLE

ROOT = Path(__file__).resolve().parent.parent
# 原始 CSV 仅保留给历史研究复现与正式对账脚本；业务查询统一读取当前活动数据集
RAW_ORDERS = ROOT / "data" / "raw" / "olist_orders_dataset.csv"
RAW_REVIEWS = ROOT / "data" / "raw" / "olist_order_reviews_dataset.csv"
REPORTS = ROOT / "reports"
_AUDIT_CACHE: Optional[Dict[str, Any]] = None
_COMPARISON_CACHE: Dict[str, Dict[str, Any]] = {}
WINDOW_DAYS = 14
RANDOM_SEEDS = list(range(1, 101))
DEFAULT_RANDOM_SEED = 42
STRATEGIES = ["first_contact_priority", "rule_tier_stage", "overdue_days_only",
              "waited_days_only", "random"]
STRATEGY_LABEL = {
    "first_contact_priority": "首次联系优先",
    "rule_tier_stage": "规则等级优先",
    "overdue_days_only": "仅按逾期天数",
    "waited_days_only": "仅按已等待天数",
    "random": "随机处理（实验基准）",
}

TIER_RANK = {"watch": 1, "medium": 2, "high": 3, "urgent": 4}
TIER_LABEL = {
    "watch": "关注（逾期 1–2 天）",
    "medium": "中风险（逾期 3–5 天）",
    "high": "高风险（逾期 6–10 天）",
    "urgent": "紧急（逾期 >10 天）",
}
TIER_ACTION = {
    "watch": "核查订单状态与物流轨迹，暂不主动外呼",
    "medium": "主动通知消费者当前进度并同步新的预计送达时间",
    "high": "优先联系物流承运商与卖家核实异常，主动安抚消费者",
    "urgent": "人工升级处理，协调改派/补发/退款方案并主管跟进",
}


def _where(filters: Optional[Dict[str, Any]], alias: str = "o") -> tuple:
    clauses, params = [], []
    for key, (col, op) in FILTER_COLUMNS.items():
        val = (filters or {}).get(key)
        if val is not None and str(val).strip() != "":
            clauses.append(f'{alias}."{col}" {op} ?')
            params.append(str(val))
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def audit_dataset_order_status(db_path=DEFAULT_DB) -> Dict[str, Any]:
    """业务审计：从当前活动数据集的生命周期订单层统计状态分布与不确定性。"""
    con = load_duckdb(Path(db_path))
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        fo = con.execute("SELECT * FROM fact_orders").df() if "fact_orders" in tables else pd.DataFrame()
        lc = (con.execute(f'SELECT * FROM "{LIFECYCLE_TABLE}"').df()
              if LIFECYCLE_TABLE in tables else fo.copy())
    finally:
        con.close()
    status_counts = lc["order_status"].value_counts().to_dict() if "order_status" in lc.columns else {}
    stages = lc["lifecycle_stage"].value_counts().to_dict() if "lifecycle_stage" in lc.columns else {}
    uncertain = (lc["state_uncertainty"].fillna("") != "").sum() if "state_uncertainty" in lc.columns else 0
    open_n = int(lc["is_open_order"].sum()) if "is_open_order" in lc.columns else 0
    overdue_open = int(lc["is_overdue_open"].sum()) if "is_overdue_open" in lc.columns else 0
    rows = [
        {"审计项": "当前数据集订单总数", "数量": len(lc), "是否可回放": "—", "说明": "来自当前活动数据集"},
        {"审计项": "有效送达订单", "数量": len(fo), "是否可回放": "是",
         "说明": "fact_orders 有效送达口径，用于经营指标与差评诊断"},
        {"审计项": "开放未签收订单", "数量": open_n, "是否可回放": "是",
         "说明": "fact_order_lifecycle 开放订单，可进入逾期预警，不混入有效送达分母"},
        {"审计项": "逾期未签收订单", "数量": overdue_open, "是否可回放": "是",
         "说明": "按评估时点承诺日期计算，进入开放订单监控与逾期预警"},
        {"审计项": "状态不确定或终态订单", "数量": int(uncertain), "是否可回放": "否",
         "说明": "取消、不可履约、状态未知或历史状态矛盾，不进入预警排序"},
    ]
    return {
        "raw_orders": int(len(lc)), "replayable_delivered": int(len(fo)),
        "open_orders": open_n, "overdue_open_orders": overdue_open,
        "status_counts": status_counts, "lifecycle_stages": stages,
        "uncertain_orders": int(uncertain), "rows": rows,
        "data_source": "current_dataset",
        "disclosure": _mode_disclosure("live_operations" if LIFECYCLE_TABLE in tables else "historical_replay"),
    }


def audit_raw_order_status(raw_path: Optional[Path] = None) -> Dict[str, Any]:
    """研究复现审计：读取原始订单 CSV；仅用于历史研究复现与正式对账脚本。"""
    global _AUDIT_CACHE
    if raw_path is None and _AUDIT_CACHE is not None:
        return _AUDIT_CACHE
    p = Path(raw_path or RAW_ORDERS)
    if not p.exists():
        raise FileNotFoundError(f"原始订单表不存在：{p}")
    o = pd.read_csv(p, encoding="utf-8-sig")
    for c in ["order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
              "order_delivered_customer_date", "order_estimated_delivery_date"]:
        o[c] = pd.to_datetime(o[c], errors="coerce")
    status_counts = o["order_status"].value_counts().to_dict()
    valid_delivered = ((o["order_status"] == "delivered") & o["order_purchase_timestamp"].notna()
                       & o["order_delivered_customer_date"].notna()
                       & o["order_estimated_delivery_date"].notna())
    excluded = o[~valid_delivered]
    rows = [
        {"审计项": "原始订单总数", "数量": len(o), "是否可回放": "—", "说明": "olist_orders_dataset.csv 全量"},
        {"审计项": "最终有效送达订单", "数量": int(valid_delivered.sum()), "是否可回放": "是",
         "说明": "状态 delivered 且下单/签收/承诺时间齐全；可回溯任一历史时点是否已签收"},
    ]
    for st, n in sorted(status_counts.items(), key=lambda x: -x[1]):
        if st == "delivered":
            continue
        rows.append({"审计项": f"非 delivered 状态：{st}", "数量": int(n), "是否可回放": "否",
                     "说明": "无法从静态快照恢复该历史时点是否取消/ unavailable/仍在运输，避免误判为逾期未签收"})
    rows.append({"审计项": "非 delivered 但含签收时间", "数量": int(excluded["order_delivered_customer_date"].notna().sum()),
                 "是否可回放": "否", "说明": "状态与签收时间矛盾，按有效送达规则排除"})
    rows.append({"审计项": "审批时间缺失（全量）", "数量": int(o["order_approved_at"].isna().sum()),
                 "是否可回放": "部分", "说明": "快照中按「截至时点未知审批」处理，不事后回填"})
    rows.append({"审计项": "物流交接时间缺失（全量）", "数量": int(o["order_delivered_carrier_date"].isna().sum()),
                 "是否可回放": "部分", "说明": "快照中按「截至时点未交接物流」处理，不事后回填"})
    out = {
        "raw_orders": int(len(o)),
        "replayable_delivered": int(valid_delivered.sum()),
        "excluded_orders": int(len(excluded)),
        "status_counts": status_counts,
        "data_start": str(o["order_purchase_timestamp"].min()),
        "data_end": str(o["order_purchase_timestamp"].max()),
        "rows": rows,
        "disclosure": ("历史逾期快照仅在最终有效送达的 96,470 笔订单上回放；"
                       "取消、unavailable 及最终未送达订单无法恢复历史时点的真实状态，"
                       "因此存在幸存者偏差，预警命中只代表历史识别效率，不能外推为真实干预效果。"),
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(REPORTS / "overdue_raw_audit.csv", index=False, encoding="utf-8-sig")
    if raw_path is None:
        _AUDIT_CACHE = out
    return out


def _filter_frame(df: pd.DataFrame, filters: Optional[Dict[str, Any]]) -> pd.DataFrame:
    for key, (col, op) in FILTER_COLUMNS.items():
        val = (filters or {}).get(key)
        if val is None or str(val).strip() == "":
            continue
        if col not in df.columns:
            continue
        s = df[col].astype(str)
        v = str(val)
        if op == "=":
            df = df[s == v]
        elif op == ">=":
            df = df[s >= v]
        elif op == "<=":
            df = df[s <= v]
        else:
            raise ValueError(f"不支持的筛选操作符：{op}")
    return df


def _demo_events_reviews() -> pd.DataFrame:
    """只读演示基线绑定版本化的原始事件源，不修改演示库、不读取原始 CSV。"""
    from backend.app.core.dataset_builder import DEMO_EVENTS_DB, build_demo_events_db
    if not DEMO_EVENTS_DB.exists():
        build_demo_events_db()
    ev = load_duckdb(DEMO_EVENTS_DB)
    try:
        return ev.execute('SELECT * FROM "order_reviews"').df()
    finally:
        ev.close()


def _resolve_lifecycle_mode(lifecycle_mode: Optional[str], detected: str) -> str:
    if lifecycle_mode is None:
        return detected
    if lifecycle_mode not in ("historical_replay", "live_operations"):
        raise ValueError(f"未知生命周期模式：{lifecycle_mode}")
    return lifecycle_mode


def _mode_disclosure(mode: str) -> str:
    if mode == "live_operations":
        return ("持续经营预警基于当前数据集全生命周期订单层，开放未签收订单可进入逾期预警；"
                "已取消、不可履约及状态不确定订单不参与预警排序，也未混入有效送达与差评分析分母。")
    return ("历史回放预警仅在最终有效送达的订单上回放；取消、unavailable 及最终未送达订单"
            "无法恢复历史时点真实状态，存在幸存者偏差，预警命中只代表历史识别效率。")


def load_base(db_path=DEFAULT_DB, filters: Optional[Dict[str, Any]] = None,
              lifecycle_mode: Optional[str] = None) -> pd.DataFrame:
    """从当前活动数据集统一读取订单、评价与生命周期事实表。

    - demo 只读基线：绑定只读原始事件源，维持历史回放验证口径；
    - sandbox / custom：读取 fact_order_lifecycle，开放未签收订单进入预警；
    - 禁止使用历史演示 CSV 静默补充用户自有数据。
    """
    db_path = Path(db_path)
    con = load_duckdb(db_path)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        fo = con.execute("SELECT * FROM fact_orders").df() if "fact_orders" in tables else pd.DataFrame()
        tm = (con.execute(f"SELECT order_id, first_review_answer_timestamp FROM {TIMING_TABLE}").df()
              if TIMING_TABLE in tables else pd.DataFrame(columns=["order_id", "first_review_answer_timestamp"]))
        if LIFECYCLE_TABLE in tables and "order_reviews" in tables:
            lc = con.execute(f'SELECT * FROM "{LIFECYCLE_TABLE}"').df()
            reviews = con.execute('SELECT * FROM "order_reviews"').df()
            detected, review_source = "live_operations", "current_dataset"
        elif "orders" in tables and "order_reviews" in tables:
            orders = con.execute('SELECT * FROM "orders"').df()
            reviews = con.execute('SELECT * FROM "order_reviews"').df()
            lc = build_order_lifecycle({"orders": orders, "order_reviews": reviews}, fo)
            detected, review_source = "live_operations", "current_dataset"
        elif db_path.resolve() == DEFAULT_DB.resolve():
            reviews = _demo_events_reviews()
            lc = fo.copy()
            detected, review_source = "historical_replay", "demo_readonly_events"
        else:
            raise ValueError(
                "当前数据集缺少 fact_order_lifecycle 与 orders / order_reviews 表，"
                "无法提供逾期预警数据；请重新导入九表或创建演示副本。原始演示 CSV 不会用于静默补充。")
    finally:
        con.close()
    mode = _resolve_lifecycle_mode(lifecycle_mode, detected)
    if mode == "historical_replay":
        if "replayable_delivered" in lc.columns:
            lc = lc[lc["replayable_delivered"] == 1].copy()
        elif not fo.empty:
            lc = lc[lc["order_id"].isin(fo["order_id"])].copy()
    elif "state_uncertainty" in lc.columns:
        lc = lc[lc["state_uncertainty"].fillna("") == ""].copy()
    lc = _filter_frame(lc, filters)
    ev = review_events_from_dataset(reviews).rename(columns={
        "first_review_at": "first_review_ts", "first_negative_at": "first_negative_ts"})
    d = lc.drop(columns=[c for c in ["first_review_ts", "first_review_score", "first_negative_ts"]
                         if c in lc.columns])
    d = d.merge(tm, on="order_id", how="left")
    d = d.merge(ev[["order_id", "first_review_ts", "first_review_score", "first_negative_ts"]],
                on="order_id", how="left")
    for c in ["order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
              "order_delivered_customer_date"]:
        d[c] = pd.to_datetime(d[c], errors="coerce")
    d["promised_date"] = pd.to_datetime(d["order_estimated_delivery_date"], errors="coerce")
    d["first_review_ts"] = pd.to_datetime(d["first_review_ts"], errors="coerce")
    d["first_negative_ts"] = pd.to_datetime(d["first_negative_ts"], errors="coerce")
    d.attrs["lifecycle_mode"] = mode
    d.attrs["review_source"] = review_source
    d.attrs["open_orders"] = int(d["is_open_order"].sum()) if "is_open_order" in d.columns else 0
    return d


def _tier(overdue: int) -> str:
    if overdue >= 11:
        return "urgent"
    if overdue >= 6:
        return "high"
    if overdue >= 3:
        return "medium"
    return "watch"


def _snapshot_from_base(base: pd.DataFrame, as_of_date: str) -> pd.DataFrame:
    """按指定日期 23:59:59 构建无未来泄漏的订单快照。"""
    snap_ts = pd.Timestamp(as_of_date) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    snap_day = snap_ts.normalize()
    d = base[base["order_purchase_timestamp"].notna() & (base["order_purchase_timestamp"] <= snap_ts)].copy()

    signed = (d["order_delivered_customer_date"].notna() & (d["order_delivered_customer_date"] <= snap_ts))
    d["is_signed_at_snapshot"] = signed.astype(int)
    d["visible_approved_ts"] = d["order_approved_at"].where(d["order_approved_at"] <= snap_ts)
    d["visible_carrier_ts"] = d["order_delivered_carrier_date"].where(d["order_delivered_carrier_date"] <= snap_ts)
    d["waited_days"] = (snap_day - d["order_purchase_timestamp"].dt.normalize()).dt.days.clip(lower=0)
    d["overdue_days"] = np.where(
        signed | d["promised_date"].isna(), 0,
        (snap_day - d["promised_date"].dt.normalize()).dt.days.clip(lower=0)).astype(int)
    d["carrier_handed_off"] = d["visible_carrier_ts"].notna().astype(int)
    d["approved_visible"] = d["visible_approved_ts"].notna().astype(int)

    review_visible = d["first_review_ts"].notna() & (d["first_review_ts"] <= snap_ts)
    d["review_visible"] = review_visible.astype(int)
    d["visible_review_score"] = np.where(review_visible, d["first_review_score"], np.nan)
    d["review_status_at_snapshot"] = np.where(
        ~review_visible, "unreviewed",
        np.where(d["visible_review_score"] <= 2, "negative", "other_review"))
    d["alert_status"] = np.where(
        signed == 1, "delivered",
        np.where(d["overdue_days"] <= 0, "not_overdue",
                 np.where(d["review_status_at_snapshot"] == "negative", "overdue_negative",
                          np.where(d["review_status_at_snapshot"] == "other_review",
                                   "overdue_other_review", "overdue_unreviewed"))))
    d["risk_tier"] = ["" if st != "overdue_unreviewed" else _tier(int(od))
                      for st, od in zip(d["alert_status"], d["overdue_days"])]
    d["tier_rank"] = d["risk_tier"].map(TIER_RANK).fillna(0).astype(int)
    stage_penalty = np.where(d["carrier_handed_off"] == 0, 15, 0) + np.where(
        (d["visible_approved_ts"].isna()) | (
            (d["visible_carrier_ts"] - d["visible_approved_ts"]).dt.total_seconds() / 3600 > 72), 6, 0)
    d["rule_priority"] = (d["tier_rank"] * 1000 + d["overdue_days"] * 10
                          + stage_penalty + np.where(d["seller_count"] >= 2, 3, 0)
                          + np.where(d["item_n"] >= 3, 2, 0))
    d["snapshot_ts"] = snap_ts
    d["snapshot_date"] = as_of_date
    return d


def _attr_int(value: Any) -> Optional[int]:
    """订单属性缺失时返回 None，不静默假定为 1 件 / 1 个卖家。"""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _trigger_reasons(r: pd.Series) -> List[str]:
    out = [f"截至 {r['snapshot_date']} 尚未签收，已超承诺送达日期 {int(r['overdue_days'])} 天"]
    if r["risk_tier"] in TIER_LABEL:
        out.append(f"触发等级：{TIER_LABEL[r['risk_tier']]}")
    if r["carrier_handed_off"] == 0:
        out.append("截至快照时点尚未交接物流（履约阶段滞后）")
    if r["approved_visible"] == 0:
        out.append("截至快照时点审批信息未知")
    else:
        hrs = (r["visible_carrier_ts"] - r["visible_approved_ts"]).total_seconds() / 3600
        if pd.isna(hrs):
            out.append("已审批但尚未交接物流，需核实商家备货")
        elif hrs > 72:
            out.append(f"审批至物流交接耗时 {hrs:.0f} 小时，超过 72 小时")
    seller_count = _attr_int(r.get("seller_count"))
    item_n = _attr_int(r.get("item_n"))
    if seller_count is not None and seller_count >= 2:
        out.append(f"跨卖家订单（{seller_count} 个卖家），需分别核查")
    if item_n is not None and item_n >= 3:
        out.append(f"多件商品（{item_n} 件），存在缺件风险")
    if seller_count is None or item_n is None:
        out.append("商品明细尚未到达，件数与卖家数未知，需人工核实")
    out.append("截至快照时点尚未提交评价，进入主动干预排序")
    return out


def _visible_timeline(r: pd.Series) -> List[Dict[str, str]]:
    snap = r["snapshot_ts"]
    events = [
        ("下单", r["order_purchase_timestamp"]),
        ("审批通过", r["visible_approved_ts"]),
        ("交接物流", r["visible_carrier_ts"]),
        ("承诺送达日期", r["promised_date"]),
    ]
    out = []
    for name, ts in events:
        if pd.notna(ts) and ts <= snap:
            out.append({"事件": name, "时间": pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M:%S")[:10] if name == "承诺送达日期"
                        else pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M:%S"), "状态": "已发生"})
    out.append({"事件": "快照扫描时点", "时间": snap.strftime("%Y-%m-%d %H:%M:%S"),
                "状态": "尚未签收" if r["is_signed_at_snapshot"] == 0 else "已签收"})
    return out


def overdue_dates(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> Dict[str, Any]:
    base = load_base(db_path, filters)
    if base.empty:
        return {"dates": [], "n_dates": 0, "snapshot_time": "23:59:59",
                "date_basis": "每日 23:59:59 订单快照", "data_status": "empty"}
    days = (base["promised_date"].dt.normalize() + pd.Timedelta(days=1)).dropna()
    if base.attrs.get("lifecycle_mode") == "live_operations":
        lo = base["order_purchase_timestamp"].min().normalize()
        hi = base["order_purchase_timestamp"].max().normalize()
    else:
        lo = max(base["order_purchase_timestamp"].min().normalize(), pd.Timestamp("2018-01-01"))
        hi = min(base["order_purchase_timestamp"].max().normalize(), pd.Timestamp("2018-10-17"))
    all_days = pd.date_range(lo, hi, freq="D") if lo <= hi else pd.DatetimeIndex([])
    return {"dates": [x.strftime("%Y-%m-%d") for x in all_days], "n_dates": len(all_days),
            "snapshot_time": "23:59:59", "date_basis": "每日 23:59:59 订单快照"}


def _daily_candidates(base: pd.DataFrame, dates: List[str]) -> Dict[str, pd.DataFrame]:
    """一次构建每日待预警候选池，供多策略同池回放复用。"""
    if base.empty or not dates:
        return {}
    lo, hi = pd.Timestamp(min(dates)), pd.Timestamp(max(dates)) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    mask = (base["promised_date"].notna() & (base["promised_date"].dt.normalize() <= hi.normalize())
            & (base["order_purchase_timestamp"] <= hi)
            & (base["order_delivered_customer_date"].isna() | (base["order_delivered_customer_date"] >= lo)))
    sub = base[mask].copy()
    if sub.empty:
        return {ds: pd.DataFrame() for ds in dates}
    out: Dict[str, pd.DataFrame] = {}
    for ds in dates:
        snap = _snapshot_from_base(sub, ds)
        out[ds] = snap[snap["alert_status"] == "overdue_unreviewed"].copy()
    return out


def _sort_key(cand: pd.DataFrame, strategy: str, rng: np.random.Generator) -> pd.DataFrame:
    if strategy == "random":
        return cand.assign(_sc=rng.random(len(cand))).sort_values(["_sc", "order_id"],
                                                                 ascending=[True, True], kind="mergesort")
    if strategy == "overdue_days_only":
        return cand.sort_values(["overdue_days", "order_id"], ascending=[False, True], kind="mergesort")
    if strategy == "waited_days_only":
        return cand.sort_values(["waited_days", "order_id"], ascending=[False, True], kind="mergesort")
    if strategy == "first_contact_priority":
        return cand.sort_values(["_ever_contacted", "rule_priority", "order_id"],
                                ascending=[True, False, True], kind="mergesort")
    if strategy == "rule_tier_stage":
        return cand.sort_values(["rule_priority", "order_id"], ascending=[False, True], kind="mergesort")
    raise ValueError(f"未知策略：{strategy}")


def _prepare_replay_days(daily: Dict[str, pd.DataFrame]) -> Dict[str, Dict[str, Any]]:
    """将每日候选表转为轻量数组，供 100 种子回放复用（避免反复 pandas 开销）。"""
    out: Dict[str, Dict[str, Any]] = {}
    cols = ["order_id", "rule_priority", "overdue_days", "waited_days", "tier_rank",
            "risk_tier", "first_review_ts", "first_review_score", "snapshot_ts"]
    for ds, df in daily.items():
        if df is None or df.empty:
            continue
        sub = df[cols]
        out[ds] = {
            "oids": sub["order_id"].tolist(),
            "priority": sub["rule_priority"].to_numpy(dtype=float),
            "overdue": sub["overdue_days"].to_numpy(dtype=float),
            "waited": sub["waited_days"].to_numpy(dtype=float),
            "rank": sub["tier_rank"].to_numpy(dtype=int),
            "tier": sub["risk_tier"].tolist(),
            "fr": sub["first_review_ts"].tolist(),
            "score": sub["first_review_score"].to_numpy(dtype=float),
            "snap_ts": sub["snapshot_ts"].iloc[0],
        }
    return out


def _contact_replay_fast(prepared: Dict[str, Dict[str, Any]], dates: List[str],
                         capacity: int, cooldown_days: int, strategy: str,
                         seed: int, escalation_override: bool, collect_rows: bool = True) -> Dict[str, Any]:
    """纯 Python/NumPy 逐日回放，供多策略与 100 随机种子高速复用。"""
    last_day: Dict[str, int] = {}
    last_rank: Dict[str, int] = {}
    contact_dates: Dict[str, List[str]] = {}
    tasks: List[Dict[str, Any]] = []
    suppressed = 0
    daily_urgent_pending: List[int] = []
    rng = np.random.default_rng(seed)
    for day_idx, ds in enumerate(dates):
        rec = prepared.get(ds)
        if rec is None:
            continue
        oids = rec["oids"]
        n = len(oids)
        priority, overdue, waited, rank = rec["priority"], rec["overdue"], rec["waited"], rec["rank"]
        tier, fr, score = rec["tier"], rec["fr"], rec["score"]
        snap_ts = rec["snap_ts"]
        deadline = snap_ts + pd.Timedelta(days=WINDOW_DAYS)
        allowed = []
        for i in range(n):
            oid = oids[i]
            pd_day = last_day.get(oid)
            if pd_day is not None and (day_idx - pd_day) < cooldown_days and (
                    (not escalation_override) or rank[i] <= last_rank[oid]):
                suppressed += 1
                continue
            allowed.append(i)
        daily_urgent_pending.append(sum(1 for i in range(n) if rank[i] == 4 and oids[i] not in contact_dates))
        if not allowed:
            continue
        if strategy == "random":
            keys = rng.random(len(allowed))
            order = np.argsort(keys, kind="mergesort").tolist()
            picked = [allowed[j] for j in order[:capacity]]
        elif strategy == "overdue_days_only":
            picked = sorted(allowed, key=lambda i: (-overdue[i], oids[i]))[:capacity]
        elif strategy == "waited_days_only":
            picked = sorted(allowed, key=lambda i: (-waited[i], oids[i]))[:capacity]
        elif strategy == "first_contact_priority":
            picked = sorted(allowed, key=lambda i: (oid_seen(oids[i], contact_dates), -priority[i], oids[i]))[:capacity]
        elif strategy == "rule_tier_stage":
            picked = sorted(allowed, key=lambda i: (-priority[i], oids[i]))[:capacity]
        else:
            raise ValueError(f"未知策略：{strategy}")
        for i in picked:
            oid = oids[i]
            r_ts = fr[i]
            observed = int(pd.notna(r_ts) and r_ts <= deadline)
            negative = int(observed and score[i] <= 2)
            is_first = oid not in contact_dates
            last_day[oid] = day_idx
            last_rank[oid] = int(rank[i])
            contact_dates.setdefault(oid, []).append(ds)
            if collect_rows:
                tasks.append({
                    "order_id": oid, "contact_date": ds, "contact_ts": snap_ts,
                    "risk_tier": tier[i], "tier_rank": int(rank[i]),
                    "overdue_days": int(overdue[i]), "strategy": strategy,
                    "is_first_contact": int(is_first), "contact_count": len(contact_dates[oid]),
                    "prev_contact_date": contact_dates[oid][-2] if len(contact_dates[oid]) > 1 else None,
                    "label_observed": observed, "first_review_ts": r_ts,
                    "first_review_negative": negative, "cooldown_days": cooldown_days,
                })
    last_contact = {oid: (pd.Timestamp(dates[d]), last_rank[oid]) for oid, d in last_day.items()}
    out: Dict[str, Any] = {"tasks": tasks, "n_suppressed_repeat": suppressed,
                           "n_unique_contacted": len(contact_dates),
                           "daily_urgent_pending": daily_urgent_pending}
    return out


def oid_seen(oid: str, contact_dates: Dict[str, List[str]]) -> int:
    return 0 if oid not in contact_dates else 1


def _contact_replay(base: pd.DataFrame, dates: List[str], capacity: int,
                    cooldown_days: int, strategy: str = "rule_tier_stage",
                    seed: int = DEFAULT_RANDOM_SEED, collect_rows: bool = True,
                    daily_candidates: Optional[Dict[str, pd.DataFrame]] = None,
                    escalation_override: bool = True,
                    return_state: bool = False,
                    prepared_days: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """逐日模拟处理记录与冷却期 / 重复联系控制；跨日维护联系状态。

    单日页面名单与批量回放共用本函数，保证 `first_contact_priority` 与首次/重复标识口径一致。
    """
    if prepared_days is not None:
        fast = _contact_replay_fast(prepared_days, dates, capacity, cooldown_days,
                                    strategy, seed, escalation_override, collect_rows)
        if return_state:
            # 仅在单日页面历史状态构造时需要，普通回放不要求
            raise ValueError("prepared_days 不支持 return_state")
        return fast
    last_contact_day: Dict[str, pd.Timestamp] = {}
    last_contact_rank: Dict[str, int] = {}
    contact_dates: Dict[str, List[str]] = {}
    tasks: List[Dict[str, Any]] = []
    suppressed = 0
    rng = np.random.default_rng(seed)
    for ds in dates:
        cand = (daily_candidates[ds] if daily_candidates is not None
                else _snapshot_from_base(base, ds).query("alert_status == 'overdue_unreviewed'"))
        if cand is None or cand.empty:
            continue
        snap_ts = cand["snapshot_ts"].iloc[0]
        snap_day = snap_ts.normalize()
        deadline = snap_ts + pd.Timedelta(days=WINDOW_DAYS)
        # 同一订单每日最多出现一次，冷却判定可用 pandas 向量化映射一次完成
        prev_day = pd.to_datetime(cand["order_id"].map(last_contact_day), errors="coerce")
        prev_rank = cand["order_id"].map(last_contact_rank).fillna(-1).astype(int)
        gap = (snap_day - prev_day).dt.days
        blocked = (prev_day.notna() & (gap < cooldown_days)
                   & ((not escalation_override) | (cand["tier_rank"] <= prev_rank)))
        if blocked.any():
            suppressed += int(blocked.sum())
        allowed = cand.loc[~blocked].copy()
        if allowed.empty:
            continue
        allowed["_ever_contacted"] = allowed["order_id"].isin(contact_dates).astype(int)
        allowed = _sort_key(allowed, strategy, rng).head(capacity)
        for r in allowed.itertuples(index=False):
            oid = r.order_id
            cur_rank = int(r.tier_rank)
            fr = r.first_review_ts
            observed = int(pd.notna(fr) and fr <= deadline)
            negative = int(observed and r.first_review_score <= 2)
            is_first = oid not in contact_dates
            last_contact_day[oid] = snap_day
            last_contact_rank[oid] = cur_rank
            contact_dates.setdefault(oid, []).append(ds)
            if collect_rows:
                tasks.append({
                    "order_id": oid, "contact_date": ds, "contact_ts": snap_ts,
                    "risk_tier": r.risk_tier, "tier_rank": cur_rank,
                    "overdue_days": int(r.overdue_days), "strategy": strategy,
                    "is_first_contact": int(is_first), "contact_count": len(contact_dates[oid]),
                    "prev_contact_date": contact_dates[oid][-2] if len(contact_dates[oid]) > 1 else None,
                    "label_observed": observed, "first_review_ts": fr,
                    "first_review_negative": negative, "cooldown_days": cooldown_days,
                })
    last_contact = {oid: (day, last_contact_rank[oid]) for oid, day in last_contact_day.items()}
    out: Dict[str, Any] = {"tasks": tasks, "n_suppressed_repeat": suppressed,
                           "n_unique_contacted": len(contact_dates)}
    if return_state:
        out.update({"last_contact": last_contact, "contact_dates": contact_dates})
    return out


def _target_negative_orders(base: pd.DataFrame, daily: Dict[str, pd.DataFrame]) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """统一覆盖率分母：首次进入候选池后完整 14 天内首次评价为差评的独立订单。"""
    first_cand: Dict[str, pd.Timestamp] = {}
    for ds, df in daily.items():
        if df.empty:
            continue
        day = pd.Timestamp(ds)
        for oid in df["order_id"].tolist():
            if oid not in first_cand:
                first_cand[oid] = day
    if not first_cand:
        empty = pd.DataFrame(columns=["order_id", "first_cand_date", "first_cand_snap_ts",
                                      "first_review_ts", "deadline"])
        return empty, empty
    meta = pd.DataFrame([{"order_id": k, "first_cand_date": v,
                          "first_cand_snap_ts": v + pd.Timedelta(hours=23, minutes=59, seconds=59)}
                         for k, v in first_cand.items()])
    cand = meta.merge(base[["order_id", "first_review_ts", "first_review_score"]], on="order_id", how="inner")
    cand["deadline"] = cand["first_cand_snap_ts"] + pd.Timedelta(days=WINDOW_DAYS)
    target = cand[cand["first_review_ts"].notna() & (cand["first_review_score"] <= 2)
                  & (cand["first_review_ts"] <= cand["deadline"])].copy()
    return cand, target


def _contact_replay_with_state(base: pd.DataFrame, dates: List[str], capacity: int,
                               cooldown_days: int, strategy: str = "rule_tier_stage",
                               escalation_override: bool = True,
                               daily_candidates: Optional[Dict[str, pd.DataFrame]] = None) -> Dict[str, Any]:
    rep = _contact_replay(base, dates, capacity, cooldown_days, strategy=strategy,
                          daily_candidates=daily_candidates,
                          escalation_override=escalation_override, return_state=True)
    return {"last_contact": rep["last_contact"], "contact_dates": rep["contact_dates"],
            "n_suppressed_repeat": rep["n_suppressed_repeat"]}


def overdue_alert(as_of_date: str, capacity: int = 50, cooldown_days: int = 7,
                  filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB,
                  lookback_days: int = 30, strategy: str = "first_contact_priority",
                  escalation_override: bool = True, seed: int = DEFAULT_RANDOM_SEED) -> Dict[str, Any]:
    """生成指定日期的逾期预警名单、售后升级名单、触发原因与模拟处理记录。"""
    if capacity < 1:
        raise ValueError("capacity 必须 ≥ 1")
    if cooldown_days < 0 or cooldown_days > 30:
        raise ValueError("cooldown_days 必须在 0–30 之间")
    if strategy not in STRATEGIES:
        raise ValueError(f"未知资源分配策略：{strategy}")
    try:
        pd.Timestamp(as_of_date)
    except Exception as e:
        raise ValueError(f"as_of_date 不是合法日期：{as_of_date}") from e
    base = load_base(db_path, filters)
    snap = _snapshot_from_base(base, as_of_date)
    lookback_start = (pd.Timestamp(as_of_date) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    history_dates = [d.strftime("%Y-%m-%d") for d in pd.date_range(
        lookback_start, (pd.Timestamp(as_of_date) - pd.Timedelta(days=1)).strftime("%Y-%m-%d"), freq="D")]
    hist_daily = _daily_candidates(base, history_dates)
    state = _contact_replay_with_state(base, history_dates, capacity, cooldown_days,
                                       strategy=strategy, escalation_override=escalation_override,
                                       daily_candidates=hist_daily)
    last_contact, contact_dates = state["last_contact"], state["contact_dates"]
    snap_ts = pd.Timestamp(as_of_date) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    cand = snap[snap["alert_status"] == "overdue_unreviewed"].copy()
    if not cand.empty:
        cand["_ever_contacted"] = cand["order_id"].isin(contact_dates).astype(int)
        cand = _sort_key(cand, strategy, np.random.default_rng(seed))
    cand_indexed = cand.set_index("order_id") if not cand.empty else pd.DataFrame()
    alerts, suppressed, contact_log = [], 0, []
    for r in cand.itertuples(index=False):
        if len(alerts) >= capacity:
            break
        oid = r.order_id
        cur_rank = int(r.tier_rank)
        prev = last_contact.get(oid)
        if prev is not None:
            prev_day, prev_rank = prev
            if (snap_ts.normalize() - prev_day).days < cooldown_days and (
                    (not escalation_override) or cur_rank <= prev_rank):
                suppressed += 1
                continue
        is_first = oid not in contact_dates
        # 以 Series 复用触发原因与可见时间线生成逻辑
        rs = cand_indexed.loc[oid]
        alerts.append({
            "priority": len(alerts) + 1, "order_id": oid,
            "risk_tier": r.risk_tier, "tier_label": TIER_LABEL[r.risk_tier],
            "overdue_days": int(r.overdue_days), "waited_days": int(r.waited_days),
            "carrier_handed_off": int(r.carrier_handed_off),
            "seller_count": _attr_int(r.seller_count), "item_n": _attr_int(r.item_n),
            "category": r.category, "customer_state": r.customer_state,
            "seller_state": r.seller_state, "suggested_action": TIER_ACTION[r.risk_tier],
            "is_first_contact": int(is_first),
            "last_simulated_contact_date": contact_dates[oid][-1] if oid in contact_dates else None,
            "simulated_contact_count": len(contact_dates.get(oid, [])),
            "trigger_reasons": _trigger_reasons(rs), "visible_timeline": _visible_timeline(rs),
        })
        contact_log.append({"order_id": oid, "contact_date": as_of_date, "risk_tier": r.risk_tier,
                            "is_first_contact": int(is_first),
                            "action": TIER_ACTION[r.risk_tier], "simulated": True})
    after = snap[snap["alert_status"] == "overdue_negative"].copy()
    after = after.sort_values(["overdue_days", "order_id"], ascending=[False, True])
    after_rows = [{
        "order_id": r["order_id"], "overdue_days": int(r["overdue_days"]),
        "visible_review_score": int(r["visible_review_score"]),
        "category": r["category"], "action": "售后升级处理（未签收已差评）",
        "visible_timeline": _visible_timeline(r),
    } for _, r in after.iterrows()]
    tier_counts = {k: int((snap["risk_tier"] == k).sum()) for k in TIER_RANK}
    urgent_pending = int((snap["risk_tier"] == "urgent").sum()
                         - sum(1 for a in alerts if a["risk_tier"] == "urgent"))
    return {
        "as_of_date": as_of_date, "snapshot_time": "23:59:59", "scope": filters or {},
        "capacity": capacity, "cooldown_days": cooldown_days, "lookback_days": lookback_days,
        "strategy": strategy, "strategy_label": STRATEGY_LABEL[strategy],
        "escalation_override": escalation_override,
        "date_basis": "每日 23:59:59 订单快照；已签收订单进入签收后流程",
        "allowed_variables": "下单/等待/承诺/逾期天数、已知审批与物流交接、商品金额件数重量、品类、买家州、卖家州、卖家数",
        "forbidden_variables": "实际最终签收时间、最终配送总时长、最终延迟天数、未来评价分数与评论",
        "kpi": {
            "n_unsigned": int((snap["is_signed_at_snapshot"] == 0).sum()),
            "n_overdue": int((snap["overdue_days"] > 0).sum()),
            "n_overdue_negative": int(len(after_rows)),
            "n_overdue_other_review": int((snap["alert_status"] == "overdue_other_review").sum()),
            "n_overdue_unreviewed": int(len(cand)),
            "n_alerted": len(alerts), "n_suppressed_repeat": suppressed,
            "n_first_contact": sum(a["is_first_contact"] for a in alerts),
            "n_repeat_contact": sum(1 - a["is_first_contact"] for a in alerts),
            "n_urgent_pending": max(urgent_pending, 0),
            "first_contact_share_pct": round(sum(a["is_first_contact"] for a in alerts) / len(alerts) * 100, 2) if alerts else None,
            "tier_counts": tier_counts,
        },
        "alert_list": alerts, "after_sales_list": after_rows,
        "contact_log": contact_log,
        "replay_scope_note": _mode_disclosure(base.attrs.get("lifecycle_mode", "historical_replay")),
        "lifecycle_mode": base.attrs.get("lifecycle_mode", "historical_replay"),
        "data_source": base.attrs.get("review_source", "current_dataset"),
        "open_orders_in_scope": base.attrs.get("open_orders", 0),
        "note": "风险等级回答订单有多严重，资源分配策略回答今日有限名额优先分给谁；模拟处理记录与冷却期仅用于历史回放，不代表真实外呼或真实干预效果",
    }


def overdue_risk_by_day(max_days: int = 30, db_path=DEFAULT_DB) -> Dict[str, Any]:
    """逐日风险集发生率（当日开始时口径）与每日结束时的未签收存量。"""
    base = load_base(db_path)
    end_data = max(base["first_review_ts"].max(), base["order_delivered_customer_date"].max())
    rows = []
    for d in range(1, max_days + 1):
        # 按承诺日期 + d 天构造每个逾期日的 23:59:59 与当日开始（前一日 23:59:59）
        day_shift = pd.Timedelta(days=d)
        day_end = base["promised_date"].dt.normalize() + day_shift + pd.Timedelta(hours=23, minutes=59, seconds=59)
        day_start = day_end - pd.Timedelta(days=1)
        valid = base["promised_date"].notna() & base["order_purchase_timestamp"].notna() & (base["order_purchase_timestamp"] <= day_start)
        # 当日开始时的风险集：已下单、已逾期、仍未签收且尚未发生首次差评
        risk_start = (valid & (base["order_delivered_customer_date"].isna() | (base["order_delivered_customer_date"] > day_start))
                      & (base["first_negative_ts"].isna() | (base["first_negative_ts"] > day_start)))
        n_risk = int(risk_start.sum())
        neg_on_day = base["first_negative_ts"].notna() & (base["first_negative_ts"] > day_start) & (base["first_negative_ts"] <= day_end) & risk_start
        at_risk_end = valid & (base["order_delivered_customer_date"].isna() | (base["order_delivered_customer_date"] > day_end))
        n_den = int(at_risk_end.sum())
        neg_cum = base["first_negative_ts"].notna() & (base["first_negative_ts"] <= day_end) & at_risk_end
        rows.append({
            "overdue_day": d, "n_risk_set_start_of_day": n_risk,
            "n_first_negative_on_day": int(neg_on_day.sum()),
            "first_negative_rate_pct": round(neg_on_day.sum() / n_risk * 100, 3) if n_risk else None,
            "n_at_risk_unsigned": n_den,
            "n_negative_cumulative": int(neg_cum.sum()),
            "cumulative_negative_rate_pct": round(neg_cum.sum() / n_den * 100, 2) if n_den else None,
        })
    neg = base[base["first_negative_ts"].notna()].copy()
    neg["negative_overdue_days"] = (neg["first_negative_ts"].dt.normalize() - neg["promised_date"].dt.normalize()).dt.days
    neg_before_delivery = (neg["first_negative_ts"] <= neg["order_delivered_customer_date"]).sum()
    summary = {
        "n_first_negative_orders": int(len(neg)),
        "n_negative_before_delivery": int(neg_before_delivery),
        "share_negative_before_delivery_pct": round(neg_before_delivery / len(neg) * 100, 2) if len(neg) else None,
        "median_negative_overdue_days": round(float(neg["negative_overdue_days"].median()), 1) if len(neg) else None,
        "p75_negative_overdue_days": round(float(neg["negative_overdue_days"].quantile(0.75)), 1) if len(neg) else None,
        "data_end": str(end_data),
        "denominator_definition": "分母 = 当日开始时仍未签收、未发生首次差评且已逾期的风险集；另保留每日结束时未签收存量 n_at_risk_unsigned",
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(REPORTS / "overdue_risk_by_day.csv", index=False, encoding="utf-8-sig")
    return {"rows": rows, "summary": summary}


def _empty_comparison_row(strat: str, n_suppressed: int = 0) -> Dict[str, Any]:
    return {
        "strategy": strat, "strategy_label": STRATEGY_LABEL[strat],
        "n_tasks": 0, "n_unique_orders": 0, "n_suppressed_repeat": n_suppressed,
        "task_observed": 0, "task_negative_hits": 0, "n_unobserved_tasks": 0,
        "task_observability_rate_pct": None, "task_precision_pct": None,
        "task_hit_rate_pct": None, "task_lift": None,
        "n_first_contact_tasks": 0, "n_repeat_tasks": 0, "first_contact_task_share_pct": None,
        "avg_contacts_per_order": None, "n_target_negative_orders": 0,
        "order_coverage_n": 0, "order_coverage_denominator": 0, "order_coverage_pct": None,
        "n_urgent_pending": 0, "urgent_pending_mean": None, "urgent_first_contact_wait_days": None,
        "capacity_utilization_pct": None,
    }


def _stats_from_runs(rows: List[Dict[str, Any]], keys: Iterable[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in keys:
        vals = [r[key] for r in rows if r.get(key) is not None]
        if not vals:
            out[key] = {"mean": None, "std": None, "min": None, "max": None, "p2_5": None, "p97_5": None}
            continue
        arr = np.asarray(vals, dtype=float)
        out[key] = {
            "mean": round(float(arr.mean()), 4),
            "std": round(float(arr.std(ddof=1)), 4) if len(arr) > 1 else 0.0,
            "min": round(float(arr.min()), 4), "max": round(float(arr.max()), 4),
            "p2_5": round(float(np.quantile(arr, 0.025)), 4),
            "p97_5": round(float(np.quantile(arr, 0.975)), 4),
        }
    return out


def _summarize_replay(tasks: List[Dict[str, Any]], target: pd.DataFrame,
                      first_cand: pd.DataFrame, daily: Dict[str, pd.DataFrame],
                      capacity: int, cooldown_days: int, escalation_override: bool,
                      strategy: str, n_suppressed: int,
                      urgent_ids: Optional[set] = None,
                      first_cand_date_map: Optional[Dict[str, pd.Timestamp]] = None,
                      target_rows: Optional[List[Tuple[str, pd.Timestamp]]] = None,
                      daily_urgent_pending: Optional[List[int]] = None) -> Dict[str, Any]:
    """纯 Python 汇总单次回放，避免 100 种子回放时重复构造 DataFrame。"""
    row = _empty_comparison_row(strategy, n_suppressed)
    if not tasks:
        return row
    n_tasks = len(tasks)
    obs = [t for t in tasks if t["label_observed"] == 1]
    hits = sum(int(t["first_review_negative"]) for t in obs)
    precision = hits / len(obs) if obs else None
    first_contact_ts: Dict[str, pd.Timestamp] = {}
    first_contact_date: Dict[str, str] = {}
    contacted: set = set()
    n_first = 0
    for t in tasks:
        oid = t["order_id"]
        contacted.add(oid)
        n_first += int(t["is_first_contact"])
        if oid not in first_contact_ts:
            first_contact_ts[oid] = t["contact_ts"]
            first_contact_date[oid] = t["contact_date"]
    n_unique = len(contacted)
    row["n_tasks"] = n_tasks
    row["n_unique_orders"] = n_unique
    row["task_observed"] = len(obs)
    row["task_negative_hits"] = hits
    row["n_unobserved_tasks"] = n_tasks - len(obs)
    row["task_observability_rate_pct"] = round(len(obs) / n_tasks * 100, 2)
    row["task_precision_pct"] = round(precision * 100, 2) if precision is not None else None
    row["task_hit_rate_pct"] = round(hits / n_tasks * 100, 2)
    row["n_first_contact_tasks"] = n_first
    row["n_repeat_tasks"] = n_tasks - n_first
    row["first_contact_task_share_pct"] = round(n_first / n_tasks * 100, 2)
    row["avg_contacts_per_order"] = round(n_tasks / n_unique, 3)
    row["n_target_negative_orders"] = int(len(target))
    row["order_coverage_denominator"] = int(len(target))
    if target_rows is None:
        target_rows = list(zip(target["order_id"].tolist(), target["first_review_ts"].tolist())) if not target.empty else []
    covered = 0
    for oid, fr in target_rows:
        ts = first_contact_ts.get(oid)
        if ts is not None and ts <= fr:
            covered += 1
    assert covered <= len(target_rows), "覆盖率分子未严格包含于分母"
    row["order_coverage_n"] = covered
    row["order_coverage_pct"] = round(covered / len(target_rows) * 100, 2) if target_rows else None
    if urgent_ids is None:
        urgent_ids = set()
        for df in daily.values():
            if not df.empty and "urgent" in set(df["risk_tier"]):
                urgent_ids.update(df.loc[df["risk_tier"] == "urgent", "order_id"].tolist())
    row["n_urgent_pending"] = max(daily_urgent_pending) if daily_urgent_pending else len(urgent_ids - contacted)
    row["urgent_pending_mean"] = round(float(np.mean(daily_urgent_pending)), 2) if daily_urgent_pending else None
    if urgent_ids and first_cand_date_map:
        waits = [(pd.Timestamp(first_contact_date[oid]) - first_cand_date_map[oid]).days
                 for oid in urgent_ids if oid in first_contact_date and oid in first_cand_date_map]
        if waits:
            row["urgent_first_contact_wait_days"] = round(float(np.mean(waits)), 2)
    n_days = len(daily)
    row["capacity_utilization_pct"] = round(n_tasks / (capacity * n_days) * 100, 2) if n_days else None
    return row


def _replay_comparison(start_date: str, end_date: str, capacity: int, cooldown_days: int,
                       escalation_override: bool, seed: int, filters: Optional[Dict[str, Any]],
                       db_path, random_seeds: int = 100, strategies: Optional[List[str]] = None,
                       daily: Optional[Dict[str, pd.DataFrame]] = None,
                       base: Optional[pd.DataFrame] = None) -> Dict[str, Any]:
    """同池同容量同冷却的规则回放；随机策略执行多个固定种子并输出分布统计。"""
    if capacity < 1:
        raise ValueError("capacity 必须 ≥ 1")
    if cooldown_days < 0 or cooldown_days > 30:
        raise ValueError("cooldown_days 必须在 0–30 之间")
    pd.Timestamp(start_date)
    pd.Timestamp(end_date)
    if pd.Timestamp(start_date) > pd.Timestamp(end_date):
        raise ValueError("start_date 不得晚于 end_date")
    dates = [d.strftime("%Y-%m-%d") for d in pd.date_range(start_date, end_date, freq="D")]
    base = load_base(db_path, filters) if base is None else base
    daily = _daily_candidates(base, dates) if daily is None else daily
    first_cand, target = _target_negative_orders(base, daily)
    urgent_ids: set = set()
    for df in daily.values():
        if not df.empty and "urgent" in set(df["risk_tier"]):
            urgent_ids.update(df.loc[df["risk_tier"] == "urgent", "order_id"].tolist())
    first_cand_date_map = (dict(zip(first_cand["order_id"].tolist(), first_cand["first_cand_date"].tolist()))
                           if not first_cand.empty else {})
    target_rows = (list(zip(target["order_id"].tolist(), target["first_review_ts"].tolist()))
                   if not target.empty else [])
    prepared = _prepare_replay_days(daily)
    strats = strategies or STRATEGIES
    rows: List[Dict[str, Any]] = []
    random_runs: List[Dict[str, Any]] = []
    random_single: Optional[Dict[str, Any]] = None
    for strat in strats:
        if strat == "random":
            seeds = RANDOM_SEEDS[:max(1, min(random_seeds, len(RANDOM_SEEDS)))]
            runs = []
            for s in seeds:
                rep = _contact_replay(base, dates, capacity, cooldown_days, strategy=strat,
                                      seed=s, prepared_days=prepared,
                                      escalation_override=escalation_override)
                runs.append(_summarize_replay(rep["tasks"], target, first_cand, daily,
                                              capacity, cooldown_days, escalation_override,
                                              strat, rep["n_suppressed_repeat"], urgent_ids,
                                              first_cand_date_map, target_rows,
                                              rep.get("daily_urgent_pending")))
            random_runs = runs
            # P3.7 遗留修正：随机策略所有计数与比率统一取多次回放均值，单次结果仅保留在 random_single_run
            numeric_keys = [k for k, v in runs[0].items()
                            if k not in ("strategy", "strategy_label")
                            and isinstance(v, (int, float)) and not isinstance(v, bool)]
            stats = _stats_from_runs(runs, numeric_keys)
            summary_row = dict(runs[0])
            for k, st in stats.items():
                summary_row[k] = st["mean"]
            summary_row["order_coverage_n"] = round(summary_row["order_coverage_n"])
            summary_row["n_tasks"] = round(summary_row["n_tasks"])
            summary_row["n_unique_orders"] = round(summary_row["n_unique_orders"])
            summary_row["random_replay"] = stats
            denom = summary_row["order_coverage_denominator"]
            if denom and summary_row["order_coverage_pct"] is not None:
                expected_cov = summary_row["order_coverage_pct"] / 100.0 * denom
                assert abs(summary_row["order_coverage_n"] - expected_cov) <= 1.0, (
                    f"随机策略覆盖数量与覆盖率不一致：{summary_row['order_coverage_n']} vs {expected_cov:.2f}")
            random_single = dict(runs[0])
            rows.append(summary_row)
        else:
            rep = _contact_replay(base, dates, capacity, cooldown_days, strategy=strat,
                                  seed=seed, prepared_days=prepared,
                                  escalation_override=escalation_override)
            rows.append(_summarize_replay(rep["tasks"], target, first_cand, daily,
                                          capacity, cooldown_days, escalation_override,
                                          strat, rep["n_suppressed_repeat"], urgent_ids,
                                          first_cand_date_map, target_rows,
                                          rep.get("daily_urgent_pending")))
    base_p = next((r["task_precision_pct"] for r in rows if r["strategy"] == "random"), None)
    for r in rows:
        if r["task_precision_pct"] is not None and base_p:
            r["task_lift"] = round(r["task_precision_pct"] / base_p, 2)
    data_status = "no_candidates" if first_cand.empty else (
        "no_target_negatives" if target.empty else "ok")
    return {
        "start_date": start_date, "end_date": end_date, "capacity_per_day": capacity,
        "cooldown_days": cooldown_days, "escalation_override": escalation_override,
        "seed": seed, "random_replay_count": len(random_runs), "random_seeds": RANDOM_SEEDS[:len(random_runs)],
        "random_single_run": random_single, "random_runs": random_runs,
        "data_status": data_status, "n_candidates": int(len(first_cand)),
        "n_target_negative_orders": int(len(target)), "rows": rows,
        "task_definition": "每次模拟预警联系为一条任务；可观测任务命中率 = 联系后 14 天内首次差评数 / 可观测任务数；全量任务命中率 = 命中数 / 全部任务数（未评价不视为好评）",
        "order_definition": "订单级覆盖率 = 首次进入候选池后 14 天内首次评价为差评的目标订单中，在首次评价前至少被联系一次的订单占比；分子严格包含于分母",
        "note": "全部策略共享同一候选池、每日容量、冷却规则与 14 天观察窗口；历史识别效率不等于实际可消除差评量",
    }


def overdue_strategy_comparison(start_date: str = "2018-01-01", end_date: str = "2018-08-31",
                                capacity: int = 50, cooldown_days: int = 7, seed: int = DEFAULT_RANDOM_SEED,
                                filters: Optional[Dict[str, Any]] = None,
                                db_path=DEFAULT_DB, escalation_override: bool = True,
                                random_seeds: int = 100) -> Dict[str, Any]:
    """策略比较 API：仅返回计算结果，不覆盖正式报告 CSV。"""
    import json as _json
    cache_key = _json.dumps([str(db_path), start_date, end_date, capacity, cooldown_days, escalation_override,
                             seed, random_seeds, filters or {}], sort_keys=True, default=str)
    if cache_key in _COMPARISON_CACHE:
        return _COMPARISON_CACHE[cache_key]
    out = _replay_comparison(start_date, end_date, capacity, cooldown_days, escalation_override,
                             seed, filters, db_path, random_seeds=random_seeds)
    if len(_COMPARISON_CACHE) >= 12:
        _COMPARISON_CACHE.clear()
    _COMPARISON_CACHE[cache_key] = out
    return out


def generate_official_overdue_reports(start_date: str = "2018-01-01", end_date: str = "2018-08-31",
                                      capacity: int = 50, cooldown_days: int = 7,
                                      escalation_override: bool = True) -> Dict[str, Any]:
    """独立脚本生成正式报告 CSV（含参数元信息），与在线 API 计算隔离。"""
    res = _replay_comparison(start_date, end_date, capacity, cooldown_days, escalation_override,
                             DEFAULT_RANDOM_SEED, None, DEFAULT_DB, random_seeds=100)
    REPORTS.mkdir(parents=True, exist_ok=True)
    rows = []
    for r in res["rows"]:
        row = dict(r)
        row.update({"report_type": "official_default", "model_version": "rule_v1",
                    "start_date": start_date, "end_date": end_date,
                    "capacity_per_day": capacity, "cooldown_days": cooldown_days,
                    "escalation_override": escalation_override,
                    "observation_window_days": WINDOW_DAYS, "random_replay_count": len(res["random_runs"])})
        rows.append(row)
    pd.DataFrame(rows).to_csv(REPORTS / "overdue_strategy_comparison.csv", index=False, encoding="utf-8-sig")
    return res


def overdue_strategy_sensitivity(capacities: Tuple[int, ...] = (10, 20, 50, 100),
                                 cooldowns: Tuple[int, ...] = (3, 7, 14),
                                 escalation_options: Tuple[bool, ...] = (True, False),
                                 start_date: str = "2018-01-01", end_date: str = "2018-08-31",
                                 random_seeds: int = 20, write_report: bool = True,
                                 db_path=DEFAULT_DB) -> Dict[str, Any]:
    """五策略 × 容量 × 冷却期 × 升级例外的参数敏感性分析。"""
    dates = [d.strftime("%Y-%m-%d") for d in pd.date_range(start_date, end_date, freq="D")]
    base = load_base(db_path)
    daily = _daily_candidates(base, dates)
    rows: List[Dict[str, Any]] = []
    for cap in capacities:
        for cd in cooldowns:
            for esc in escalation_options:
                res = _replay_comparison(start_date, end_date, cap, cd, esc, DEFAULT_RANDOM_SEED,
                                         None, db_path, random_seeds=random_seeds,
                                         daily=daily, base=base)
                for r in res["rows"]:
                    rows.append({
                        "capacity_per_day": cap, "cooldown_days": cd,
                        "escalation_override": esc, "random_replay_count": len(res["random_runs"]),
                        "n_candidates": res["n_candidates"],
                        "n_target_negative_orders": res["n_target_negative_orders"],
                        "data_status": res["data_status"], **r,
                    })
    if write_report:
        REPORTS.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(REPORTS / "overdue_strategy_sensitivity.csv", index=False, encoding="utf-8-sig")
    return {"rows": rows, "n_configs": len(capacities) * len(cooldowns) * len(escalation_options),
            "random_replay_count_per_cell": random_seeds,
            "note": "历史探索性敏感性分析；随机策略每格使用固定种子并报告均值，非严格因果推断"}


def overdue_strategy_period_validation(periods: Tuple[Tuple[str, str], ...] =
                                       (("2018-01-01", "2018-04-30"), ("2018-05-01", "2018-08-31")),
                                       capacity: int = 50, cooldown_days: int = 7,
                                       escalation_override: bool = True,
                                       random_seeds: int = 100, write_report: bool = True,
                                       db_path=DEFAULT_DB) -> Dict[str, Any]:
    """1–4 月与 5–8 月时间分段验证（历史探索性）。"""
    rows: List[Dict[str, Any]] = []
    for s, e in periods:
        res = _replay_comparison(s, e, capacity, cooldown_days, escalation_override,
                                 DEFAULT_RANDOM_SEED, None, db_path, random_seeds=random_seeds)
        for r in res["rows"]:
            rows.append({
                "period": f"{s}~{e}", "capacity_per_day": capacity, "cooldown_days": cooldown_days,
                "escalation_override": escalation_override,
                "n_candidates": res["n_candidates"],
                "n_target_negative_orders": res["n_target_negative_orders"],
                "data_status": res["data_status"], **r,
            })
    if write_report:
        REPORTS.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(REPORTS / "overdue_strategy_period_validation.csv", index=False, encoding="utf-8-sig")
    return {"rows": rows, "periods": [f"{s}~{e}" for s, e in periods],
            "note": "各分段独立回放（5–8 月未承接 1–4 月模拟处理状态），属于历史探索性稳健性对照"}


def modeling_feasibility_audit() -> List[Dict[str, str]]:
    """统计建模可行性审计：第一版坚持规则预警，不强行训练新模型。"""
    return [
        {"维度": "历史状态可恢复性", "现状": "仅有最终订单表，无法恢复每日订单状态机与取消/不可用事件",
         "结论": "先做规则系统，明确披露幸存者偏差"},
        {"维度": "特征时点可用性", "现状": "审批、物流交接时间存在缺失，且无法观测每日物流扫描节点",
         "结论": "仅使用快照时点可见事件，缺失按「未知」处理，不事后回填"},
        {"维度": "标签与右截断", "现状": "差评可在签收前发生，且部分订单永不评价",
         "结论": "以首次评价/首次差评 + 14 天观察窗口定义标签，未评价不标好评"},
        {"维度": "重复联系与干预疲劳", "现状": "连续多日同一订单反复入选会放大任务级指标",
         "结论": "引入模拟处理记录、冷却期、升级例外，并将风险等级与资源分配顺序拆分"},
        {"维度": "后续建模准入条件", "现状": "规则基线尚未验证排序收益与真实干预效果",
         "结论": "待积累每日状态日志与真实外呼结果后，再评估独立签收前模型，现阶段不引入复杂算法"},
    ]

