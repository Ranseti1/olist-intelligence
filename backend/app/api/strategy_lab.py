"""P5 策略实验室与方案保存/比较 API（严格绑定活动数据集版本）。"""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from analytics import strategy_lab as SL
from backend.app.core import scenarios as SC
from backend.app.core.datasets import dataset_context

router = APIRouter(prefix="/api/v1", tags=["decisionflow-strategy-lab"])


def _ctx(request: Request, dataset_id: Optional[str]) -> Dict[str, Any]:
    did = dataset_id or request.headers.get("x-olist-dataset")
    try:
        return dataset_context(did)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _err(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/lab/catalog")
def lab_catalog():
    return {
        "strategy_types": SL.STRATEGY_TYPES,
        "scenarios": [
            {"type": "callback_allocation", "title": "客服回访资源分配", "subtitle": "今天只能回访 50 单，应该优先联系谁？",
             "inputs": ["业务日期", "每日回访单量", "风险范围", "调查策略"],
             "reuse": "P3.4 V1.2 严格时间外验证 + P3.6 批次名单"},
            {"type": "overdue_disposition", "title": "逾期订单处置", "subtitle": "如何减少重复联系并覆盖更多风险单？",
             "inputs": ["每日联系容量", "联系冷却期", "首次联系优先", "风险升级突破冷却期"],
             "reuse": "P3.6 逾期预警回放引擎"},
            {"type": "seller_investigation", "title": "商家调查资源分配", "subtitle": "本月只能调查 20 家，应该优先调查谁？",
             "inputs": ["调查容量", "最低订单量", "调查目标", "观察时间范围"],
             "reuse": "P4.1 严格时间快照与候选池诊断引擎"},
            {"type": "delivery_promise_recompute", "title": "配送承诺情景分析", "subtitle": "调整承诺天数后，历史超承诺率如何变？",
             "inputs": ["基准情景承诺天数", "情景承诺天数", "品类/州筛选"],
             "reuse": "历史订单分类重算，无因果主张"},
        ],

    }


@router.post("/lab/run")
def lab_run(request: Request, payload: Dict[str, Any]):
    ctx = _ctx(request, payload.get("dataset_id"))
    st = str(payload.get("strategy_type") or "")
    if st not in SL.STRATEGY_TYPES or st == "marketing_budget":
        raise HTTPException(status_code=422, detail="未知 Olist 策略场景")
    try:
        res = SL.run_scenario(st, dict(payload.get("parameters") or {}), ctx["db_path"],
                              dataset_id=ctx["dataset_id"], dataset_version=ctx["dataset_version"])
    except (ValueError, KeyError, TypeError) as exc:
        raise _err(exc) from exc
    runtime_as_of = res.get("parameters", {}).get("business_date") or res.get("business_as_of") or None
    res["result_snapshot"] = {
        **(res.get("result_snapshot") or {}),
        "runtime_business_as_of": runtime_as_of,
        "runtime_dataset_version": ctx["dataset_version"],
    }
    return SL.json_safe({
        **res,
        "dataset_id": ctx["dataset_id"], "dataset_name": ctx["dataset_name"],
        "dataset_version": ctx["dataset_version"], "readonly": ctx["readonly"],
        "model_version": "v1.2" if st == "callback_allocation" else "research",
        "business_as_of": res.get("parameters", {}).get("business_date") or res.get("business_as_of"),
        "data_source_policy": "策略计算严格由当前活动数据集版本驱动，禁止回退演示排名或跨工作空间混用",
    })


@router.post("/lab/export.csv")
def lab_export(request: Request, payload: Dict[str, Any]):
    ctx = _ctx(request, payload.get("dataset_id"))
    st = str(payload.get("strategy_type") or "")
    try:
        res = SL.run_scenario(st, dict(payload.get("parameters") or {}), ctx["db_path"],
                              dataset_id=ctx["dataset_id"], dataset_version=ctx["dataset_version"])
    except (ValueError, KeyError, TypeError) as exc:
        raise _err(exc) from exc
    rows = res.get("export_rows") or []
    if not rows:
        raise HTTPException(status_code=422, detail="当前场景没有可导出的名单（请增大容量或调整日期/筛选条件）")
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()), extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return Response(content=("\ufeff" + buf.getvalue()).encode("utf-8"),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="decisionflow_{st}.csv"'})


@router.get("/scenarios")
def scenarios_list(workspace_id: str = Query("olist", pattern="^(olist)$"),
                   strategy_type: Optional[str] = None):
    return {"workspace_id": workspace_id,
            "scenarios": SC.list_scenarios(workspace_id, strategy_type),
            "fields": list(SC.FIELDS)}


@router.post("/scenarios")
def scenarios_create(payload: Dict[str, Any]):
    try:
        return SC.create_scenario(payload)
    except SC.ScenarioError as exc:
        raise _err(exc) from exc


@router.post("/scenarios/compare")
def scenarios_compare(payload: Dict[str, Any]):
    try:
        return SC.compare_scenarios(list(payload.get("scenario_ids") or []), payload.get("current_context"))
    except SC.ScenarioError as exc:
        raise _err(exc) from exc


@router.get("/scenarios/export.csv")
def scenarios_export(workspace_id: str = Query("olist", pattern="^(olist)$"),
                     scenario_ids: Optional[str] = None):
    ids = [x.strip() for x in (scenario_ids or "").split(",") if x.strip()] or None
    return Response(content=SC.export_scenarios_csv(workspace_id, ids),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="decisionflow_{workspace_id}_scenarios.csv"'})


@router.put("/scenarios/{scenario_id}/rename")
def scenarios_rename(scenario_id: str, payload: Dict[str, Any]):
    try:
        return SC.rename_scenario(scenario_id, payload.get("scenario_name"))
    except SC.ScenarioError as exc:
        raise _err(exc) from exc


@router.post("/scenarios/{scenario_id}/copy")
def scenarios_copy(scenario_id: str, payload: Optional[Dict[str, Any]] = None):
    try:
        return SC.copy_scenario(scenario_id, (payload or {}).get("scenario_name"))
    except SC.ScenarioError as exc:
        raise _err(exc) from exc


@router.delete("/scenarios/{scenario_id}")
def scenarios_delete(scenario_id: str):
    try:
        return SC.delete_scenario(scenario_id)
    except SC.ScenarioError as exc:
        raise _err(exc) from exc
