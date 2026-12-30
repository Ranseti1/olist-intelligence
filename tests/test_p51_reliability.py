"""P5.1 可靠性收口测试（Codex「olist产品」ordinal 1447）。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from analytics import strategy_lab as SL
from backend.app.core import scenarios as SC
from backend.app.core.config import DEFAULT_DB_PATH
from backend.app.main import app

client = TestClient(app)
created: list[str] = []


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    for sid in created:
        try:
            SC.delete_scenario(sid)
        except SC.ScenarioError:
            pass
    created.clear()


def _create(payload):
    r = client.post("/api/v1/scenarios", json=payload)
    assert r.status_code == 200, r.text
    created.append(r.json()["scenario_id"])
    return r.json()


def test_callback_strategies_generate_distinct_lists_and_export_metadata():
    """客服策略选择必须与当日名单、CSV 导出一致，四种策略不得给出同一名单。"""
    tops = {}
    for st in ("model_risk", "delay_priority", "duration_priority", "random"):
        r = client.post("/api/v1/lab/run", json={
            "strategy_type": "callback_allocation",
            "parameters": {"capacity": 100, "strategy": st},
        })
        assert r.status_code == 200, r.text
        d = r.json()
        rows = d["export_rows"]
        assert len(rows) == 100
        assert d["execution_list"]["strategy"] == st
        assert d["historical_performance"]["strategy"] == st
        assert d["business_as_of"] == d["parameters"]["business_date"] == d["kpi"]["batch_date"]
        assert d["result_snapshot"]["runtime_business_as_of"] == d["business_as_of"]
        for col in ("策略名称", "排名序号", "入选原因", "业务日期", "数据版本", "排序依据"):
            assert col in rows[0]
        assert rows[0]["业务日期"] == d["business_as_of"]
        assert rows[0]["数据版本"] == "demo · v1"
        assert rows[0]["排名序号"] == 1
        tops[st] = tuple(x["order_id"] for x in rows)
    assert len(set(tops.values())) == 4
    rnd = client.post("/api/v1/lab/run", json={
        "strategy_type": "callback_allocation",
        "parameters": {"capacity": 100, "strategy": "random"},
    }).json()
    assert rnd["historical_performance"]["random_replay_count"] == 100
    assert rnd["execution_list"]["single_run_seed"] == 42
    assert "单次" in rnd["execution_list"]["note"]


def test_callback_selection_never_exceeds_candidates_or_capacity():
    """实际入选不得超过候选订单与计划容量，剩余容量如实计算。"""
    r = client.post("/api/v1/lab/run", json={
        "strategy_type": "callback_allocation",
        "parameters": {"capacity": 1000, "strategy": "model_risk"},
    })
    assert r.status_code == 200, r.text
    d = r.json()
    k = d["kpi"]
    assert k["planned_capacity"] == 1000
    assert 0 < k["n_candidates"] < 1000
    assert k["n_selected"] == k["n_candidates"] == len(d["export_rows"])
    assert k["remaining_capacity"] == 1000 - k["n_selected"]
    assert d["result_snapshot"]["n_selected"] == k["n_selected"]
    assert d["result_snapshot"]["remaining_capacity"] == k["remaining_capacity"]


def test_seller_metrics_follow_selected_strategy_and_three_windows():
    """历史覆盖率、名单、边际收益与目标反推必须同策略；三窗口并列展示并支持切换。"""
    out = {}
    for st in ("excess", "bad"):
        r = client.post("/api/v1/lab/run", json={
            "strategy_type": "seller_investigation",
            "parameters": {"capacity": 20, "min_n": 100, "sort_by": st,
                           "target_coverage": 0.8, "temporal_window": "W3"},
        })
        assert r.status_code == 200, r.text
        d = r.json()
        assert len(d["window_comparison"]) == 3
        assert [w["window"] for w in d["window_comparison"]] == ["W1", "W2", "W3"]
        assert d["parameters"]["temporal_window"] == "W3"
        assert d["result_snapshot"]["temporal_window"] == "W3"
        assert d["kpi"]["future_coverage_cohort_pct"] is not None
        assert d["kpi"]["future_coverage_all_pct"] is not None
        assert d["kpi"]["candidate_pool_ceiling_pct"] == 38.67
        assert d["evaluation_window"]["overlap_note"]
        out[st] = (d["kpi"]["historical_coverage_pct"],
                   d["kpi"]["marginal_plus_10_pp"],
                   d["kpi"]["minimal_sellers_for_target"]["min_sellers"],
                   d["kpi"]["future_coverage_cohort_pct"],
                   d["kpi"]["future_coverage_all_pct"])
    assert out["excess"][:3] != out["bad"][:3]
    assert out["bad"][3:] == (84.59, 32.71)  # Codex 1447 W3 经营发现


def test_delivery_promise_full_export_and_review_denominator():
    """配送承诺页面预览 500、CSV 完整导出 8,163，差评率分母为有评价订单。"""
    r = client.post("/api/v1/lab/run", json={
        "strategy_type": "delivery_promise_recompute",
        "parameters": {"current_promised_days": 15, "new_promised_days": 18},
    })
    assert r.status_code == 200, r.text
    d = r.json()
    k = d["kpi"]
    assert k["n_orders"] == 96470
    assert k["historical_late_rate_pct"] == 6.77
    assert k["affected_orders"] == k["n_export_rows"] == 8163 == len(d["export_rows"])
    assert k["n_preview_rows"] == len(d["preview_rows"]) == 500
    assert k["changed_with_review"] == 8114
    assert k["changed_unreviewed"] == 49
    assert k["changed_negative_orders"] == 956
    assert k["changed_negative_rate_pct"] == 11.78
    assert d["causal_claim_allowed"] is False
    exp = client.post("/api/v1/lab/export.csv", json={
        "strategy_type": "delivery_promise_recompute",
        "parameters": {"current_promised_days": 15, "new_promised_days": 18},
    })
    assert exp.status_code == 200
    assert len(exp.content.decode("utf-8-sig").splitlines()) == 8164


def test_scenario_comparability_scope_and_three_modes():
    """人群筛选须进入可比键；区分同策略容量、同容量策略与综合比较三种模式。"""
    def mk(name, params, window=None):
        return _create({"scenario_name": name, "workspace_id": "olist", "dataset_id": "demo",
                        "dataset_version": 1, "strategy_type": "seller_investigation",
                        "parameters": params, "evaluation_window": window or {"selected_window": "W1"},
                        "result_snapshot": {"historical_coverage_pct": 61.88, "future_coverage_all_pct": 88.97}})
    a = mk("P5.1.3 测试A", {"capacity": 10, "sort_by": "excess"})
    b = mk("P5.1.3 测试B", {"capacity": 20, "sort_by": "excess"})
    c = mk("P5.1.3 测试C", {"capacity": 20, "sort_by": "bad"})
    d = mk("P5.1.3 测试D", {"capacity": 30, "sort_by": "bad"})
    e = mk("P5.1.3 测试E", {"capacity": 20, "sort_by": "excess", "customer_state": "SP"})
    f = mk("P5.1.3 测试F", {"capacity": 20, "sort_by": "excess"}, {"selected_window": "W3"})
    g = mk("P5.1.3 测试G", {"capacity": 20, "sort_by": "excess", "min_n": 50})

    cap = client.post("/api/v1/scenarios/compare", json={"scenario_ids": [a["scenario_id"], b["scenario_id"]]}).json()
    assert cap["comparable"] is True and cap["comparison_mode"] == "same_strategy_capacity"
    assert cap["single_factor_marginal_allowed"] is True and len(cap["marginal"]) == 1

    st = client.post("/api/v1/scenarios/compare", json={"scenario_ids": [b["scenario_id"], c["scenario_id"]]}).json()
    assert st["comparable"] is True and st["comparison_mode"] == "same_capacity_strategy"
    assert st["single_factor_marginal_allowed"] is False and st["marginal"] == []

    mix = client.post("/api/v1/scenarios/compare", json={"scenario_ids": [a["scenario_id"], d["scenario_id"]]}).json()
    assert mix["comparable"] is True and mix["comparison_mode"] == "combined"
    assert mix["single_factor_marginal_allowed"] is False and mix["marginal"] == []
    assert "禁止将全部差异解释为增加资源容量" in mix["mode_note"]

    for other, keyword in ((e, "客户州"), (f, "验证窗口"), (g, "最低合格样本量")):
        bad = client.post("/api/v1/scenarios/compare", json={
            "scenario_ids": [b["scenario_id"], other["scenario_id"]],
        }).json()
        assert bad["comparable"] is False and any(keyword in x for x in bad["mismatch_reasons"])

