"""P6 Olist 报告构建层：全部指标由当前活动数据集版本动态计算并固化为快照。

规则引擎自动撰写，不接入大模型；无数据月份不生成虚假 0% 与经营建议；
小样本关闭不可靠结论；可比上期存在时才展示环比。
"""
from __future__ import annotations

import calendar
import functools
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from analytics import diagnostics as D
from analytics import seller_governance_service as SG
from analytics.data_pipeline import DEFAULT_DB, load_duckdb
from backend.app.core import scenarios as SC
from backend.app.core.config import ROOT

CACHE_DIR = ROOT / "data" / "report_cache"

METRIC_DICT: Dict[str, Dict[str, str]] = {
    "n_orders": {"label": "有效送达订单", "definition": "fact_orders 中当前筛选周期的有效送达订单数"},
    "n_scored": {"label": "有评价订单", "definition": "有效送达订单中具备有效评价的订单数（差评率分母）"},
    "negative_rate_pct": {"label": "差评率", "definition": "差评订单数 / 有评价订单数 × 100%"},
    "delayed_rate_pct": {"label": "延迟率", "definition": "按原预计送达日判定延迟的订单数 / 有效送达订单数 × 100%"},
    "delayed_negative_rate_pct": {"label": "延迟订单差评率", "definition": "延迟且有评价订单中的差评占比"},
    "ontime_negative_share_pct": {"label": "准时订单差评贡献度", "definition": "未延迟差评数 / 全部差评数 × 100%"},
    "high_risk_sellers": {"label": "正向超额差评商家", "definition": "严格同级基准下正向超额差评 > 0 的合格商家数"},
    "qualified_sellers": {"label": "合格商家", "definition": "单卖家有评价订单且订单数 ≥ 最低合格样本量的商家数"},
    "top20_coverage_pct": {"label": "Top20 历史超额差评覆盖率", "definition": "前 20 家商家正向超额差评合计 / 全体正向超额差评合计"},
    "item_sales_brl": {"label": "商品销售额（BRL）", "definition": "当前筛选周期内有效订单 item_price 合计"},
    "avg_fulfillment_days": {"label": "平均履约天数", "definition": "下单至签收平均总天数"},
    "dq_time_anomaly_orders": {"label": "时间异常订单", "definition": "有评分有效订单中任意时间先后异常计数"},
}


def _m(val: Any, unit: str = "", note: str = "") -> Dict[str, Any]:
    return {"value": val, "unit": unit, "note": note}


def _month_list(start: str, end: str) -> List[str]:
    y, m = int(start[:4]), int(start[5:7])
    ey, em = int(end[:4]), int(end[5:7])
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _shift_month(month: str, delta: int) -> str:
    y, m = int(month[:4]), int(month[5:7]) + delta
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    return f"{y:04d}-{m:02d}"


def _period_config(filters: Dict[str, Any], db_path) -> Dict[str, Any]:
    f = dict(filters or {})
    mode = str(f.get("period_mode") or "all")
    con = load_duckdb(db_path)
    try:
        months = [r[0] for r in con.execute('SELECT DISTINCT "month" FROM fact_orders ORDER BY "month"').fetchall() if r[0]]
    finally:
        con.close()
    data_min, data_max = (months[0], months[-1]) if months else (None, None)
    cur_start, cur_end, label, prev = None, None, "全量历史数据", None
    if mode == "month":
        cur_start = cur_end = str(f.get("month") or data_max or "")
        label = f"{cur_start} 月度"
        prev = (_shift_month(cur_start, -1), _shift_month(cur_start, -1))
    elif mode == "quarter":
        q = str(f.get("quarter") or "")
        if len(q) >= 7 and "Q" in q.upper():
            y, qi = int(q[:4]), int(q.upper().split("Q")[1])
            cur_start = f"{y:04d}-{(qi - 1) * 3 + 1:02d}"
            cur_end = f"{y:04d}-{qi * 3:02d}"
            label = f"{q.upper()} 季度"
            span = _month_list(cur_start, cur_end)
            prev = (_shift_month(span[0], -len(span)), _shift_month(span[-1], -len(span)))
    elif mode == "custom":
        cur_start = f.get("start_month") or data_min
        cur_end = f.get("end_month") or data_max
        label = f"{cur_start or '—'} ~ {cur_end or '—'} 自定义周期"
        if cur_start and cur_end:
            span = _month_list(cur_start, cur_end)
            prev = (_shift_month(span[0], -len(span)), _shift_month(span[-1], -len(span)))
    else:
        mode = "all"
        cur_start, cur_end = data_min, data_max
        label = f"全量历史数据（{data_min or '—'} ~ {data_max or '—'}）"
    out_filters = {k: v for k, v in f.items()
                   if k in ("category", "customer_state", "seller_state")
                   and v is not None and str(v).strip() != ""}
    if cur_start:
        out_filters["start_month"] = cur_start
    if cur_end:
        out_filters["end_month"] = cur_end
    return {
        "mode": mode, "label": label, "start_month": cur_start, "end_month": cur_end,
        "comparison_period": None if not prev else {"start_month": prev[0], "end_month": prev[1],
                                                   "label": f"{prev[0]} ~ {prev[1]}"},
        "filters": out_filters,
    }


@functools.lru_cache(maxsize=16)
def _cached_seller_curve(db_path: str, mtime_ns: int) -> str:
    return json.dumps(SG.seller_overview(db_path), ensure_ascii=False, default=str)


def _chart_seller_curve(filters: Dict[str, Any], db_path) -> Dict[str, Any]:
    """本期商家覆盖曲线：严格跟随当前报告周期、品类与州筛选，分母为本期正向超额差评合计。"""
    fo = D.query_orders(filters, db_path=db_path)
    g = D.seller_governance(fo)
    rows = []
    if not g.empty:
        ex = g["_excess"].astype(float).clip(lower=0)
        tot = float(ex.sum())
        if tot > 0:
            cum = ex.sort_values(ascending=False).cumsum() / tot * 100
            for k in list(range(1, min(21, len(cum) + 1))) + ([30, 50] if len(cum) >= 50 else []):
                if k <= len(cum):
                    rows.append({"label": str(k), "x": k, "coverage_pct": round(float(cum.iloc[k - 1]), 2)})
    return {
        "title": "本期商家调查覆盖曲线（超额差评量优先）", "type": "line",
        "x_axis": "value", "x_label": "调查容量（家）",
        "series": [{"key": "coverage_pct", "label": "本期覆盖率 %"}],
        "rows": rows, "note": "严格跟随本期报告筛选；分母为本期候选商家正向超额差评合计，非全体未来覆盖；横轴按实际调查家数等比例绘制",
        "scope": "本期筛选口径",
    }


