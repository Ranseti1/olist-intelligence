"""P5 方案保存与比较公共能力（DecisionFlow 两个工作空间分别调用）。

方案保存当时的数据集版本、模型版本、业务截止与结果快照；数据更新后旧方案仍保留
当时计算结果，用户可选择用最新数据重算。不同工作空间、不同实验、不同数据版本、
不同口径的方案禁止直接数值排名，只允许同一决策目标与可比口径下比较。
"""
from __future__ import annotations

import csv
import io
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.core.config import ROOT

DATASETS_ROOT = Path(os.environ.get("DECISIONFLOW_DATASETS_ROOT", str(ROOT / "data" / "datasets")))
LOCK = threading.RLock()
FIELDS = (
    "scenario_id", "scenario_name", "workspace_id", "dataset_id", "dataset_version",
    "experiment_id", "model_version", "business_as_of", "strategy_type", "parameters",
    "evaluation_window", "result_snapshot", "created_at", "updated_at",
)
COMPARE_KEYS = (
    "workspace_id", "strategy_type", "dataset_id", "dataset_version",
    "experiment_id", "model_version", "business_as_of", "evaluation_window",
)
COMPARE_LABELS = {
    "workspace_id": "工作空间", "strategy_type": "决策目标", "dataset_id": "数据集",
    "dataset_version": "数据版本", "experiment_id": "实验", "model_version": "模型版本",
    "business_as_of": "业务截止", "evaluation_window": "评估窗口",
}

# P5.1.3：业务人群与筛选条件也必须进入可比口径检查
SCOPE_PARAM_KEYS = {
    "customer_state": "客户州", "seller_state": "商家州", "category": "商品品类",
    "start_month": "历史观察起始月", "end_month": "历史观察结束月",
    "start_date": "业务执行起始日期", "end_date": "业务执行结束日期",
    "business_date": "业务实际执行日期", "min_n": "最低合格样本量",
    "candidate_pool": "候选池定义", "review_window": "评价观察窗口",
    "experiment_subjects": "实验对象", "experiment_arm": "实验分组",
}
SCOPE_WINDOW_KEYS = {
    "selected_window": "验证窗口", "temporal_window": "验证窗口",
    "start_month": "历史观察起始月", "end_month": "历史观察结束月",
    "start_date": "业务执行起始日期", "end_date": "业务执行结束日期",
    "review_observation_window": "评价观察窗口",
    "candidate_pool_definition": "候选池定义",
    "experiment_subjects": "实验对象", "experiment_arms": "实验分组",
}
CAPACITY_KEY = "capacity"
MODE_LABELS = {
    "same_strategy_capacity": "同策略容量比较",
    "same_capacity_strategy": "同容量策略比较",
    "combined": "综合方案比较",
}


class ScenarioError(ValueError):
    pass


def _path(workspace_id: str) -> Path:
    return DATASETS_ROOT / workspace_id / "scenarios.json"


def _read(workspace_id: str) -> Dict[str, Any]:
    p = _path(workspace_id)
    if not p.exists():
        return {"schema_version": "1.0", "workspace_id": workspace_id, "scenarios": []}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": "1.0", "workspace_id": workspace_id, "scenarios": []}
    d.setdefault("scenarios", [])
    return d


