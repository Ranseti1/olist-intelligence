"""报告生成底层接口（P1 提供动态数据导出，P6 扩展 PDF / Excel 报告中心）。

所有内容由当前筛选与模型实时计算，禁止把历史固定结论写死在报告中。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from analytics import diagnostics, risk_prediction, strategy_simulator
from analytics.seller_governance import seller_governance

ROOT = Path(__file__).resolve().parent.parent


def build_diagnostic_report(filters: Optional[Dict[str, Any]] = None,
                            seller_capacity: int = 20) -> Dict[str, Any]:
    """按当前筛选动态组装经营诊断报告数据。"""
    return {
        "scope": filters or {},
        "overview": diagnostics.overview(filters),
        "bad_reviews": diagnostics.bad_review_breakdown(filters, "is_delayed"),
        "promise": diagnostics.promise_diagnostics(filters),
        "topics": diagnostics.topic_diagnostics(filters),
        "seller_allocation": strategy_simulator.seller_allocation(capacity=seller_capacity),
        "model_info": risk_prediction.model_info(),
        "note": "全部数值由程序按筛选条件实时计算；历史数据回放，不表示今日经营情况",
    }


def export_seller_list(out_path: Path, capacity: int = 20, sort_by: str = "excess") -> Path:
    """导出当前策略下的商家重点调查名单 CSV。"""
    from analytics.data_pipeline import DEFAULT_DB, load_duckdb
    con = load_duckdb(DEFAULT_DB)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
    finally:
        con.close()
    g = seller_governance(fo)
    col = {"excess": "_excess", "excess_smooth": "excess_smooth", "rate": "rate", "bad": "bad"}[sort_by]
    top = g.sort_values(col, ascending=False).head(capacity).copy()
    top["excess"] = top["_excess"].round(2)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    top.drop(columns=["_excess"]).to_csv(out, index=False, encoding="utf-8-sig")
    return out


def export_diagnostic_json(out_path: Path, filters: Optional[Dict[str, Any]] = None) -> Path:
    report = build_diagnostic_report(filters)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return out

