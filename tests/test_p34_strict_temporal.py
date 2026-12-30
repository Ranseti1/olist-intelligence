"""P3.4 严格时间验证、统一批次候选池与边界状态回归测试。"""
import pandas as pd
from fastapi.testclient import TestClient

from analytics import callback_analysis, prediction_timing
from backend.app.main import app

client = TestClient(app)


def test_v12_artifact_and_strict_metadata():
    b = callback_analysis.load_callback_bundle(model_version="v1.2")
    m = b["metadata"]
    assert m["model_version"] == "1.2.0"
    assert m["observation_window_days"] == 14
    assert m["metrics"]["train_n"] == 35809
    assert m["metrics"]["test_candidates_n"] == 50981
    assert m["metrics"]["test_labeled_n"] == 49679
    assert m["metrics"]["raw_auc"] == 0.652
    assert "first_review_score" in m["forbidden_inputs"]
    assert callback_analysis.load_callback_bundle(model_version="v1.1")["metadata"]["model_version"] == "1.1.0"


def test_timing_table_has_batch_fields_and_excludes_same_day_reviews():
    tm = prediction_timing.query_timing()
    for c in ["delivery_timestamp", "batch_generated_at", "visible_review_score_at_batch",
              "review_status_at_batch", "eligible_at_batch", "callback_execution_status",
              "label_observed_7d", "label_observed_14d", "label_observed_30d",
              "observed_negative_7d", "observed_negative_14d", "observed_negative_30d"]:
        assert c in tm.columns
    assert int(tm["eligible_at_batch"].sum()) == 90739
    assert int(tm["eligible_for_callback"].sum()) == 91702
    # 批次时点已评价但签收时未评价的订单被排除
    excluded = tm[(tm["eligible_for_callback"] == 1) & (tm["eligible_at_batch"] == 0)]
    assert len(excluded) == 963
    assert excluded["review_status_at_batch"].isin(["negative_at_batch", "other_review_at_batch"]).all()
    assert set(tm["review_status_at_batch"].unique()) == {
        "unreviewed_at_batch", "negative_at_batch", "other_review_at_batch"}


def test_codex_500_filter_returns_200_with_null_metrics():
    r = client.get("/api/v1/orders/history/validation", params={
        "start_month": "2018-01", "end_month": "2018-01",
        "category": "auto", "customer_state": "BA", "seller_state": "MS"})
    assert r.status_code == 200
    d = r.json()
    assert d["data_status"] == "no_observed_labels"
    assert d["n_candidates"] == 1 and d["n_labeled"] == 0
    assert len(d["strategies"]) == 5
    assert all(s["precision_at_k_pct"] is None and s["lift_at_k"] is None for s in d["strategies"])
    assert all(m["auc"] is None and m["pr_auc"] is None and m["brier"] is None for m in d["model_metrics"])
    assert d["business_conclusion"] is None and d["calibration"] == []


def test_history_validation_edge_statuses(monkeypatch):
    base = callback_analysis.query_joined({"start_month": "2018-01"})
    # 无候选订单
    monkeypatch.setattr(callback_analysis, "query_joined", lambda *a, **k: base.iloc[0:0].copy())
    e0 = callback_analysis.history_validation()
    assert e0["data_status"] == "no_candidates" and e0["strategies"] == []
    # 评价全部为差评（单一类别）
    one = base[base["eligible_at_batch"] == 1].head(10).copy()
    one["label_observed_14d"] = 1
    one["observed_negative_14d"] = 1.0
    monkeypatch.setattr(callback_analysis, "query_joined", lambda *a, **k: one.copy())
    e1 = callback_analysis.history_validation()
    assert e1["data_status"] == "single_class"
    assert all(m["auc"] is None for m in e1["model_metrics"])
    # 极小样本
    small = base[base["eligible_at_batch"] == 1].head(8).copy()
    small["label_observed_14d"] = [1, 1, 1, 1, 1, 1, 1, 0]
    small["observed_negative_14d"] = [1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, float("nan")]
    monkeypatch.setattr(callback_analysis, "query_joined", lambda *a, **k: small.copy())
    e2 = callback_analysis.history_validation()
    assert e2["data_status"] == "low_sample"


def test_health_exposes_all_model_versions():
    d = client.get("/api/v1/health").json()
    assert d["status"] == "ok"
    assert d["models"] == {"historical_risk": "1.0.0", "callback_risk": "1.1.0", "strict_callback_risk": "1.2.0"}
    assert d["default_version"] == "v1.2"


def test_batch_uses_unified_end_of_day_pool():
    d = callback_analysis.callback_batch("2018-01-25", 10, model_version="v1.2")
    assert d["model_version"] == "1.2.0"
    assert d["batch_generated_at"] == "2018-01-25 23:59:59"
    assert d["kpi"]["n_reviewed_at_batch"] >= d["kpi"]["n_already_reviewed"]
    assert d["kpi"]["n_eligible"] <= d["kpi"]["n_delivered"] - d["kpi"]["n_reviewed_at_batch"]
    assert all(r["review_status_at_batch"] == "unreviewed_at_batch" for r in d["callback_list"])
    assert all(r["eligible_at_batch"] == 1 for r in d["callback_list"])

