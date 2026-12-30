"""DecisionFlow 数据集注册与版本管理（P3.8A）。

三种数据来源：
- demo：原始历史演示数据，只读，永不接受业务写入；
- sandbox：演示数据库副本，可导入、修改、回滚；
- custom：用户空白经营数据集，可导入、修改、回滚。

所有版本以独立 DuckDB 文件保存（dataset_dir/vN.duckdb），切换版本通过
原子替换当前活动路径完成，避免并发读写出现半更新结果；缓存键包含
workspace_id + dataset_id + dataset_version。
"""
from __future__ import annotations

import json
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.app.core.config import DEFAULT_DB_PATH, ROOT
from backend.app.core.table_digest import combined_digest
from analytics.data_pipeline import close_shared_connection

DATASETS_ROOT = Path(os.environ.get("DECISIONFLOW_DATASETS_ROOT", str(ROOT / "data" / "datasets")))
REGISTRY_LOCK = threading.RLock()
SCHEMA_VERSION = "1.0"


class VersionConflictError(Exception):
    """预览生成后活动版本已变化，旧预览不得提交。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _registry_path(workspace_id: str) -> Path:
    return DATASETS_ROOT / workspace_id / "registry.json"


def _safe_rel(path: Path) -> str:
    p = Path(path).resolve()
    try:
        return str(p.relative_to(ROOT.resolve())).replace("\\", "/")
    except ValueError:
        # 支持 DECISIONFLOW_DATASETS_ROOT 指向仓库外的独立目录
        return str(p).replace("\\", "/")


def _resolve_rel(rel: str) -> Path:
    p = Path(rel)
    return (p if p.is_absolute() else ROOT / p).resolve()


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def default_registry(workspace_id: str) -> Dict[str, Any]:
    if workspace_id == "olist":
        demo_db = DEFAULT_DB_PATH.resolve()
        demo = {
            "workspace_id": "olist",
            "dataset_id": "demo",
            "dataset_name": "Olist 历史演示数据",
            "dataset_type": "demo",
            "dataset_version": 1,
            "schema_version": SCHEMA_VERSION,
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "data_cutoff": "2018-08-31",
            "source_type": "historical_public_csv",
            "quality_status": "ok",
            "readonly": True,
            "db_path": _safe_rel(demo_db),
            "active_version": 1,
            "versions": [{
                "version": 1, "db_path": _safe_rel(demo_db), "created_at": now_iso(),
                "import_id": None, "note": "原始历史演示基线（只读）",
                "content_digest": None, "combined_digest": None,
            }],
            "imports": [],
            "logs": [{"at": now_iso(), "action": "register_demo", "detail": "原始演示数据注册为只读"}],
        }
        return {"workspace_id": "olist", "schema_version": SCHEMA_VERSION,
                "active_dataset_id": "demo", "datasets": {"demo": demo}}
    raise ValueError("Unknown workspace")

def load_registry(workspace_id: str = "olist") -> Dict[str, Any]:
    with REGISTRY_LOCK:
        path = _registry_path(workspace_id)
        if not path.exists():
            reg = default_registry(workspace_id)
            _atomic_write_json(path, reg)
            return reg
        return json.loads(path.read_text(encoding="utf-8"))


def save_registry(reg: Dict[str, Any]) -> None:
    with REGISTRY_LOCK:
        _atomic_write_json(_registry_path(reg["workspace_id"]), reg)


def list_datasets(workspace_id: str = "olist") -> List[Dict[str, Any]]:
    reg = load_registry(workspace_id)
    return [dict(v) for v in reg["datasets"].values()]


def get_dataset(dataset_id: str, workspace_id: str = "olist") -> Dict[str, Any]:
    reg = load_registry(workspace_id)
    if dataset_id not in reg["datasets"]:
        raise KeyError(f"数据集不存在：{workspace_id}/{dataset_id}")
    return reg["datasets"][dataset_id]


def active_version_record(dataset: Dict[str, Any]) -> Dict[str, Any]:
    versions = dataset.get("versions") or []
    v = dataset.get("active_version", dataset.get("dataset_version", 1))
    for rec in versions:
        if rec["version"] == v:
            return rec
    return {"version": v, "db_path": dataset.get("db_path")}


def resolve_db_path(dataset_id: Optional[str] = None, workspace_id: str = "olist") -> Path:
    """解析业务查询应使用的 DuckDB 路径；未指定时使用当前活动数据集。"""
    if workspace_id != "olist":
        raise KeyError(f"工作空间 {workspace_id} 的数据管理将在 P3.8B 开放")
    reg = load_registry(workspace_id)
    did = dataset_id or reg["active_dataset_id"]
    ds = reg["datasets"].get(did)
    if ds is None:
        raise KeyError(f"数据集不存在：{did}")
    rel = active_version_record(ds).get("db_path") or ds.get("db_path")
    if not rel:
        raise FileNotFoundError(f"数据集 {did} 尚未绑定数据库文件")
    path = _resolve_rel(rel)
    if not path.exists():
        raise FileNotFoundError(f"数据集数据库文件缺失：{path}")
    return path


def dataset_context(dataset_id: Optional[str] = None, workspace_id: str = "olist") -> Dict[str, Any]:
    reg = load_registry(workspace_id)
    did = dataset_id or reg["active_dataset_id"]
    ds = reg["datasets"].get(did)
    if ds is None:
        raise KeyError(f"数据集不存在：{did}")
    ver = active_version_record(ds)
    return {
        "workspace_id": workspace_id,
        "dataset_id": ds["dataset_id"],
        "dataset_name": ds["dataset_name"],
        "dataset_type": ds["dataset_type"],
        "dataset_version": ver["version"],
        "schema_version": ds["schema_version"],
        "readonly": bool(ds["readonly"]),
        "data_cutoff": ds.get("data_cutoff"),
        "db_path": _resolve_rel(ver["db_path"] or ds["db_path"]),
        "content_digest": ver.get("combined_digest"),
    }


def set_active_dataset(dataset_id: str, workspace_id: str = "olist") -> Dict[str, Any]:
    with REGISTRY_LOCK:
        reg = load_registry(workspace_id)
        if dataset_id not in reg["datasets"]:
            raise KeyError(f"数据集不存在：{dataset_id}")
        reg["active_dataset_id"] = dataset_id
        reg["datasets"][dataset_id]["logs"].append(
            {"at": now_iso(), "action": "activate", "detail": f"切换活动数据集为 {dataset_id}"})
        save_registry(reg)
        close_shared_connection()
        return reg["datasets"][dataset_id]


def create_dataset(dataset_name: str, dataset_type: str,
                   from_dataset_id: Optional[str] = None,
                   workspace_id: str = "olist") -> Dict[str, Any]:
    """创建 sandbox（演示副本）或 custom（空白自有）数据集；原始 demo 不可复制为只读写入目标。"""
    if workspace_id != "olist":
        raise KeyError("仅 Olist 工作空间开放 P3.8A 数据集管理")
    if dataset_type not in ("sandbox", "custom"):
        raise ValueError("dataset_type 仅支持 sandbox / custom")
    name = (dataset_name or "").strip()
    if not name:
        raise ValueError("数据集名称不能为空")
    with REGISTRY_LOCK:
        reg = load_registry(workspace_id)
        if any(d["dataset_name"] == name for d in reg["datasets"].values()):
            raise ValueError(f"数据集名称已存在：{name}")
        import uuid as _uuid
        ds_id = f"{dataset_type}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{_uuid.uuid4().hex[:4]}"
        ds_dir = DATASETS_ROOT / workspace_id / ds_id
        ds_dir.mkdir(parents=True, exist_ok=True)
        db_path = ds_dir / "v1.duckdb"
        from backend.app.core.dataset_builder import build_sandbox_db, build_blank_db
        if dataset_type == "sandbox":
            src = resolve_db_path(from_dataset_id or "demo", workspace_id)
            content = build_sandbox_db(src, db_path)
            note = f"基于 {from_dataset_id or 'demo'} 创建隔离演示副本"
        else:
            content = build_blank_db(db_path)
            note = "创建空白自有经营数据集"
        cutoff = "2018-08-31" if dataset_type == "sandbox" else None
        ds = {
            "workspace_id": workspace_id,
            "dataset_id": ds_id,
            "dataset_name": name,
            "dataset_type": dataset_type,
            "dataset_version": 1,
            "schema_version": SCHEMA_VERSION,
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "data_cutoff": cutoff,
            "source_type": "demo_copy" if dataset_type == "sandbox" else "user_upload",
            "quality_status": "ok",
            "readonly": False,
            "db_path": _safe_rel(db_path),
            "active_version": 1,
            "versions": [{
                "version": 1, "db_path": _safe_rel(db_path), "created_at": now_iso(),
                "import_id": None, "note": note,
                "content_digest": content, "combined_digest": combined_digest(content),
            }],
            "imports": [],
            "logs": [{"at": now_iso(), "action": "create", "detail": note}],
        }
        reg["datasets"][ds_id] = ds
        reg["active_dataset_id"] = ds_id
        save_registry(reg)
        close_shared_connection()
        return ds


def commit_version(dataset_id: str, candidate_db_path: Path,
                   import_record: Dict[str, Any], content: Dict[str, str],
                   note: str = "", data_cutoff: Optional[str] = None,
                   workspace_id: str = "olist",
                   expected_version: Optional[int] = None,
                   expected_digest: Optional[str] = None) -> Dict[str, Any]:
    """将候选库原子登记为新版本；失败不改变现有活动版本。

    同一提交锁内完成预览基准版本校验，避免两个并发预览相互覆盖。
    """
    with REGISTRY_LOCK:
        reg = load_registry(workspace_id)
        ds = reg["datasets"].get(dataset_id)
        if ds is None:
            raise KeyError(f"数据集不存在：{dataset_id}")
        if ds["readonly"]:
            raise PermissionError("只读演示数据不接受更新写入")
        cur_ver = active_version_record(ds)
        if expected_version is not None and ds.get("active_version") != expected_version:
            raise VersionConflictError(
                f"数据集已在预览期间发生更新（预览基准 v{expected_version}，当前活动 v{ds.get('active_version')}），"
                "请重新生成导入预览")
        if expected_digest is not None and cur_ver.get("combined_digest") not in (None, expected_digest):
            raise VersionConflictError(
                "数据集内容已在预览期间发生变化，请重新生成导入预览")
        iid = import_record.get("import_id")
        if iid and any(i.get("import_id") == iid for i in ds.get("imports", [])):
            raise VersionConflictError("该导入批次已确认，不得重复提交")
        next_ver = max([v["version"] for v in ds["versions"]] + [ds["dataset_version"]]) + 1
        ds_dir = DATASETS_ROOT / workspace_id / dataset_id
        ds_dir.mkdir(parents=True, exist_ok=True)
        final_path = ds_dir / f"v{next_ver}.duckdb"
        tmp_path = ds_dir / f".v{next_ver}.tmp.duckdb"
        shutil.copy2(candidate_db_path, tmp_path)
        os.replace(tmp_path, final_path)
        close_shared_connection()
        ver_rec = {
            "version": next_ver, "db_path": _safe_rel(final_path), "created_at": now_iso(),
            "import_id": import_record.get("import_id"), "note": note or import_record.get("import_type", ""),
            "content_digest": content, "combined_digest": combined_digest(content),
        }
        ds["versions"].append(ver_rec)
        ds["active_version"] = next_ver
        ds["dataset_version"] = next_ver
        ds["db_path"] = ver_rec["db_path"]
        ds["updated_at"] = now_iso()
        if data_cutoff:
            ds["data_cutoff"] = data_cutoff
        ds["imports"].append(import_record)
        ds["logs"].append({"at": now_iso(), "action": "commit_import",
                           "detail": f"{import_record.get('import_id')} -> v{next_ver}"})
        save_registry(reg)
        return ds


def rollback_version(dataset_id: str, target_version: int,
                     workspace_id: str = "olist") -> Dict[str, Any]:
    with REGISTRY_LOCK:
        reg = load_registry(workspace_id)
        ds = reg["datasets"].get(dataset_id)
        if ds is None:
            raise KeyError(f"数据集不存在：{dataset_id}")
        if ds["readonly"]:
            raise PermissionError("只读演示数据不支持回滚")
        match = next((v for v in ds["versions"] if v["version"] == target_version), None)
        if match is None:
            raise ValueError(f"版本 v{target_version} 不存在")
        path = _resolve_rel(match["db_path"])
        if not path.exists():
            raise FileNotFoundError(f"版本文件缺失：{path}")
        ds["active_version"] = target_version
        ds["db_path"] = match["db_path"]
        ds["updated_at"] = now_iso()
        ds["logs"].append({"at": now_iso(), "action": "rollback",
                           "detail": f"回滚至 v{target_version}（{match.get('note', '')}）"})
        save_registry(reg)
        close_shared_connection()
        return ds

