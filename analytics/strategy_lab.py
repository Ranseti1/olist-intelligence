"""P5 策略实验室服务层：复用 P3.4 / P3.6 / P4.1 引擎，统一四个经营场景的输入输出。

设计原则：
1. 不开发新预测模型、不新增第三套数据集；四个场景均复用已冻结研究与业务引擎。
2. 严格绑定当前活动数据集版本（db_path），禁止回退演示库。
3. 配送承诺场景仅做历史情景重算，禁止输出因果效应或「预计减少 X 条差评」。
4. 每个场景返回统一 result_snapshot，供方案保存与同口径比较。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from analytics import callback_analysis as CA
from analytics import overdue_warning as OW
from analytics import seller_governance_service as SGS
from analytics.data_pipeline import load_duckdb

STRATEGY_TYPES = {
    "callback_allocation": "客服回访资源分配",
    "overdue_disposition": "逾期订单处置",
    "seller_investigation": "商家调查资源分配",
    "delivery_promise_recompute": "配送承诺情景分析",

}


def _pct(num: float, den: float) -> Optional[float]:
    return round(num / den * 100, 2) if den else None


def json_safe(obj: Any) -> Any:
    """将 NaN / inf 转为 None、numpy 标量转为 Python 原生类型，保证 FastAPI JSON 可序列化。"""
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return None if not np.isfinite(v) else v
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj


def _read_orders(db_path) -> pd.DataFrame:
    db = load_duckdb(db_path)
    try:
        return db.execute("SELECT * FROM fact_orders WHERE is_valid_delivered=1").df()
    finally:
        db.close()


def callback_allocation(db_path, business_date: Optional[str] = None, capacity: int = 100,
                        strategy: str = "model_risk", start_month: Optional[str] = None,
                        end_month: Optional[str] = None, category: Optional[str] = None,
                        customer_state: Optional[str] = None, seed: int = 42,
                        dataset_id: Optional[str] = None, dataset_version: Optional[int] = None) -> Dict[str, Any]:
    """场景一：有限客服容量下的当日执行名单与历史 Precision@K / Recall@K / Lift@K。

    P5.1.1：当日名单、历史验证与 CSV 导出共用 CA.rank_callback_strategy 同一排序规则；
    计划容量、候选订单、实际入选与剩余容量严格区分，历史验证表现独立展示。
    """
    if capacity < 1:
        raise ValueError("每日回访容量必须 ≥ 1 单")
    if strategy not in CA.STRATEGY_LABELS:
        raise ValueError(f"未知回访策略：{strategy}")
    filters = {k: v for k, v in {"start_month": start_month, "end_month": end_month,
                                 "category": category, "customer_state": customer_state}.items() if v}
    val = CA.history_validation(filters, capacity, seed, db_path, model_version="v1.2")
    dates = CA.available_dates(filters, db_path)
    if business_date:
        as_of = business_date
    else:
        in_window = [d for d in dates.get("dates", [])
                     if "2018-01-01" <= str(d.get("delivery_date", "")) <= "2018-08-31"
                     and int(d.get("n_eligible") or 0) > 0]
        enough = [d["delivery_date"] for d in in_window if int(d.get("n_eligible") or 0) >= capacity]
        if enough:
            as_of = enough[-1]
        else:
            as_of = max(in_window, key=lambda d: int(d.get("n_eligible") or 0))["delivery_date"] if in_window else None
    batch = (CA.callback_batch(as_of, capacity, filters, "v1.2", db_path,
                               strategy=strategy, seed=seed) if as_of else None)
    rows = (val.get("strategies") or [])
    chosen = next((r for r in rows if r.get("strategy") == strategy), None)
    batch_rows = (batch or {}).get("callback_list") or []
    kpi = batch["kpi"] if batch else {}
    n_candidates = int(kpi.get("n_eligible") or 0)
    n_selected = len(batch_rows)
    remaining = max(0, capacity - n_selected)
    data_ver = (f"{dataset_id} · v{dataset_version}" if dataset_id and dataset_version
                else (f"v{dataset_version}" if dataset_version else "当前活动数据集"))
    strategy_name = CA.STRATEGY_LABELS.get(strategy, strategy)
    sort_basis = CA.STRATEGY_SORT_BASIS.get(strategy, strategy)
    export_rows = []
    for r in batch_rows:
        item = dict(r)
        item["策略名称"] = strategy_name
        item["排名序号"] = r["rank"]
        item["入选原因"] = r["selection_reason"]
        item["业务日期"] = as_of
        item["数据版本"] = data_ver
        item["排序依据"] = sort_basis
        export_rows.append(item)
    random_row = next((r for r in rows if r.get("strategy") == "random"), None)
    precision = chosen.get("precision_at_k_pct") if chosen else None
    random_precision = random_row.get("precision_at_k_pct") if random_row else None
    n_obs = chosen.get("n_list_observed") if chosen else None
    hit = (int(round(precision / 100 * n_obs)) if None not in (precision, n_obs) else None)
    vs_random = (round(float(precision) - float(random_precision), 2)
                 if None not in (precision, random_precision) else None)
    hist = {
        "basis": val.get("date_basis"), "label_basis": val.get("label_basis"),
        "capacity_per_day": capacity, "strategy": strategy, "strategy_name": strategy_name,
        "precision_at_k_pct": precision,
        "recall_at_k_pct": chosen.get("recall_at_k_pct") if chosen else None,
        "lift_at_k": chosen.get("lift_at_k") if chosen else None,
        "list_observability_rate_pct": chosen.get("list_observability_rate_pct") if chosen else None,
        "n_list_observed": n_obs,
        "n_list_unobserved": chosen.get("n_list_unobserved") if chosen else None,
        "observed_negatives_in_list": hit,
        "random_precision_at_k_pct": random_precision,
        "precision_vs_random_pp": vs_random,
        "random_replay_count": chosen.get("random_replay_count") if strategy == "random" else None,
        "single_run_seed": chosen.get("single_run_seed") if strategy == "random" else None,
        "note": "历史验证周期内每日容量的汇总表现，不代表当日名单中已确认的差评人数。",
    }
    execution = {
        "business_date": as_of, "planned_capacity": capacity, "n_candidates": n_candidates,
        "n_selected": n_selected, "remaining_capacity": remaining,
        "strategy": strategy, "strategy_name": strategy_name, "sort_basis": sort_basis,
        "single_run_seed": seed if strategy == "random" else None,
        "note": ("当日执行名单按所选策略生成；随机策略为单次可复现种子抽样，"
                 "与历史 100 次随机回放均值不同。") if strategy == "random"
                else "当日执行名单按所选策略生成，与历史验证共用同一排序函数。",
    }
    return {
        "strategy_type": "callback_allocation",
        "workspace_id": "olist",
        "parameters": {"business_date": as_of, "capacity": capacity, "strategy": strategy,
                       "start_month": start_month, "end_month": end_month,
                       "category": category, "customer_state": customer_state, "seed": seed},
        "evaluation_window": {"basis": val.get("date_basis"), "label_basis": val.get("label_basis"),
                              "model_version": "v1.2"},
        "kpi": {"planned_capacity": capacity, "n_candidates": n_candidates,
                "n_selected": n_selected, "remaining_capacity": remaining,
                "precision_at_k_pct": hist["precision_at_k_pct"],
                "recall_at_k_pct": hist["recall_at_k_pct"],
                "lift_at_k": hist["lift_at_k"],
                "list_observability_rate_pct": hist["list_observability_rate_pct"],
                "n_list_observed": hist["n_list_observed"],
                "n_list_unobserved": hist["n_list_unobserved"],
                "observed_negatives_in_list": hist["observed_negatives_in_list"],
                "random_precision_at_k_pct": hist["random_precision_at_k_pct"],
                "precision_vs_random_pp": hist["precision_vs_random_pp"],
                "batch_date": as_of},
        "execution_list": execution,
        "historical_performance": hist,
        "result_snapshot": {
            "planned_capacity": capacity, "n_candidates": n_candidates,
            "n_selected": n_selected, "remaining_capacity": remaining,
            "strategy": strategy, "strategy_name": strategy_name, "batch_date": as_of,
            "historical_precision_at_k_pct": hist["precision_at_k_pct"],
            "historical_recall_at_k_pct": hist["recall_at_k_pct"],
            "historical_lift_at_k": hist["lift_at_k"],
            "historical_list_observability_rate_pct": hist["list_observability_rate_pct"],
            "n_list_observed": hist["n_list_observed"],
            "observed_negatives_in_list": hist["observed_negatives_in_list"],
            "random_precision_at_k_pct": hist["random_precision_at_k_pct"],
            "precision_vs_random_pp": hist["precision_vs_random_pp"],
            "observability_rate_pct": kpi.get("observability_rate_pct"),
        },
        "strategies": rows,
        "validation_status": val.get("data_status"),
        "validation_note": val.get("data_status_note"),
        "conclusion": val.get("business_conclusion"),
        "export_rows": export_rows,
        "note": ("当日执行名单复用 CA.rank_callback_strategy，与历史验证及 CSV 导出共用同一策略排序；"
                 "历史识别效率不等于实际可消除差评量。"),
    }


def overdue_disposition(db_path, start_date: str = "2018-01-01", end_date: str = "2018-08-31",
                        capacity: int = 50, cooldown_days: int = 7,
                        first_contact_priority: bool = True, escalation_override: bool = True,
                        random_seeds: int = 100, seed: int = 42) -> Dict[str, Any]:
    """场景二：每日联系容量、冷却期与首次联系优先策略对比。"""
    if start_date > end_date:
        raise ValueError("开始日期晚于结束日期")
    res = OW.overdue_strategy_comparison(start_date, end_date, capacity, cooldown_days, seed,
                                         None, db_path=db_path,
                                         escalation_override=escalation_override, random_seeds=random_seeds)
    rows = res.get("rows") or []
    main_name = "first_contact_priority" if first_contact_priority else "rule_tier_stage"
    main = next((r for r in rows if r.get("strategy") == main_name), None)
    repeat = _pct(float(main.get("n_repeat_tasks") or 0), float(main.get("n_tasks") or 0)) if main else None
    return {
        "strategy_type": "overdue_disposition",
        "workspace_id": "olist",
        "parameters": {"start_date": start_date, "end_date": end_date, "capacity": capacity,
                       "cooldown_days": cooldown_days, "first_contact_priority": first_contact_priority,
                       "escalation_override": escalation_override, "random_seeds": random_seeds, "seed": seed},
        "evaluation_window": {"start_date": start_date, "end_date": end_date, "basis": "签收前逾期预警回放"},
        "kpi": {"n_tasks": main.get("n_tasks") if main else 0,
                "n_unique_orders": main.get("n_unique_orders") if main else 0,
                "repeat_contact_rate_pct": repeat,
                "order_coverage_pct": main.get("order_coverage_pct") if main else None,
                "task_precision_pct": main.get("task_precision_pct") if main else None,
                "task_observability_rate_pct": main.get("task_observability_rate_pct") if main else None},
        "result_snapshot": {
            "n_tasks": main.get("n_tasks") if main else 0,
            "n_unique_orders": main.get("n_unique_orders") if main else 0,
            "repeat_contact_rate_pct": repeat,
            "order_coverage_pct": main.get("order_coverage_pct") if main else None,
            "task_precision_pct": main.get("task_precision_pct") if main else None,
        },
        "strategies": rows,
        "data_status": res.get("data_status"),
        "note": res.get("note") or "复用 P3.6 逾期预警回放引擎；历史识别效率不等于实际可消除差评量。",
        "export_rows": [],
    }


def seller_investigation(db_path, capacity: int = 20, min_n: int = 100,
                         sort_by: str = "excess", target_coverage: float = 0.8,
                         temporal_window: str = "W1") -> Dict[str, Any]:
    """场景三：有限调查容量、候选池上限、三窗口时间外覆盖率与同策略边际收益。

    P5.1.2：当前覆盖率、调查名单、边际收益与目标覆盖率反推统一使用 sort_by；
    默认展示 W1/W2/W3 三窗口比较并支持切换，保存方案记录所选验证窗口；重叠窗口不合并为独立样本。
    """
    if temporal_window not in ("W1", "W2", "W3"):
        raise ValueError("验证窗口仅支持 W1、W2、W3")
    cap = SGS.capacity_comparison(db_path, capacity, min_n, target_coverage, sort_by=sort_by)
    temp = SGS.temporal_validation(db_path, min_n, capacity)
    pri = SGS.seller_priority(db_path, capacity, min_n, sort_by)
    chosen = next((s for s in cap["strategies"] if s["strategy"] == sort_by), None)
    window_comparison = []
    for w in temp["windows"]:
        st_row = next((s for s in w["strategies"] if s["strategy"] == sort_by), None)
        window_comparison.append({
            "window": w["window"]["id"], "label": w["window"]["label"],
            "n_hist_qualified": w.get("cohort", {}).get("n_historical_sellers"),
            "n_future_qualified": w.get("cohort", {}).get("n_future_sellers"),
            "candidate_pool_ceiling_pct": w.get("candidate_pool_ceiling_pct"),
            "future_coverage_cohort_pct": st_row.get("future_coverage_cohort_pct") if st_row else None,
            "future_coverage_all_pct": st_row.get("future_coverage_all_pct") if st_row else None,
        })
    active_w = next((w for w in window_comparison if w["window"] == temporal_window), window_comparison[0])
    return {
        "strategy_type": "seller_investigation",
        "workspace_id": "olist",
        "parameters": {"capacity": capacity, "min_n": min_n, "sort_by": sort_by,
                       "target_coverage": target_coverage, "temporal_window": temporal_window},
        "evaluation_window": {"basis": f"全量历史 + P4.1 严格时间外验证 {temporal_window}",
                              "selected_window": temporal_window,
                              "temporal_windows": [w["window"]["label"] for w in temp["windows"]],
                              "overlap_note": temp.get("windows_overlap_note")},
        "kpi": {"historical_coverage_pct": chosen.get("coverage_pct") if chosen else None,
                "future_coverage_all_pct": active_w.get("future_coverage_all_pct"),
                "future_coverage_cohort_pct": active_w.get("future_coverage_cohort_pct"),
                "candidate_pool_ceiling_pct": active_w.get("candidate_pool_ceiling_pct"),
                "marginal_plus_10_pp": cap.get("marginal_plus_10", {}).get("marginal_coverage_pp"),
                "minimal_sellers_for_target": cap.get("minimal_sellers_for_target"),
                "selected_window": temporal_window},
        "result_snapshot": {
            "historical_coverage_pct": chosen.get("coverage_pct") if chosen else None,
            "temporal_window": temporal_window,
            "future_coverage_all_pct": active_w.get("future_coverage_all_pct"),
            "future_coverage_cohort_pct": active_w.get("future_coverage_cohort_pct"),
            "candidate_pool_ceiling_pct": active_w.get("candidate_pool_ceiling_pct"),
            "marginal_plus_10_pp": cap.get("marginal_plus_10", {}).get("marginal_coverage_pp"),
            "minimal_sellers_for_target": cap.get("minimal_sellers_for_target", {}).get("min_sellers"),
        },
        "strategies": cap["strategies"],
        "temporal_windows": temp["windows"],
        "window_comparison": window_comparison,
        "recommended_list": pri.get("export_rows") or [],
        "export_rows": pri.get("export_rows") or [],
        "note": ("复用 P4.1 严格时间快照引擎；覆盖率、名单、边际收益与目标反推统一使用所选策略 "
                 f"({cap.get('strategy_label', sort_by)})；W1/W2/W3 时间窗口存在重叠，不得合并为独立样本。"),
    }


def delivery_promise_recompute(db_path, current_promised_days: int = 15, new_promised_days: int = 18,
                               start_month: Optional[str] = None, end_month: Optional[str] = None,
                               category: Optional[str] = None, customer_state: Optional[str] = None) -> Dict[str, Any]:
    """场景四：配送承诺调整的纯历史分类重算，不做因果效应估计。"""
    if current_promised_days < 1 or new_promised_days < 1 or current_promised_days > 90 or new_promised_days > 90:
        raise ValueError("配送承诺天数须在 1–90 之间")
    fo = _read_orders(db_path)
    if fo.empty:
        raise ValueError("当前活动数据集没有有效送达订单")
    if start_month:
        fo = fo[fo["month"].astype(str) >= start_month]
    if end_month:
        fo = fo[fo["month"].astype(str) <= end_month]
    if category:
        fo = fo[fo["category"] == category]
    if customer_state:
        fo = fo[fo["customer_state"] == customer_state]
    if fo.empty:
        raise ValueError("当前筛选条件下没有有效送达订单")
    actual = (pd.to_datetime(fo["order_delivered_customer_date"], errors="coerce")
              - pd.to_datetime(fo["order_purchase_timestamp"], errors="coerce")).dt.total_seconds() / 86400
    fo = fo.assign(actual_days=actual).dropna(subset=["actual_days"])
    fo["old_over"] = (fo["actual_days"] > current_promised_days).astype(int)
    fo["new_over"] = (fo["actual_days"] > new_promised_days).astype(int)
    fo["changed"] = (fo["old_over"] != fo["new_over"]).astype(int)
    fo["added_over"] = ((fo["old_over"] == 0) & (fo["new_over"] == 1)).astype(int)
    fo["removed_over"] = ((fo["old_over"] == 1) & (fo["new_over"] == 0)).astype(int)
    n = len(fo)
    n_old, n_new = int(fo["old_over"].sum()), int(fo["new_over"].sum())
    affected = int(fo["changed"].sum())
    neg = fo["is_negative"].astype(float) if "is_negative" in fo.columns else pd.Series(0.0, index=fo.index)
    changed = fo[fo["changed"] == 1]

    def _breakdown(col: str) -> List[Dict[str, Any]]:
        if col not in fo.columns:
            return []
        g = fo.groupby(col).agg(n=("changed", "size"), affected=("changed", "sum"),
                                old_over=("old_over", "sum"), new_over=("new_over", "sum")).reset_index()
        g["affected_pct"] = (g["affected"] / g["n"] * 100).round(2)
        return [{"value": str(r[col]), "n": int(r["n"]), "affected": int(r["affected"]),
                 "affected_pct": float(r["affected_pct"]),
                 "old_over": int(r["old_over"]), "new_over": int(r["new_over"])}
                for _, r in g.sort_values("affected", ascending=False).head(12).iterrows()]

    changed_neg = neg[fo["changed"] == 1]
    changed_reviewed = int(changed_neg.notna().sum())
    changed_unreviewed = affected - changed_reviewed
    changed_negative_orders = int(np.nansum(changed_neg)) if affected else 0
    changed_negative_rate = _pct(changed_negative_orders, changed_reviewed)
    hist_late = _pct(int(fo["is_delayed"].sum()), n) if "is_delayed" in fo.columns else None
    export_cols = ["order_id", "category", "customer_state", "single_seller_id",
                   "actual_days", "old_over", "new_over", "is_negative"]
    all_export = changed[export_cols].to_dict("records") if not changed.empty else []
    preview_rows = all_export[:500]
    return {
        "strategy_type": "delivery_promise_recompute",
        "workspace_id": "olist",
        "parameters": {"current_promised_days": current_promised_days, "new_promised_days": new_promised_days,
                       "start_month": start_month, "end_month": end_month,
                       "category": category, "customer_state": customer_state},
        "evaluation_window": {"start_month": start_month, "end_month": end_month,
                              "basis": "历史有效送达订单实际送达耗时重算", "causal_claim_allowed": False},
        "kpi": {"n_orders": n,
                "historical_late_rate_pct": hist_late,
                "old_over_promised": n_old, "old_over_promised_pct": _pct(n_old, n),
                "new_over_promised": n_new, "new_over_promised_pct": _pct(n_new, n),
                "affected_orders": affected, "affected_pct": _pct(affected, n),
                "added_over_promised": int(fo["added_over"].sum()),
                "removed_over_promised": int(fo["removed_over"].sum()),
                "changed_with_review": changed_reviewed,
                "changed_unreviewed": changed_unreviewed,
                "changed_negative_rate_pct": changed_negative_rate,
                "changed_negative_orders": changed_negative_orders,
                "overall_negative_rate_pct": round(float(neg.mean()) * 100, 2),
                "n_export_rows": len(all_export), "n_preview_rows": len(preview_rows)},
        "result_snapshot": {
            "old_over_promised_pct": _pct(n_old, n),
            "new_over_promised_pct": _pct(n_new, n),
            "affected_orders": affected,
            "affected_pct": _pct(affected, n),
            "changed_negative_orders": changed_negative_orders,
            "changed_with_review": changed_reviewed,
            "changed_unreviewed": changed_unreviewed,
            "changed_negative_rate_pct": changed_negative_rate,
        },
        "breakdown": {"category": _breakdown("category"), "customer_state": _breakdown("customer_state"),
                      "seller": _breakdown("single_seller_id")},
        "preview_rows": preview_rows,
        "export_rows": all_export,
        "causal_claim_allowed": False,
        "note": ("历史情景重算：仅按新承诺天数重新分类历史订单的超承诺状态，并展示受影响订单的实际差评表现。"
                 "真实历史延迟率按每笔订单原本预计送达日期计算，与统一基准情景承诺天数下的超承诺率口径不同。"
                 "未识别调整承诺带来的真实因果效应，消费者购买决策、预期变化与真实差评改善尚未经过实验验证，"
                 "不得解读为「延长 N 天承诺预计减少 X 条差评」。"),
    }


def run_scenario(strategy_type: str, params: Dict[str, Any], db_path,
                 dataset_id: Optional[str] = None, dataset_version: Optional[int] = None) -> Dict[str, Any]:
    if strategy_type == "callback_allocation":
        return callback_allocation(db_path, dataset_id=dataset_id, dataset_version=dataset_version, **params)
    if strategy_type == "overdue_disposition":
        return overdue_disposition(db_path, **params)
    if strategy_type == "seller_investigation":
        return seller_investigation(db_path, **params)
    if strategy_type == "delivery_promise_recompute":
        return delivery_promise_recompute(db_path, **params)
    raise ValueError(f"未知策略场景：{strategy_type}")
