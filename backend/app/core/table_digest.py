"""核心事实表内容校验值（P3.8A 遗留修正 #6）。

DuckDB 物理文件哈希会因为运行期审计日志或页面布局变化而变动，
不能作为「核心业务数据未变」的证据。本模块对指定表的规范化行内容计算 SHA256，
与物理文件字节无关，可用于数据集版本登记、集成前后对账与回滚核验。
"""
from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Dict, Iterable, Optional

import pandas as pd

from analytics.data_pipeline import load_duckdb

CORE_PROCESSED_TABLES = [
    "fact_orders", "fact_order_items", "fact_reviews", "fact_review_topics",
    "bridge_order_seller", "dim_products", "dim_sellers", "dim_date",
    "fact_prediction_timing",
]
CORE_RAW_TABLES = [
    "orders", "order_items", "order_payments", "order_reviews",
    "customers", "products", "sellers", "geolocation", "category_translation",
]


def table_digest(df: pd.DataFrame) -> str:
    """对单表内容计算稳定的 SHA256（列名 + 按值排序后的行序列化）。"""
    if df.empty:
        return hashlib.sha256(("EMPTY|" + "|".join(map(str, df.columns))).encode("utf-8")).hexdigest()
    h = hashlib.sha256()
    h.update(("|".join(map(str, df.columns)) + "\n").encode("utf-8"))
    cols = list(df.columns)
    # 按所有列做字典序排序，避免写入顺序差异影响内容摘要；
    # 使用 pandas C 引擎序列化替代逐行 Python 拼接，百万级表也可秒级完成。
    df = df.sort_values(cols, kind="mergesort", na_position="first")
    buf = df.to_csv(index=False, sep="\x1f", na_rep="", lineterminator="\n",
                    quoting=csv.QUOTE_MINIMAL)
    h.update(buf.encode("utf-8"))
    return h.hexdigest()


def content_digest(db_path: Path, tables: Optional[Iterable[str]] = None) -> Dict[str, str]:
    """读取 DuckDB 中指定表的内容摘要，返回 {table_name: sha256}。"""
    db_path = Path(db_path)
    names = list(tables or CORE_PROCESSED_TABLES)
    con = load_duckdb(db_path)
    try:
        out: Dict[str, str] = {}
        for name in names:
            try:
                df = con.execute(f'SELECT * FROM "{name}"').df()
            except Exception:
                out[name] = "MISSING"
                continue
            out[name] = table_digest(df)
        return out
    finally:
        con.close()


def combined_digest(digests: Dict[str, str]) -> str:
    """将多表摘要合并为单一版本指纹。"""
    h = hashlib.sha256()
    for name in sorted(digests):
        h.update(f"{name}:{digests[name]}\n".encode("utf-8"))
    return h.hexdigest()

