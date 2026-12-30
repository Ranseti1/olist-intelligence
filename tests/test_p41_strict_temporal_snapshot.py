"""P4.1 严格历史快照与时间外验证测试（Codex ordinal 1388 验收要求）。"""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from analytics import seller_governance as SG
from analytics import seller_governance_service as S
from backend.app.core.config import DEFAULT_DB_PATH

GOV = "/api/v1/sellers/governance"


def _synthetic_db(path: Path, o1_history_score: float = 1.0) -> Path:
    """构造最小活动库：验证首日评价、截止后签收订单、后续覆盖评价三类边界。"""
    orders = pd.DataFrame([
        {"order_id": "O1", "month": "2017-12", "order_purchase_timestamp": "2017-12-15 10:00:00",
         "order_delivered_customer_date": "2017-12-28 10:00:00", "is_valid_delivered": 1,
         "seller_count": 1, "single_seller_id": "S1", "seller_state": "SP", "category": "cat_a",
         "has_review": 1, "is_negative": 1, "review_score": o1_history_score, "has_comment": 0},
        {"order_id": "O2", "month": "2017-12", "order_purchase_timestamp": "2017-12-15 10:00:00",
         "order_delivered_customer_date": "2018-01-08 10:00:00", "is_valid_delivered": 1,
         "seller_count": 1, "single_seller_id": "S2", "seller_state": "SP", "category": "cat_a",
         "has_review": 1, "is_negative": 1, "review_score": 1.0, "has_comment": 0},
        {"order_id": "O3", "month": "2018-01", "order_purchase_timestamp": "2017-12-30 10:00:00",
         "order_delivered_customer_date": "2017-12-31 10:00:00", "is_valid_delivered": 1,
         "seller_count": 1, "single_seller_id": "S3", "seller_state": "SP", "category": "cat_a",
         "has_review": 0, "is_negative": 0, "review_score": None, "has_comment": 0},
    ])
    events = pd.DataFrame([
        {"review_id": "R1", "order_id": "O1", "review_score": o1_history_score,
         "review_creation_date": "2017-12-20 00:00:00", "review_answer_timestamp": "2017-12-21 00:00:00",
         "comment_length": 0, "has_comment": 0, "is_negative": int(o1_history_score <= 2), "_row": 0},
        {"review_id": "R1B", "order_id": "O1", "review_score": 5.0,
         "review_creation_date": "2018-01-10 00:00:00", "review_answer_timestamp": "2018-01-11 00:00:00",
         "comment_length": 0, "has_comment": 0, "is_negative": 0, "_row": 1},
        {"review_id": "R2", "order_id": "O2", "review_score": 1.0,
         "review_creation_date": "2017-12-29 00:00:00", "review_answer_timestamp": "2017-12-30 00:00:00",
         "comment_length": 0, "has_comment": 0, "is_negative": 1, "_row": 2},
        {"review_id": "R3", "order_id": "O3", "review_score": 1.0,
         "review_creation_date": "2018-01-01 00:00:00", "review_answer_timestamp": "2018-01-01 10:00:00",
         "comment_length": 0, "has_comment": 0, "is_negative": 1, "_row": 3},
    ])
    con = duckdb.connect(str(path))
    con.register("_o", orders)
    con.execute("CREATE TABLE fact_orders AS SELECT * FROM _o")
    con.unregister("_o")
    con.register("_r", events)
    con.execute("CREATE TABLE raw_review_events AS SELECT * FROM _r")
    con.execute("CREATE TABLE fact_reviews AS SELECT * FROM _r")
    con.unregister("_r")
    con.close()
    return path


