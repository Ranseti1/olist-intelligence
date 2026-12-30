"""统一订单级属性聚合层（P3.8A.1 遗留补丁）。

从当前活动数据集的原始 orders / customers / order_items / products / sellers /
order_payments / category_translation 直接计算订单级商品、卖家、客户与支付属性。

设计约束：
- 属性计算完全不依赖订单是否最终送达，fact_orders 与 fact_order_lifecycle 共用本模块；
- 缺少商品明细时保留 NaN / 未知，不静默填充为「单件、单卖家」；
- 品类口径与既有 fact_orders 一致：订单内金额最高的品类；
- 卖家州口径与既有 fact_orders 一致：订单首条明细对应卖家的所在州。
"""
from __future__ import annotations

from typing import Dict, Iterable, Optional

import numpy as np
import pandas as pd

ATTRIBUTE_COLUMNS = [
    "customer_state", "month", "item_n", "category", "weight_kg", "seller_count",
    "seller_state", "item_price", "freight_value", "payment_value", "payment_count",
    "payment_installments", "payment_types", "is_cross_seller", "single_seller_id",
    "first_seller_id", "attributes_known",
]


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def _col(df: pd.DataFrame, name: str) -> pd.Series:
    if name in df.columns:
        return df[name]
    return pd.Series([np.nan] * len(df), index=df.index, dtype=object)


def build_order_attributes(raw_tables: Dict[str, pd.DataFrame],
                           order_ids: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """构建订单级统一属性表，返回以 order_id 为键的 DataFrame。

    order_ids 用于限定输出范围（例如全生命周期订单全量）；为 None 时输出全部可见订单。
    """
    orders = raw_tables.get("orders")
    if orders is None or orders.empty:
        return pd.DataFrame(columns=["order_id"] + ATTRIBUTE_COLUMNS)

    o = orders.copy()
    o["order_id"] = o["order_id"].astype(str).str.strip()
    if order_ids is not None:
        wanted = set(str(x).strip() for x in order_ids)
        o = o[o["order_id"].isin(wanted)]
    o = o[o["order_id"] != ""].drop_duplicates("order_id", keep="first").reset_index(drop=True)
    if o.empty:
        return pd.DataFrame(columns=["order_id"] + ATTRIBUTE_COLUMNS)

    items = raw_tables.get("order_items")
    if items is not None and not items.empty:
        items = items.copy()
        items["order_id"] = items["order_id"].astype(str).str.strip()
        items = items[items["order_id"].isin(set(o["order_id"]))].copy()
    else:
        items = pd.DataFrame()

    products = raw_tables.get("products")
    sellers = raw_tables.get("sellers")
    customers = raw_tables.get("customers")
    payments = raw_tables.get("order_payments")
    trans = raw_tables.get("category_translation")

    cat_en_map = {}
    if trans is not None and not trans.empty:
        cat_en_map = dict(zip(_col(trans, "product_category_name").fillna("").astype(str),
                              _col(trans, "product_category_name_english").fillna("").astype(str)))
    prod_cat = (dict(zip(_col(products, "product_id").astype(str),
                         _col(products, "product_category_name")))
                if products is not None and not products.empty else {})
    prod_w = (dict(zip(_col(products, "product_id").astype(str),
                       _col(products, "product_weight_g").map(_num)))
              if products is not None and not products.empty else {})
    cust_state = (dict(zip(_col(customers, "customer_id").astype(str),
                           _col(customers, "customer_state")))
                  if customers is not None and not customers.empty else {})
    sell_state = (dict(zip(_col(sellers, "seller_id").astype(str),
                           _col(sellers, "seller_state")))
                  if sellers is not None and not sellers.empty else {})

    base = pd.DataFrame({"order_id": o["order_id"]})
    base["customer_state"] = _col(o, "customer_id").astype(str).map(cust_state)
    purchase_ts = pd.to_datetime(_col(o, "order_purchase_timestamp"), errors="coerce")
    base["month"] = purchase_ts.dt.strftime("%Y-%m")

    if not items.empty:
        it = items.copy()
        it["price"] = _col(it, "price").map(_num)
        it["freight_value"] = _col(it, "freight_value").map(_num)
        it["item_no"] = pd.to_numeric(_col(it, "order_item_id"), errors="coerce")
        it["category_en"] = (_col(it, "product_id").astype(str).map(prod_cat)
                             .map(lambda x: cat_en_map.get(x, "unknown" if not x else x)))
        it["weight_kg"] = _col(it, "product_id").astype(str).map(prod_w).fillna(0.0) / 1000.0
        it["seller_state"] = _col(it, "seller_id").astype(str).map(sell_state)

        cat_price = it.groupby(["order_id", "category_en"], as_index=False)["price"].sum()
        cat_top = (cat_price.sort_values(["order_id", "price"], ascending=[True, False])
                   .drop_duplicates("order_id").set_index("order_id")["category_en"])
        item_agg = it.groupby("order_id").agg(
            item_price=("price", "sum"), freight_value=("freight_value", "sum"),
            item_n=("item_no", "size"), weight_kg=("weight_kg", "sum"),
            seller_count=("seller_id", "nunique"), first_seller_id=("seller_id", "first"),
        )
        item_agg["category"] = cat_top
        first_rows = it.drop_duplicates("order_id").set_index("order_id")
        item_agg["seller_state"] = first_rows["seller_id"].astype(str).map(sell_state)
        base = base.merge(item_agg, on="order_id", how="left")
        base["first_seller_id"] = base["first_seller_id"].where(base["seller_count"].notna())
        base["is_cross_seller"] = (base["seller_count"].fillna(0) >= 2).astype(int)
        base["single_seller_id"] = np.where(base["seller_count"] == 1,
                                            base["first_seller_id"], "")
        base["attributes_known"] = (base["item_n"].notna() & base["seller_count"].notna()).astype(int)
    else:
        for c in ["item_price", "freight_value", "item_n", "weight_kg", "seller_count",
                  "first_seller_id", "category", "seller_state"]:
            base[c] = np.nan
        base["is_cross_seller"] = 0
        base["single_seller_id"] = ""
        base["attributes_known"] = 0

    if payments is not None and not payments.empty:
        pay = payments.copy()
        pay["order_id"] = pay["order_id"].astype(str).str.strip()
        pay = pay[pay["order_id"].isin(set(o["order_id"]))].copy()
        if not pay.empty:
            pay["payment_value"] = _col(pay, "payment_value").map(_num)
            pay["payment_installments"] = pd.to_numeric(
                _col(pay, "payment_installments"), errors="coerce").fillna(0)
            pay_agg = pay.groupby("order_id").agg(
                payment_value=("payment_value", "sum"),
                payment_installments=("payment_installments", "max"),
                payment_count=("payment_sequential", "size"),
                payment_types=("payment_type", lambda s: "|".join(sorted(set(s)))),
            )
            base = base.merge(pay_agg, on="order_id", how="left")
        else:
            base["payment_value"] = np.nan
            base["payment_installments"] = np.nan
            base["payment_count"] = np.nan
            base["payment_types"] = np.nan
    else:
        base["payment_value"] = np.nan
        base["payment_installments"] = np.nan
        base["payment_count"] = np.nan
        base["payment_types"] = np.nan

    return base[["order_id"] + ATTRIBUTE_COLUMNS]

