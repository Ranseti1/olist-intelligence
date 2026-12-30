"""P6 公共报告数据结构、生成时快照与导出渲染框架。

设计约束（报告快照）：
- 报告生成时固化 metrics_snapshot / conclusions_snapshot / chart_data_snapshot；
  旧报告永不依赖当前活动数据集重新计算，数据增量更新或回滚后仍保持原样。
- 网页预览 / PDF / Excel / CSV 均从同一快照渲染，保证口径一致。
- 默认不包含客户级或订单级敏感明细；明细名单仍通过策略实验室的明确导出入口获取。
- 自动撰写使用规则引擎，不接入大模型。
"""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.core.config import ROOT

DATASETS_ROOT = Path(os.environ.get("DECISIONFLOW_DATASETS_ROOT", str(ROOT / "data" / "datasets")))
ARTIFACTS_ROOT = Path(os.environ.get("DECISIONFLOW_REPORT_ARTIFACTS_ROOT", str(ROOT / "data" / "reports")))
LOCK = threading.RLock()

REPORT_FIELDS = (
    "report_id", "report_name", "report_type", "workspace_id",
    "dataset_id", "dataset_version", "business_as_of", "reporting_period",
    "filters", "scenario_ids", "experiment_id", "model_version",
    "metrics_snapshot", "conclusions_snapshot", "chart_data_snapshot",
    "pages", "currency", "data_completeness", "causal_claim_allowed",
    "created_at", "status", "parent_report_id", "source_of_truth",
)
REPORT_TYPES = {
    "olist": {
        "executive_summary": {"title": "管理层摘要", "pages": "1 页（A4 纵向）",
                              "desc": "经营表现、三条关键发现、两张核心图、行动建议与结论边界"},
        "business_diagnostics": {"title": "经营诊断报告", "pages": "约 5 页",
                                 "desc": "管理层摘要、趋势与差评来源、履约链条与配送承诺、订单风险与商家治理、资源配置与限制"},
        "seller_governance": {"title": "商家治理报告", "pages": "2–3 页",
                              "desc": "严格时间快照、候选池覆盖上限、三窗口比较与调查建议"},
        "strategy_comparison": {"title": "策略比较报告", "pages": "2–3 页",
                                "desc": "方案参数、可比性检查、历史验证、边际收益、推荐依据与未验证假设"},
    },

}


class ReportError(ValueError):
    pass


def _path(workspace_id: str) -> Path:
    return DATASETS_ROOT / workspace_id / "reports.json"


def _artifact_dir(workspace_id: str, report_id: str) -> Path:
    return ARTIFACTS_ROOT / workspace_id / report_id


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _read(workspace_id: str) -> Dict[str, Any]:
    with LOCK:
        p = _path(workspace_id)
        if not p.exists():
            return {"schema_version": "1.0", "workspace_id": workspace_id, "reports": []}
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"schema_version": "1.0", "workspace_id": workspace_id, "reports": []}
        d.setdefault("reports", [])
        return d


