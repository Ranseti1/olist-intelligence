"""全量业务数据验收基准（全部由程序计算，不允许硬编码进产品）。"""
from pathlib import Path
import pandas as pd
import pytest

from analytics import diagnostics
from analytics.data_pipeline import DEFAULT_DB, load_processed_csv, load_duckdb
from models.train import train_out_of_time_model

@pytest.fixture(scope="module")
def overview():
    return diagnostics.overview()


def test_duckdb_matches_csv():
    con = load_duckdb(DEFAULT_DB)
    try:
        n = con.execute("SELECT count(*) FROM fact_orders").fetchone()[0]
        assert n == 96470
        assert con.execute("SELECT count(*) FROM fact_review_topics").fetchone()[0] == 38874
    finally:
        con.close()


def test_business_acceptance_baselines(overview):
    """Codex 方案第十七章 12 项业务数据验收基准。"""
    assert overview["n_orders"] == 96470
    assert overview["n_scored"] == 95824
    assert overview["n_negative"] == 12270
    assert overview["negative_rate_pct"] == 12.80
    assert overview["delayed_rate_pct"] == 6.77
    assert overview["delayed_negative_rate_pct"] == 62.40
    assert overview["ontime_negative_share_pct"] == 67.55
    assert overview["qualified_sellers"] == 201
    assert overview["positive_excess_total"] == 1058.9
    assert overview["top20_coverage_pct"] == 61.88


def test_topic_baseline():
    t = diagnostics.topic_diagnostics()
    assert t["n_negative_texts"] == 9233
    assert len(t["topics"]) == 6


def test_out_of_time_auc_baseline():
    _, _, meta, _ = train_out_of_time_model()
    assert meta["metrics"]["train_n"] == 43362
    assert meta["metrics"]["test_n"] == 52462
    assert meta["metrics"]["test_auc"] == pytest.approx(0.7416, abs=0.0001)
    assert meta["order_id_overlap"] == 0
    assert meta["year_month_dummies"] is False
    assert meta["preprocessing_fit_scope"] == "training_only"


def test_filter_logic():
    o = diagnostics.overview({"start_month": "2018-01", "end_month": "2018-12"})
    assert o["n_orders"] > 0 and o["n_orders"] < 96470
    assert o["data_range"]["start_month"] == "2018-01"
    assert o["data_range"]["end_month"] <= "2018-12"