def _chart_seller_curve_full(db_path) -> Dict[str, Any]:
    """固定历史参考曲线：明确标注全量历史参考，不随当前报告筛选变化。"""
    mtime = os.stat(db_path).st_mtime_ns
    so = json.loads(_cached_seller_curve(str(db_path), mtime))
    rows = [{"label": str(p.get("capacity")), "x": int(p.get("capacity")),
             "coverage_pct": p.get("coverage_pct")}
            for p in (so.get("coverage_curve") or [])[:30] if p.get("capacity") is not None]
    return {
        "title": "全量历史参考 · 商家调查覆盖曲线", "type": "line",
        "x_axis": "value", "x_label": "调查容量（家）",
        "series": [{"key": "coverage_pct", "label": "全量历史覆盖率 %"}],
        "rows": rows, "note": "全量历史参考，不随本期筛选变化；仅用于与本期表现对照，非本期经营发现；横轴按实际调查家数等比例绘制",
        "scope": "全量历史参考",
    }


def _temporal_windows(db_path, min_n: int = 100, capacity: int = 20) -> Optional[List[Dict[str, Any]]]:
    """严格时间快照 33–47s，按数据文件 mtime 固化磁盘缓存，避免每次生成报告重复计算。"""
    try:
        mtime = os.stat(db_path).st_mtime_ns
        key = f"{os.path.basename(str(db_path))}_{mtime}_{min_n}_{capacity}"
        p = CACHE_DIR / f"temporal_{key}.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8")).get("windows")
        data = SG.temporal_validation(db_path, min_n=min_n, capacity=capacity)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
        return data.get("windows")
    except Exception:
        return None


def _core_metrics(filters: Dict[str, Any], db_path) -> Dict[str, Any]:
    ov = D.overview(filters, db_path=db_path)
    return {
        "n_orders": ov["n_orders"],
        "n_scored": ov["n_scored"],
        "n_negative": ov["n_negative"],
        "n_delayed_negative": ov["n_delayed_negative"],
        "n_ontime_negative": ov["n_ontime_negative"],
        "n_delayed_scored": ov["n_delayed_scored"],
        "n_ontime_scored": ov["n_ontime_scored"],
        "negative_rate_pct": ov["negative_rate_pct"],
        "delayed_rate_pct": ov["delayed_rate_pct"],
        "delayed_negative_rate_pct": ov["delayed_negative_rate_pct"],
        "ontime_negative_rate_pct": ov["ontime_negative_rate_pct"],
        "delayed_negative_share_pct": ov["delayed_negative_share_pct"],
        "ontime_negative_share_pct": ov["ontime_negative_share_pct"],
        "qualified_sellers": ov["qualified_sellers"],
        "high_risk_sellers": ov["high_risk_sellers"],
        "positive_excess_total": ov["positive_excess_total"],
        "top20_coverage_pct": ov["top20_coverage_pct"],
        "item_sales_brl": ov["item_sales_brl"],
        "avg_fulfillment_days": ov["avg_fulfillment_days"],
        "dq_time_anomaly_orders": ov["dq_time_anomaly_orders"],
        "data_status": ov["data_status"],
        "data_range": ov["data_range"],
        "auto_insights": ov["auto_insights"],
    }


def _chart_trend(filters: Dict[str, Any], db_path) -> Dict[str, Any]:
    tr = D.metrics_trends(filters, db_path=db_path)
    rows = []
    for r in tr.get("rows") or []:
        small = bool(r.get("is_low_sample")) or r.get("sample_status") == "小样本"
        rows.append({"label": r["month"] + ("*" if small else ""),
                     "month": r["month"], "negative_rate_pct": r["negative_rate_pct"],
                     "delayed_rate_pct": r["delayed_rate_pct"], "n_orders": r["n_orders"],
                     "n_scored": r["n_scored"], "is_complete_month": r["is_complete_month"],
                     "sample_status": r["sample_status"], "is_low_sample": small})
    return {
        "title": "月度差评率与延迟率趋势（柱形为当月有效订单数）", "type": "line",
        "series": [{"key": "negative_rate_pct", "label": "差评率 %"},
                   {"key": "delayed_rate_pct", "label": "延迟率 %"}],
        "secondary_bar_key": "n_orders", "secondary_bar_label": "有效订单数",
        "rows": rows,
        "note": "灰色柱形表示当月有效订单数；* 标注小样本月份（有效订单或有评价订单 < 30），"
                "早期高延迟率应结合样本量解读。" + str(tr.get("note") or ""),
    }


def _chart_bad_source(filters: Dict[str, Any], db_path) -> Dict[str, Any]:
    br = D.bad_review_breakdown(filters, "is_delayed", db_path=db_path)
    rows = [{"label": str(r.get("label") or r.get("value")),
             "share_pct": r.get("share_pct"), "bad": r.get("bad"), "n": r.get("n"),
             "rate_pct": r.get("rate_pct")} for r in br]
    return {
        "title": "差评来源贡献度（延迟 / 未延迟）", "type": "bar",
        "series": [{"key": "share_pct", "label": "差评贡献 %"}],
        "rows": rows, "note": "分母为当前筛选周期全部差评订单",
    }


