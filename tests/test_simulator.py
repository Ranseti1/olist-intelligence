"""策略实验室与 API 冒烟测试。"""
from fastapi.testclient import TestClient
import pytest

from analytics import strategy_simulator
from backend.app.main import app

client = TestClient(app)


@pytest.fixture(scope="module")
def allocation():
    return strategy_simulator.seller_allocation(capacity=20, sort_by="excess", target_coverage=0.8)


def test_seller_allocation_strategies(allocation):
    comp = allocation["strategy_comparison"]
    assert len(comp) == 4
    assert len(allocation["recommended_sellers"]) == 20
    by_name = {r["strategy"]: r for r in comp}
    assert by_name["超额差评量排序"]["coverage_pct"] == 61.88
    assert by_name["超额差评量排序"]["excess"] == 655.3
    assert by_name["超额差评量排序"]["excess"] > by_name["差评率排序"]["excess"]
    assert by_name["超额差评量排序"]["excess"] > by_name["差评数量排序"]["excess"]
    target = allocation["target_coverage_analysis"]
    assert target["min_sellers"] is not None
    assert target["achieved_coverage_pct"] >= 80.0
    assert len(target["cumulative_curve"]) == 201


def test_callback_capacity_simulation():
    model_best = strategy_simulator.callback_capacity_simulation(capacity=5246, sort_by="model_risk")
    random_base = strategy_simulator.callback_capacity_simulation(capacity=5246, sort_by="random")
    assert model_best["test_set_orders"] == 52462
    assert model_best["captured_negatives"] > random_base["captured_negatives"]
    assert 0 < model_best["capture_rate_pct"] <= 100


def test_delivery_promise_simulation():
    base = strategy_simulator.delivery_promise_simulation()
    faster = strategy_simulator.delivery_promise_simulation(
        transport_days_saved=2.0, approve_ship_reduction=0.3)
    assert base["n_orders"] == 52462
    assert base["delta_percentage_points"] == 0.0
    assert faster["simulated_estimated_negative_rate_pct"] < base["baseline_estimated_negative_rate_pct"]
    assert "模型估计变化" in faster["note"]
    with pytest.raises(ValueError, match="不合理时间关系"):
        strategy_simulator.delivery_promise_simulation(transport_days_saved=30.0)


def test_api_smoke():
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/models/info").json()["metrics"]["test_auc"] == pytest.approx(0.7416, abs=0.0001)
    ov = client.get("/api/v1/metrics/overview").json()
    assert ov["n_orders"] == 96470
    assert len(ov["auto_insights"]) >= 2
    assert client.get("/api/v1/diagnostics/bad-reviews?dimension=category").json()["rows"]
    assert client.get("/api/v1/diagnostics/fulfillment").json()["stages"]
    assert client.get("/api/v1/diagnostics/promise").json()["cross"]
    assert client.get("/api/v1/diagnostics/topics").json()["n_negative_texts"] == 9233
    assert client.get("/api/v1/sellers/ranking?top_n=5").json()["total_qualified"] == 201
    assert client.get("/api/v1/simulator/seller-allocation?capacity=20").status_code == 200
    assert client.get("/api/v1/simulator/callback-capacity?capacity=150").status_code == 200
    assert client.get("/api/v1/metrics/overview?start_month=2018-01&end_month=2018-12").json()["n_orders"] < 96470

