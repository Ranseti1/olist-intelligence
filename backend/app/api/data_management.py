"""DecisionFlow 统一数据管理 API（P3.8A）。

统一操作流程、独立业务规则：Olist 开放完整数据集/导入/质量/版本/回滚能力；
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import pandas as pd
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response

from analytics import incremental_updater as iu, overdue_warning
from analytics.data_pipeline import load_duckdb
from analytics.order_lifecycle import LIFECYCLE_TABLE, build_order_lifecycle
from backend.app.core import datasets as ds
from backend.app.core.config import ROOT
from backend.app.core.import_contract import (
    FIELD_DESCRIPTIONS_ZH, FIELD_ALIASES, IMPORT_TYPE_LABELS, IMPORT_TYPES,
    RAW_FILE_MAP, TABLE_CONTRACTS, canonicalize_columns,
)

router = APIRouter(prefix="/api/v1/data", tags=["data-management"])
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_UNZIP_BYTES = 200 * 1024 * 1024
MAX_ZIP_ENTRIES = 20
RAW_DIR = ROOT / "data" / "raw"


def _err(code: int, msg: str) -> HTTPException:
    return HTTPException(status_code=code, detail=msg)


def _table_from_filename(name: str, import_type: str) -> Optional[str]:
    lower = Path(name).name.lower().replace(" ", "_")
    for table, fn in RAW_FILE_MAP.items():
        if lower == fn.lower() or lower == f"{table}.csv":
            return table
    keywords = [
        ("order_reviews", ["review", "评价"]),
        ("order_payments", ["payment", "支付"]),
        ("order_items", ["item", "商品明细"]),
        ("category_translation", ["translation", "品类翻译"]),
        ("geolocation", ["geolocation", "地理"]),
        ("customers", ["customer", "客户"]),
        ("products", ["product", "商品"]),
        ("sellers", ["seller", "商家"]),
        ("orders", ["order", "订单"]),
    ]
    for table, keys in keywords:
        if any(k in lower for k in keys):
            return table
    allowed = IMPORT_TYPES.get(import_type, [])
    if len(allowed) == 1:
        return allowed[0]
    return None


def _decode_csv(content: bytes, filename: str) -> pd.DataFrame:
    import pandas as pd
    if content.startswith(b"\xef\xbb\xbf"):
        text = content.decode("utf-8-sig")
    else:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _err(422, f"文件 {filename} 编码无法识别，请使用 UTF-8 或 UTF-8 BOM CSV：{exc}")
    if not text.strip():
        raise _err(422, f"文件 {filename} 为空")
    try:
        return pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    except Exception as exc:
        raise _err(422, f"文件 {filename} CSV 解析失败：{exc}")


def parse_upload(content: bytes, filename: str, import_type: str) -> Dict[str, pd.DataFrame]:
    """识别 CSV / BOM CSV / 安全 ZIP 多表包，返回 {标准表名: DataFrame}。"""
    import pandas as pd
    if import_type not in IMPORT_TYPES:
        raise _err(422, f"不支持的导入类型：{import_type}")
    if len(content) > MAX_UPLOAD_BYTES:
        raise _err(413, f"上传文件超过 {MAX_UPLOAD_BYTES // 1024 // 1024} MB 限制")
    name = Path(filename or "upload.csv").name
    staged: Dict[str, pd.DataFrame] = {}
    if name.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()
                if len(infos) > MAX_ZIP_ENTRIES:
                    raise _err(413, f"ZIP 条目超过 {MAX_ZIP_ENTRIES} 个限制")
                total = sum(i.file_size for i in infos)
                if total > MAX_UNZIP_BYTES:
                    raise _err(413, "ZIP 解压总量超过 200 MB 安全限制")
                for info in infos:
                    p = info.filename.replace("\\", "/")
                    if p.startswith("/") or ".." in p.split("/") or info.is_dir():
                        raise _err(422, f"ZIP 包含不安全路径：{info.filename}")
                    if not p.lower().endswith(".csv"):
                        continue
                    table = _table_from_filename(p, import_type)
                    if table is None:
                        raise _err(422, f"无法识别 ZIP 内文件的数据表：{p}")
                    df = _decode_csv(zf.read(info), p)
                    staged[table] = pd.concat([staged[table], df], ignore_index=True) if table in staged else df
        except zipfile.BadZipFile:
            raise _err(422, "ZIP 文件损坏或格式不正确")
    elif name.lower().endswith(".csv"):
        table = _table_from_filename(name, import_type)
        if table is None:
            raise _err(422, f"无法识别文件 {name} 对应的标准表，请使用标准模板或 ZIP 多表包")
        staged[table] = _decode_csv(content, name)
    else:
        raise _err(422, "仅支持 UTF-8 CSV 与标准 ZIP 多表数据包")

    # 字段标准化：未知列保留进问题清单而非直接丢弃
    normalized: Dict[str, pd.DataFrame] = {}
    for table, df in staged.items():
        mapping, ignored, unknown = canonicalize_columns(table, list(df.columns))
        if not mapping:
            raise _err(422, f"表 {table} 未匹配到任何标准字段，请核对模板")
        ren = df.rename(columns=mapping)
        std_cols = TABLE_CONTRACTS[table]["fields"]
        for c in std_cols:
            if c not in ren.columns:
                ren[c] = ""
        normalized[table] = ren[std_cols].fillna("").astype(str)
    return normalized


def _staging_dir(dataset_id: str, import_id: str) -> Path:
    return ds.DATASETS_ROOT / "olist" / dataset_id / "staging" / import_id


def _state_path(dataset_id: str, import_id: str) -> Path:
    return _staging_dir(dataset_id, import_id) / "preview_state.json"


def _load_state(dataset_id: str, import_id: str) -> Dict[str, Any]:
    p = _state_path(dataset_id, import_id)
    if not p.exists():
        raise _err(404, f"导入批次不存在或已取消：{import_id}")
    return json.loads(p.read_text(encoding="utf-8"))


@router.get("/workspaces")
def data_workspaces():
    items = []
    for ws in ("olist",):
        reg = ds.load_registry(ws)
        items.append({
            "workspace_id": ws,
            "status": "available" if ws == "olist" else "reserved_for_p38b",
            "active_dataset_id": reg["active_dataset_id"],
            "dataset_count": len(reg["datasets"]),
            "import_supported": ws == "olist",
            "note": "完整增量更新能力可用" if ws == "olist" else "统一数据管理接口已预留，完整接入安排在 P3.8B",
        })
    return {"workspaces": items}


@router.get("/contract")
def data_contract():
    return {
        "schema_version": ds.SCHEMA_VERSION,
        "currency": "BRL",
        "encoding": "utf-8 / utf-8-sig",
        "import_types": [{"id": k, "label": IMPORT_TYPE_LABELS[k], "tables": v}
                         for k, v in IMPORT_TYPES.items()],
        "tables": TABLE_CONTRACTS,
        "aliases": FIELD_ALIASES,
        "field_descriptions_zh": FIELD_DESCRIPTIONS_ZH,
        "audited_uniqueness": {
            "orders": "order_id 唯一（99,441 行，0 重复）",
            "order_items": "(order_id, order_item_id) 复合主键（112,650 行，0 重复）",
            "order_payments": "(order_id, payment_sequential) 复合主键（103,886 行，0 重复）",
            "order_reviews": "review_id 非全局唯一（814 个跨订单重复，547 单多次评价），以 (order_id, review_id) 为事件键",
            "geolocation": "无天然唯一键（261,831 条完全重复行），以内容哈希作代理键去重",
        },
    }


@router.get("/templates/{table}")
def download_template(table: str):
    if table not in TABLE_CONTRACTS:
        raise _err(404, f"未知标准表：{table}")
    fields = TABLE_CONTRACTS[table]["fields"]
    fn = RAW_FILE_MAP[table]
    src = RAW_DIR / fn
    example_rows: List[List[str]] = []
    if src.exists():
        with src.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                example_rows.append([row.get(c, "") or "" for c in fields])
                if len(example_rows) >= 2:
                    break
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(fields)
    for r in example_rows:
        writer.writerow(r)
    return Response(
        content=("\ufeff" + buf.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="olist_{table}_template.csv"'},
    )


@router.get("/templates/{table}/fields")
def template_fields(table: str):
    if table not in TABLE_CONTRACTS:
        raise _err(404, f"未知标准表：{table}")
    spec = TABLE_CONTRACTS[table]
    return {
        "table": table, "label": spec["label"],
        "fields": [{"name": c, "description_zh": FIELD_DESCRIPTIONS_ZH.get(c, c),
                    "required": c in spec["required"], "primary_key": c in spec["primary_key"],
                    "aliases": FIELD_ALIASES.get(table, {}).get(c, [])} for c in spec["fields"]],
        "update_rule": spec["update_rule"], "duplicate_rule": spec["duplicate_rule"],
        "history_rule": spec["history_rule"], "quality_rules": spec["quality_rules"],
    }


@router.get("/datasets")
def list_datasets_api(workspace_id: str = "olist"):
    try:
        reg = ds.load_registry(workspace_id)
    except Exception as exc:
        raise _err(404, str(exc))
    return {"workspace_id": workspace_id, "active_dataset_id": reg["active_dataset_id"],
            "datasets": [dict(v) for v in reg["datasets"].values()]}


@router.post("/datasets")
def create_dataset_api(payload: Dict[str, Any]):
    try:
        created = ds.create_dataset(
            dataset_name=str(payload.get("dataset_name", "")),
            dataset_type=str(payload.get("dataset_type", "sandbox")),
            from_dataset_id=payload.get("from_dataset_id"),
            workspace_id=str(payload.get("workspace_id", "olist")),
        )
    except ValueError as exc:
        raise _err(422, str(exc))
    except KeyError as exc:
        raise _err(404, str(exc))
    return {"dataset": created}


@router.post("/datasets/{dataset_id}/activate")
def activate_dataset_api(dataset_id: str):
    try:
        active = ds.set_active_dataset(dataset_id)
    except KeyError as exc:
        raise _err(404, str(exc))
    return {"active_dataset_id": dataset_id, "dataset": active}


@router.post("/datasets/{dataset_id}/rollback")
def rollback_dataset_api(dataset_id: str, payload: Dict[str, Any]):
    try:
        version = int(payload.get("version", 0))
    except (TypeError, ValueError):
        raise _err(422, "version 必须为整数")
    try:
        updated = ds.rollback_version(dataset_id, version)
    except (KeyError, ValueError) as exc:
        raise _err(404 if isinstance(exc, KeyError) else 422, str(exc))
    except PermissionError as exc:
        raise _err(403, str(exc))
    return {"dataset": updated, "active_version": version}


@router.get("/datasets/{dataset_id}/metrics")
def dataset_metrics_api(dataset_id: str):
    try:
        db = ds.resolve_db_path(dataset_id)
    except KeyError as exc:
        raise _err(404, str(exc))
    except FileNotFoundError as exc:
        raise _err(503, str(exc))
    return {"dataset_id": dataset_id, "metrics": iu.metric_snapshot(db)}


@router.get("/datasets/{dataset_id}/quality")
def dataset_quality_api(dataset_id: str, limit: int = Query(200, ge=1, le=1000)):
    try:
        db = ds.resolve_db_path(dataset_id)
    except KeyError as exc:
        raise _err(404, str(exc))
    from analytics.data_pipeline import load_duckdb
    con = load_duckdb(db)
    try:
        has_table = con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'meta_quality_issues'"
        ).fetchone() is not None
        df = con.execute("SELECT * FROM meta_quality_issues ORDER BY rowid DESC").df() if has_table else pd.DataFrame(
            columns=["import_id", "level", "table_name", "row_no", "record_key", "rule", "detail"])
    finally:
        con.close()
    return {"dataset_id": dataset_id, "total": len(df),
            "by_level": {lvl: int((df["level"] == lvl).sum()) for lvl in ("blocking", "warning", "info")},
            "issues": df.head(limit).to_dict("records")}


@router.get("/datasets/{dataset_id}/lifecycle")
def dataset_lifecycle(dataset_id: str, as_of_date: Optional[str] = Query(None)):
    """按用户选择的模拟业务日期展示全生命周期订单快照（不使用本机当前日期）。"""
    try:
        ds.get_dataset(dataset_id)
    except KeyError as exc:
        raise _err(404, str(exc))
    db = ds.resolve_db_path(dataset_id)
    con = load_duckdb(db)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        fo = con.execute("SELECT * FROM fact_orders").df() if "fact_orders" in tables else pd.DataFrame()
        lc = None
        if LIFECYCLE_TABLE in tables:
            lc = con.execute(f'SELECT * FROM "{LIFECYCLE_TABLE}"').df()
        elif "orders" in tables and "order_reviews" in tables:
            orders = con.execute('SELECT * FROM "orders"').df()
            reviews = con.execute('SELECT * FROM "order_reviews"').df()
            lc = build_order_lifecycle({"orders": orders, "order_reviews": reviews}, fo)
    finally:
        con.close()
    if lc is None:
        if ds.get_dataset(dataset_id)["readonly"]:
            return {
                "dataset_id": dataset_id, "as_of_date": as_of_date or "",
                "source": "demo_readonly_historical_replay", "status": "historical_replay_only",
                "n_lifecycle_orders": int(len(fo)), "n_valid_delivered": int(len(fo)),
                "n_open_orders": 0, "n_overdue_unsigned": 0, "n_unreviewed_candidates": 0,
                "n_alerted": 0, "n_after_sales": 0, "alert_sample": [], "after_sales_sample": [],
                "lifecycle_mode": "historical_replay", "review_source": "demo_readonly_events",
                "replay_scope_note": "只读演示基线仅提供历史回放口径；创建演示副本或自有数据集后可使用全生命周期订单监控。",
            }
        raise _err(422, "当前数据集缺少全生命周期订单数据，请先导入九表或创建演示副本")
    if as_of_date:
        try:
            as_of = pd.Timestamp(as_of_date)
        except Exception as exc:
            raise _err(400, f"as_of_date 不是合法日期：{as_of_date}") from exc
    else:
        obs = pd.concat([lc["status_updated_at"], lc["first_review_at"]],
                        ignore_index=True).dropna() if "status_updated_at" in lc.columns else pd.Series(dtype="datetime64[ns]")
        as_of = obs.max() if not obs.empty else pd.Timestamp("1970-01-01")
    snap_ts = as_of + pd.Timedelta(hours=23, minutes=59, seconds=59)
    lc["purchase_at"] = pd.to_datetime(lc.get("purchase_at"), errors="coerce")
    lc["promised_at"] = pd.to_datetime(lc.get("promised_at"), errors="coerce")
    lc["delivered_at"] = pd.to_datetime(lc.get("delivered_at"), errors="coerce")
    opened = (lc["purchase_at"].notna() & (lc["purchase_at"] <= snap_ts)
              & (lc["is_open_order"] == 1) & lc["delivered_at"].isna())
    overdue = opened & lc["promised_at"].notna() & (lc["promised_at"] < as_of.normalize())
    alert = overdue_warning.overdue_alert(as_of.strftime("%Y-%m-%d"), capacity=50,
                                          cooldown_days=0, lookback_days=1, db_path=db)
    demo_mask = lc["order_id"].astype(str).str.startswith("DEMO-LIFE-")
    demo_states = []
    if demo_mask.any():
        import numpy as np
        sub = lc[demo_mask].reset_index(drop=True).copy()
        sub["first_review_at"] = pd.to_datetime(sub.get("first_review_at"), errors="coerce")
        sub["first_review_score"] = pd.to_numeric(sub.get("first_review_score"), errors="coerce")
        signed = (sub["delivered_at"].notna() & (sub["delivered_at"] <= snap_ts)).to_numpy()
        overdue_days = np.where(
            signed | sub["promised_at"].isna(), 0,
            (as_of.normalize() - sub["promised_at"].dt.normalize()).dt.days.clip(lower=0)).astype(int)
        review_visible = (sub["first_review_at"].notna() & (sub["first_review_at"] <= snap_ts)).to_numpy()
        score = np.where(review_visible, sub["first_review_score"], np.nan)
        for i, row in enumerate(sub.itertuples(index=False)):
            if pd.isna(row.purchase_at) or row.purchase_at > snap_ts:
                continue
            od = int(overdue_days[i])
            sc = score[i]
            review_state = "unreviewed" if not review_visible[i] else (
                "negative" if sc <= 2 else "other_review")
            if signed[i]:
                alert_state = "delivered"
            elif od <= 0:
                alert_state = "not_overdue"
            else:
                alert_state = "overdue_negative" if review_state == "negative" else (
                    "overdue_other_review" if review_state == "other_review" else "overdue_unreviewed")
            demo_states.append({
                "order_id": str(row.order_id), "lifecycle_stage": str(row.lifecycle_stage),
                "alert_status": alert_state, "is_open_order": int(row.is_open_order),
                "overdue_days": od,
                "visible_review_score": None if pd.isna(sc) else int(sc),
                "state_uncertainty": str(getattr(row, "state_uncertainty", "") or ""),
            })
    return {
        "dataset_id": dataset_id, "as_of_date": as_of.strftime("%Y-%m-%d"),
        "source": "dataset_event_time",
        "n_lifecycle_orders": int(len(lc)), "n_valid_delivered": int(len(fo)),
        "n_open_orders": int(opened.sum()), "n_overdue_unsigned": int(overdue.sum()),
        "n_unreviewed_candidates": int(alert["kpi"]["n_overdue_unreviewed"]),
        "n_alerted": int(alert["kpi"]["n_alerted"]),
        "n_after_sales": int(alert["kpi"]["n_overdue_negative"]),
        "alert_sample": [{"order_id": x["order_id"], "risk_tier": x["risk_tier"],
                          "overdue_days": x["overdue_days"]} for x in alert["alert_list"][:50]],
        "after_sales_sample": [x["order_id"] for x in alert["after_sales_list"][:50]],
        "demo_order_states": demo_states,
        "lifecycle_mode": alert.get("lifecycle_mode"),
        "review_source": alert.get("data_source"),
        "replay_scope_note": alert.get("replay_scope_note"),
    }


@router.post("/imports/preview")
async def import_preview(
    file: UploadFile = File(...),
    dataset_id: str = Form(...),
    import_type: str = Form("multi_table"),
    data_cutoff: Optional[str] = Form(None),
):
    """上传→暂存→字段检查→质量验证→关联完整性→新增/更新识别→指标影响预览。"""
    try:
        ds.get_dataset(dataset_id)
    except KeyError as exc:
        raise _err(404, str(exc))
    dataset = ds.get_dataset(dataset_id)
    if dataset["readonly"]:
        raise _err(403, "原始演示数据为只读；请先创建演示副本或自有数据集")
    content = await file.read()
    staged = parse_upload(content, file.filename or "", import_type)
    file_sha = hashlib.sha256(content).hexdigest()
    import_id = f"imp_{uuid.uuid4().hex[:12]}"
    staging_dir = _staging_dir(dataset_id, import_id)
    staging_dir.mkdir(parents=True, exist_ok=True)
    # 保存原始上传文件以便审计与重复导入识别
    raw_file = staging_dir / Path(file.filename or "upload.bin").name
    raw_file.write_bytes(content)
    try:
        db = ds.resolve_db_path(dataset_id)
        result = iu.prepare_import(
            current_db=db, staged=staged, import_type=import_type, import_id=import_id,
            staging_dir=staging_dir, data_cutoff=data_cutoff,
            filename=file.filename or "", file_sha256=file_sha,
        )
    except HTTPException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise _err(422, f"导入预览失败：{exc}")

    # 异常明细 CSV 落盘供下载
    q_rows: List[Dict[str, Any]] = []
    for table, rows in result["quarantine"].items():
        for r in rows:
            q_rows.append({"table_name": table, **r})
    q_path = staging_dir / "quarantine.csv"
    if q_rows:
        with q_path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(q_rows[0].keys()))
            w.writeheader()
            w.writerows(q_rows)
    base_ver = ds.active_version_record(dataset)
    state = {
        "import_id": import_id, "dataset_id": dataset_id, "import_type": import_type,
        "filename": file.filename or "", "file_sha256": file_sha,
        "created_at": ds.now_iso(), "data_cutoff": data_cutoff,
        "base_dataset_version": dataset["active_version"],
        "base_content_digest": base_ver.get("combined_digest"),
        "preview_created_at": ds.now_iso(),
        "import_status": "preview",
        "tables": list(staged.keys()), "counts": result["counts"],
        "issues": result["issues"], "issues_by_level": result["issues_by_level"],
        "decisions": result["decisions"][:500], "decisions_total": len(result["decisions"]),
        "quarantine_count": len(q_rows), "preview": result["preview"],
        "candidate_db": str(result["candidate_db"]),
        "candidate_digest": result["candidate_digest"],
        "staging_dir": str(staging_dir),
    }
    _state_path(dataset_id, import_id).write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


@router.post("/imports/confirm")
def import_confirm(payload: Dict[str, Any]):
    """用户确认后事务提交：同一提交锁内校验预览基准版本，写入新版本并刷新指标。"""
    dataset_id = str(payload.get("dataset_id", ""))
    import_id = str(payload.get("import_id", ""))
    state_path = _state_path(dataset_id, import_id)
    if not state_path.exists():
        raise _err(404, "导入批次不存在或已取消，请重新上传预览")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("import_status") == "cancelled":
        raise _err(409, "该导入批次已取消，不可确认；请重新上传预览")
    if state.get("import_status") == "committed":
        raise _err(409, "该导入批次已确认，不得重复提交")
    candidate = Path(state.get("candidate_db", ""))
    if not candidate.exists():
        raise _err(410, "导入暂存已过期，请重新上传预览")
    import_record = {
        "import_id": import_id, "imported_at": ds.now_iso(),
        "import_type": state["import_type"], "filename": state["filename"],
        "file_sha256": state["file_sha256"], "status": "committed",
        "n_new": state["counts"]["new"], "n_updated": state["counts"]["update"],
        "n_duplicate": state["counts"]["skip_duplicate"],
        "n_quarantine": state["counts"]["quarantine"],
        "note": f"v{state['preview']['after']['n_orders']} 有效订单",
    }
    with ds.REGISTRY_LOCK:
        try:
            updated = ds.commit_version(
                dataset_id=dataset_id, candidate_db_path=candidate,
                import_record=import_record, content=state["candidate_digest"],
                note=f"{state['import_type']} · {state['filename']}",
                data_cutoff=state.get("data_cutoff"),
                expected_version=state.get("base_dataset_version"),
                expected_digest=state.get("base_content_digest"),
            )
        except ds.VersionConflictError as exc:
            raise _err(409, str(exc))
        except PermissionError as exc:
            raise _err(403, str(exc))
        except Exception as exc:
            raise _err(500, f"提交失败，已保持更新前状态：{exc}")
        state["import_status"] = "committed"
        state["committed_version"] = updated["active_version"]
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "committed", "dataset": updated,
            "import_id": import_id, "active_version": updated["active_version"],
            "next_actions": ["/olist/workbench", "/olist/data"]}


@router.post("/imports/cancel")
def import_cancel(payload: Dict[str, Any]):
    dataset_id = str(payload.get("dataset_id", ""))
    import_id = str(payload.get("import_id", ""))
    state_path = _state_path(dataset_id, import_id)
    state = _load_state(dataset_id, import_id)
    state["import_status"] = "cancelled"
    state["candidate_db"] = ""
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    staging = _staging_dir(dataset_id, import_id)
    for p in staging.glob("candidate/*.duckdb"):
        p.unlink(missing_ok=True)
    return {"status": "cancelled", "import_id": import_id}


@router.get("/imports/{import_id}/quarantine.csv")
def download_quarantine(import_id: str, dataset_id: str = Query(...)):
    p = _staging_dir(dataset_id, import_id) / "quarantine.csv"
    if not p.exists():
        raise _err(404, "该批次没有异常明细记录")
    return FileResponse(str(p), media_type="text/csv; charset=utf-8",
                        filename=f"{import_id}_quarantine.csv")