def _write(workspace_id: str, data: Dict[str, Any]) -> None:
    p = _path(workspace_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _short_id() -> str:
    return uuid.uuid4().hex[:8]


def list_reports(workspace_id: str = "olist", report_type: Optional[str] = None) -> List[Dict[str, Any]]:
    if workspace_id not in REPORT_TYPES:
        raise ReportError("workspace_id 仅支持 olist")
    rows = _read(workspace_id)["reports"]
    if report_type:
        rows = [r for r in rows if r.get("report_type") == report_type]
    return sorted(rows, key=lambda r: r.get("created_at", ""), reverse=True)


def get_report(report_id: str, workspace_id: Optional[str] = None) -> Dict[str, Any]:
    with LOCK:
        for ws in ([workspace_id] if workspace_id else list(REPORT_TYPES)):
            for r in _read(ws)["reports"]:
                if r.get("report_id") == report_id:
                    return r
    raise ReportError(f"报告不存在：{report_id}")


def create_report(payload: Dict[str, Any]) -> Dict[str, Any]:
    ws = str(payload.get("workspace_id") or "olist").strip()
    if ws not in REPORT_TYPES:
        raise ReportError("workspace_id 仅支持 olist")
    rt = str(payload.get("report_type") or "").strip()
    if rt not in REPORT_TYPES[ws]:
        raise ReportError(f"未知报告模板：{rt}")
    name = str(payload.get("report_name") or REPORT_TYPES[ws][rt]["title"]).strip()
    if not name:
        raise ReportError("报告名称不能为空")
    now = _now()
    report = {
        "report_id": f"rpt_{datetime.now().strftime('%Y%m%d%H%M%S')}_{_short_id()}",
        "report_name": name[:120],
        "report_type": rt,
        "workspace_id": ws,
        "dataset_id": str(payload.get("dataset_id") or ""),
        "dataset_version": int(payload.get("dataset_version") or 1),
        "business_as_of": payload.get("business_as_of"),
        "reporting_period": dict(payload.get("reporting_period") or {}),
        "filters": dict(payload.get("filters") or {}),
        "scenario_ids": list(payload.get("scenario_ids") or []),
        "experiment_id": payload.get("experiment_id"),
        "model_version": str(payload.get("model_version") or "research"),
        "metrics_snapshot": dict(payload.get("metrics_snapshot") or {}),
        "conclusions_snapshot": dict(payload.get("conclusions_snapshot") or {}),
        "chart_data_snapshot": dict(payload.get("chart_data_snapshot") or {}),
        "pages": list(payload.get("pages") or []),
        "currency": "BRL",
        "data_completeness": dict(payload.get("data_completeness") or {}),
        "causal_claim_allowed": bool(payload.get("causal_claim_allowed", False)),
        "created_at": now,
        "status": "ready",
        "parent_report_id": payload.get("parent_report_id"),
        "source_of_truth": "报告生成时快照；不依赖当前活动数据集重新计算",
    }
    with LOCK:
        d = _read(ws)
        d["reports"].append(report)
        _write(ws, d)
    return report


def delete_report(report_id: str) -> Dict[str, Any]:
    with LOCK:
        for ws in REPORT_TYPES:
            d = _read(ws)
            before = len(d["reports"])
            d["reports"] = [r for r in d["reports"] if r.get("report_id") != report_id]
            if len(d["reports"]) < before:
                _write(ws, d)
                return {"deleted": report_id, "workspace_id": ws}
    raise ReportError(f"报告不存在：{report_id}")


def copy_report(report_id: str, new_name: Optional[str] = None) -> Dict[str, Any]:
    src = get_report(report_id)
    payload = {k: src.get(k) for k in REPORT_FIELDS if k not in ("report_id", "created_at", "status")}
    payload["report_name"] = new_name or (src["report_name"] + " · 副本")
    payload["parent_report_id"] = report_id
    return create_report(payload)


def save_artifacts(workspace_id: str, report_id: str, artifacts: Dict[str, bytes]) -> Dict[str, str]:
    """保存渲染产物到报告独立目录，返回相对文件名。"""
    d = _artifact_dir(workspace_id, report_id)
    d.mkdir(parents=True, exist_ok=True)
    out: Dict[str, str] = {}
    for ext, content in artifacts.items():
        p = d / f"{report_id}.{ext}"
        p.write_bytes(content)
        out[ext] = str(p)
    return out


def load_artifact(workspace_id: str, report_id: str, ext: str) -> bytes:
    p = _artifact_dir(workspace_id, report_id) / f"{report_id}.{ext}"
    if not p.exists():
        raise ReportError(f"报告产物不存在：{report_id}.{ext}")
    return p.read_bytes()


# ---------------------------------------------------------------------------
# 通用渲染：PDF / Excel / CSV（全部仅依赖报告快照）
# ---------------------------------------------------------------------------

FONT_PATHS = [
    os.environ.get("OLIST_CJK_FONT", ""),
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
]
FONT_NAME = "DecisionFlowCJK"


def _ensure_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if FONT_NAME in pdfmetrics.getRegisteredFontNames():
        return FONT_NAME
    for path in FONT_PATHS:
        if Path(path).exists():
            try:
                pdfmetrics.registerFont(TTFont(FONT_NAME, path, subfontIndex=0))
                return FONT_NAME
            except Exception:
                continue
    raise ReportError("未找到可用的中文字体，无法生成 PDF")


def _fmt(value: Any, suffix: str = "") -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:,.2f}{suffix}"
    if isinstance(value, int):
        return f"{value:,}{suffix}"
    return str(value)


def _chart_x_values(chart: Dict[str, Any]) -> Optional[List[float]]:
    """数值横轴坐标：容量曲线必须按真实容量间距绘制，不能将 10/20/30/50 当作等距分类点。"""
    rows = chart.get("rows") or []
    if not rows or chart.get("x_axis") != "value":
        return None
    xs = [r.get("x") if r.get("x") is not None else r.get("label") for r in rows]
    try:
        return [float(v) for v in xs]
    except (TypeError, ValueError):
        return None