def _write(workspace_id: str, data: Dict[str, Any]) -> None:
    p = _path(workspace_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _normalize(payload: Dict[str, Any]) -> Dict[str, Any]:
    ws = str(payload.get("workspace_id") or "olist").strip()
    if ws not in ("olist",):
        raise ScenarioError("workspace_id 仅支持 olist")
    name = str(payload.get("scenario_name") or "").strip()
    if not name:
        raise ScenarioError("方案名称不能为空")
    st = str(payload.get("strategy_type") or "").strip()
    if not st:
        raise ScenarioError("strategy_type 不能为空")
    return {
        "scenario_name": name[:120],
        "workspace_id": ws,
        "dataset_id": str(payload.get("dataset_id") or ""),
        "dataset_version": int(payload.get("dataset_version") or 1),
        "experiment_id": payload.get("experiment_id") or None,
        "model_version": str(payload.get("model_version") or "research"),
        "business_as_of": payload.get("business_as_of") or None,
        "strategy_type": st,
        "parameters": dict(payload.get("parameters") or {}),
        "evaluation_window": dict(payload.get("evaluation_window") or {}),
        "result_snapshot": dict(payload.get("result_snapshot") or {}),
    }


def create_scenario(payload: Dict[str, Any]) -> Dict[str, Any]:
    with LOCK:
        row = _normalize(payload)
        data = _read(row["workspace_id"])
        if any(s["scenario_name"] == row["scenario_name"] for s in data["scenarios"]):
            raise ScenarioError("同一工作空间内方案名称不能重复")
        now = _now()
        row.update({
            "scenario_id": f"scn_{uuid.uuid4().hex[:12]}",
            "created_at": now, "updated_at": now,
        })
        data["scenarios"].append(row)
        _write(row["workspace_id"], data)
        return row


def list_scenarios(workspace_id: str = "olist", strategy_type: Optional[str] = None) -> List[Dict[str, Any]]:
    with LOCK:
        rows = _read(workspace_id)["scenarios"]
        if strategy_type:
            rows = [r for r in rows if r.get("strategy_type") == strategy_type]
        return sorted(rows, key=lambda r: (r.get("created_at") or "", r.get("scenario_id") or ""), reverse=True)


def get_scenario(scenario_id: str) -> Dict[str, Any]:
    with LOCK:
        for ws in ("olist",):
            for r in _read(ws)["scenarios"]:
                if r["scenario_id"] == scenario_id:
                    return r
        raise ScenarioError(f"方案不存在：{scenario_id}")


def rename_scenario(scenario_id: str, scenario_name: str) -> Dict[str, Any]:
    name = str(scenario_name or "").strip()
    if not name:
        raise ScenarioError("方案名称不能为空")
    with LOCK:
        row = get_scenario(scenario_id)
        data = _read(row["workspace_id"])
        if any(s["scenario_id"] != scenario_id and s["scenario_name"] == name for s in data["scenarios"]):
            raise ScenarioError("同一工作空间内方案名称不能重复")
        for s in data["scenarios"]:
            if s["scenario_id"] == scenario_id:
                s["scenario_name"] = name[:120]
                s["updated_at"] = _now()
                out = s
        _write(row["workspace_id"], data)
        return out


def copy_scenario(scenario_id: str, scenario_name: Optional[str] = None) -> Dict[str, Any]:
    with LOCK:
        row = dict(get_scenario(scenario_id))
        name = str(scenario_name or (row["scenario_name"] + " · 副本")).strip()
        row.pop("scenario_id", None)
        row.pop("created_at", None)
        row.pop("updated_at", None)
        row["scenario_name"] = name[:120]
        return create_scenario(row)


def delete_scenario(scenario_id: str) -> Dict[str, Any]:
    with LOCK:
        row = get_scenario(scenario_id)
        data = _read(row["workspace_id"])
        data["scenarios"] = [s for s in data["scenarios"] if s["scenario_id"] != scenario_id]
        _write(row["workspace_id"], data)
        return {"deleted": scenario_id}


def _val_text(v: Any) -> str:
    if v is None or v == "":
        return "未设定"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return str(v)


def _mismatch_reasons(rows: List[Dict[str, Any]]) -> List[str]:
    reasons: List[str] = []
    for key in COMPARE_KEYS:
        vals = {_val_text(r.get(key)) for r in rows}
        if len(vals) > 1:
            reasons.append(f"{COMPARE_LABELS[key]}不一致（{', '.join(sorted(vals))}）")
    # 业务人群、筛选条件、观察窗口与实验分组必须一致
    for label_key, scope_keys in (("parameters", SCOPE_PARAM_KEYS), ("evaluation_window", SCOPE_WINDOW_KEYS)):
        for key, label in scope_keys.items():
            vals = {_val_text((r.get(label_key) or {}).get(key)) for r in rows}
            if len(vals) > 1:
                reasons.append(f"{label}不一致（{', '.join(sorted(vals))}）")
    return reasons


def _comparison_mode(rows: List[Dict[str, Any]]) -> tuple[str, bool, List[str]]:
    """区分同容量策略比较、同策略容量比较与综合方案比较，防止单因素收益误读。"""
    param_keys = sorted({k for r in rows for k in (r.get("parameters") or {}).keys()})
    differing = [k for k in param_keys
                 if len({_val_text((r.get("parameters") or {}).get(k)) for r in rows}) > 1]
    cap_vals = {_val_text((r.get("parameters") or {}).get(CAPACITY_KEY)) for r in rows}
    capacity_differs = len(cap_vals) > 1
    other_diffs = [k for k in differing if k != CAPACITY_KEY]
    if capacity_differs and not other_diffs:
        return "same_strategy_capacity", True, differing
    if not capacity_differs and other_diffs:
        return "same_capacity_strategy", False, differing
    if not differing:
        return "same_strategy_capacity", False, differing
    return "combined", False, differing


def compare_scenarios(scenario_ids: List[str], current_context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """同口径方案比较；不同数据版本/实验/工作空间/人群只给提示，禁止直接数值排名。"""
    rows = [get_scenario(sid) for sid in scenario_ids]
    if not rows:
        raise ScenarioError("请至少选择一个方案")
    reasons = _mismatch_reasons(rows)
    stale = []
    if current_context:
        for r in rows:
            diffs = [k for k in ("dataset_id", "dataset_version")
                     if current_context.get(k) is not None and str(r.get(k)) != str(current_context.get(k))]
            if diffs:
                stale.append({"scenario_id": r["scenario_id"], "scenario_name": r["scenario_name"],
                              "reason": "方案基于历史数据版本，与当前活动数据集不一致",
                              "fields": diffs})
    comparable = not reasons
    mode, single_factor_marginal, differing_params = _comparison_mode(rows)
    table = []
    for r in rows:
        snap = r.get("result_snapshot") or {}
        table.append({
            "scenario_id": r["scenario_id"], "scenario_name": r["scenario_name"],
            "capacity": (r.get("parameters") or {}).get(CAPACITY_KEY),
            "sort_by": (r.get("parameters") or {}).get("sort_by") or (r.get("parameters") or {}).get("strategy"),
            "dataset_version": r.get("dataset_version"), "created_at": r.get("created_at"),
            "snapshot": snap,
        })
    marginal = []
    if comparable and single_factor_marginal and len(table) >= 2:
        ordered = sorted([t for t in table if t["capacity"] is not None], key=lambda x: float(x["capacity"]))
        for a, b in zip(ordered, ordered[1:]):
            va, vb = a["snapshot"], b["snapshot"]
            hist_a, hist_b = va.get("historical_coverage_pct"), vb.get("historical_coverage_pct")
            fut_a, fut_b = va.get("future_coverage_all_pct"), vb.get("future_coverage_all_pct")
            marginal.append({
                "from_scenario": a["scenario_name"], "to_scenario": b["scenario_name"],
                "capacity_delta": (float(b["capacity"]) - float(a["capacity"])) if None not in (a["capacity"], b["capacity"]) else None,
                "historical_coverage_delta_pp": round(float(hist_b) - float(hist_a), 2)
                if None not in (hist_a, hist_b) else None,
                "future_coverage_delta_pp": round(float(fut_b) - float(fut_a), 2)
                if None not in (fut_a, fut_b) else None,
            })
    mode_note = {
        "same_strategy_capacity": "仅容量变化，可按同策略计算单因素容量边际收益。",
        "same_capacity_strategy": "容量相同、排序策略不同，仅可做同容量策略并列比较，禁止给出容量边际收益。",
        "combined": "同时改变容量与其他参数，仅可做综合方案并列展示，禁止将全部差异解释为增加资源容量的单因素收益。",
    }[mode]
    return {
        "comparable": comparable, "mismatch_reasons": reasons, "stale_version_warnings": stale,
        "comparison_mode": mode, "comparison_mode_label": MODE_LABELS[mode],
        "differing_parameters": differing_params,
        "single_factor_marginal_allowed": bool(comparable and single_factor_marginal),
        "mode_note": mode_note,
        "scenarios": table, "marginal": marginal,
        "policy": ("只允许同一决策目标、同一工作空间、同一数据集版本、同一实验、同一人群筛选与可比口径下的方案进行数值排名；"
                   "同策略容量比较才计算单因素边际收益；不同数据版本的方案保留当时快照，可用最新数据重算后再比较。"),
    }


def export_scenarios_csv(workspace_id: str = "olist", scenario_ids: Optional[List[str]] = None) -> bytes:
    with LOCK:
        rows = list_scenarios(workspace_id)
        if scenario_ids:
            ids = set(scenario_ids)
            rows = [r for r in rows if r["scenario_id"] in ids]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            item = dict(r)
            for k in ("parameters", "evaluation_window", "result_snapshot"):
                item[k] = json.dumps(item.get(k) or {}, ensure_ascii=False)
            w.writerow(item)
        return ("\ufeff" + buf.getvalue()).encode("utf-8")