def _action_rules(m: Dict[str, Any], period_label: str, small_sample: bool) -> List[Dict[str, Any]]:
    if small_sample or m["data_status"] in ("empty", "no_scored"):
        return []
    actions = []
    if (m.get("delayed_rate_pct") or 0) >= 5 and (m.get("delayed_negative_rate_pct") or 0) >= 20:
        actions.append({
            "priority": "P0", "action": "对逾期未签收订单及时分流",
            "basis": f"延迟率 {m['delayed_rate_pct']}%、延迟订单差评率 {m['delayed_negative_rate_pct']}%（n={m['n_delayed_scored']:,}）",
            "scope": period_label,
        })
    if (m.get("top20_coverage_pct") or 0) >= 50 and (m.get("qualified_sellers") or 0) > 20:
        actions.append({
            "priority": "P1", "action": "优先调查正向超额差评集中的重点商家",
            "basis": f"Top20 覆盖 {m['top20_coverage_pct']}% 历史正向超额差评（合格商家 {m['qualified_sellers']} 家）",
            "scope": period_label,
        })
    if (m.get("ontime_negative_share_pct") or 0) >= 50:
        actions.append({
            "priority": "P1", "action": "排查准时订单中的商品质量与服务问题",
            "basis": f"准时订单贡献 {m['ontime_negative_share_pct']}% 差评（{m['n_ontime_negative']:,}/{m['n_negative']:,}）",
            "scope": period_label,
        })
    return actions