def _chart_png(chart: Dict[str, Any], width: float = 460, height: float = 150) -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["SimHei", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    rows = chart.get("rows") or []
    fig, ax = plt.subplots(figsize=(width / 72, height / 72), dpi=120)
    if rows:
        xs = _chart_x_values(chart)
        x: Any = xs if xs is not None else [str(r.get("label", "")) for r in rows]
        series = chart.get("series") or []
        for s in series:
            ys = [r.get(s["key"]) for r in rows]
            if chart.get("type") == "line":
                ax.plot(x, ys, marker="o", linewidth=1.6, label=s.get("label", s["key"]))
            else:
                ax.bar(x, [0 if v is None else float(v) for v in ys], label=s.get("label", s["key"]))
        # 月度趋势图叠加订单量柱形，便于判断早期高延迟率是否为小样本波动
        bar_key = chart.get("secondary_bar_key")
        if bar_key and xs is None:
            ax2 = ax.twinx()
            vals = [float(r.get(bar_key) or 0) for r in rows]
            ax2.bar(x, vals, color="#94A3B8", alpha=0.30, width=0.55,
                    label=chart.get("secondary_bar_label", bar_key))
            ax2.set_ylabel(chart.get("secondary_bar_label", bar_key), fontsize=7)
            ax2.tick_params(labelsize=6)
            ax2.set_ylim(bottom=0)
            ax2.spines["top"].set_visible(False)
        ax.set_title(chart.get("title", ""), fontsize=10)
        handles, labels = ax.get_legend_handles_labels()
        if bar_key and xs is None:
            h2, l2 = ax2.get_legend_handles_labels()
            handles, labels = handles + h2, labels + l2
        if len(handles) > 1:
            ax.legend(handles, labels, fontsize=7, loc="best")
        if xs is not None:
            ax.set_xticks(xs)
            ax.set_xlabel(chart.get("x_label", "调查容量（家）"), fontsize=7)
        ax.tick_params(labelsize=7)
        ax.grid(axis="y", alpha=0.25)
        if chart.get("type") == "bar" or bar_key:
            ax.set_ylim(bottom=0)
        fig.tight_layout()
    else:
        ax.axis("off")
        ax.text(0.5, 0.5, "当前周期无足够数据绘制图表", ha="center", va="center", fontsize=10)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def render_pdf(report: Dict[str, Any], out_path: Path) -> Path:
    """A4 纵向报告渲染：中文字体嵌入、自动分页、图表完整、清晰页码与页脚边界。"""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
    )

    font = _ensure_font()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    period = report.get("reporting_period") or {}
    footer_text = (
        f"数据集 {report.get('dataset_id')} · v{report.get('dataset_version')} ｜ "
        f"周期 {period.get('label', '—')} ｜ 业务截止 {report.get('business_as_of') or '—'} ｜ "
        f"生成 {report.get('created_at') or _now()} ｜ 模型 {report.get('model_version')} ｜ "
        f"因果口径：{'设计支持范围内允许营销增量' if report.get('causal_claim_allowed') else '历史回放，非因果估计'}"
    )
    doc = SimpleDocTemplate(
        str(out_path), pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=18 * mm,
        title=report.get("report_name", "DecisionFlow 报告"), author="DecisionFlow",
    )
    avail = A4[0] - 30 * mm
    st_title = ParagraphStyle("t", fontName=font, fontSize=17, leading=22, textColor=colors.HexColor("#0F172A"))
    st_sub = ParagraphStyle("s", fontName=font, fontSize=8.5, leading=12, textColor=colors.HexColor("#475569"))
    st_h = ParagraphStyle("h", fontName=font, fontSize=11, leading=15, textColor=colors.HexColor("#0F172A"),
                          spaceBefore=6, spaceAfter=3)
    st_body = ParagraphStyle("b", fontName=font, fontSize=8.2, leading=11.5, alignment=TA_LEFT,
                             wordWrap="CJK", textColor=colors.HexColor("#1E293B"))
    st_cell = ParagraphStyle("c", fontName=font, fontSize=7.2, leading=9.5, wordWrap="CJK")
    st_cell_h = ParagraphStyle("ch", fontName=font, fontSize=7.2, leading=9.5, wordWrap="CJK",
                               textColor=colors.white)

    def _page_no(canvas, _doc):
        from reportlab.pdfbase import pdfmetrics
        canvas.saveState()
        canvas.setFont(font, 7)
        canvas.setFillColor(colors.HexColor("#64748B"))
        max_w = A4[0] - 30 * mm - 44
        shown = footer_text
        while len(shown) > 10 and pdfmetrics.stringWidth(shown, font, 7) > max_w:
            shown = shown[:-1]
        canvas.drawString(15 * mm, 11 * mm, shown + ("…" if shown != footer_text else ""))
        canvas.drawRightString(A4[0] - 15 * mm, 11 * mm, f"第 {canvas.getPageNumber()} 页")
        canvas.restoreState()

    def _table(headers, rows, widths=None):
        n = len(headers)
        w = widths or [avail / n] * n
        data = [[Paragraph(str(h), st_cell_h) for h in headers]]
        for row in rows:
            data.append([Paragraph(_fmt(v), st_cell) for v in row])
        t = Table(data, colWidths=w, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ]))
        return t

    def _chart_from_snapshot(idx: int):
        charts = (report.get("chart_data_snapshot") or {}).get("charts") or []
        if idx >= len(charts):
            return None
        png = _chart_png(charts[idx])
        return Image(io.BytesIO(png), width=min(avail, 440), height=min(avail * 0.32, 140))

    story: List[Any] = []
    pages = report.get("pages") or []
    for pi, page in enumerate(pages):
        if pi > 0:
            story.append(PageBreak())
        sections = page.get("sections") or []
        story.append(Paragraph(page.get("title") or report.get("report_name", ""), st_title))
        if page.get("subtitle"):
            story.append(Paragraph(page["subtitle"], st_sub))
        story.append(Spacer(1, 5))
        for si, sec in enumerate(sections):
            kind = sec.get("type")
            if kind == "kpi":
                items = sec.get("items") or []
                per_row = min(6, max(2, len(items)))
                rows = [items[i:i + per_row] for i in range(0, len(items), per_row)]
                tab = [[Paragraph(f"<b>{_fmt(it.get('value'))}</b><br/>{it.get('label', '')}",
                                  st_cell) for it in r] for r in rows]
                t = Table(tab, colWidths=[avail / per_row] * per_row, hAlign="LEFT")
                t.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F1F5F9")),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#E2E8F0")),
                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ]))
                story.append(t)
            elif kind == "text":
                if sec.get("heading"):
                    story.append(Paragraph(sec["heading"], st_h))
                story.append(Paragraph(sec.get("body", ""), st_body))
            elif kind == "table":
                if sec.get("heading"):
                    story.append(Paragraph(sec["heading"], st_h))
                story.append(_table(sec.get("headers") or [], sec.get("rows") or [], sec.get("widths")))
            elif kind == "chart":
                img = _chart_from_snapshot(int(sec.get("index", 0)))
                if img is not None:
                    if sec.get("heading"):
                        story.append(Paragraph(sec["heading"], st_h))
                    story.append(img)
            elif kind == "boundary":
                story.append(Spacer(1, 4))
                story.append(Paragraph("数据与结论边界", st_h))
                story.append(Paragraph("；".join(str(x) for x in (sec.get("items") or [])), st_body))
            if not (pi == len(pages) - 1 and si == len(sections) - 1):
                story.append(Spacer(1, 3))
    doc.build(story, onFirstPage=_page_no, onLaterPages=_page_no)
    return out_path


