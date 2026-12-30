"""商家治理 LOSO 正确性测试（合成小样本 + 真实 201 家基准校验）。"""
import numpy as np
import pandas as pd
import pytest

from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from analytics.seller_governance import coverage, rank_by_strategy, seller_governance


def make_rows(sid, cat, state, n, bad):
    return pd.DataFrame({
        "single_seller_id": [sid] * n,
        "category": [cat] * n,
        "seller_state": [state] * n,
        "is_negative": [1] * bad + [0] * (n - bad),
        "has_review": [1] * n,
        "seller_count": [1] * n,
    })


def build_synthetic():
    return pd.concat([
        make_rows("A", "c2", "SP", 20, 4),
        make_rows("A", "c1", "SP", 60, 12),
        make_rows("A", "c1", "PR", 40, 8),
        make_rows("B", "c1", "SP", 150, 15),
        make_rows("B", "c1", "PR", 120, 12),
        make_rows("B", "c2", "SP", 110, 11),
        make_rows("C", "c1", "SP", 50, 25),
    ], ignore_index=True)


def brute_force_expected(s, sid, min_n=100):
    si = s[s["single_seller_id"] == sid]
    all_n, all_b = len(s), s["is_negative"].sum()
    own_n, own_b = len(si), si["is_negative"].sum()
    expected = 0.0
    for (c, st), cg in si.groupby(["category", "seller_state"]):
        n_ics = len(cg)
        pool = s[(s["category"] == c) & (s["seller_state"] == st)]
        own = si[(si["category"] == c) & (si["seller_state"] == st)]
        rem_n, rem_b = len(pool) - len(own), pool["is_negative"].sum() - own["is_negative"].sum()
        if rem_n >= min_n:
            p = rem_b / rem_n
        else:
            pool = s[s["category"] == c]
            own = si[si["category"] == c]
            rem_n, rem_b = len(pool) - len(own), pool["is_negative"].sum() - own["is_negative"].sum()
            if rem_n >= min_n:
                p = rem_b / rem_n
            else:
                p = (all_b - own_b) / (all_n - own_n)
        expected += n_ics * p
    return expected


def test_loso_synthetic_correctness():
    fo = build_synthetic()
    g = seller_governance(fo, min_n=100)
    cov = coverage(g)
    by_id = g.set_index("single_seller_id")
    assert set(by_id.index) == {"A", "B"}
    a = by_id.loc["A"]
    assert a["main_category"] == "c1" and a["seller_state"] == "SP"
    assert np.isclose(a["expected"], 18.0, atol=1e-9)
    assert np.isclose(a["_excess"], 6.0, atol=1e-9)
    assert np.isclose(a["benchmark"], 15.0, atol=1e-9)
    b = by_id.loc["B"]
    assert b["fallback_cells"] == 2
    for sid in ["A", "B"]:
        assert np.isclose(by_id.loc[sid, "expected"], brute_force_expected(fo, sid), atol=1e-9)
    fo_shuf = fo.sample(frac=1, random_state=7).reset_index(drop=True)
    g2 = seller_governance(fo_shuf, min_n=100).set_index("single_seller_id")
    for sid in ["A", "B"]:
        for col in ["expected", "_excess", "benchmark", "benchmark_level", "fallback_cells"]:
            assert g2.loc[sid, col] == by_id.loc[sid, col]
    assert np.isclose(cov.loc[cov["top_k"] == 5, "excess"].iloc[0], 6.0, atol=1e-9)


def test_real_governance_baseline():
    con = load_duckdb(DEFAULT_DB)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
    finally:
        con.close()
    g = seller_governance(fo)
    cov = coverage(g)
    assert len(g) == 201
    assert int(g["n"].sum()) == 56211
    assert int(g["bad"].sum()) == 7204
    assert round(float(g.loc[g["_excess"] > 0, "_excess"].sum()), 1) == 1058.9
    assert int(cov.loc[cov["top_k"] == 20, "orders"].iloc[0]) == 11447
    assert int(cov.loc[cov["top_k"] == 20, "bad"].iloc[0]) == 2088
    assert float(cov.loc[cov["top_k"] == 20, "excess"].iloc[0]) == 655.3
    assert float(cov.loc[cov["top_k"] == 20, "excess_coverage_pct"].iloc[0]) == 61.88
    assert str(g.iloc[0]["single_seller_id"]).startswith("7c67e144")
    with pytest.raises(ValueError):
        rank_by_strategy(g, "unknown")