def _findings(m: Dict[str, Any], period_label: str, small_sample: bool,
              windows: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    if small_sample or m["data_status"] in ("empty", "no_scored"):
        return []
    out: List[Dict[str, Any]] = []
    if m.get("ontime_negative_share_pct") is not None and m.get("delayed_negative_rate_pct") is not None:
        multiple = round(m["delayed_negative_rate_pct"] / max(m["ontime_negative_rate_pct"] or 0.01, 0.01), 1)
        out.append({
            "title": f"延迟订单差评率 {m['delayed_negative_rate_pct']}%，但 {m['ontime_negative_share_pct']}% 的差评来自未延迟订单",
            "evidence": f"延迟差评 {m['n_delayed_negative']:,}/{m['n_delayed_scored']:,}；"
                        f"未延迟差评 {m['n_ontime_negative']:,}/{m['n_ontime_scored']:,}；延迟差评率为未延迟的 {multiple} 倍",
            "scope": f"{period_label} · 有评价有效订单 {m['n_scored']:,} 笔，差评 {m['n_negative']:,} 条",
        })
    if m.get("top20_coverage_pct") is not None and (m.get("qualified_sellers") or 0) > 20:
        out.append({
            "title": f"前 20 家重点商家覆盖 {m['top20_coverage_pct']}% 的历史正向超额差评",
            "evidence": f"正向超额差评合计 {m['positive_excess_total']}；合格商家 {m['qualified_sellers']} 家，正向超额商家 {m['high_risk_sellers']} 家",
            "scope": f"{period_label} · 单卖家有评价订单且满足最低合格样本量；本期候选商家内部覆盖口径",
        })
    w3 = next((w for w in (windows or []) if (w.get("window") or {}).get("id") == "W3"), None)
    if w3:
        m3 = w3.get("metrics") or {}
        cap = w3.get("candidate_pool_ceiling_pct") or m3.get("candidate_pool_ceiling_pct")
        if cap is not None:
            out.append({
                "title": f"W3 历史商家候选池覆盖上限仅 {cap}%",
                "evidence": "历史候选商家内部可覆盖较高比例未来超额差评，但候选池上限限制全体未来覆盖；"
                            "三个滚动窗口存在重叠，不能解释为全时期稳定优势",
                "scope": "W3 全量演示数据严格时间快照（非自定义周期筛选），历史/未来合格商家见窗口审计",
            })
    return out[:3]


def _kpi_section(m: Dict[str, Any], prev: Optional[Dict[str, Any]], keys: List[str]) -> Dict[str, Any]:
    items = []
    for k in keys:
        val = m.get(k)
        delta = None
        if prev is not None and prev.get(k) is not None and val is not None:
            delta = round(float(val) - float(prev[k]), 2)
        label = METRIC_DICT.get(k, {}).get("label", k)
        suffix = "%" if k.endswith("_pct") else ""
        text = "—" if val is None else f"{val:,.2f}{suffix}" if isinstance(val, float) else f"{val:,}{suffix}"
        if delta is not None:
            text += f"（环比 {delta:+.2f}{suffix}）"
        items.append({"label": label, "value": text, "key": k, "raw_value": val, "delta": delta})
    return {"type": "kpi", "items": items}


SCOPE_LEGEND = {
    "本期经营指标": "严格跟随报告筛选（时间周期、品类、客户州、商家州）",
    "本期差评来源": "严格跟随报告筛选",
    "本期商家表现": "严格跟随报告筛选",
    "历史模型验证": "保留原始验证周期并标注，不随本期筛选重算",
    "W1/W2/W3商家验证": "保留固定历史窗口并标注（窗口互相重叠）",
    "固定历史参考曲线": "明确标注全量历史参考，不随本期筛选变化",
}


def _boundary(report: Dict[str, Any], extra: Optional[List[str]] = None,
              concise: bool = False) -> List[str]:
    period = report.get("reporting_period") or {}
    comp = (report.get("data_completeness") or {})
    if concise:
        # 一页摘要只保留精简边界框，完整口径与去重规则见 docs/methodology.md
        return [
            f"数据集 {report.get('dataset_id')} · v{report.get('dataset_version')} ｜ "
            f"统计周期：{period.get('label')} ｜ 模型 {report.get('model_version')}",
            f"数据完整性：{comp.get('summary', '历史演示数据')}",
            "仅为历史回放与规则触发建议，不构成因果效应估计；仅含聚合结果，不含客户级明细",
            "完整口径、评价去重规则与验证边界见 docs/methodology.md",
        ] + (extra or [])
    items = [
        f"数据集与版本：{report.get('dataset_id')} · v{report.get('dataset_version')}",
        f"统计周期：{period.get('label')}",
        f"业务截止时间：{report.get('business_as_of') or '—'}",
        f"生成时间：{report.get('created_at') or '见报告生成记录'}",
        f"模型版本：{report.get('model_version')}",
        f"数据完整性：{comp.get('summary', '历史演示数据')}",
        "历史验证与因果声明：仅为历史回放与规则触发建议，不构成因果效应估计；配送承诺情景不支持因果解读",
        "报告默认只含聚合结果，不含客户级敏感明细",
        "口径分层：本期经营指标、本期差评来源、本期商家表现严格跟随筛选；历史模型验证、W1/W2/W3 商家验证与固定历史参考曲线保留原口径并标注",
        "评价去重主口径与交叉核验附注见 docs/methodology.md",
    ]
    notice = (report.get("conclusions_snapshot") or {}).get("historical_validation_notice")
    if notice:
        items.append(f"历史验证数据提示：{notice}")
    return items + (extra or [])


def _base_report(report_type: str, report_name: Optional[str], filters: Dict[str, Any],
                 scenario_ids: List[str], db_path, dataset_id: str, dataset_version: int,
                 model_version: str = "v1.2") -> Dict[str, Any]:
    from backend.app.core import reports as R
    P = _period_config(filters, db_path)
    f = P["filters"]
    m = _core_metrics(f, db_path)
    prev = None
    if P["comparison_period"]:
        pf = {k: v for k, v in f.items() if k not in ("start_month", "end_month")}
        pf.update({"start_month": P["comparison_period"]["start_month"],
                   "end_month": P["comparison_period"]["end_month"]})
        pm = _core_metrics(pf, db_path)
        if pm["n_orders"] > 0 and pm["n_scored"] > 0:
            prev = pm
    empty = m["data_status"] == "empty"
    small = (not empty) and (m["n_orders"] < 30 or m["n_scored"] < 30)
    full_dataset = P["mode"] == "all" and not any(f.get(k) for k in ("category", "customer_state", "seller_state"))
    windows = (_temporal_windows(db_path)
               if full_dataset and report_type in ("executive_summary", "seller_governance", "business_diagnostics")
               else None)
    findings = _findings(m, P["label"], small or empty, windows)
    actions = _action_rules(m, P["label"], small or empty)
    chart_trend = _chart_trend(f, db_path)
    chart_source = _chart_bad_source(f, db_path)
    chart_seller = _chart_seller_curve(f, db_path)
    chart_seller_full = _chart_seller_curve_full(db_path)
    # 数据范围不覆盖原历史验证窗口时，明确提示缺少对应验证数据
    historical_notice = None
    if report_type != "strategy_comparison":
        if windows is None and not full_dataset:
            historical_notice = "当前筛选周期未包含 W1/W2/W3 严格时间快照与历史模型验证结果，本期仅呈现筛选范围内指标。"
        elif windows is None:
            historical_notice = "当前活动数据缺少 W1/W2/W3 历史验证所需窗口，已关闭历史验证结论与候选池上限引用。"
    completeness = {
        "summary": "当前周期无有效订单" if empty else (
            "小样本，关闭不可靠结论与经营建议" if small else
            f"有效送达 {m['n_orders']:,} 笔，有评价 {m['n_scored']:,} 笔，时间异常 {m['dq_time_anomaly_orders']:,} 笔"),
        "is_empty": empty, "is_low_sample": small,
        "n_orders": m["n_orders"], "n_scored": m["n_scored"],
        "incomplete_months": [r["label"] for r in chart_trend["rows"] if not r.get("is_complete_month")],
    }
    metrics_snapshot = {k: _m(m.get(k), "%" if k.endswith("_pct") else "", METRIC_DICT.get(k, {}).get("definition", ""))
                        for k in METRIC_DICT}
    metrics_snapshot["n_negative"] = _m(m.get("n_negative"), "", "有评价订单中的差评条数")
    if prev:
        metrics_snapshot["has_comparable_previous_period"] = _m(True, "", P["comparison_period"]["label"])
        metrics_snapshot["previous_period_n_orders"] = _m(prev["n_orders"], "", P["comparison_period"]["label"])
    else:
        metrics_snapshot["has_comparable_previous_period"] = _m(False, "", "无可比上期，环比已隐藏")
    conclusions = {
        "findings": findings, "actions": actions, "metric_dict": METRIC_DICT,
        "sample_warning": small, "empty_warning": empty,
        "scope_legend": SCOPE_LEGEND,
        "historical_validation_notice": historical_notice,
        "has_w1_w3_windows": bool(windows),
        "rule_engine": "规则触发与动态模板，未接入大模型",
    }
    charts = {"charts": [chart_trend, chart_source, chart_seller, chart_seller_full]}
    report = {
        "report_name": report_name or R.REPORT_TYPES["olist"][report_type]["title"],
        "report_type": report_type, "workspace_id": "olist", "currency": "BRL",
        "dataset_id": dataset_id, "dataset_version": dataset_version,
        "business_as_of": (filters or {}).get("business_as_of") or None,
        "reporting_period": P, "filters": f, "scenario_ids": scenario_ids,
        "experiment_id": None, "model_version": model_version,
        "metrics_snapshot": metrics_snapshot, "conclusions_snapshot": conclusions,
        "chart_data_snapshot": charts, "data_completeness": completeness,
        "causal_claim_allowed": False, "created_at": R._now(),
    }
    return report, m, prev, findings, actions, charts, completeness


def _pages_summary(report, m, prev, findings, actions, charts, completeness) -> List[Dict[str, Any]]:
    period = report["reporting_period"]["label"]
    empty = completeness["is_empty"]
    small = completeness["is_low_sample"]
    sections: List[Dict[str, Any]] = []
    if empty:
        sections.append({"type": "text", "heading": "数据状态",
                         "body": f"当前周期（{period}）无有效订单，不计算比率、不生成图表与经营建议。"})
    elif small:
        sections.append({"type": "text", "heading": "样本限制",
                         "body": f"当前周期仅 {m['n_orders']:,} 笔有效订单、{m['n_scored']:,} 笔有评价订单，"
                                 "样本不足，关闭不可靠结论与经营建议。"})
    else:
        sections.append(_kpi_section(m, prev, ["n_orders", "negative_rate_pct", "delayed_rate_pct",
                                               "high_risk_sellers", "top20_coverage_pct", "item_sales_brl"]))
        sections.append({"type": "text", "heading": "本期最重要的经营发现",
                         "body": "；".join(f"({i + 1}) {x['title']}｜{x['scope']}" for i, x in enumerate(findings)) or "当前周期未触发规则结论"})
        sections.append({"type": "chart", "heading": "核心图表 1 · 月度差评率与延迟率趋势（含订单量与小样本标注）", "index": 0})
        sections.append({"type": "chart", "heading": "核心图表 2 · 差评来源贡献度", "index": 1})
        sections.append({"type": "table", "heading": "经营行动建议（规则触发）",
                         "headers": ["优先级", "建议行动", "触发依据"],
                         "rows": [[a["priority"], a["action"], a["basis"]] for a in actions] or [["—", "当前未触发行动建议", "—"]]})
        # 发现明细与分母在 Excel「结论与行动」页完整保留，一页摘要不重复展开口径说明
    sections.append({"type": "boundary", "items": _boundary(report, concise=True)})
    return [{"title": "一页管理层摘要", "subtitle": f"统计周期：{period} ｜ 规则引擎自动撰写", "sections": sections}]


def build_executive_summary(filters: Optional[Dict[str, Any]] = None, report_name: Optional[str] = None,
                            scenario_ids: Optional[List[str]] = None, db_path=DEFAULT_DB,
                            dataset_id: str = "demo", dataset_version: int = 1) -> Dict[str, Any]:
    report, m, prev, findings, actions, charts, comp = _base_report(
        "executive_summary", report_name, filters or {}, scenario_ids or [],
        db_path, dataset_id, dataset_version)
    report["pages"] = _pages_summary(report, m, prev, findings, actions, charts, comp)
    return report


def build_business_diagnostics(filters: Optional[Dict[str, Any]] = None, report_name: Optional[str] = None,
                               scenario_ids: Optional[List[str]] = None, db_path=DEFAULT_DB,
                               dataset_id: str = "demo", dataset_version: int = 1) -> Dict[str, Any]:
    report, m, prev, findings, actions, charts, comp = _base_report(
        "business_diagnostics", report_name, filters or {}, scenario_ids or [],
        db_path, dataset_id, dataset_version)
    f = report["filters"]
    period = report["reporting_period"]["label"]
    pages = _pages_summary(report, m, prev, findings, actions, charts, comp)
    pages[0]["title"] = "第 1 页 · 管理层摘要"
    if not comp["is_empty"]:
        br = D.bad_review_breakdown(f, "is_delayed", db_path=db_path)
        ful = D.fulfillment_chain(f, db_path=db_path)
        prom = D.promise_diagnostics(f, db_path=db_path)
        all_trend = D.metrics_trends(f, db_path=db_path).get("rows") or []
        rows_trend = [[r["month"], r["n_orders"], r["negative_rate_pct"], r["delayed_rate_pct"],
                       r["coverage_status"], r["sample_status"]]
                      for r in all_trend[-12:]]
        pages.append({"title": "第 2 页 · 经营趋势与差评来源", "subtitle": period, "sections": [
            {"type": "table", "heading": f"月度指标与覆盖状态（近 {len(rows_trend)} 个月，完整序列见 Excel 图表源数据）",
             "headers": ["月份", "有效订单", "差评率 %", "延迟率 %", "覆盖状态", "样本状态"], "rows": rows_trend},
            {"type": "chart", "heading": "月度趋势图（柱形为订单量，* 为小样本）", "index": 0},
            {"type": "chart", "heading": "差评来源贡献度", "index": 1},
            {"type": "text", "heading": "差评来源分母",
             "body": "；".join(f"{r.get('label')}: {r.get('bad')}/{m['n_negative']}（{r.get('share_pct')}%）" for r in br)},
        ]})
        prom_rows = [[r.get("actual_span"), r.get("promise_status"), f"{r.get('n', 0):,}",
                      f"{r.get('bad', 0):,}", "—" if r.get("rate_pct") is None else f"{r.get('rate_pct')}%"]
                     for r in (prom.get("cross") or [])]
        ful_rows = [[r.get("stage"), r.get("unit"), f"{r.get('n', 0):,}",
                     r.get("p50"), r.get("p90"), r.get("p95"), r.get("anomaly_count"), r.get("missing_count")]
                    for r in (ful.get("stages") or [])]
        pages.append({"title": "第 3 页 · 履约链条与配送承诺", "subtitle": period, "sections": [
            {"type": "text", "heading": "履约与承诺诊断",
             "body": f"平均履约天数 {m['avg_fulfillment_days']} 天；真实历史延迟率 {m['delayed_rate_pct']}%。"
                     "下表按实际履约耗时与是否超承诺交叉统计差评率，用于识别履约风险环节。"},
            {"type": "table", "heading": "实际耗时 × 承诺状态差评率",
             "headers": ["实际耗时", "承诺状态", "有评价订单", "差评数", "差评率"], "rows": prom_rows},
            {"type": "table", "heading": "履约链条环节分位数",
             "headers": ["环节", "单位", "样本数", "P50", "P90", "P95", "时间异常", "缺失"], "rows": ful_rows},
            {"type": "text", "heading": "因果边界",
             "body": "配送承诺情景仅做历史订单重分类，不估计因果效应；真实历史延迟率按原预计送达日计算。"
                     "各阶段中位数不能直接相加得到总体中位数。"},
        ]})
        pages.append({"title": "第 4 页 · 订单风险与商家治理", "subtitle": period, "sections": [
            {"type": "kpi", "items": [
                {"label": "合格商家", "value": m["qualified_sellers"]},
                {"label": "正向超额商家", "value": m["high_risk_sellers"]},
                {"label": "Top20 覆盖率", "value": f"{m['top20_coverage_pct']}%"},
                {"label": "正向超额合计", "value": m["positive_excess_total"]},
            ]},
            {"type": "chart", "heading": "本期商家治理覆盖曲线（严格跟随筛选）", "index": 2},
            {"type": "text", "heading": "严格时间快照与口径分层",
             "body": "W1/W2/W3 三个滚动窗口为固定历史窗口且互相重叠，不是独立样本；候选池覆盖上限约束全体未来覆盖，详见商家治理报告。"
                     "全量历史参考曲线在图表源数据中单独保留并标注，不混作本期经营发现。"},
        ]})
    pages.append({"title": "第 5 页 · 资源配置建议与分析限制", "subtitle": period, "sections": [
        {"type": "table", "heading": "行动建议",
         "headers": ["优先级", "建议行动", "触发依据", "适用范围"],
         "rows": [[a["priority"], a["action"], a["basis"], a["scope"]] for a in actions] or [["—", "无", "—", "—"]]},
        {"type": "text", "heading": "分析限制",
         "body": "历史回放结论不构成因果推断；小样本或无数据周期自动关闭不可靠结论；"
                 "报告快照依赖生成时数据版本，不随活动数据集变化重算。"},
        {"type": "boundary", "items": _boundary(report)},
    ]})
    report["pages"] = pages
    return report


def build_seller_governance(filters: Optional[Dict[str, Any]] = None, report_name: Optional[str] = None,
                            scenario_ids: Optional[List[str]] = None, db_path=DEFAULT_DB,
                            dataset_id: str = "demo", dataset_version: int = 1) -> Dict[str, Any]:
    report, m, prev, findings, actions, charts, comp = _base_report(
        "seller_governance", report_name, filters or {}, scenario_ids or [],
        db_path, dataset_id, dataset_version)
    windows = _temporal_windows(db_path)
    rows = []
    for w in windows or []:
        wm = w.get("window") or {}
        strat = next((s for s in (w.get("strategies") or []) if s.get("strategy") == "excess"), {})
        rows.append([wm.get("id"), wm.get("obs_start") + " ~ " + wm.get("obs_end"),
                     wm.get("val_start") + " ~ " + wm.get("val_end"),
                     (w.get("historical_audit") or {}).get("n_qualified_sellers"),
                     (w.get("future_audit") or {}).get("n_qualified_sellers"),
                     strat.get("future_coverage_cohort_pct"),
                     strat.get("future_coverage_all_pct"),
                     w.get("candidate_pool_ceiling_pct")])
    pages = [{"title": "商家治理与时间外验证", "subtitle": report["reporting_period"]["label"], "sections": [
        {"type": "kpi", "items": [
            {"label": "合格商家", "value": m["qualified_sellers"]},
            {"label": "正向超额商家", "value": m["high_risk_sellers"]},
            {"label": "Top20 覆盖率", "value": f"{m['top20_coverage_pct']}%"},
        ]},
        {"type": "table", "heading": "W1/W2/W3 严格时间快照",
         "headers": ["窗口", "历史观察", "未来验证", "历史合格", "未来合格", "池内覆盖 %", "全体覆盖 %", "候选池上限 %"],
         "rows": rows},
        {"type": "chart", "heading": "本期商家治理覆盖曲线（严格跟随筛选）", "index": 2},
        {"type": "text", "heading": "时间口径分层",
         "body": "本期 KPI 与覆盖曲线严格跟随报告筛选；上表 W1/W2/W3 为固定历史窗口，保留原始验证周期并标注，"
                 "不随本期筛选重算；全量历史参考曲线单独标注，不混作本期发现。"
                 + (f" {report['conclusions_snapshot']['historical_validation_notice']}"
                    if report['conclusions_snapshot'].get('historical_validation_notice') else "")},
        {"type": "text", "heading": "窗口重叠与评价去重主口径",
         "body": "W1/W2/W3 存在时间重叠，不得解释为全时期稳定优势。产品唯一正式评价去重口径为："
                 "严格时间快照先按截止时点筛选原始评价事件，再按「评价提交时间（review_creation_date）取当时最新，"
                 "同提交时间按原始 CSV 行序取先出现者」去重。交叉核验附注：开发期曾按「评价回答时间优先」复核，"
                 "合格商家一致、覆盖率偏差 ≤1.5pp，仅作交叉核验，不作为产品口径；两种规则与差异详见 docs/methodology.md。"},
        {"type": "boundary", "items": _boundary(report)},
    ]}]
    report["pages"] = pages
    return report


STRATEGY_BUSINESS_LABELS = {
    "seller_investigation": "商家调查资源分配",
    "callback_allocation": "客服回访资源分配",
    "overdue_disposition": "逾期订单处置",
    "delivery_promise_recompute": "配送承诺情景分析",
    "marketing_budget_strategy": "营销预算策略",
}
SORT_BUSINESS_LABELS = {
    "excess": "超额差评量优先", "bad": "差评数量优先", "rate": "差评率优先",
    "excess_smooth": "小样本校正超额优先", "random": "随机抽样",
    "model_risk": "模型风险优先", "delay_priority": "延迟优先",
    "duration_priority": "配送时长优先", "v1_model_risk": "模型风险优先",
    "v11_model_risk": "模型风险优先",
}


def _bfmt(val: Any, suffix: str = "", digits: int = 2) -> str:
    """管理层报告统一业务格式化：不输出 JSON、内部变量名与 True/False。"""
    if val is None or val == "":
        return "—"
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, (int, float)):
        if suffix in ("%", "pp"):
            return f"{val:,.{digits}f}{suffix}"
        if isinstance(val, int) or float(val).is_integer():
            return f"{int(val):,}{suffix}"
        return f"{val:,.{digits}f}{suffix}"
    return str(val)