BIZ_LABELS = {
    "capacity": "资源容量", "sort_by": "排序策略", "strategy": "策略", "strategy_name": "策略名称",
    "min_n": "最低合格样本量", "target_coverage": "目标覆盖率", "temporal_window": "验证窗口",
    "current_promised_days": "基准情景承诺天数", "new_promised_days": "新承诺天数",
    "cooldown_days": "冷却期（天）", "first_contact_priority": "首次联系优先",
    "escalation_override": "升级覆盖", "random_seeds": "随机回放次数", "seed": "随机种子",
    "historical_coverage_pct": "历史覆盖率", "future_coverage_all_pct": "未来覆盖率",
    "future_coverage_cohort_pct": "候选池内未来覆盖率", "candidate_pool_ceiling_pct": "候选池覆盖上限",
    "marginal_plus_10_pp": "再增加10家时的历史覆盖增量", "minimal_sellers_for_target": "达标所需商家数",
    "n_candidates": "候选订单", "n_selected": "实际入选", "planned_capacity": "计划容量",
    "remaining_capacity": "剩余容量", "batch_date": "业务执行日期",
    "historical_precision_at_k_pct": "入选名单差评命中率", "historical_recall_at_k_pct": "差评订单覆盖率",
    "historical_lift_at_k": "相对基准识别倍数", "observability_rate_pct": "评价可观察率",
    "n_tasks": "处理任务数", "order_coverage_pct": "独立订单覆盖率", "task_precision_pct": "任务差评命中率",
    "affected_orders": "受影响订单", "affected_pct": "受影响占比", "old_over_promised_pct": "基准超承诺率",
    "new_over_promised_pct": "新情景超承诺率", "changed_with_review": "有评价订单",
    "changed_unreviewed": "未评价订单", "changed_negative_orders": "差评订单",
    "changed_negative_rate_pct": "受影响订单差评率",     "budget_share": "预算占比",
}
BIZ_METRIC_KEY_LABELS = {"causal_claim_allowed": "因果结论准入"}