def test_strict_snapshot_excludes_first_day_review_late_delivery_and_uses_then_visible_review(tmp_path):
    """验证开始当天提交的评价、截止后签收订单不得进入历史；后续覆盖评价不可改变历史快照。"""
    db = _synthetic_db(tmp_path / "a.duckdb")
    fo = S.load_orders(db, as_of_cutoff="2018-01-01")
    ids = set(fo["order_id"].astype(str))
    assert "O1" in ids and "O2" not in ids and "O3" in ids
    o3 = fo[fo["order_id"] == "O3"].iloc[0]
    assert int(o3["has_review"]) == 0 and int(o3["is_negative"]) == 0
    o1 = fo[fo["order_id"] == "O1"].iloc[0]
    assert int(o1["has_review"]) == 1 and int(o1["is_negative"]) == 1 and float(o1["review_score"]) == 1.0
    audit = S.snapshot_audit(db, "2018-01-01")
    assert audit["n_first_day_review_orders"] == 1
    assert audit["n_undelivered_with_visible_review"] == 1
    assert audit["n_superseded_historical_reviews"] == 1


def test_same_order_id_isolated_between_active_datasets(tmp_path):
    """相同订单 ID 在不同活动数据集中独立计算，修改评价只影响所属数据集。"""
    db1 = _synthetic_db(tmp_path / "d1.duckdb")
    db2 = _synthetic_db(tmp_path / "d2.duckdb", o1_history_score=5.0)
    a = S.load_orders(db1, as_of_cutoff="2018-01-01")
    b = S.load_orders(db2, as_of_cutoff="2018-01-01")
    assert float(a.loc[a["order_id"] == "O1", "is_negative"].iloc[0]) == 1.0
    assert float(b.loc[b["order_id"] == "O1", "is_negative"].iloc[0]) == 0.0
    assert float(a.loc[a["order_id"] == "O1", "review_score"].iloc[0]) == 1.0
    assert float(b.loc[b["order_id"] == "O1", "review_score"].iloc[0]) == 5.0


def test_no_future_qualified_sellers_returns_null_and_empty_state(tmp_path):
    """无未来合格商家时分母返回 None，空状态与建议不崩溃。"""
    db = _synthetic_db(tmp_path / "empty.duckdb")
    win = {"id": "E1", "label": "无未来样本", "obs_start": "2017-01-01", "obs_end": "2017-12-31",
           "rank_date": "2018-01-01", "val_start": "2018-01-01", "val_end": "2018-03-31"}
    v = S.temporal_validation(db, min_n=100, capacity=20, windows=[win])
    w = v["windows"][0]
    assert w["future_audit"]["n_qualified_sellers"] == 0
    assert w["candidate_pool_ceiling_pct"] is None
    assert all(s["future_coverage_all_pct"] is None and s["future_coverage_cohort_pct"] is None
               for s in w["strategies"])


def test_p4_full_research_baseline_unchanged():
    """不指定历史时点时，完整研究基准（201 / 1,058.9 / 61.9%）保持不变。"""
    fo = S.load_orders(DEFAULT_DB_PATH)
    g = SG.seller_governance(fo, 100)
    assert len(g) == 201
    assert int(g["n"].sum()) == 56211
    assert int(g["bad"].sum()) == 7204
    assert int((g["_excess"] > 0).sum()) == 89
    assert round(float(g["_excess"].clip(lower=0).sum()), 1) == 1058.9
    assert round(float(g.loc[g["_excess"] > 0, "excess_smooth"].sum()), 1) == 1028.6
    top20 = float(SG.rank_by_strategy(g, "excess").head(20)["_excess"].clip(lower=0).sum())
    assert round(top20 / float(g["_excess"].clip(lower=0).sum()) * 100, 1) == 61.9


@pytest.fixture(scope="module")
def strict_temporal():
    return S.temporal_validation(DEFAULT_DB_PATH, capacity=20)


