"""Olist 增量更新引擎（P3.8A）。

严格区分新增、更新、跳过重复与异常隔离，保证：
- 同一文件重复导入不产生重复订单或金额；
- 空字段不覆盖已有有效信息；
- 旧订单状态不覆盖新状态；
- 无可靠更新时间依据的冲突记录进入待处理；
- 已有订单新增评价可更新诊断，多次支付正确聚合，跨卖家不重复累加；
- 评价事件按 (order_id, review_id) 保留历史，可恢复指定时点可见状态；
- 未签收订单可进入经营库，但不混入有效送达口径；
- 候选库独立生成，确认前原数据完全不受影响，事务失败可恢复。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb
import pandas as pd

from analytics import data_pipeline, diagnostics, prediction_timing
from analytics.order_lifecycle import LIFECYCLE_TABLE, build_order_lifecycle
from backend.app.core.import_contract import RAW_FILE_MAP, TABLE_CONTRACTS, canonicalize_columns
from backend.app.core.table_digest import CORE_PROCESSED_TABLES, content_digest

STATUS_PROGRESS = {
    "pending": 0, "approved": 1, "invoiced": 1, "processing": 1, "shipped": 2,
    "delivered": 3, "canceled": 3, "unavailable": 1, "created": 0, "": -1,
}

TIMESTAMP_FIELDS = {
    "order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
    "order_delivered_customer_date", "order_estimated_delivery_date",
    "shipping_limit_date", "review_creation_date", "review_answer_timestamp",
}


def _row_key(table: str, row: Dict[str, Any]) -> str:
    spec = TABLE_CONTRACTS[table]
    pk = spec.get("primary_key") or []
    if pk:
        return "|".join(str(row.get(c, "") or "") for c in pk)
    return hashlib.sha256(json.dumps(
        {c: str(row.get(c, "") or "") for c in spec["fields"]},
        sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _parse_ts(val: Any) -> Optional[datetime]:
    s = str(val or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def _validate_row(table: str, row: Dict[str, Any], row_no: int,
                  data_cutoff: Optional[str]) -> List[Dict[str, Any]]:
    """三级数据质量检查：阻断 / 警告 / 信息。"""
    spec = TABLE_CONTRACTS[table]
    issues: List[Dict[str, Any]] = []

    def add(level: str, rule: str, detail: str):
        issues.append({"level": level, "table_name": table, "row_no": row_no,
                       "record_key": _row_key(table, row), "rule": rule, "detail": detail})

    for c in spec["required"]:
        if not str(row.get(c, "") or "").strip():
            add("blocking", "missing_required", f"必填字段 {c} 为空")
    for c in spec["datetime"]:
        raw = str(row.get(c, "") or "").strip()
        if raw and _parse_ts(raw) is None:
            add("blocking", "invalid_timestamp", f"{c} 无法解析：{raw}")
    for c in spec["numeric"]:
        raw = str(row.get(c, "") or "").strip()
        if raw:
            try:
                v = float(raw)
                if v < 0:
                    add("warning", "negative_numeric", f"{c} 为负数：{raw}")
            except ValueError:
                add("blocking", "invalid_numeric", f"{c} 非数值：{raw}")
    if table == "order_reviews":
        raw = str(row.get("review_score", "") or "").strip()
        if raw:
            try:
                v = float(raw)
                if not (1 <= v <= 5):
                    add("blocking", "review_score_range", f"评分超出 1–5：{raw}")
            except ValueError:
                pass
    if table == "orders":
        p = _parse_ts(row.get("order_purchase_timestamp"))
        d = _parse_ts(row.get("order_delivered_customer_date"))
        c = _parse_ts(row.get("order_delivered_carrier_date"))
        a = _parse_ts(row.get("order_approved_at"))
        if d and p and d < p:
            add("blocking", "delivery_before_purchase", "签收时间早于下单时间")
        if c and a and c < a:
            add("warning", "negative_approve_ship", "物流交接时间早于审批时间")
        if d and c and d < c:
            add("warning", "delivery_before_carrier", "签收时间早于物流交接时间")
        if a and p and a < p:
            add("warning", "approve_before_purchase", "审批时间早于下单时间")
        if not d and str(row.get("order_status", "") or "").lower() == "delivered":
            add("warning", "delivered_without_receipt", "状态为 delivered 但缺少实际签收时间")
        if not d:
            add("info", "undelivered_order", "未签收订单允许签收时间为空，不进入有效送达口径")
        est = _parse_ts(row.get("order_estimated_delivery_date"))
        if est and d and d > est:
            add("info", "late_delivery", "实际签收晚于预计送达日期")
        if data_cutoff:
            cut = _parse_ts(data_cutoff)
            if cut and p and p > cut:
                add("warning", "after_data_cutoff", f"下单时间晚于业务截止 {data_cutoff}")
            if cut and d and d > cut:
                add("warning", "future_delivery", f"签收时间晚于业务截止 {data_cutoff}")
    if table == "order_payments":
        add("info", "payment_record", "支付记录按 (order_id, payment_sequential) 聚合；一单多支付属正常业务")
    if table == "order_reviews":
        add("info", "review_event", "评价按 (order_id, review_id) 保留事件，review_id 非全局唯一")
    if table == "geolocation":
        add("info", "geo_surrogate_key", "地理表无天然主键，以内容哈希去重")
    return issues


def _merge_rows(table: str, existing: Dict[str, Any], incoming: Dict[str, Any],
                row_no: int) -> Tuple[str, Dict[str, Any], List[Dict[str, Any]]]:
    """返回 (decision, merged_row, issues)。decision ∈ new/update/skip_duplicate/conflict。"""
    issues: List[Dict[str, Any]] = []
    fields = TABLE_CONTRACTS[table]["fields"]
    merged = dict(existing)
    changed = False

    def issue(level: str, rule: str, detail: str):
        issues.append({"level": level, "table_name": table, "row_no": row_no,
                       "record_key": _row_key(table, incoming), "rule": rule, "detail": detail})

    if table == "orders":
        old_prog = STATUS_PROGRESS.get(str(existing.get("order_status", "") or "").lower(), 0)
        new_prog = STATUS_PROGRESS.get(str(incoming.get("order_status", "") or "").lower(), 0)
        old_deliv = _parse_ts(existing.get("order_delivered_customer_date"))
        new_deliv = _parse_ts(incoming.get("order_delivered_customer_date"))
        if new_prog < old_prog or (old_deliv and new_deliv and new_deliv < old_deliv):
            issue("warning", "stale_status_ignored", " incoming 状态时间早于现有记录，已阻止旧状态覆盖")
            return "conflict", merged, issues
        if new_prog > old_prog:
            issue("info", "status_advanced", "订单状态按时间顺序推进")

    for c in fields:
        if table == "orders" and c == "order_status":
            old_s = str(existing.get(c, "") or "").strip()
            new_s = str(incoming.get(c, "") or "").strip()
            if new_s and new_s != old_s and STATUS_PROGRESS.get(new_s.lower(), 0) >= STATUS_PROGRESS.get(old_s.lower(), 0):
                merged[c] = new_s
                changed = True
            continue
        old = str(existing.get(c, "") or "").strip()
        new = str(incoming.get(c, "") or "").strip()
        if not new:
            continue  # 空字段不覆盖已有有效信息
        if not old:
            merged[c] = new
            changed = True
        elif old != new:
            if table == "orders" and c in TIMESTAMP_FIELDS:
                ot, nt = _parse_ts(old), _parse_ts(new)
                if ot and nt and nt >= ot:
                    merged[c] = new
                    changed = True
                    continue
            if table == "order_reviews" and c in ("review_comment_message", "review_comment_title"):
                # 评价文本更新保留事件关系，不覆盖历史；同一事件键完全相同已在前置判重中处理
                issue("warning", "review_event_conflict", f"{c} 内容不同，保留现有事件并隔离冲突")
                return "conflict", merged, issues
            issue("warning", "field_conflict", f"{c} 冲突：现有 {old[:40]} / 新值 {new[:40]}；保留现有值")
    return ("update" if changed else "skip_duplicate"), merged, issues


def load_dataset_raw_tables(db_path: Path) -> Dict[str, pd.DataFrame]:
    """读取数据集 DuckDB 中的九张原始表。"""
    con = None
    from analytics.data_pipeline import load_duckdb
    con = load_duckdb(db_path)
    try:
        out: Dict[str, pd.DataFrame] = {}
        for table in RAW_FILE_MAP:
            try:
                df = con.execute(f'SELECT * FROM "{table}"').df()
            except Exception:
                df = pd.DataFrame(columns=TABLE_CONTRACTS[table]["fields"])
            out[table] = df.astype(str).replace("nan", "").replace("None", "")
        return out
    finally:
        con.close()


def apply_staged_tables(current_tables: Dict[str, pd.DataFrame],
                        staged: Dict[str, pd.DataFrame],
                        data_cutoff: Optional[str] = None) -> Dict[str, Any]:
    """执行新增/更新/跳过/隔离判定，返回合并后的原始表与决策明细。"""
    merged_tables = {t: df.copy() for t, df in current_tables.items()}
    decisions: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    info_counts: Dict[str, int] = {}
    quarantine_rows: Dict[str, List[Dict[str, Any]]] = {}

    for table, df in staged.items():
        spec = TABLE_CONTRACTS[table]
        fields = spec["fields"]
        mapping, ignored, unknown = canonicalize_columns(table, list(df.columns))
        if unknown:
            issues.append({"level": "warning", "table_name": table, "row_no": 0,
                           "record_key": "", "rule": "unknown_columns",
                           "detail": "忽略未知字段：" + ", ".join(unknown)})
        std = df.rename(columns=mapping).copy()
        for c in fields:
            if c not in std.columns:
                std[c] = ""
        std = std[fields].fillna("").astype(str)

        # 地理表无天然主键（百万级），按全字段内容哈希向量化去重，避免逐行字典开销
        if table == "geolocation":
            old = merged_tables.get(table, pd.DataFrame(columns=fields))
            combined = pd.concat([old, std], ignore_index=True).drop_duplicates()
            n_new_geo = len(combined) - len(old)
            merged_tables[table] = combined
            issues.append({"level": "info", "table_name": table, "row_no": 0, "record_key": "",
                           "rule": "geo_surrogate_key",
                           "detail": f"本次 {len(std)} 行，按内容哈希去重后新增 {n_new_geo} 行"})
            decisions.append({"table": table, "row_no": 0, "key": "content_hash",
                              "decision": "new" if n_new_geo > 0 else "skip_duplicate",
                              "reason": f"content dedup +{n_new_geo}"})
            continue

        existing_map: Dict[str, Dict[str, Any]] = {}
        for rec in merged_tables.get(table, pd.DataFrame(columns=fields)).to_dict("records"):
            existing_map[_row_key(table, rec)] = {c: str(rec.get(c, "") or "") for c in fields}
        q_rows: List[Dict[str, Any]] = []
        for idx, rec in enumerate(std.to_dict("records"), start=1):
            row = {c: str(rec.get(c, "") or "").strip() for c in fields}
            row_issues = _validate_row(table, row, idx, data_cutoff)
            for ri in row_issues:
                if ri["level"] == "info":
                    if info_counts.get(table, 0) < 2000:
                        issues.append(ri)
                        info_counts[table] = info_counts.get(table, 0) + 1
                else:
                    issues.append(ri)
            if any(i["level"] == "blocking" for i in row_issues):
                decisions.append({"table": table, "row_no": idx, "key": _row_key(table, row),
                                  "decision": "quarantine", "reason": "blocking_quality"})
                q_rows.append(row)
                continue
            key = _row_key(table, row)
            if key in existing_map:
                decision, merged_row, merge_issues = _merge_rows(table, existing_map[key], row, idx)
                issues.extend(merge_issues)
                if decision == "conflict":
                    decisions.append({"table": table, "row_no": idx, "key": key,
                                      "decision": "quarantine", "reason": "unresolved_conflict"})
                    q_rows.append(row)
                    continue
                if decision == "update":
                    existing_map[key] = merged_row
                decisions.append({"table": table, "row_no": idx, "key": key,
                                  "decision": decision, "reason": ""})
            else:
                existing_map[key] = row
                decisions.append({"table": table, "row_no": idx, "key": key,
                                  "decision": "new", "reason": ""})
        merged_tables[table] = pd.DataFrame(list(existing_map.values()), columns=fields)
        if q_rows:
            quarantine_rows[table] = q_rows
    counts = {d: sum(1 for x in decisions if x["decision"] == d)
              for d in ("new", "update", "skip_duplicate", "quarantine")}
    return {"tables": merged_tables, "decisions": decisions[:5000], "issues": issues,
            "quarantine": quarantine_rows, "counts": counts}


def metric_snapshot(db_path: Path) -> Dict[str, Any]:
    """用于更新前后预览的核心经营指标。"""
    ov = diagnostics.overview({}, db_path=db_path)
    con = None
    from analytics.data_pipeline import load_duckdb
    con = load_duckdb(db_path)
    try:
        n_unreviewed = con.execute(
            "SELECT count(*) FROM fact_orders WHERE has_review = 0 AND is_valid_delivered = 1"
        ).fetchone()[0]
        n_undelivered = con.execute(
            "SELECT count(*) FROM fact_orders WHERE is_valid_delivered = 0"
        ).fetchone()[0]
    finally:
        con.close()
    return {
        "n_orders": ov["n_orders"], "n_scored": ov["n_scored"], "n_negative": ov["n_negative"],
        "negative_rate_pct": ov["negative_rate_pct"], "delayed_rate_pct": ov["delayed_rate_pct"],
        "avg_fulfillment_days": ov["avg_fulfillment_days"],
        "undelivered_in_pool": n_undelivered, "pending_callback_orders": n_unreviewed,
        "data_range": ov["data_range"],
    }


def rebuild_candidate_db(current_db: Path, candidate_raw: Dict[str, pd.DataFrame],
                         import_id: str, import_type: str, issues: List[Dict[str, Any]],
                         quarantine: Dict[str, List[Dict[str, Any]]],
                         candidate_dir: Path) -> Tuple[Path, Dict[str, str]]:
    """从候选原始九表重建完整分析层并写入独立候选数据库（不影响当前库）。"""
    candidate_dir.mkdir(parents=True, exist_ok=True)
    tmp_raw_dir = candidate_dir / "raw_rebuild"
    tmp_raw_dir.mkdir(exist_ok=True)
    for table, fn in RAW_FILE_MAP.items():
        df = candidate_raw.get(table, pd.DataFrame(columns=TABLE_CONTRACTS[table]["fields"]))
        df.to_csv(tmp_raw_dir / fn, index=False, encoding="utf-8")
    processed, _ = data_pipeline.build_tables(tmp_raw_dir, expected_total_rows=None)
    for fn, df in processed.items():
        for c, nd in data_pipeline.ROUND_MAP.items():
            if c in df.columns:
                df[c] = df[c].round(nd)
    timing = prediction_timing.build_timing_table(
        db_path=current_db, write_csv=False, write_duckdb=False,
        raw_reviews_df=candidate_raw["order_reviews"],
        fact_orders_df=processed["fact_orders.csv"],
    )
    candidate_db = candidate_dir / f"candidate_{import_id}.duckdb"
    shutil.copy2(current_db, candidate_db)
    data_pipeline.close_shared_connection()
    con = duckdb.connect(str(candidate_db), read_only=False)
    try:
        for fn, df in processed.items():
            con.register("_cand_df", df)
            con.execute(f'CREATE OR REPLACE TABLE "{fn[:-4]}" AS SELECT * FROM _cand_df')
            con.unregister("_cand_df")
        con.register("_timing_df", timing)
        con.execute("CREATE OR REPLACE TABLE fact_prediction_timing AS SELECT * FROM _timing_df")
        con.unregister("_timing_df")
        lifecycle = build_order_lifecycle(
            candidate_raw, processed["fact_orders.csv"], source_batch_id=import_id)
        con.register("_lifecycle_df", lifecycle)
        con.execute(f'CREATE OR REPLACE TABLE "{LIFECYCLE_TABLE}" AS SELECT * FROM _lifecycle_df')
        con.unregister("_lifecycle_df")
        for table, df in candidate_raw.items():
            con.register("_raw_df", df)
            con.execute(f'CREATE OR REPLACE TABLE "{table}" AS SELECT * FROM _raw_df')
            con.unregister("_raw_df")
        # 严格历史快照所需的原始评价事件表：来自当前活动数据集的 order_reviews，不回退演示 CSV
        events = data_pipeline.build_raw_review_events(candidate_raw.get("order_reviews", pd.DataFrame()))
        con.register("_events_df", events)
        con.execute("CREATE OR REPLACE TABLE raw_review_events AS SELECT * FROM _events_df")
        con.unregister("_events_df")
        con.execute("CREATE OR REPLACE TABLE meta_quality_issues (import_id VARCHAR, level VARCHAR, "
                    "table_name VARCHAR, row_no INTEGER, record_key VARCHAR, rule VARCHAR, detail VARCHAR)")
        if issues:
            stored = [i for i in issues if i["level"] != "info"] + [i for i in issues if i["level"] == "info"][:2000]
            con.executemany("INSERT INTO meta_quality_issues VALUES (?,?,?,?,?,?,?)", [
                (import_id, i["level"], i["table_name"], i["row_no"], i["record_key"][:256],
                 i["rule"], i["detail"][:512]) for i in stored])
        con.execute("INSERT INTO meta_imports VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            import_id, datetime.now().isoformat(timespec="seconds"), import_type, "", "",
            "preview", 0, 0, 0, 0, "候选库预览，尚未确认写入",
        ])
    finally:
        con.close()
    digest = content_digest(candidate_db, CORE_PROCESSED_TABLES)
    return candidate_db, digest


def prepare_import(current_db: Path, staged: Dict[str, pd.DataFrame],
                   import_type: str, import_id: str, staging_dir: Path,
                   data_cutoff: Optional[str] = None,
                   filename: str = "", file_sha256: str = "") -> Dict[str, Any]:
    """完成字段检查、质量验证、影响预览，生成候选库；原库零改动。"""
    current_raw = load_dataset_raw_tables(current_db)
    result = apply_staged_tables(current_raw, staged, data_cutoff)
    before = metric_snapshot(current_db)
    candidate_db, digest = rebuild_candidate_db(
        current_db, result["tables"], import_id, import_type,
        result["issues"], result["quarantine"], staging_dir / "candidate",
    )
    after = metric_snapshot(candidate_db)
    issues_by_level = {lvl: sum(1 for i in result["issues"] if i["level"] == lvl)
                       for lvl in ("blocking", "warning", "info")}
    preview = {
        "before": before, "after": after,
        "delta": {
            "n_orders": after["n_orders"] - before["n_orders"],
            "n_scored": after["n_scored"] - before["n_scored"],
            "n_negative": after["n_negative"] - before["n_negative"],
            "negative_rate_pct": round(after["negative_rate_pct"] - before["negative_rate_pct"], 4)
            if after["negative_rate_pct"] is not None and before["negative_rate_pct"] is not None else None,
            "delayed_rate_pct": round(after["delayed_rate_pct"] - before["delayed_rate_pct"], 4)
            if after["delayed_rate_pct"] is not None and before["delayed_rate_pct"] is not None else None,
            "pending_callback_orders": after["pending_callback_orders"] - before["pending_callback_orders"],
        },
    }
    return {
        "import_id": import_id, "import_type": import_type, "filename": filename,
        "file_sha256": file_sha256, "staging_dir": staging_dir,
        "candidate_db": candidate_db, "candidate_digest": digest,
        "counts": result["counts"], "issues": result["issues"],
        "issues_by_level": issues_by_level, "decisions": result["decisions"],
        "quarantine": result["quarantine"], "preview": preview,
    }

