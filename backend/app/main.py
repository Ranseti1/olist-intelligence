"""DecisionFlow 统一平台 FastAPI 入口（P3.7.5 / H4 Olist）。

启动：python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
端口与 CORS 环境变量见 README.md。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from backend.app.api.data_management import router as data_router
from backend.app.api.reports import router as reports_router
from backend.app.api.routes import router
from backend.app.api.seller_governance import router as seller_governance_router
from backend.app.api.strategy_lab import router as strategy_lab_router
from backend.app.core.config import (
    API_TITLE, API_VERSION, CORS_ORIGINS, 
    PRODUCT_NAME, ROOT,
)

app = FastAPI(
    title=API_TITLE,
    version=API_VERSION,
    description="DecisionFlow — 企业经营分析与策略决策平台（Olist 独立版）",
)


@app.middleware("http")
async def olist_namespace_alias(request, call_next):
    """将 /api/v1/olist/* 映射到既有的 /api/v1/*，为多工作空间命名空间预留统一入口。"""
    path = request.scope.get("path", "")
    if path.startswith("/api/v1/olist/"):
        request.scope["path"] = "/api/v1/" + path[len("/api/v1/olist/"):]
        if "raw_path" in request.scope:
            request.scope["raw_path"] = request.scope["path"].encode("utf-8")
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(data_router)
app.include_router(seller_governance_router)
app.include_router(strategy_lab_router)
app.include_router(reports_router)
app.include_router(router)


@app.get("/")
def root():
    return {"product": PRODUCT_NAME, "version": API_VERSION,
            "docs": "/docs", "api_prefix": "/api/v1",
            "workspace": "olist"}


SAMPLE_REPORTS = [
    ("olist_executive_summary.pdf", "电商经营治理 · 一页管理层摘要", "olist", 1),
    ("olist_business_diagnostics.pdf", "电商经营治理 · 经营诊断报告", "olist", 5),
    ("olist_seller_governance.pdf", "电商经营治理 · 商家治理报告", "olist", 1),
    ("olist_strategy_comparison.pdf", "电商经营治理 · 策略比较报告", "olist", 1),
]
SAMPLE_DIR = ROOT / "assets" / "report_samples"


@app.get("/api/v1/sample-reports")
def sample_reports():
    """P7.1 首页示例报告入口：仅公开演示数据与聚合指标的样例 PDF。"""
    return {"items": [
        {"filename": fn, "label": label, "workspace": ws, "pages": pages,
         "url": f"/api/v1/sample-reports/{fn}"}
        for fn, label, ws, pages in SAMPLE_REPORTS
        if (SAMPLE_DIR / fn).exists()
    ]}


@app.get("/api/v1/sample-reports/{filename}")
def sample_report_file(filename: str):
    meta = next((m for m in SAMPLE_REPORTS if m[0] == filename), None)
    if not meta:
        raise HTTPException(status_code=404, detail="未知示例报告")
    p = SAMPLE_DIR / filename
    if not p.exists():
        raise HTTPException(status_code=404, detail="示例报告尚未生成")
    return FileResponse(str(p), media_type="application/pdf", filename=filename)
