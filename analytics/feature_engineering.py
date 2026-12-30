"""Olist 产品预测模型特征工程（严格复刻原 Notebook Cell 21 / 23）。

核心约束：
1. 预处理参数（中位数、均值、标准差、类别水平与基准组）仅在训练集拟合；
2. 严格时间外模型不使用年月哑变量；
3. 输入仅含业务变量，禁止使用 review_score / review_comment_message / 主题标记；
4. 时间异常按 P0.2 方案 B 处理：先识别 approve_ship_h_anomaly，再置缺失 + 训练集中位数填补 + 标记。
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

CONT = [
    "delay_pos", "delay_neg", "approve_ship_hours", "log_price", "freight_ratio",
    "log_weight_kg", "item_n", "payment_installments",
]
CAT_BASE = ["customer_state", "seller_state", "category"]
EXTRA_FLAG = "approve_ship_h_missing"
MIN_CAT_COUNT = 500

# 单笔预测允许的业务输入字段（白名单，禁止评分与评论进入预测）
ORDER_INPUT_FIELDS = [
    "item_price", "freight_value", "item_n", "weight_kg", "seller_count", "category",
    "customer_state", "seller_state", "payment_installments",
    "order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
    "order_estimated_delivery_date", "order_delivered_customer_date",
]
FORBIDDEN_INPUT_FIELDS = {"review_score", "is_negative", "review_comment_message", "has_comment"}


def parse_dt(value: Any) -> pd.Timestamp:
    if value is None or value == "":
        return pd.NaT
    if isinstance(value, pd.Timestamp):
        return value
    if isinstance(value, datetime):
        return pd.Timestamp(value)
    s = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return pd.Timestamp(datetime.strptime(s, fmt))
        except ValueError:
            continue
    return pd.Timestamp(s)


def enrich_features(df: pd.DataFrame) -> pd.DataFrame:
    """从统一数据层的基础字段衍生模型特征（与 Notebook Cell 21 完全一致）。"""
    out = df.copy()
    for c in ["item_price", "weight_kg", "item_n", "payment_installments", "freight_ratio",
              "delay_days", "approve_ship_hours", "is_cross_seller"]:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")

    out["log_price"] = np.log1p(out["item_price"].fillna(0.0))
    out["log_weight_kg"] = np.log1p(out["weight_kg"].fillna(0.0))
    out["delay_pos"] = np.maximum(out["delay_days"], 0)
    out["delay_neg"] = np.minimum(out["delay_days"], 0)
    out["approve_ship_h_anomaly"] = (out["approve_ship_hours"] < 0).astype(int)
    out.loc[out["approve_ship_hours"] < 0, "approve_ship_hours"] = np.nan
    out["approve_ship_h_missing"] = out["approve_ship_hours"].isna().astype(int)
    return out


def derive_order_features(order: Dict[str, Any]) -> Tuple[pd.DataFrame, List[str]]:
    """将单笔业务输入转换为 enrich_features 所需的基础字段，并做时间逻辑校验。

    返回 (one_row_df, data_quality_warnings)。硬时间错误抛出 ValueError。
    """
    unknown = set(order.keys()) & FORBIDDEN_INPUT_FIELDS
    if unknown:
        raise ValueError(f"预测输入禁止包含评分或评论字段：{sorted(unknown)}")

    p = parse_dt(order.get("order_purchase_timestamp"))
    a = parse_dt(order.get("order_approved_at"))
    c = parse_dt(order.get("order_delivered_carrier_date"))
    e = parse_dt(order.get("order_estimated_delivery_date"))
    d = parse_dt(order.get("order_delivered_customer_date"))
    if pd.isna(p) or pd.isna(e) or pd.isna(d):
        raise ValueError("下单时间、预计送达日期、实际送达日期均为必填项")
    if d < p:
        raise ValueError("实际送达时间早于下单时间，时间逻辑非法")
    if not pd.isna(a) and a < p:
        raise ValueError("订单批准时间早于下单时间，时间逻辑非法")
    if not pd.isna(c) and d < c:
        raise ValueError("实际送达时间早于物流交接时间，时间逻辑非法")

    warnings: List[str] = []
    approve_ship_hours = (c - a).total_seconds() / 3600 if (not pd.isna(c) and not pd.isna(a)) else np.nan
    if not pd.isna(approve_ship_hours) and approve_ship_hours < 0:
        warnings.append("approve_ship_hours_negative: 物流交接早于订单批准，按 P0.2 方案 B 置缺失并标记")
    if pd.isna(approve_ship_hours):
        warnings.append("approve_ship_hours_missing: 批准或物流交接时间缺失，已按训练集中位数填补并标记")

    item_price = float(order.get("item_price") or 0.0)
    freight_value = float(order.get("freight_value") or 0.0)
    weight_kg = float(order.get("weight_kg") or 0.0)
    item_n = int(order.get("item_n") or 1)
    seller_count = int(order.get("seller_count") or 1)
    if item_price < 0 or freight_value < 0 or weight_kg < 0 or item_n < 1 or seller_count < 1:
        raise ValueError("金额、重量、件数或卖家数量不合法")

    row = {
        "order_purchase_timestamp": p,
        "order_approved_at": a,
        "order_delivered_carrier_date": c,
        "order_estimated_delivery_date": e,
        "order_delivered_customer_date": d,
        "delay_days": float((d.normalize() - e.normalize()).days),
        "approve_ship_hours": approve_ship_hours,
        "item_price": item_price,
        "freight_value": freight_value,
        "freight_ratio": (freight_value / item_price) if item_price > 0 else np.nan,
        "item_n": item_n,
        "weight_kg": weight_kg,
        "payment_installments": int(order.get("payment_installments") or 0),
        "seller_count": seller_count,
        "is_cross_seller": int(seller_count >= 2),
        "category": order.get("category") or "unknown",
        "customer_state": order.get("customer_state") or "unknown",
        "seller_state": order.get("seller_state") or "unknown",
    }
    return pd.DataFrame([row]), warnings


class FeaturePreprocessor:
    """可序列化的特征构造器，严格复刻 Notebook 的 make_prep。"""

    def __init__(self, cont: Optional[List[str]] = None, cat: Optional[List[str]] = None,
                 extra_flag: Optional[str] = EXTRA_FLAG, min_cat_count: int = MIN_CAT_COUNT):
        self.cont = list(cont or CONT)
        self.cat = list(cat or CAT_BASE)
        self.extra_flag = extra_flag
        self.min_cat_count = min_cat_count
        self.stats: Dict[str, Tuple[float, float, float]] = {}
        self.cat_levels: Dict[str, Tuple[str, List[str]]] = {}
        self.feature_names: List[str] = []

    def fit(self, enriched: pd.DataFrame) -> "FeaturePreprocessor":
        self.stats = {}
        for c in self.cont:
            v = enriched[c].dropna()
            self.stats[c] = (float(v.median()), float(v.mean()), float(v.std(ddof=1)) or 1.0)
        self.cat_levels = {}
        for k in self.cat:
            cnt = enriched[k].fillna("Other").value_counts()
            top = [x for x, n in cnt.items() if n >= self.min_cat_count]
            self.cat_levels[k] = (top[0], top[1:])
        self.feature_names = list(self.build(enriched).columns)
        return self

    def build(self, enriched: pd.DataFrame) -> pd.DataFrame:
        cols: Dict[str, np.ndarray] = {"const": np.ones(len(enriched), dtype=float)}
        for c in self.cont:
            med, mu, sd = self.stats[c]
            cols[c + "_z"] = (enriched[c].fillna(med).to_numpy(dtype=float) - mu) / sd
        if self.extra_flag:
            cols[self.extra_flag] = enriched[self.extra_flag].to_numpy(dtype=float)
        for k in self.cat:
            base, non_base = self.cat_levels[k]
            s = enriched[k].fillna("Other")
            for x in non_base:
                cols[f"{k}={x}"] = (s == x).to_numpy(dtype=float)
            cols[f"{k}=Other"] = (~s.isin([base] + non_base)).to_numpy(dtype=float)
        cols["is_cross_seller"] = enriched["is_cross_seller"].to_numpy(dtype=float)
        return pd.DataFrame(cols, index=enriched.index, columns=list(cols.keys()))

    def transform(self, enriched: pd.DataFrame) -> pd.DataFrame:
        X = self.build(enriched)
        return X.reindex(columns=self.feature_names, fill_value=0.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cont": self.cont, "cat": self.cat, "extra_flag": self.extra_flag,
            "min_cat_count": self.min_cat_count,
            "stats": {k: list(v) for k, v in self.stats.items()},
            "cat_levels": {k: [v[0], list(v[1])] for k, v in self.cat_levels.items()},
            "feature_names": self.feature_names,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "FeaturePreprocessor":
        obj = cls(d["cont"], d["cat"], d["extra_flag"], d["min_cat_count"])
        obj.stats = {k: tuple(v) for k, v in d["stats"].items()}
        obj.cat_levels = {k: (v[0], list(v[1])) for k, v in d["cat_levels"].items()}
        obj.feature_names = list(d["feature_names"])
        return obj

