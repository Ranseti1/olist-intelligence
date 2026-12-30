"""P3.8A.1 全生命周期订单数据层（fact_order_lifecycle）。

设计原则：
- 保留 fact_orders 的「有效送达订单」分析口径（96,470 笔），不把未签收订单混入
  经营指标、差评诊断、签收后模型验证的分母；
- 从当前活动数据集的原始 orders 表生成全生命周期订单视图，覆盖尚未审批、
  待发货、已交接物流未签收、逾期未签收、已签收、已取消/不可履约及状态未知订单；
- 仅保留当前已知事件，支持缺少最终签收时间的新增订单，不依赖未来事件；
- 对无法从静态快照准确恢复历史状态的订单显式标记不确定性；
- 评价记录与首次评价/首次差评时间一律来自当前数据集，不读取固定演示 CSV。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from analytics.order_attributes import ATTRIBUTE_COLUMNS, build_order_attributes

LIFECYCLE_TABLE = "fact_order_lifecycle"

_ORDER_TS_COLS = [
    "order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
    "order_delivered_customer_date", "order_estimated_delivery_date",
]
_BASE_ATTR_COLS = [
    "customer_state", "month", "item_n", "category", "weight_kg", "seller_count",
    "seller_state", "item_price", "freight_value", "payment_value", "payment_count",
    "is_cross_seller", "has_review", "review_score",
]
_ATTR_COLS = _BASE_ATTR_COLS + [c for c in ATTRIBUTE_COLUMNS if c not in _BASE_ATTR_COLS]
_TERMINAL_STATUSES = {"canceled", "unavailable"}
_UNKNOWN_STATUSES = {"", "nan", "none", "unknown", "null"}


def review_events_from_dataset(order_reviews: pd.DataFrame) -> pd.DataFrame:
    """从当前数据集的评价表计算首次评价、首次差评与可见评分。"""
    if order_reviews is None or order_reviews.empty:
        return pd.DataFrame(columns=["order_id", "first_review_at", "first_review_score",
                                     "first_negative_at", "review_count"])
    r = order_reviews.copy()
    r["_row"] = range(len(r))
    ts_col = "review_answer_timestamp" if "review_answer_timestamp" in r.columns else "review_creation_date"
    r["_ts"] = pd.to_datetime(r[ts_col], errors="coerce") if ts_col in r.columns else pd.NaT
    r["_score"] = pd.to_numeric(r.get("review_score"), errors="coerce")
    r = r[r["order_id"].notna() & (r["order_id"].astype(str).str.strip() != "")]
    r = r.sort_values(["order_id", "_ts", "_row"], ascending=[True, True, True], kind="mergesort")
    first = r.drop_duplicates("order_id", keep="first")[
        ["order_id", "_ts", "_score"]
    ].rename(columns={"_ts": "first_review_at", "_score": "first_review_score"})
    neg = r[r["_score"] <= 2].drop_duplicates("order_id", keep="first")[
        ["order_id", "_ts"]
    ].rename(columns={"_ts": "first_negative_at"})
    counts = r.groupby("order_id", sort=False).size().rename("review_count").reset_index()
    return first.merge(neg, on="order_id", how="left").merge(counts, on="order_id", how="left")


def build_order_lifecycle(raw_tables: Dict[str, pd.DataFrame],
                          fact_orders: pd.DataFrame,
                          as_of_time: Optional[str] = None,
                          source_batch_id: Optional[str] = None) -> pd.DataFrame:
    """由当前数据集的原始 orders / order_reviews 与 fact_orders 生成全生命周期事实表。"""
    orders = raw_tables.get("orders")
    if orders is None or orders.empty:
        return pd.DataFrame(columns=[
            "order_id", "order_status", "purchase_at", "approved_at", "carrier_at",
            "promised_at", "delivered_at", "status_updated_at", "first_review_at",
            "visible_review_score", "first_negative_at", "as_of_time", "source_batch_id",
            "replayable_delivered", "lifecycle_stage", "state_uncertainty",
            "uncertainty_reason", "is_open_order", "is_overdue_open",
            "order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
            "order_delivered_customer_date", "order_estimated_delivery_date",
        ] + _ATTR_COLS)
    d = orders.copy()
    d["order_id"] = d["order_id"].astype(str).str.strip()
    d = d[d["order_id"] != ""].drop_duplicates("order_id", keep="first").reset_index(drop=True)
    for c in _ORDER_TS_COLS:
        if c not in d.columns:
            d[c] = pd.NaT
        d[c] = pd.to_datetime(d[c], errors="coerce")
    d["order_status"] = d["order_status"].fillna("").astype(str).str.strip().str.lower()
    d["order_status"] = d["order_status"].replace(list(_UNKNOWN_STATUSES), "unknown")

    fo = fact_orders.copy() if fact_orders is not None else pd.DataFrame()
    if not fo.empty:
        fo["order_id"] = fo["order_id"].astype(str).str.strip()
        delivered_flag = fo[["order_id", "is_valid_delivered"]].drop_duplicates("order_id", keep="first")
    else:
        delivered_flag = pd.DataFrame(columns=["order_id", "is_valid_delivered"])
    d = d.merge(delivered_flag, on="order_id", how="left")
    valid_delivered_flag = pd.to_numeric(d.get("is_valid_delivered"), errors="coerce").fillna(0)
    d["replayable_delivered"] = np.where(
        (d["order_status"] == "delivered") & (valid_delivered_flag == 1), 1, 0).astype(int)
    d = d.drop(columns=["is_valid_delivered"])

    # 统一订单级属性聚合：不受订单是否送达限制，缺少明细时保留未知而非假定单件单卖家
    attrs = build_order_attributes(raw_tables, order_ids=d["order_id"])
    d = d.merge(attrs, on="order_id", how="left")

    reviews = review_events_from_dataset(raw_tables.get("order_reviews"))
    d = d.merge(reviews, on="order_id", how="left")
    d["first_review_at"] = pd.to_datetime(d["first_review_at"], errors="coerce")
    d["first_negative_at"] = pd.to_datetime(d["first_negative_at"], errors="coerce")
    d["has_review"] = d["first_review_at"].notna().astype(int)
    d["review_score"] = d["first_review_score"]

    # 有效签收时间：仅 delivered 状态且具备签收时间才视为签收；其余清空以避免未来/矛盾事件
    delivered_conflict = (d["order_status"] != "delivered") & d["order_delivered_customer_date"].notna()
    delivered_at = d["order_delivered_customer_date"].where(d["order_status"] == "delivered")
    d["delivered_at"] = delivered_at
    d["order_delivered_customer_date"] = delivered_at

    # 当前已知状态更新时间（不含未来未知事件）
    d["status_updated_at"] = d[[c for c in _ORDER_TS_COLS if c != "order_estimated_delivery_date"]].max(axis=1)
    if as_of_time is None:
        obs = pd.concat([d["status_updated_at"], d["first_review_at"]], ignore_index=True).dropna()
        as_of_time = str(obs.max()) if not obs.empty else "1970-01-01 00:00:00"
    as_of_ts = pd.to_datetime(as_of_time, errors="coerce")
    if pd.isna(as_of_ts):
        as_of_ts = d["status_updated_at"].max()
    d["as_of_time"] = as_of_ts
    d["source_batch_id"] = source_batch_id or "demo_baseline"
    visible_review = d["first_review_at"].notna() & (d["first_review_at"] <= as_of_ts)
    d["visible_review_score"] = np.where(visible_review, d["first_review_score"], np.nan)

    # 阶段判定（只使用当前已知状态与时间，不依赖未来签收结果）
    stage = np.full(len(d), "unknown", dtype=object)
    st = d["order_status"].to_numpy()
    approved = d["order_approved_at"].notna().to_numpy()
    carrier = d["order_delivered_carrier_date"].notna().to_numpy()
    signed = d["delivered_at"].notna().to_numpy()
    promised = d["order_estimated_delivery_date"]
    overdue = signed == False  # noqa: E712
    overdue = overdue & promised.notna().to_numpy() & (promised <= as_of_ts).to_numpy()
    stage[st == "canceled"] = "canceled"
    stage[st == "unavailable"] = "unavailable"
    stage[(st == "delivered") & signed & (d["replayable_delivered"].to_numpy() == 1)] = "delivered"
    stage[(st == "delivered") & (~signed | (d["replayable_delivered"].to_numpy() == 0))] = "delivered_unverified"
    stage[(st == "unknown") | (~np.isin(st, list(_TERMINAL_STATUSES) + ["delivered", "unknown"]))] = "unknown_status"
    open_mask = np.isin(st, ["pending", "approved", "in_transit", "shipped", "processing", "created"])
    stage[open_mask & ~approved] = "waiting_approval"
    stage[open_mask & approved & ~carrier] = "approved_waiting_carrier"
    stage[open_mask & approved & carrier & ~overdue] = "in_transit"
    stage[open_mask & approved & carrier & overdue] = "overdue_unsigned"
    stage[open_mask & ~approved & overdue] = "overdue_unsigned"
    d["lifecycle_stage"] = stage

    # 不确定性与历史可回放性标记
    uncertainty = np.full(len(d), "", dtype=object)
    reason = np.full(len(d), "", dtype=object)
    terminal = np.isin(st, list(_TERMINAL_STATUSES))
    unknown = st == "unknown"
    incomplete_delivered = (st == "delivered") & (d["replayable_delivered"].to_numpy() == 0)
    uncertainty[terminal] = "terminal_not_fulfillable"
    reason[terminal] = "终态取消/不可履约，不进入逾期预警"
    uncertainty[unknown] = "unknown_status"
    reason[unknown] = "订单状态缺失或未知，无法判断履约阶段"
    uncertainty[delivered_conflict.to_numpy()] = "conflicting_status_and_delivery_time"
    reason[delivered_conflict.to_numpy()] = "非 delivered 状态却含签收时间，已清空签收时间避免误判"
    uncertainty[incomplete_delivered] = "incomplete_delivery_timestamps"
    reason[incomplete_delivered] = "历史 delivered 订单缺少完整有效送达时间，无法准确回放历史状态"
    d["state_uncertainty"] = uncertainty
    d["uncertainty_reason"] = reason

    d["is_open_order"] = ((d["replayable_delivered"] == 0) & (~terminal) & (~unknown)
                          & (~delivered_conflict) & (d["delivered_at"].isna())).astype(int)
    d["is_overdue_open"] = ((d["is_open_order"] == 1)
                            & (d["order_estimated_delivery_date"] <= as_of_ts)).astype(int)

    d = d.rename(columns={
        "order_purchase_timestamp": "purchase_at",
        "order_approved_at": "approved_at",
        "order_delivered_carrier_date": "carrier_at",
        "order_estimated_delivery_date": "promised_at",
    })
    # 保留 analytics 层既有列名供逾期预警、筛选与规则评分复用
    d["order_purchase_timestamp"] = d["purchase_at"]
    d["order_approved_at"] = d["approved_at"]
    d["order_delivered_carrier_date"] = d["carrier_at"]
    d["order_delivered_customer_date"] = d["delivered_at"]
    d["order_estimated_delivery_date"] = d["promised_at"]
    d["first_review_ts"] = d["first_review_at"]
    d["first_review_score"] = d["first_review_score"].astype(float)
    d["first_negative_ts"] = d["first_negative_at"]
    for c in _ATTR_COLS:
        if c not in d.columns:
            d[c] = np.nan
    for c in ["seller_count", "item_n", "payment_count", "is_cross_seller", "attributes_known"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    # 缺失商品明细保持 NaN / 未知标记，禁止静默填充为「单件、单卖家」
    return d