def _strategy_metric_template(row: Dict[str, Any]) -> List[tuple]:
    """按决策场景返回业务指标模板 (指标名, 格式化值)，不含结果快照 JSON。"""
    st = row.get("strategy_type") or ""
    p = row.get("parameters") or {}
    s = row.get("result_snapshot") or {}
    if st == "seller_investigation":
        win = str(s.get("temporal_window") or "W1")
        return [
            ("调查容量", _bfmt(p.get("capacity"), " 家")),
            ("排序策略", SORT_BUSINESS_LABELS.get(p.get("sort_by"), str(p.get("sort_by") or "—"))),
            ("历史覆盖率", _bfmt(s.get("historical_coverage_pct"), "%")),
            (f"{win} 未来覆盖率", _bfmt(s.get("future_coverage_all_pct"), "%")),
            ("候选池覆盖上限", _bfmt(s.get("candidate_pool_ceiling_pct"), "%")),
            ("再增加 10 家时的历史覆盖增量", _bfmt(s.get("marginal_plus_10_pp"), "pp")),
            ("达 80% 覆盖所需商家", _bfmt(s.get("minimal_sellers_for_target"), " 家")),
        ]
    if st == "callback_allocation":
        return [
            ("计划回访容量", _bfmt(p.get("capacity"), " 单")),
            ("实际入选订单数", _bfmt(s.get("n_selected"), " 单")),
            ("可观测订单数", _bfmt(s.get("n_list_observed"), " 单")),
            ("可观测率", _bfmt(s.get("historical_list_observability_rate_pct"), "%")),
            ("差评命中率", _bfmt(s.get("historical_precision_at_k_pct"), "%")),
            ("命中差评数量", _bfmt(s.get("observed_negatives_in_list"), " 单")),
            ("与随机策略差异", _bfmt(s.get("precision_vs_random_pp"), "pp")),
            ("差评订单覆盖率", _bfmt(s.get("historical_recall_at_k_pct"), "%")),
        ]
    if st == "overdue_disposition":
        return [
            ("每日联系容量", _bfmt(p.get("capacity"), " 次")),
            ("冷却期", _bfmt(p.get("cooldown_days"), " 天")),
            ("首次联系优先", _bfmt(p.get("first_contact_priority"))),
            ("处理任务数", _bfmt(s.get("n_tasks"))),
            ("独立订单覆盖", _bfmt(s.get("order_coverage_pct"), "%")),
            ("任务差评命中率", _bfmt(s.get("task_precision_pct"), "%")),
        ]
    if st == "delivery_promise_recompute":
        return [
            ("基准情景承诺天数", _bfmt(p.get("current_promised_days"), " 天")),
            ("新承诺天数", _bfmt(p.get("new_promised_days"), " 天")),
            ("受影响订单", _bfmt(s.get("affected_orders"), " 笔")),
            ("受影响占比", _bfmt(s.get("affected_pct"), "%")),
            ("新情景超承诺率", _bfmt(s.get("new_over_promised_pct"), "%")),
            ("有评价订单", _bfmt(s.get("changed_with_review"), " 笔")),
            ("受影响订单差评率", _bfmt(s.get("changed_negative_rate_pct"), "%")),
        ]
    generic = [
        ("决策目标", STRATEGY_BUSINESS_LABELS.get(st, st or "—")),
        ("数据版本", _bfmt(row.get("dataset_version"))),
        ("资源容量", _bfmt(p.get("capacity"))),
        ("排序策略", SORT_BUSINESS_LABELS.get(p.get("sort_by") or p.get("strategy"),
                                         str(p.get("sort_by") or p.get("strategy") or "—"))),
    ]
    for key, label in (("historical_coverage_pct", "历史覆盖率"),
                       ("future_coverage_all_pct", "未来覆盖率"),
                       ("historical_precision_at_k_pct", "入选名单差评命中率"),
                       ("affected_orders", "受影响订单"),
                       ("uplift_pct", "营销增量")):
        if s.get(key) is not None:
            generic.append((label, _bfmt(s.get(key), "%" if "pct" in key else "")))
    return generic