INTERNAL_NAME_PATTERN = re.compile(r"P\d+\s*|3套同策略容量|同策略容量\s*")


def business_scenario_name(scenario_name: str, strategy_type: str = "",
                           parameters: Optional[Dict[str, Any]] = None) -> str:
    """把开发期内部方案名（如 P61 3套同策略容量 10家）转为对外业务名称。"""
    name = str(scenario_name or "").strip()
    if not name or not INTERNAL_NAME_PATTERN.search(name):
        return name
    cap = ((parameters or {}).get("capacity"))
    unit = "家" if strategy_type == "seller_investigation" else (
        "单" if strategy_type == "callback_allocation" else "")
    prefix = "调查" if strategy_type == "seller_investigation" else (
        "回访" if strategy_type == "callback_allocation" else "容量")
    if cap is not None:
        return f"{prefix}{cap}{unit}"
    return INTERNAL_NAME_PATTERN.sub("", name).strip(" ·-_") or name


def _biz_kv(obj: Any) -> str:
    """把方案参数/结果快照翻译为业务可读摘要，隐藏开发字段名与布尔字面量。"""
    if not isinstance(obj, dict) or not obj:
        return "—"
    parts = []
    for k, v in obj.items():
        if isinstance(v, (dict, list)) or v is None:
            continue
        label = BIZ_LABELS.get(k)
        if not label:
            continue
        if isinstance(v, bool):
            txt = "是" if v else "否"
        elif isinstance(v, float):
            txt = f"{v:,.2f}"
        else:
            txt = str(v)
        parts.append(f"{label}：{txt}")
    return "；".join(parts) or "—"


