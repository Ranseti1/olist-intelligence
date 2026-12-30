"""Olist Intelligence REST API 路由（P1 + P2.0 + P3 + P3.8A 数据集上下文）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from analytics import callback_analysis, diagnostics, overdue_warning, prediction_timing, risk_prediction, strategy_simulator
from analytics.data_pipeline import load_duckdb
from analytics.diagnostics import query_orders
from analytics.seller_governance import rank_by_strategy, seller_governance
from backend.app.core.config import DEFAULT_DB_PATH
from backend.app.core.datasets import dataset_context, resolve_db_path
from backend.app.schemas.prediction import BatchInput, CsvImportInput, OrderInput, SingleAssessmentInput

router = APIRouter(prefix="/api/v1")


def _db(dataset_id: Optional[str]) -> Path:
    try:
        return resolve_db_path(dataset_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def get_filters(
    start_month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"),
    end_month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"),
    category: Optional[str] = None,
    customer_state: Optional[str] = None,
    seller_state: Optional[str] = None,
    dataset_id: Optional[str] = Query(None, description="数据集标识；留空使用当前活动数据集"),
) -> Dict[str, Any]:
    """全局统一筛选上下文 + 数据集版本上下文。"""
    for label, val in [("start_month", start_month), ("end_month", end_month)]:
        if val is not None:
            try:
                y, m = int(val[:4]), int(val[5:7])
                if not (1 <= m <= 12):
                    raise ValueError
            except ValueError:
                raise HTTPException(status_code=422, detail=f"{label} 不是合法月份（应为 YYYY-MM，月份 01-12）：{val}")
    if start_month and end_month and start_month > end_month:
        raise HTTPException(status_code=422, detail=f"开始月份 {start_month} 晚于结束月份 {end_month}，请调整时间区间")
    out = {k: v for k, v in {
        "start_month": start_month, "end_month": end_month,
        "category": category, "customer_state": customer_state,
        "seller_state": seller_state,
    }.items() if v is not None}
    ctx = _dataset_context_or_422(dataset_id)
    out["_dataset"] = ctx
    out["_db_path"] = ctx["db_path"]
    return out


def _dataset_context_or_422(dataset_id: Optional[str]) -> Dict[str, Any]:
    try:
        return dataset_context(dataset_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def _clean(filters: Dict[str, Any]) -> Dict[str, Any]:
    """对外业务 scope 不包含内部数据集上下文键。"""
    return {k: v for k, v in filters.items() if not k.startswith("_")}


def _safe(fn, *args, **kwargs):
    """自动剥离筛选字典中的内部数据集上下文键，保持业务 scope 与基线一致。"""
    try:
        clean_args = tuple(_clean(a) if isinstance(a, dict) and "_db_path" in a else a for a in args)
        return fn(*clean_args, **kwargs)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))


def _dbkw(filters: Dict[str, Any]) -> Dict[str, Any]:
    return {"db_path": filters["_db_path"]}


@router.get("/health")
def health(dataset_id: Optional[str] = None):
    db = _db(dataset_id)
    try:
        con = load_duckdb(db)
        try:
            n_orders = con.execute("SELECT count(*) FROM fact_orders").fetchone()[0]
            rng = con.execute("SELECT min(month), max(month) FROM fact_orders").fetchone()
        finally:
            con.close()
        info = risk_prediction.model_info()
        v11 = callback_analysis.load_callback_bundle(model_version="v1.1")["metadata"]["model_version"]
        v12 = callback_analysis.load_callback_bundle(model_version="v1.2")["metadata"]["model_version"]
        ctx = _dataset_context_or_422(dataset_id)
        return {"status": "ok", "n_orders": n_orders, "data_range": {"start_month": rng[0], "end_month": rng[1]},
                "model_version": info["model_version"],
                "models": {"historical_risk": info["model_version"],
                           "callback_risk": v11,
                           "strict_callback_risk": v12},
                "default_version": callback_analysis.DEFAULT_MODEL_VERSION,
                "dataset_id": ctx["dataset_id"], "dataset_version": ctx["dataset_version"],
                "dataset_name": ctx["dataset_name"]}
    except FileNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))


@router.get("/models/info")
def models_info():
    return _safe(risk_prediction.model_info)


@router.get("/metadata/filters")
def metadata_filters(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.metadata_filters, **_dbkw(filters))


@router.get("/metrics/overview")
def metrics_overview(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.overview, filters, **_dbkw(filters))


@router.get("/metrics/trends")
def metrics_trends(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.metrics_trends, filters, **_dbkw(filters))


@router.get("/diagnostics/bad-reviews")
def bad_reviews(dimension: str = "is_delayed", filters: Dict[str, Any] = Depends(get_filters)):
    return {"dimension": dimension, "scope": {k: v for k, v in filters.items() if not k.startswith("_")},
            "rows": _safe(diagnostics.bad_review_breakdown, filters, dimension, **_dbkw(filters))}


@router.get("/diagnostics/fulfillment")
def fulfillment(order_type: str = "all", filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.fulfillment_chain, filters, order_type, **_dbkw(filters))


@router.get("/diagnostics/promise")
def promise(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.promise_diagnostics, filters, **_dbkw(filters))


@router.get("/diagnostics/daily-curve")
def daily_curve(threshold_days: int = Query(15, ge=1, le=90),
                filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.daily_curve, filters, threshold_days, **_dbkw(filters))


@router.get("/diagnostics/threshold")
def threshold(threshold_days: int = Query(15, ge=1, le=90),
              filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.threshold_analysis, filters, threshold_days, **_dbkw(filters))


@router.get("/diagnostics/topics")
def topics(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.topic_diagnostics, filters, **_dbkw(filters))


@router.get("/diagnostics/data-quality")
def data_quality(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(diagnostics.data_quality, filters, **_dbkw(filters))


@router.post("/predictions/order")
def predict_one(order: OrderInput):
    return _safe(risk_prediction.predict_order, order.model_dump())


@router.post("/predictions/batch")
def predict_batch(payload: BatchInput, dataset_id: Optional[str] = None):
    if bool(payload.order_ids) == bool(payload.orders):
        raise HTTPException(status_code=422, detail="order_ids 与 orders 必须二选一")
    orders = [o.model_dump() for o in payload.orders] if payload.orders else None
    return _safe(risk_prediction.predict_orders, payload.order_ids, orders, db_path=_db(dataset_id))


@router.get("/sellers/ranking")
def sellers_ranking(sort_by: str = "excess", top_n: int = Query(20, ge=1, le=201),
                    filters: Dict[str, Any] = Depends(get_filters)):
    try:
        fo = query_orders(_clean(filters), db_path=filters["_db_path"])
        g = rank_by_strategy(seller_governance(fo), sort_by)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    top = g.head(top_n).copy()
    for c in ["rate", "ci_lo", "ci_hi", "benchmark", "expected", "_excess",
              "rate_smooth", "excess_smooth"]:
        top[c] = top[c].round(2)
    return {
        "scope": {k: v for k, v in filters.items() if not k.startswith("_")}, "sort_by": sort_by,
        "reference_basis": "当前筛选范围内 LOSO 同业基准",
        "total_qualified": int(len(g)), "rows": top.to_dict("records"),
    }


@router.get("/simulator/seller-allocation")
def seller_allocation(capacity: int = Query(20, ge=1, le=201), sort_by: str = "excess",
                      target_coverage: Optional[float] = Query(0.8, gt=0, le=1),
                      filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(strategy_simulator.seller_allocation, capacity, sort_by, target_coverage,
                 filters, **_dbkw(filters))


@router.get("/simulator/delivery-promise")
def delivery_promise(transport_days_saved: float = Query(0.0, ge=0, le=30),
                     approve_ship_reduction: float = Query(0.0, ge=0, le=1),
                     promised_days_adjustment: float = Query(0.0, ge=-15, le=15),
                     category: Optional[str] = None, customer_state: Optional[str] = None,
                     dataset_id: Optional[str] = None):
    return _safe(strategy_simulator.delivery_promise_simulation, transport_days_saved,
                 approve_ship_reduction, promised_days_adjustment, category, customer_state,
                 db_path=_db(dataset_id))


@router.get("/simulator/callback-capacity")
def callback_capacity(capacity: int = Query(150, ge=1, le=10000),
                      sort_by: str = "model_risk", seed: int = 42,
                      dataset_id: Optional[str] = None):
    return _safe(strategy_simulator.callback_capacity_simulation, capacity, sort_by, seed,
                 db_path=_db(dataset_id))


# ---------------------------------------------------------------------------
# P3「03 订单风险与客户干预」
# ---------------------------------------------------------------------------

@router.get("/orders/timing/audit")
def timing_audit(dataset_id: Optional[str] = None):
    """P3.0 预测时点与目标人群审计的 9 项基准复算。"""
    return _safe(prediction_timing.audit_prediction_timing, db_path=_db(dataset_id))


@router.get("/orders/samples")
def order_samples(dataset_id: Optional[str] = None):
    """四类真实历史订单示例（隐藏评价结果与评论字段）。"""
    return _safe(callback_analysis.sample_orders, db_path=_db(dataset_id))


@router.post("/orders/assess")
def assess_order(payload: SingleAssessmentInput):
    return _safe(callback_analysis.assess_single_order, payload.order.model_dump(),
                 payload.model_version, payload.scope_tag, payload.review_status_as_of)


@router.get("/orders/callback/dates")
def callback_dates(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(callback_analysis.available_dates, filters, **_dbkw(filters))


@router.get("/orders/callback/batch")
def callback_batch(as_of_date: str, capacity: int = Query(100, ge=1, le=5000),
                   model_version: str = Query("v1.2", pattern=r"^v1\.[012]$"),
                   filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(callback_analysis.callback_batch, as_of_date, capacity, filters,
                 model_version, **_dbkw(filters))


@router.post("/orders/callback/import")
def callback_import(payload: CsvImportInput):
    return _safe(callback_analysis.import_csv_assessment, payload.rows, payload.model_version)


@router.get("/orders/history/validation")
def history_validation(capacity: int = Query(100, ge=1, le=500), seed: int = 42,
                       model_version: str = Query("v1.2", pattern=r"^v1\.[12]$"),
                       filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(callback_analysis.history_validation, filters, capacity, seed,
                 model_version=model_version, **_dbkw(filters))


# ---------------------------------------------------------------------------
# P3.5「逾期订单预警」（签收前规则预警）
# ---------------------------------------------------------------------------

@router.get("/orders/overdue/audit")
def overdue_audit(dataset_id: Optional[str] = Query(None)):
    """当前数据集订单生命周期状态审计与统计建模可行性结论。"""
    return _safe(lambda: {
        "raw_order_audit": overdue_warning.audit_dataset_order_status(_db(dataset_id)),
        "modeling_feasibility": overdue_warning.modeling_feasibility_audit(),
    })


@router.get("/orders/overdue/dates")
def overdue_dates(filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(overdue_warning.overdue_dates, filters, **_dbkw(filters))


@router.get("/orders/overdue/alerts")
def overdue_alerts(as_of_date: str, capacity: int = Query(50, ge=1, le=500),
                   cooldown_days: int = Query(7, ge=0, le=30),
                   lookback_days: int = Query(30, ge=0, le=60),
                   strategy: str = Query("first_contact_priority",
                                         pattern=r"^(first_contact_priority|rule_tier_stage|overdue_days_only|waited_days_only|random)$"),
                   escalation_override: bool = Query(True), seed: int = 42,
                   filters: Dict[str, Any] = Depends(get_filters)):
    return _safe(overdue_warning.overdue_alert, as_of_date, capacity, cooldown_days, filters,
                 lookback_days=lookback_days, strategy=strategy,
                 escalation_override=escalation_override, seed=seed, **_dbkw(filters))


@router.get("/orders/overdue/risk-by-day")
def overdue_risk_by_day(max_days: int = Query(30, ge=1, le=60),
                        dataset_id: Optional[str] = None):
    return _safe(overdue_warning.overdue_risk_by_day, max_days=max_days, db_path=_db(dataset_id))


@router.get("/orders/overdue/strategy-comparison")
def overdue_strategy_comparison(start_date: str = "2018-01-01", end_date: str = "2018-08-31",
                                capacity: int = Query(50, ge=1, le=200),
                                cooldown_days: int = Query(7, ge=0, le=30), seed: int = 42,
                                escalation_override: bool = Query(True),
                                random_seeds: int = Query(100, ge=1, le=100),
                                filters: Dict[str, Any] = Depends(get_filters)):
    if start_date > end_date:
        raise HTTPException(status_code=422, detail="开始日期晚于结束日期")
    return _safe(overdue_warning.overdue_strategy_comparison, start_date, end_date,
                 capacity, cooldown_days, seed, filters,
                 escalation_override=escalation_override, random_seeds=random_seeds,
                 **_dbkw(filters))


@router.get("/orders/overdue/sensitivity")
def overdue_sensitivity(random_seeds: int = Query(20, ge=1, le=100),
                        dataset_id: Optional[str] = None):
    """按需运行参数敏感性网格（不默认加载，避免首屏耗时）。"""
    return _safe(overdue_warning.overdue_strategy_sensitivity, random_seeds=random_seeds,
                 write_report=False, db_path=_db(dataset_id))


@router.get("/orders/overdue/period-validation")
def overdue_period_validation(random_seeds: int = Query(100, ge=1, le=100),
                              dataset_id: Optional[str] = None):
    """按需运行 1–4 月 / 5–8 月时间分段验证。"""
    return _safe(overdue_warning.overdue_strategy_period_validation,
                 random_seeds=random_seeds, write_report=False, db_path=_db(dataset_id))