def _strategy_recommendation(cmp: Dict[str, Any], capacity_label: str) -> str:
    if not cmp.get("comparable"):
        return ("本次方案口径不一致，不能生成优劣排名或单因素收益结论；"
                "需先统一" + "、".join(cmp.get("mismatch_reasons") or ["关键口径"]) + "后重新比较。")
    mode = cmp.get("comparison_mode")
    if mode == "same_strategy_capacity":
        marginal = cmp.get("marginal") or []
        f_deltas = [x.get("future_coverage_delta_pp") for x in marginal
                    if x.get("future_coverage_delta_pp") is not None]
        h_deltas = [x.get("historical_coverage_delta_pp") for x in marginal
                    if x.get("historical_coverage_delta_pp") is not None]
        ceilings = [(s.get("snapshot") or {}).get("candidate_pool_ceiling_pct")
                    for s in cmp.get("scenarios") or []]
        ceilings = [float(c) for c in ceilings if c is not None]
        if f_deltas and max(abs(float(d)) for d in f_deltas) < 0.01 and h_deltas and max(h_deltas) > 0:
            return (f"本窗口中仅提高{capacity_label}并未提升未来覆盖（未来覆盖增量均为 0.00pp），"
                    "历史覆盖上升主要来自集中度回放；建议先核查候选池更新机制与执行成本，再决定是否扩容。"
                    "结论受三个滚动窗口重叠与历史回放限制，不代表线上干预收益。")
        if f_deltas and abs(float(f_deltas[-1])) < 0.01 and h_deltas and float(h_deltas[-1]) > 0:
            return (f"本窗口中继续提高{capacity_label}未带来额外的未来覆盖提升（末档未来覆盖增量 0.00pp），"
                    "而历史覆盖率仍随容量上升；建议先核查候选池更新机制与执行成本，再决定是否继续扩容。"
                    "结论受三个滚动窗口重叠与历史回放限制，不代表线上干预收益。")
        ceiling_note = (f"候选池覆盖上限最低仅 {min(ceilings):.2f}%，扩容前需同步检查候选池更新机制；"
                        if ceilings and min(ceilings) < 100 else "")
        return (f"本次比较仅调整{capacity_label}，其他策略参数保持一致，可以进一步评估增加资源所带来的历史覆盖变化；"
                + ceiling_note +
                "最终决策仍需结合时间窗口重叠与执行成本，不能仅按历史覆盖率最大化决策。")
    if mode == "same_capacity_strategy":
        return ("本次资源容量相同、排序策略不同，仅可做同容量下的策略并列比较，"
                "无法单独判断新增容量带来的覆盖变化。")
    return ("本次同时调整了策略方式与资源容量，无法单独判断新增容量带来的覆盖变化，"
            "仅作综合方案并列展示；如需评估容量边际收益，请固定策略后重新比较。")