def test_three_windows_reconcile_codex_strict_reference(strict_temporal):
    """与 Codex 独立严格复算参考值对账（合格商家精确一致，覆盖率偏差 ≤1.5pp）。"""
    ref = {
        "W1": {"hist": 48, "future": 22, "bad": 95.12, "excess": 89.09},
        "W2": {"hist": 51, "future": 23, "bad": 82.07, "excess": 79.14},
        "W3": {"hist": 60, "future": 25, "bad": 84.59, "excess": 82.20},
    }
    assert len(strict_temporal["windows"]) == 3
    for w in strict_temporal["windows"]:
        r = ref[w["window"]["id"]]
        assert w["historical_audit"]["n_qualified_sellers"] == r["hist"]
        assert w["future_audit"]["n_qualified_sellers"] == r["future"]
        bad = next(s for s in w["strategies"] if s["strategy"] == "bad")
        exc = next(s for s in w["strategies"] if s["strategy"] == "excess")
        assert abs(bad["future_coverage_cohort_pct"] - r["bad"]) <= 1.5
        assert abs(exc["future_coverage_cohort_pct"] - r["excess"]) <= 1.5
        assert bad["future_coverage_cohort_pct"] > exc["future_coverage_cohort_pct"]
    w3 = strict_temporal["windows"][2]
    assert 37.0 <= w3["candidate_pool_ceiling_pct"] <= 40.0
    assert w3["future_excess_outside_pool"] > 60
    assert "新进入合格范围" in " ".join(w3["business_suggestions"])


def test_ceiling_multiplication_and_null_denominator(strict_temporal):
    """全体覆盖率 = 候选池覆盖上限 × 候选池内覆盖率；分母 0 返回 None。"""
    assert S._pct(1.0, 0.0) is None
    for w in strict_temporal["windows"]:
        ceiling = w["candidate_pool_ceiling_pct"]
        for s in w["strategies"]:
            if s["strategy"] == "random" or ceiling is None:
                continue
            expected = ceiling * (s["future_coverage_cohort_pct"] or 0.0) / 100.0
            assert abs((s["future_coverage_all_pct"] or 0.0) - expected) <= 0.06
    assert all("–" not in w["window"]["label"] and "Q" not in w["window"]["label"]
               for w in strict_temporal["windows"])


def test_random_strategy_uses_same_seed_set_for_all_summaries(strict_temporal):
    """随机策略的全部汇总指标（覆盖率、重合率、状态）均来自同一 100 固定种子集合。"""
    for w in strict_temporal["windows"]:
        rnd = next(s for s in w["strategies"] if s["strategy"] == "random")
        assert rnd["n_seeds"] == 100
        assert rnd["random_p5_cohort_pct"] <= rnd["future_coverage_cohort_pct"] <= rnd["random_p95_cohort_pct"]
        # 独立复算 100 种子名单与超额策略名单的平均重合率
        hist_g = S.governance_frame(DEFAULT_DB_PATH, min_n=100, as_of_cutoff=w["ranking_cutoff"],
                                    start_date=w["window"]["obs_start"], end_date=w["window"]["obs_end"])
        top = set(S._rank(hist_g, "excess").head(20)["single_seller_id"].astype(str))
        overlaps = [len(set(S._rank(hist_g, "random", seed).head(20)["single_seller_id"].astype(str)) & top)
                    / max(len(top), 1) * 100 for seed in range(42, 142)]
        assert abs(rnd["overlap_with_excess_pct"] - sum(overlaps) / len(overlaps)) <= 0.02


def test_api_temporal_exposes_new_fields():
    """API 返回 P4.1.2 全部新增字段与严格快照审计。"""
    from fastapi.testclient import TestClient
    from backend.app.main import app
    client = TestClient(app)
    r = client.get(f"{GOV}/temporal", params={"capacity": 20})
    assert r.status_code == 200
    w = r.json()["windows"][0]
    for key in ("candidate_pool_ceiling_pct", "future_excess_outside_pool",
                "n_future_newly_qualified", "n_no_observed_orders", "n_insufficient_sample",
                "snapshot_audit", "historical_strategy_coverage", "business_suggestions"):
        assert key in w

