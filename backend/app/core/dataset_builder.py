"""数据集数据库构建器：演示副本与空白自有数据集（P3.8A）。"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict

import duckdb
import pandas as pd

from analytics.data_pipeline import DEFAULT_DB, close_shared_connection, load_duckdb
from analytics.order_lifecycle import LIFECYCLE_TABLE, build_order_lifecycle
from backend.app.core.config import ROOT
from backend.app.core.import_contract import RAW_FILE_MAP, TABLE_CONTRACTS
from backend.app.core.table_digest import CORE_PROCESSED_TABLES, CORE_RAW_TABLES, combined_digest, content_digest

RAW_DIR = ROOT / "data" / "raw"
DEMO_EVENTS_DB = ROOT / "data" / "processed" / "olist_demo_events.duckdb"


def load_raw_csvs(raw_dir: Path = RAW_DIR) -> Dict[str, pd.DataFrame]:
    """读取原始九表，键为契约标准表名。"""
    out: Dict[str, pd.DataFrame] = {}
    for table, fn in RAW_FILE_MAP.items():
        p = Path(raw_dir) / fn
        if p.exists():
            out[table] = pd.read_csv(p, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        else:
            out[table] = pd.DataFrame(columns=TABLE_CONTRACTS[table]["fields"])
    return out


def _write_raw_tables(con: duckdb.DuckDBPyConnection, raw_tables: Dict[str, pd.DataFrame]) -> None:
    for table, df in raw_tables.items():
        con.register("_raw_df", df)
        con.execute(f'CREATE OR REPLACE TABLE "{table}" AS SELECT * FROM _raw_df')
        con.unregister("_raw_df")


def _write_meta(con: duckdb.DuckDBPyConnection, note: str) -> None:
    con.execute("CREATE OR REPLACE TABLE meta_dataset (key VARCHAR, value VARCHAR)")
    con.executemany("INSERT INTO meta_dataset VALUES (?, ?)", [
        ("schema_version", "1.0"), ("init_note", note),
    ])
    con.execute("""CREATE OR REPLACE TABLE meta_imports (
        import_id VARCHAR, imported_at VARCHAR, import_type VARCHAR, filename VARCHAR,
        file_sha256 VARCHAR, status VARCHAR, n_new INTEGER, n_updated INTEGER,
        n_duplicate INTEGER, n_quarantine INTEGER, note VARCHAR)""")
    con.execute("""CREATE OR REPLACE TABLE meta_quality_issues (
        import_id VARCHAR, level VARCHAR, table_name VARCHAR, row_no INTEGER,
        record_key VARCHAR, rule VARCHAR, detail VARCHAR)""")


def _write_lifecycle(con: duckdb.DuckDBPyConnection, raw_tables: Dict[str, pd.DataFrame],
                     source_batch_id: str = "demo_baseline") -> None:
    """在当前可写数据库中生成全生命周期订单事实表。"""
    fo = con.execute("SELECT * FROM fact_orders").df()
    lifecycle = build_order_lifecycle(raw_tables, fo, source_batch_id=source_batch_id)
    con.register("_lifecycle_df", lifecycle)
    con.execute(f'CREATE OR REPLACE TABLE "{LIFECYCLE_TABLE}" AS SELECT * FROM _lifecycle_df')
    con.unregister("_lifecycle_df")


def build_demo_events_db(out_db: Path = DEMO_EVENTS_DB) -> Dict[str, str]:
    """为只读 demo 建立版本绑定的原始事件数据源（不修改原演示库）。

    仅用于初始化与只读演示回放；自有/沙箱数据集严禁回退到本数据源。
    """
    out_db = Path(out_db)
    out_db.parent.mkdir(parents=True, exist_ok=True)
    raw_tables = load_raw_csvs()
    con = duckdb.connect(str(out_db), read_only=False)
    try:
        _write_raw_tables(con, raw_tables)
        _write_meta(con, "只读演示基线原始事件源（版本绑定）")
        con.execute("CREATE OR REPLACE TABLE demo_events_binding (key VARCHAR, value VARCHAR)")
        con.executemany("INSERT INTO demo_events_binding VALUES (?, ?)", [
            ("demo_db", str(DEFAULT_DB.resolve())),
            ("demo_content_digest", combined_digest(content_digest(DEFAULT_DB, CORE_PROCESSED_TABLES))),
        ])
    finally:
        con.close()
    return content_digest(out_db, CORE_RAW_TABLES)


def build_sandbox_db(src_db: Path, out_db: Path) -> Dict[str, str]:
    """基于可读演示库复制并补齐原始九表与全生命周期数据层，生成独立可写副本。"""
    out_db = Path(out_db)
    out_db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_db, out_db)
    raw_tables = load_raw_csvs()
    close_shared_connection()
    con = duckdb.connect(str(out_db), read_only=False)
    try:
        _write_raw_tables(con, raw_tables)
        _write_meta(con, "演示数据隔离副本")
        _write_lifecycle(con, raw_tables, source_batch_id="demo_baseline")
    finally:
        con.close()
    return content_digest(out_db, CORE_PROCESSED_TABLES)


def build_blank_db(out_db: Path) -> Dict[str, str]:
    """创建空白自有数据集：九张空原始表 + 与演示库一致的分析表结构。"""
    out_db = Path(out_db)
    out_db.parent.mkdir(parents=True, exist_ok=True)
    if out_db.exists():
        out_db.unlink()
    # 从只读演示库复制表结构（零行）
    src = load_duckdb(DEFAULT_DB)
    schemas: Dict[str, pd.DataFrame] = {}
    try:
        for name in CORE_PROCESSED_TABLES:
            schemas[name] = src.execute(f'SELECT * FROM "{name}" WHERE 1=0').df()
    finally:
        src.close()
        close_shared_connection()
    con = duckdb.connect(str(out_db), read_only=False)
    try:
        for name, df in schemas.items():
            con.register("_schema_df", df)
            con.execute(f'CREATE TABLE "{name}" AS SELECT * FROM _schema_df')
            con.unregister("_schema_df")
        empty_raw = {t: pd.DataFrame(columns=TABLE_CONTRACTS[t]["fields"]) for t in RAW_FILE_MAP}
        _write_raw_tables(con, empty_raw)
        _write_meta(con, "空白自有经营数据集")
        _write_lifecycle(con, empty_raw, source_batch_id="blank_dataset")
    finally:
        con.close()
    return content_digest(out_db, CORE_PROCESSED_TABLES)