def render_excel(report: Dict[str, Any], out_path: Path) -> Path:
    """Excel 渲染：指标汇总、图表源数据、方案参数、指标字典（不含客户级明细）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="1E3A5F")
    head_font = Font(color="FFFFFF", bold=True)

    def _sheet(name, headers, rows):
        ws = wb.create_sheet(name)
        ws.append(headers)
        for c in ws[1]:
            c.fill, c.font = head_fill, head_font
            c.alignment = Alignment(horizontal="center")
        for r in rows:
            ws.append([None if v is None else v for v in r])
        for col in ws.columns:
            width = max([len(str(c.value or "")) for c in col] + [10])
            ws.column_dimensions[col[0].column_letter].width = min(width * 1.3, 46)
        ws.freeze_panes = "A2"
        return ws

    # 摘要页
    ws0 = wb.active
    ws0.title = "指标汇总"
    meta = [
        ("报告编号", report.get("report_id")), ("报告名称", report.get("report_name")),
        ("报告模板", report.get("report_type")), ("工作空间", report.get("workspace_id")),
        ("数据集与版本", f"{report.get('dataset_id')} · v{report.get('dataset_version')}"),
        ("统计周期", (report.get("reporting_period") or {}).get("label")),
        ("业务截止时间", report.get("business_as_of")), ("生成时间", report.get("created_at")),
        ("模型版本", report.get("model_version")), ("币种", report.get("currency")),
        ("因果声明", "允许" if report.get("causal_claim_allowed") else "不允许（历史回放/情景重算）"),
        ("快照说明", report.get("source_of_truth")),
    ]
    ws0.append(["字段", "值"])
    for c in ws0[1]:
        c.fill, c.font = head_fill, head_font
    for k, v in meta:
        ws0.append([k, v])
    ws0.append([])
    ws0.append(["指标", "数值", "单位/分母", "说明"])
    for c in ws0[ws0.max_row]:
        c.fill, c.font = head_fill, head_font
    for k, v in (report.get("metrics_snapshot") or {}).items():
        label = BIZ_METRIC_KEY_LABELS.get(k, k)
        if isinstance(v, dict):
            val = v.get("value")
            if isinstance(val, bool):
                val = "是" if val else "否"
            ws0.append([label, val, v.get("unit") or v.get("denominator") or "", v.get("note") or ""])
        else:
            ws0.append([label, ("是" if v else "否") if isinstance(v, bool) else v, "", ""])

    # 图表源数据
    chart_rows = []
    for chart in (report.get("chart_data_snapshot") or {}).get("charts") or []:
        for r in chart.get("rows") or []:
            row = {"图表": chart.get("title"), "标签": r.get("label")}
            for s in chart.get("series") or []:
                row[s.get("label", s["key"])] = r.get(s["key"])
            chart_rows.append(row)
    if chart_rows:
        headers = list(dict.fromkeys([k for row in chart_rows for k in row]))
        _sheet("图表源数据", headers, [[row.get(h) for h in headers] for row in chart_rows])
    else:
        _sheet("图表源数据", ["图表", "标签"], [])

    # 结论与行动
    concl = report.get("conclusions_snapshot") or {}
    _sheet("结论与行动", ["类别", "标题", "证据/依据", "适用范围", "优先级"],
           [["经营发现", f.get("title"), f.get("evidence"), f.get("scope"), ""]
            for f in concl.get("findings") or []]
           + [["行动建议", a.get("action"), a.get("basis"), a.get("scope") or "", a.get("priority")]
              for a in concl.get("actions") or []])

    # 方案参数与可比性（业务化呈现，不输出 JSON、内部变量名或 True/False）
    sc = concl.get("scenario_comparison") or {}
    _sheet("方案参数", ["方案", "参数摘要", "结果摘要", "可比性", "说明"],
           [[s.get("display_name") or business_scenario_name(
                 s.get("scenario_name"), "", s.get("parameters")),
             _biz_kv(s.get("parameters")),
             _biz_kv(s.get("snapshot")),
             "可比" if sc.get("comparable", True) else "不可比",
             "；".join(sc.get("mismatch_reasons") or [])]
            for s in sc.get("scenarios") or []] or
           [["未选择方案", "", "", "", ""]])

    # 指标字典
    _sheet("指标字典", ["指标键", "中文名称", "口径说明"],
           [[BIZ_METRIC_KEY_LABELS.get(k, k), (concl.get("metric_dict") or {}).get(k, {}).get("label", k),
             (concl.get("metric_dict") or {}).get(k, {}).get("definition", "见对应模块技术文档")]
            for k in (report.get("metrics_snapshot") or {})])

    wb.save(out_path)
    return out_path


def render_csv(report: Dict[str, Any], out_path: Path) -> Path:
    """指标快照平铺 CSV（聚合结果，不含客户级明细）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["report_id", "report_name", "report_type", "workspace_id", "dataset_id",
                    "dataset_version", "period", "metric", "value", "unit_or_denominator", "note"])
        period = (report.get("reporting_period") or {}).get("label", "")
        for k, v in (report.get("metrics_snapshot") or {}).items():
            if isinstance(v, dict):
                w.writerow([report.get("report_id"), report.get("report_name"), report.get("report_type"),
                            report.get("workspace_id"), report.get("dataset_id"), report.get("dataset_version"),
                            period, k, v.get("value"), v.get("unit") or v.get("denominator") or "", v.get("note") or ""])
            else:
                w.writerow([report.get("report_id"), report.get("report_name"), report.get("report_type"),
                            report.get("workspace_id"), report.get("dataset_id"), report.get("dataset_version"),
                            period, k, v, "", ""])
    return out_path


def render_all(report: Dict[str, Any]) -> Dict[str, bytes]:
    """一次性生成 PDF / Excel / CSV 快照产物。"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        pdf = render_pdf(report, d / "report.pdf")
        xlsx = render_excel(report, d / "report.xlsx")
        csvp = render_csv(report, d / "report.csv")
        return {"pdf": pdf.read_bytes(), "xlsx": xlsx.read_bytes(), "csv": csvp.read_bytes()}
