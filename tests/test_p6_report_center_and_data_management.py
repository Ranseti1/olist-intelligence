"""P6 报告中心与数据管理专项测试（Codex 发布前验收清单）。

覆盖：方案保存后快照一致性、筛选口径、空数据报告、增量预览不修改正式数据、
确认更新、版本回滚、数据集切换结果隔离，以及容量曲线数值横轴、单位与方法口径。

全部使用小型合成数据集在临时目录运行，不依赖真实原始九表，也不改动发布包数据。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analytics import data_pipeline as DP
from analytics import incremental_updater as IU
from analytics import report_center as RC
from backend.app.core import datasets as ds
from backend.app.core import reports as R
from backend.app.core import scenarios as SC
from backend.app.core import table_digest as TD
from backend.app.core.config import ROOT as APP_ROOT
from backend.app.core.import_contract import RAW_FILE_MAP, TABLE_CONTRACTS

TINY_ROWS = {
    "orders": [
        {"order_id": "O1", "customer_id": "C1", "order_status": "delivered",
         "order_purchase_timestamp": "2018-01-01 10:00:00", "order_approved_at": "2018-01-01 11:00:00",
         "order_delivered_carrier_date": "2018-01-02 10:00:00", "order_delivered_customer_date": "2018-01-05 10:00:00",
         "order_estimated_delivery_date": "2018-01-10 00:00:00"},
        {"order_id": "O2", "customer_id": "C2", "order_status": "delivered",
         "order_purchase_timestamp": "2018-01-03 10:00:00", "order_approved_at": "2018-01-03 11:00:00",
         "order_delivered_carrier_date": "2018-01-04 10:00:00", "order_delivered_customer_date": "2018-01-08 10:00:00",
         "order_estimated_delivery_date": "2018-01-06 00:00:00"},
    ],
    "order_items": [
        {"order_id": "O1", "order_item_id": "1", "product_id": "P1", "seller_id": "S1",
         "shipping_limit_date": "2018-01-02 10:00:00", "price": "100.00", "freight_value": "10.00"},
        {"order_id": "O2", "order_item_id": "1", "product_id": "P1", "seller_id": "S2",
         "shipping_limit_date": "2018-01-04 10:00:00", "price": "80.00", "freight_value": "8.00"},
    ],
    "order_payments": [
        {"order_id": "O1", "payment_sequential": "1", "payment_type": "credit_card",
         "payment_installments": "1", "payment_value": "110.00"},
        {"order_id": "O2", "payment_sequential": "1", "payment_type": "credit_card",
         "payment_installments": "1", "payment_value": "88.00"},
    ],
    "order_reviews": [
        {"review_id": "R1", "order_id": "O1", "review_score": "1", "review_comment_title": "",
         "review_comment_message": "bad", "review_creation_date": "2018-01-10 10:00:00",
         "review_answer_timestamp": "2018-01-11 10:00:00"},
        {"review_id": "R2", "order_id": "O2", "review_score": "5", "review_comment_title": "",
         "review_comment_message": "", "review_creation_date": "2018-01-12 10:00:00",
         "review_answer_timestamp": "2018-01-13 10:00:00"},
    ],
    "customers": [
        {"customer_id": "C1", "customer_unique_id": "U1", "customer_zip_code_prefix": "01000",
         "customer_city": "sao paulo", "customer_state": "SP"},
        {"customer_id": "C2", "customer_unique_id": "U2", "customer_zip_code_prefix": "01000",
         "customer_city": "sao paulo", "customer_state": "RJ"},
    ],
    "products": [
        {"product_id": "P1", "product_category_name": "casa", "product_name_lenght": "4",
         "product_description_lenght": "10", "product_photos_qty": "1", "product_weight_g": "1000",
         "product_length_cm": "10", "product_height_cm": "10", "product_width_cm": "10"},
    ],
    "sellers": [
        {"seller_id": "S1", "seller_zip_code_prefix": "01000", "seller_city": "sao paulo", "seller_state": "SP"},
        {"seller_id": "S2", "seller_zip_code_prefix": "01000", "seller_city": "rio", "seller_state": "RJ"},
    ],
    "geolocation": [
        {"geolocation_zip_code_prefix": "01000", "geolocation_lat": "-23.5", "geolocation_lng": "-46.6",
         "geolocation_city": "sao paulo", "geolocation_state": "SP"},
    ],
    "category_translation": [
        {"product_category_name": "casa", "product_category_name_english": "home"},
    ],
}


def _write_raw(base: Path, overrides: dict | None = None) -> Path:
    raw = base / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    data = {k: [dict(r) for r in v] for k, v in TINY_ROWS.items()}
    if overrides:
        for table, rows in overrides.items():
            data[table] = [dict(r) for r in rows]
    for table, vals in data.items():
        pd.DataFrame(vals, columns=TABLE_CONTRACTS[table]["fields"]).to_csv(
            raw / RAW_FILE_MAP[table], index=False, encoding="utf-8")
    return raw


def _build_db(base: Path, overrides: dict | None = None) -> Path:
    raw = _write_raw(base, overrides)
    processed, _ = DP.build_tables(raw, expected_total_rows=None)
    db = base / "dataset.duckdb"
    db.unlink(missing_ok=True)
    con = duckdb.connect(str(db))
    try:
        for fn, df in processed.items():
            con.register("_processed", df)
            con.execute(f'CREATE TABLE "{fn[:-4]}" AS SELECT * FROM _processed')
            con.unregister("_processed")
        for table in TABLE_CONTRACTS:
            df = pd.read_csv(raw / RAW_FILE_MAP[table], dtype=str, keep_default_na=False, encoding="utf-8-sig")
            con.register("_raw_tbl", df)
            con.execute(f'CREATE OR REPLACE TABLE "{table}" AS SELECT * FROM _raw_tbl')
            con.unregister("_raw_tbl")
        con.execute("CREATE OR REPLACE TABLE meta_dataset (key VARCHAR, value VARCHAR)")
        con.execute("CREATE OR REPLACE TABLE meta_imports (import_id VARCHAR, imported_at VARCHAR, import_type VARCHAR, "
                    "filename VARCHAR, file_sha256 VARCHAR, status VARCHAR, n_new INTEGER, n_updated INTEGER, "
                    "n_duplicate INTEGER, n_quarantine INTEGER, note VARCHAR)")
        con.execute("CREATE OR REPLACE TABLE meta_quality_issues (import_id VARCHAR, level VARCHAR, table_name VARCHAR, "
                    "row_no INTEGER, record_key VARCHAR, rule VARCHAR, detail VARCHAR)")
    finally:
        con.close()
    return db


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """隔离的报告中心与数据目录，并注册一个可写 sandbox 数据集。"""
    dp_root = tmp_path / "datasets"
    art_root = tmp_path / "reports"
    cache_dir = tmp_path / "cache"
    for mod, attr, val in ((R, "DATASETS_ROOT", dp_root), (R, "ARTIFACTS_ROOT", art_root),
                           (SC, "DATASETS_ROOT", dp_root), (ds, "DATASETS_ROOT", dp_root),
                           (RC, "CACHE_DIR", cache_dir)):
        monkeypatch.setattr(mod, attr, val)
    db = _build_db(tmp_path / "tiny")
    digest = TD.content_digest(db, TD.CORE_PROCESSED_TABLES)
    ds_id = "sandbox_test"
    ds_dir = dp_root / "olist" / ds_id
    ds_dir.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copy2(db, ds_dir / "v1.duckdb")
    reg = {
        "workspace_id": "olist", "schema_version": ds.SCHEMA_VERSION,
        "active_dataset_id": ds_id,
        "datasets": {
            ds_id: {
                "workspace_id": "olist", "dataset_id": ds_id, "dataset_name": "测试沙箱",
                "dataset_type": "sandbox", "dataset_version": 1, "schema_version": ds.SCHEMA_VERSION,
                "created_at": ds.now_iso(), "updated_at": ds.now_iso(), "data_cutoff": "2018-01-31",
                "source_type": "demo_copy", "quality_status": "ok", "readonly": False,
                "db_path": ds._safe_rel(ds_dir / "v1.duckdb"), "active_version": 1,
                "versions": [{
                    "version": 1, "db_path": ds._safe_rel(ds_dir / "v1.duckdb"),
                    "created_at": ds.now_iso(), "import_id": None, "note": "基线",
                    "content_digest": digest, "combined_digest": TD.combined_digest(digest),
                }],
                "imports": [],
                "logs": [{"at": ds.now_iso(), "action": "register", "detail": "测试基线"}],
            }
        },
    }
    ds.save_registry(reg)
    DP.close_shared_connection()
    yield {"db": ds_dir / "v1.duckdb", "dataset_id": ds_id, "tmp": tmp_path}
    DP.close_shared_connection()


def _scenario(name: str, strategy_type: str, capacity: int, snapshot: dict | None = None,
              extra_params: dict | None = None) -> dict:
    return SC.create_scenario({
        "scenario_name": name, "workspace_id": "olist", "dataset_id": "sandbox_test",
        "dataset_version": 1, "model_version": "v1.2", "business_as_of": "2018-01-31",
        "strategy_type": strategy_type, "parameters": {"capacity": capacity, **(extra_params or {})},
        "evaluation_window": {"basis": "test"}, "result_snapshot": snapshot or {},
    })


def test_capacity_curve_uses_numeric_x_axis(sandbox):
    """容量横轴按真实数值等比例绘制：20→30 与 10→20 等距，30→50 为两倍距离。"""
    chart = RC._chart_seller_curve({}, sandbox["db"])
    assert chart["x_axis"] == "value" and chart["x_label"] == "调查容量（家）"
    assert all(r["x"] == int(r["label"]) for r in chart["rows"])
    assert R._chart_x_values(chart) == ([r["x"] for r in chart["rows"]] if chart["rows"] else None)
    assert R._chart_png(chart).startswith(b"\x89PNG")
    full = RC._chart_seller_curve_full(sandbox["db"])
    assert full["x_axis"] == "value" and all("x" in r for r in full["rows"])
    # 直接验证真实发布数据中的 10/20/30/50 数值间距
    spec = {"title": "容量间距验证", "type": "line", "x_axis": "value",
            "series": [{"key": "coverage_pct", "label": "覆盖率 %"}],
            "rows": [{"label": str(k), "x": k, "coverage_pct": v}
                     for k, v in ((10, 43.06), (20, 61.88), (30, 75.34), (50, 84.59))]}
    xs = R._chart_x_values(spec)
    assert xs == [10, 20, 30, 50]
    assert (xs[2] - xs[1]) == (xs[1] - xs[0]) and (xs[3] - xs[2]) == 2 * (xs[1] - xs[0])
    assert R._chart_png(spec).startswith(b"\x89PNG")


def test_callback_capacity_unit_and_side_by_side_metrics(sandbox):
    """回访容量统一为“单”，并排展示可观测、命中与随机策略差异。"""
    sid = _scenario("回访100单", "callback_allocation", 100, {
        "n_selected": 100, "n_list_observed": 88, "historical_list_observability_rate_pct": 88.0,
        "historical_precision_at_k_pct": 14.13, "observed_negatives_in_list": 12,
        "precision_vs_random_pp": 4.37, "historical_recall_at_k_pct": 11.2,
    })["scenario_id"]
    report = RC.build_strategy_comparison([sid], db_path=sandbox["db"])
    rows = report["pages"][0]["sections"][1]["rows"]
    by_label = {r[0]: r[1] for r in rows}
    assert by_label["计划回访容量"] == "100 单"
    assert by_label["实际入选订单数"] == "100 单"
    assert by_label["可观测订单数"] == "88 单"
    assert by_label["可观测率"] == "88.00%"
    assert by_label["差评命中率"] == "14.13%"
    assert by_label["命中差评数量"] == "12 单"
    assert by_label["与随机策略差异"] == "4.37pp"
    assert not any(" 人" in str(v) for row in rows for v in row)


def test_internal_scenario_names_replaced_and_snapshots_render(sandbox):
    """内部 P61 方案名不出现在 PDF / Excel，原始名称保留在映射中供审计。"""
    ids = []
    for cap in (10, 20, 30):
        s = _scenario(f"P61 3套同策略容量 {cap}家", "seller_investigation", cap,
                      {"historical_coverage_pct": 43.06 + (cap - 10) * 0.9,
                       "future_coverage_all_pct": 88.97, "candidate_pool_ceiling_pct": 100.0})
        ids.append(s["scenario_id"])
    report = RC.build_strategy_comparison(ids, db_path=sandbox["db"])
    headers = report["pages"][0]["sections"][1]["headers"]
    assert headers == ["指标", "调查10家", "调查20家", "调查30家"]
    assert "P61" not in json.dumps(report["pages"], ensure_ascii=False)
    assert "scenario_name_mapping" in report["conclusions_snapshot"]
    assert "候选池更新机制" in report["conclusions_snapshot"]["recommendation_text"]
    saved = R.create_report(report)
    artifacts = R.render_all(saved)
    assert artifacts["pdf"].startswith(b"%PDF") and artifacts["xlsx"].startswith(b"PK")
    from openpyxl import load_workbook
    import io
    wb = load_workbook(io.BytesIO(artifacts["xlsx"]))
    assert "调查10家" in [c.value for row in wb["方案参数"].iter_rows() for c in row]


def test_dedup_main_rule_and_methodology_doc(sandbox):
    """报告只声明唯一主口径，交叉核验作为附注，详细规则链接到方法文档。"""
    report = RC.build_seller_governance(db_path=sandbox["db"])
    body = next(s["body"] for s in report["pages"][0]["sections"]
                if s.get("heading") == "窗口重叠与评价去重主口径")
    assert "评价提交时间" in body and "原始 CSV 行序" in body
    assert "交叉核验附注" in body and "不作为产品口径" in body
    method = (APP_ROOT / "docs" / "methodology.md").read_text(encoding="utf-8")
    assert "唯一正式口径" in method and "评价回答时间优先" in method


def test_trend_chart_has_sample_size_and_summary_boundary_concise(sandbox):
    """月度趋势图叠加订单量并标注小样本，一页摘要保留精简边界框。"""
    report = RC.build_executive_summary(db_path=sandbox["db"])
    charts = report["chart_data_snapshot"]["charts"]
    assert charts[0]["secondary_bar_key"] == "n_orders"
    assert all("n_orders" in r and "month" in r for r in charts[0]["rows"])
    assert "小样本" in charts[0]["note"]
    assert R._chart_png(charts[0]).startswith(b"\x89PNG")
    boundary = report["pages"][0]["sections"][-1]
    assert boundary["type"] == "boundary" and len(boundary["items"]) <= 4
    assert "docs/methodology.md" in boundary["items"][-1]


def test_report_snapshot_consistency_after_scenario_change(sandbox):
    """方案保存生成报告后，修改方案或数据均不得改变旧报告快照。"""
    sid = _scenario("调查10家", "seller_investigation", 10,
                    {"historical_coverage_pct": 43.06})["scenario_id"]
    report = R.create_report(RC.build_strategy_comparison([sid], db_path=sandbox["db"]))
    before = json.dumps({k: report[k] for k in ("metrics_snapshot", "conclusions_snapshot", "chart_data_snapshot")},
                        ensure_ascii=False, sort_keys=True)
    SC.rename_scenario(sid, "调查10家 · 改名")
    after = R.get_report(report["report_id"])
    assert before == json.dumps({k: after[k] for k in ("metrics_snapshot", "conclusions_snapshot", "chart_data_snapshot")},
                                ensure_ascii=False, sort_keys=True)


def test_filter_scope_and_empty_data_report(sandbox, tmp_path):
    """筛选口径严格生效；空数据周期关闭结论与建议，三种产物均可渲染。"""
    full = RC.build_executive_summary(db_path=sandbox["db"])
    filtered = RC.build_executive_summary({"customer_state": "RJ"}, db_path=sandbox["db"])
    assert full["metrics_snapshot"]["n_orders"]["value"] == 2
    assert filtered["metrics_snapshot"]["n_orders"]["value"] == 1
    assert filtered["filters"]["customer_state"] == "RJ"
    empty = RC.build_executive_summary({"period_mode": "custom", "start_month": "1900-01",
                                        "end_month": "1900-01"}, db_path=sandbox["db"])
    assert empty["data_completeness"]["is_empty"] is True
    assert empty["conclusions_snapshot"]["empty_warning"] is True
    assert empty["conclusions_snapshot"]["findings"] == []
    assert empty["conclusions_snapshot"]["actions"] == []
    saved = R.create_report(empty)
    artifacts = R.render_all(saved)
    assert artifacts["pdf"].startswith(b"%PDF") and artifacts["xlsx"].startswith(b"PK")


def test_incremental_preview_does_not_modify_formal_data(sandbox):
    """增量预览只生成候选库，正式活动库内容摘要与指标保持不变。"""
    db = sandbox["db"]
    before_digest = TD.combined_digest(TD.content_digest(db, TD.CORE_PROCESSED_TABLES))
    before = IU.metric_snapshot(db)
    staged = {"orders": pd.DataFrame([{**TINY_ROWS["orders"][0], "order_id": "O3",
                                       "order_purchase_timestamp": "2018-01-06 10:00:00",
                                       "order_approved_at": "2018-01-06 11:00:00",
                                       "order_delivered_carrier_date": "2018-01-07 10:00:00",
                                       "order_delivered_customer_date": "2018-01-09 10:00:00",
                                       "order_estimated_delivery_date": "2018-01-15 00:00:00"}])}
    staging = sandbox["tmp"] / "staging"
    result = IU.prepare_import(db, staged, "multi_table", "imp_test", staging)
    assert Path(result["candidate_db"]).exists()
    assert result["preview"]["delta"]["n_orders"] == 1
    assert result["counts"]["new"] == 1
    assert TD.combined_digest(TD.content_digest(db, TD.CORE_PROCESSED_TABLES)) == before_digest
    assert IU.metric_snapshot(db) == before


def test_confirm_update_and_rollback(sandbox):
    """确认更新写入 v2 并刷新指标；回滚 v1 后指标完整恢复。"""
    db = sandbox["db"]
    ds_id = sandbox["dataset_id"]
    base_ver = ds.active_version_record(ds.get_dataset(ds_id))
    staged = {"orders": pd.DataFrame([{**TINY_ROWS["orders"][0], "order_id": "O3",
                                       "order_purchase_timestamp": "2018-01-06 10:00:00",
                                       "order_approved_at": "2018-01-06 11:00:00",
                                       "order_delivered_carrier_date": "2018-01-07 10:00:00",
                                       "order_delivered_customer_date": "2018-01-09 10:00:00",
                                       "order_estimated_delivery_date": "2018-01-15 00:00:00"}])}
    result = IU.prepare_import(db, staged, "multi_table", "imp_commit", sandbox["tmp"] / "staging2")
    assert result["preview"]["after"]["n_orders"] == 3
    updated = ds.commit_version(
        dataset_id=ds_id, candidate_db_path=Path(result["candidate_db"]),
        import_record={"import_id": "imp_commit", "note": "确认更新"},
        content=result["candidate_digest"], note="增量确认",
        expected_version=1, expected_digest=base_ver["combined_digest"],
    )
    assert updated["active_version"] == 2
    assert IU.metric_snapshot(ds.resolve_db_path(ds_id))["n_orders"] == 3
    ds.rollback_version(ds_id, 1)
    assert ds.get_dataset(ds_id)["active_version"] == 1
    assert IU.metric_snapshot(ds.resolve_db_path(ds_id))["n_orders"] == 2


def test_dataset_switch_isolation(sandbox, tmp_path):
    """切换活动数据集后结果严格隔离，旧报告快照不随切换重算。"""
    ds_id = sandbox["dataset_id"]
    ctx_a = ds.dataset_context(ds_id)
    report_a = R.create_report(RC.build_executive_summary(
        db_path=ctx_a["db_path"], dataset_id=ctx_a["dataset_id"],
        dataset_version=ctx_a["dataset_version"]))
    alt_db = _build_db(tmp_path / "alt", overrides={
        "order_reviews": [{**TINY_ROWS["order_reviews"][0], "review_score": "5"},
                          {**TINY_ROWS["order_reviews"][1], "review_score": "1"}],
    })
    alt_id = "sandbox_alt"
    alt_dir = ds.DATASETS_ROOT / "olist" / alt_id
    alt_dir.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copy2(alt_db, alt_dir / "v1.duckdb")
    reg = ds.load_registry("olist")
    digest = TD.content_digest(alt_dir / "v1.duckdb", TD.CORE_PROCESSED_TABLES)
    reg["datasets"][alt_id] = {
        "workspace_id": "olist", "dataset_id": alt_id, "dataset_name": "对照沙箱",
        "dataset_type": "sandbox", "dataset_version": 1, "schema_version": ds.SCHEMA_VERSION,
        "created_at": ds.now_iso(), "updated_at": ds.now_iso(), "data_cutoff": "2018-01-31",
        "source_type": "demo_copy", "quality_status": "ok", "readonly": False,
        "db_path": ds._safe_rel(alt_dir / "v1.duckdb"), "active_version": 1,
        "versions": [{"version": 1, "db_path": ds._safe_rel(alt_dir / "v1.duckdb"),
                      "created_at": ds.now_iso(), "import_id": None, "note": "对照",
                      "content_digest": digest, "combined_digest": TD.combined_digest(digest)}],
        "imports": [], "logs": [],
    }
    ds.save_registry(reg)
    ds.set_active_dataset(alt_id)
    ctx_b = ds.dataset_context()
    assert ctx_b["dataset_id"] == alt_id and ctx_b["db_path"] != ctx_a["db_path"]
    report_b = R.create_report(RC.build_executive_summary(
        db_path=ctx_b["db_path"], dataset_id=ctx_b["dataset_id"],
        dataset_version=ctx_b["dataset_version"]))
    assert report_a["metrics_snapshot"]["negative_rate_pct"]["value"] == 50.0
    assert report_b["metrics_snapshot"]["negative_rate_pct"]["value"] == 50.0
    assert report_a["metrics_snapshot"]["n_negative"]["value"] == 1
    assert R.get_report(report_a["report_id"])["dataset_id"] == ds_id
    assert R.get_report(report_b["report_id"])["dataset_id"] == alt_id
