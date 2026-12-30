"""P4 商家治理 API：概览、调查优先级、诊断、资源配置与时间外验证。

所有端点严格绑定当前活动数据集版本，禁止回退演示商家排名。
"""
from __future__ import annotations

import csv
import io
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from analytics import seller_governance_service as SGS
from backend.app.core.datasets import dataset_context

router = APIRouter(prefix="/api/v1/sellers/governance", tags=["olist-seller-governance"])


def _db(request: Request, dataset_id: Optional[str]) -> Any:
    did = dataset_id or request.headers.get("x-olist-dataset")
    try:
        return dataset_context(did)["db_path"]
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _safe(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 明确向前端暴露数据/口径异常，不静默回退演示库
        raise HTTPException(status_code=422, detail=f"商家治理计算失败：{exc}") from exc


@router.get("/context")
def context(request: Request, dataset_id: Optional[str] = None,
            as_of_date: Optional[str] = None,
            min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000)):
    did = dataset_id or request.headers.get("x-olist-dataset")
    try:
        ctx = dataset_context(did)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    audit = _safe(SGS.frame_audit, ctx["db_path"], min_n, as_of_date)
    return {
        "dataset_id": ctx["dataset_id"], "dataset_name": ctx["dataset_name"],
        "dataset_type": ctx["dataset_type"], "dataset_version": ctx["dataset_version"],
        "readonly": ctx["readonly"], "data_cutoff": ctx["data_cutoff"],
        "as_of_date": as_of_date, "min_n": min_n,
        "benchmark_scope": SGS._scope_text(min_n, as_of_date),
        "audit": audit,
        "data_source_policy": "商家治理结果严格由当前活动数据集版本计算，禁止读取历史演示排名作为回退数据",
    }


@router.get("/overview")
def overview(request: Request, dataset_id: Optional[str] = None,
             as_of_date: Optional[str] = None,
             min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000),
             category: Optional[str] = None, seller_state: Optional[str] = None):
    return _safe(SGS.seller_overview, _db(request, dataset_id), min_n, as_of_date, category, seller_state)


@router.get("/priority")
def priority(request: Request, dataset_id: Optional[str] = None,
             as_of_date: Optional[str] = None,
             min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000),
             capacity: int = Query(default=20, ge=1, le=500),
             sort_by: str = Query(default="excess"),
             category: Optional[str] = None, seller_state: Optional[str] = None,
             seller_id: Optional[str] = Query(None, alias="seller_id_query")):
    return _safe(SGS.seller_priority, _db(request, dataset_id), capacity, min_n,
                 sort_by, category, seller_state, seller_id, as_of_date)


@router.get("/priority/export.csv")
def priority_export(request: Request, dataset_id: Optional[str] = None,
                    as_of_date: Optional[str] = None,
                    min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000),
                    capacity: int = Query(default=20, ge=1, le=500),
                    sort_by: str = Query(default="excess"),
                    category: Optional[str] = None, seller_state: Optional[str] = None,
                    seller_id: Optional[str] = Query(None, alias="seller_id_query")):
    res = _safe(SGS.seller_priority, _db(request, dataset_id), capacity, min_n,
                sort_by, category, seller_state, seller_id, as_of_date)
    rows = res["export_rows"]
    buf = io.StringIO()
    fields = ["rank", "single_seller_id", "seller_state", "main_category", "n", "bad",
              "rate", "ci_lo", "ci_hi", "benchmark", "benchmark_level", "expected",
              "excess", "excess_smooth", "fallback_cells", "n_cells"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return Response(content=("\ufeff" + buf.getvalue()).encode("utf-8"),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="seller_investigation_list.csv"'})


@router.get("/diagnosis")
def diagnosis(request: Request, seller_id: str,
              dataset_id: Optional[str] = None, as_of_date: Optional[str] = None,
              min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000)):
    return _safe(SGS.seller_diagnosis, _db(request, dataset_id), seller_id, min_n, as_of_date)


@router.get("/capacity")
def capacity(request: Request, dataset_id: Optional[str] = None,
             as_of_date: Optional[str] = None,
             min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000),
             capacity: int = Query(default=20, ge=1, le=500),
             target_coverage: float = Query(default=0.8, gt=0, le=1),
             random_seeds: int = Query(default=SGS.RANDOM_SEEDS, ge=100, le=500)):
    return _safe(SGS.capacity_comparison, _db(request, dataset_id), capacity, min_n,
                 target_coverage, random_seeds, as_of_date)


@router.get("/temporal")
def temporal(request: Request, dataset_id: Optional[str] = None,
             min_n: int = Query(default=SGS.DEFAULT_MIN_N, ge=20, le=2000),
             capacity: int = Query(default=20, ge=1, le=100),
             random_seeds: int = Query(default=SGS.RANDOM_SEEDS, ge=100, le=500)):
    return _safe(SGS.temporal_validation, _db(request, dataset_id), min_n, capacity, random_seeds)