def build_strategy_comparison(scenario_ids: List[str], filters: Optional[Dict[str, Any]] = None,
                              report_name: Optional[str] = None, db_path=DEFAULT_DB,
                              dataset_id: str = "demo", dataset_version: int = 1) -> Dict[str, Any]:
    report, m, prev, findings, actions, charts, comp = _base_report(
        "strategy_comparison", report_name, filters or {}, scenario_ids or [],
        db_path, dataset_id, dataset_version)
    from backend.app.core.reports import business_scenario_name
    cmp = SC.compare_scenarios(scenario_ids, {"dataset_id": dataset_id, "dataset_version": dataset_version})
    full_rows = {sid: SC.get_scenario(sid) for sid in scenario_ids}
    strategy_type = (full_rows.get(scenario_ids[0]) or {}).get("strategy_type") if scenario_ids else None
    capacity_label = "调查容量" if strategy_type == "seller_investigation" else "计划回访容量"
    recommendation = _strategy_recommendation(cmp, capacity_label)
    # 展示层统一业务名称；原始方案名保留在 scenario_name_mapping 中供审计追溯
    display_map = {}
    for s in cmp.get("scenarios") or []:
        row = full_rows.get(s["scenario_id"], {})
        display_map[s["scenario_name"]] = business_scenario_name(
            s["scenario_name"], strategy_type, row.get("parameters"))
    cmp_display = dict(cmp)
    cmp_display["scenarios"] = [
        {**s, "display_name": display_map.get(s["scenario_name"], s["scenario_name"]),
         "scenario_name": display_map.get(s["scenario_name"], s["scenario_name"])}
        for s in cmp.get("scenarios") or []
    ]
    cmp_display["marginal"] = [
        {**x, "from_scenario": display_map.get(x.get("from_scenario"), x.get("from_scenario")),
         "to_scenario": display_map.get(x.get("to_scenario"), x.get("to_scenario"))}
        for x in cmp.get("marginal") or []
    ]
    report["conclusions_snapshot"]["scenario_comparison"] = cmp_display
    report["conclusions_snapshot"]["scenario_name_mapping"] = {
        raw: display_map[raw] for raw in display_map if raw != display_map[raw]
    }
    report["conclusions_snapshot"]["comparable"] = cmp["comparable"]
    report["conclusions_snapshot"]["comparison_mode"] = cmp.get("comparison_mode")
    report["conclusions_snapshot"]["recommendation_text"] = recommendation
    report["conclusions_snapshot"]["unverified_assumptions"] = [
        "历史验证表现不代表未来实际执行效果",
        "方案未做因果随机化验证，不输出因果型收益主张",
        "容量历史覆盖增量仅在同策略同口径容量比较下可解释",
        "W1/W2/W3 三个滚动窗口存在重叠，不是独立样本",
    ]
    templates = [(display_map.get(s["scenario_name"], s["scenario_name"]),
                  _strategy_metric_template(full_rows.get(s["scenario_id"], {})))
                 for s in cmp.get("scenarios") or []]
    metric_headers = ["指标"] + [name for name, _ in templates]
    all_labels = []
    for _, vals in templates:
        for label, _ in vals:
            if label not in all_labels:
                all_labels.append(label)
    metric_rows = [[label] + [dict(vals).get(label, "—") for _, vals in templates]
                   for label in all_labels]
    report["conclusions_snapshot"]["business_metric_rows"] = {"headers": metric_headers, "rows": metric_rows}
    metric_note = (
        "「再增加 10 家时的历史覆盖增量」= 当前容量 + 10 家相对当前容量的历史覆盖率差，各方案基准不同（非同一基准）；"
        if strategy_type == "seller_investigation" else
        "差评命中率 = 命中差评数量 / 可观测订单数；可观测订单指 14 天观察窗内产生评价的入选订单，未评价不计为好评；"
        "与随机策略差异为同容量历史差评命中率之差（pp）。"
    )
    sections: List[Dict[str, Any]] = [
        {"type": "text", "heading": "经营目标及资源约束",
         "body": f"决策目标：{STRATEGY_BUSINESS_LABELS.get(strategy_type, strategy_type or '综合比较')}；"
                 f"参与方案 {len(scenario_ids)} 套；比较模式：{cmp.get('comparison_mode_label', '—')}。"
                 "方案结果保留各自保存时的验证周期与口径，不随本报告展示周期重算。 " + metric_note},
        {"type": "table", "heading": "各方案核心业务指标", "headers": metric_headers, "rows": metric_rows},
        {"type": "text", "heading": "方案可比性检查",
         "body": ("同口径可比；" if cmp["comparable"] else "不可比，禁止生成优劣排名与误导性增量收益；")
                 + f"{cmp.get('mode_note', '')} "
                 + ("；不可比原因：" + "；".join(cmp.get("mismatch_reasons") or []) if cmp.get("mismatch_reasons") else "")},
        {"type": "text", "heading": "推荐方案及选择依据", "body": recommendation},
    ]
    if cmp["comparable"] and cmp.get("marginal"):
        sections.append({"type": "table", "heading": "同策略容量历史覆盖增量（相邻容量对比，非统一基准）",
                         "headers": ["基准方案", "比较方案", "容量增量", "历史覆盖增量 pp", "未来覆盖增量 pp"],
                         "rows": [[x.get("from_scenario"), x.get("to_scenario"),
                                   _bfmt(x.get("capacity_delta"), " 家" if strategy_type == "seller_investigation" else " 单"),
                                   _bfmt(x.get("historical_coverage_delta_pp"), "pp"),
                                   _bfmt(x.get("future_coverage_delta_pp"), "pp")]
                                  for x in cmp_display["marginal"]]})
    sections.append({"type": "text", "heading": "尚未验证的假设",
                     "body": "；".join(report["conclusions_snapshot"]["unverified_assumptions"])})
    sections.append({"type": "boundary", "items": _boundary(report)})
    report["pages"] = [{"title": "策略比较报告", "subtitle": f"比较模式：{cmp.get('comparison_mode_label', '不可比')}",
                        "sections": sections}]
    return report


BUILDERS = {
    "executive_summary": build_executive_summary,
    "business_diagnostics": build_business_diagnostics,
    "seller_governance": build_seller_governance,
    "strategy_comparison": build_strategy_comparison,
}

