"""100 笔独立测试集订单的模型一致性测试（原分析模型 ↔ 产品预测模块 ↔ API）。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm
from fastapi.testclient import TestClient
from sklearn.linear_model import LogisticRegression

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.feature_engineering import enrich_features
from analytics.risk_prediction import predict_order, predict_orders
from backend.app.main import app

CONT = ["delay_pos", "delay_neg", "approve_ship_hours", "log_price", "freight_ratio",
        "log_weight_kg", "item_n", "payment_installments"]
CAT_BASE = ["customer_state", "seller_state", "category"]
SAMPLE_N = 100
SEED = 2026


def notebook_make_prep(df, cont, cat, extra_flag="approve_ship_h_missing"):
    """独立复刻 Notebook Cell 21 的 make_prep，作为交叉校验基准。"""
    st = {}
    for c in cont:
        v = df[c].dropna()
        st[c] = (float(v.median()), float(v.mean()), float(v.std(ddof=1)) or 1.0)
    lv = {}
    for k in cat:
        cnt = df[k].fillna("Other").value_counts()
        top = [x for x, n in cnt.items() if n >= 500]
        lv[k] = (top[0], top[1:])

    def build_X(d):
        cols = {}
        for c in cont:
            med, mu, sd = st[c]
            cols[c + "_z"] = (d[c].fillna(med).to_numpy() - mu) / sd
        if extra_flag:
            cols[extra_flag] = d[extra_flag].to_numpy(dtype=float)
        for k in cat:
            base, non_base = lv[k]
            s = d[k].fillna("Other")
            for x in non_base:
                cols[f"{k}={x}"] = (s == x).to_numpy(dtype=float)
            cols[f"{k}=Other"] = (~s.isin([base] + non_base)).to_numpy(dtype=float)
        cols["is_cross_seller"] = d["is_cross_seller"].to_numpy(dtype=float)
        return sm.add_constant(pd.DataFrame(cols, index=d.index), has_constant="add")

    return build_X


def load_scored():
    con = load_duckdb(DEFAULT_DB)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
    finally:
        con.close()
    return fo[fo["has_review"] == 1].copy()


def to_order_input(row):
    """从数据层记录构造 14 个业务输入字段（不含评分与评论）。"""
    return {
        "item_price": float(row["item_price"]),
        "freight_value": float(row["freight_value"]),
        "item_n": int(row["item_n"]),
        "weight_kg": float(row["weight_kg"]),
        "seller_count": int(row["seller_count"]),
        "category": str(row["category"]),
        "customer_state": str(row["customer_state"]),
        "seller_state": str(row["seller_state"]),
        "payment_installments": int(row["payment_installments"]),
        "order_purchase_timestamp": str(row["order_purchase_timestamp"]),
        "order_approved_at": str(row["order_approved_at"]) if pd.notna(row["order_approved_at"]) else None,
        "order_delivered_carrier_date": (str(row["order_delivered_carrier_date"])
                                         if pd.notna(row["order_delivered_carrier_date"]) else None),
        "order_estimated_delivery_date": str(row["order_estimated_delivery_date"]),
        "order_delivered_customer_date": str(row["order_delivered_customer_date"]),
    }


@pytest.fixture(scope="module")
def sample_100():
    scored = load_scored()
    tr = enrich_features(scored[scored["month"] < "2018-01"].copy())
    te = enrich_features(scored[scored["month"] >= "2018-01"].copy())
    build_X = notebook_make_prep(tr, CONT, CAT_BASE)
    ref_model = LogisticRegression(max_iter=1000, C=1.0).fit(build_X(tr), tr["is_negative"].to_numpy())
    # 随机选择 100 笔独立测试集订单
    picked = te.sample(n=SAMPLE_N, random_state=SEED).reset_index(drop=True)
    ref_prob = ref_model.predict_proba(build_X(picked))[:, 1]
    return picked, ref_prob


def test_100_orders_consistency(sample_100):
    """Notebook 基准模型 vs 产品预测模块 vs API 输出三者一致。"""
    picked, ref_prob = sample_100
    client = TestClient(app)
    orders = [to_order_input(r) for _, r in picked.iterrows()]
    prod_prob = np.array([predict_order(o)["risk_probability"] for o in orders])
    api_prob = np.array([client.post("/api/v1/predictions/order", json=o).json()["risk_probability"]
                         for o in orders])
    assert len(orders) == 100
    # 数据层 CSV 将 approve_ship_hours 四舍五入至 2 位，接口由时间戳重算，允许 1e-3 展示精度差
    assert np.max(np.abs(prod_prob - ref_prob)) < 1e-3
    assert np.max(np.abs(api_prob - prod_prob)) < 1e-9
    assert np.array_equal(np.argsort(-ref_prob), np.argsort(-prod_prob)), "风险排序不一致"


def test_batch_matches_single(sample_100):
    picked, _ = sample_100
    orders = [to_order_input(r) for _, r in picked.iterrows()]
    batch = predict_orders(orders=orders)
    single = [predict_order(o)["risk_probability"] for o in orders]
    assert batch["n"] == 100
    assert np.allclose(sorted(batch["predictions"][i]["risk_probability"] for i in range(100)), sorted(single), atol=1e-9)


def test_batch_by_order_ids(sample_100):
    picked, _ = sample_100
    res = predict_orders(order_ids=picked["order_id"].tolist()[:10])
    assert res["n"] == 10
    assert all(0 <= r["risk_probability"] <= 1 for r in res["predictions"])


def test_forbidden_inputs_and_invalid_time():
    valid = {
        "item_price": 100.0, "freight_value": 10.0, "item_n": 1, "weight_kg": 1.0,
        "seller_count": 1, "category": "unknown", "customer_state": "SP", "seller_state": "SP",
        "payment_installments": 1,
        "order_purchase_timestamp": "2018-03-01 10:00:00",
        "order_approved_at": "2018-03-01 12:00:00",
        "order_delivered_carrier_date": "2018-03-03 12:00:00",
        "order_estimated_delivery_date": "2018-03-10",
        "order_delivered_customer_date": "2018-03-06 15:00:00",
    }
    with pytest.raises(ValueError, match="禁止包含评分或评论字段"):
        predict_order({**valid, "review_score": 1})
    client = TestClient(app)
    assert client.post("/api/v1/predictions/order", json={**valid, "review_score": 1}).status_code == 422
    assert client.post("/api/v1/predictions/order", json={**valid, "order_delivered_customer_date": "2018-02-01 10:00:00"}).status_code == 422
    ok = client.post("/api/v1/predictions/order", json=valid)
    assert ok.status_code == 200
    assert 0 <= ok.json()["risk_probability"] <= 1

