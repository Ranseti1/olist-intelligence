from __future__ import annotations

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from analytics import report_center as RC
from backend.app.core import reports as R
from backend.app.core.datasets import dataset_context

router = APIRouter(prefix="/api/v1/reports", tags=["decisionflow-report-center"])


def _err(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/catalog")
def catalog(workspace_id: str = Query("olist", pattern="^(olist)$")):
    return {
        "workspace_id": workspace_id,
        "templates": R.REPORT_TYPES[workspace_id],
        "recent_reports": R.list_reports(workspace_id),
        "rules": {
            "rule_engine": "规则引擎自动撰写，不接入大模型",
            "snapshot": "生成时固化指标、结论与图表数据；旧报告不依赖当前活动数据集重算",
            "no_sensitive_detail": "报告默认只含聚合结果，客户级明细走明确名单导出入口",
        },
    }


@router.get("")
def reports_list(workspace_id: str = Query("olist", pattern="^(olist)$")):
    return {"workspace_id": workspace_id, "reports": R.list_reports(workspace_id)}


@router.post("/generate")
def generate(request: Request, payload: Dict[str, Any]):
    ws = str(payload.get("workspace_id") or "olist")
    if ws != "olist":
        raise HTTPException(status_code=422, detail="仅支持 Olist")
    rt = str(payload.get("report_type") or "executive_summary")
    if rt not in RC.BUILDERS:
        raise HTTPException(status_code=422, detail=f"未知 Olist 报告模板：{rt}")
    try:
        ctx = dataset_context(payload.get("dataset_id") or request.headers.get("x-olist-dataset"))
        filters = {
            "period_mode": payload.get("period_mode", "all"),
            "month": payload.get("month"), "quarter": payload.get("quarter"),
            "start_month": payload.get("start_month"), "end_month": payload.get("end_month"),
            "category": payload.get("category"), "customer_state": payload.get("customer_state"),
            "seller_state": payload.get("seller_state"),
            "business_as_of": payload.get("business_as_of"),
        }
        scenario_ids = [str(x) for x in (payload.get("scenario_ids") or [])]
        built = RC.BUILDERS[rt](
            filters=filters, report_name=payload.get("report_name"), scenario_ids=scenario_ids,
            db_path=ctx["db_path"], dataset_id=ctx["dataset_id"], dataset_version=ctx["dataset_version"],
        )
        report = R.create_report(built)
        artifacts = R.render_all(report)
        paths = R.save_artifacts(ws, report["report_id"], artifacts)
        return {**report, "artifacts": {k: v for k, v in paths.items()}}
    except R.ReportError as exc:
        raise _err(exc) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise _err(exc) from exc


@router.get("/{report_id}")
def report_detail(report_id: str, workspace_id: Optional[str] = Query(None)):
    try:
        return R.get_report(report_id, workspace_id)
    except R.ReportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{report_id}/download")
def download(report_id: str, format: str = Query("pdf", pattern="^(pdf|xlsx|csv|json)$")):
    try:
        report = R.get_report(report_id)
        if format == "json":
            body = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
        else:
            body = R.load_artifact(report["workspace_id"], report_id, format)
        media = {"pdf": "application/pdf", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                 "csv": "text/csv; charset=utf-8", "json": "application/json; charset=utf-8"}[format]
        return Response(content=body, media_type=media,
                        headers={"Content-Disposition": f'attachment; filename="{report_id}.{format}"'})
    except R.ReportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{report_id}/copy")
def copy(report_id: str, payload: Optional[Dict[str, Any]] = None):
    try:
        return R.copy_report(report_id, (payload or {}).get("report_name"))
    except R.ReportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{report_id}")
def delete(report_id: str):
    try:
        return R.delete_report(report_id)
    except R.ReportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{report_id}/regenerate")
def regenerate(request: Request, report_id: str):
    """使用当前活动数据集生成新报告，旧报告及产物保持不变。"""
    try:
        old = R.get_report(report_id, "olist")
    except R.ReportError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    rt = old["report_type"]
    if rt not in RC.BUILDERS:
        raise HTTPException(status_code=422, detail="该模板不支持重新生成")
    ctx = dataset_context(request.headers.get("x-olist-dataset"))
    filters = dict(old.get("filters") or {})
    filters.pop("start_month", None)
    filters.pop("end_month", None)
    period = old.get("reporting_period") or {}
    if period.get("mode") == "custom" and period.get("start_month"):
        filters["start_month"], filters["end_month"] = period["start_month"], period["end_month"]
    try:
        built = RC.BUILDERS[rt](
            filters=filters, report_name=old["report_name"] + " · 重算",
            scenario_ids=old.get("scenario_ids") or [],
            db_path=ctx["db_path"], dataset_id=ctx["dataset_id"], dataset_version=ctx["dataset_version"],
        )
        built["parent_report_id"] = old["report_id"]
        report = R.create_report(built)
        artifacts = R.render_all(report)
        paths = R.save_artifacts("olist", report["report_id"], artifacts)
        return {**report, "artifacts": paths, "source_report_id": old["report_id"]}
    except (ValueError, KeyError, TypeError, R.ReportError) as exc:
        raise _err(exc) from exc
