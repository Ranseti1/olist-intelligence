"""P3.0 预测时点与目标人群审计（Codex 发现的核心业务问题）。

关键结论：不能假设消费者一定在签收之后才提交评价。
本模块从原始评价表提取每笔订单首次评价提交时间，与实际签收时间比较，
建立「评估时点已知信息」字段，用于候选人群划分与售后/回访分流。

严格约束：
- 评价时间与评价状态仅用于候选人群划分、售后分流及历史效果验证；
- 禁止将评分、评论或未来才产生的评价信息用于风险预测特征；
- 最终未评价订单不得默认标记为好评，须单独报告结果可观测率；
- 保留原始 V1.0 模型，不覆盖其文件与结果。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import duckdb
import numpy as np
import pandas as pd

from analytics.data_pipeline import DEFAULT_DB, close_shared_connection, load_duckdb
from analytics.diagnostics import FILTER_COLUMNS
from analytics.feature_engineering import FORBIDDEN_INPUT_FIELDS, enrich_features

ROOT = Path(__file__).resolve().parent.parent
RAW_REVIEWS = ROOT / "data" / "raw" / "olist_order_reviews_dataset.csv"
TIMING_CSV = ROOT / "data" / "processed" / "fact_prediction_timing.csv"
REPORTS = ROOT / "reports"
TIMING_TABLE = "fact_prediction_timing"


def _where(filters: Optional[Dict[str, Any]]) -> tuple:
    clauses, params = [], []
    for key, (col, op) in FILTER_COLUMNS.items():
        val = (filters or {}).get(key)
        if val is not None and str(val).strip() != "":
            clauses.append(f'"{col}" {op} ?')
            params.append(str(val))
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def load_review_timing(raw_path: Optional[Path] = None, raw_reviews_df=None):
    """从原始评价表提取首次提交评价时间、首次评价分数，以及签收时可见的评价分数。

    - first_review_answer_timestamp = MIN(review_answer_timestamp)
    - first_review_score：首次提交评价对应的评分（与最终/最新评价区分）
    - visible_review_score_at_delivery：仅取 review_answer_timestamp <= 签收时间的评价，
      取其最低分（保守判定售后需求），不使用之后更新的评价。
    """
    if raw_reviews_df is not None:
        r = raw_reviews_df.copy()
    else:
        p = Path(raw_path or RAW_REVIEWS)
        if not p.exists():
            raise FileNotFoundError(f"原始评价表不存在：{p}")
        r = pd.read_csv(p, encoding="utf-8-sig")
    r["answer_ts"] = pd.to_datetime(r["review_answer_timestamp"], errors="coerce")
    r["creation_ts"] = pd.to_datetime(r["review_creation_date"], errors="coerce")
    r["review_score"] = pd.to_numeric(r["review_score"], errors="coerce")
    r["_row"] = range(len(r))
    # 首次评价按提交时间排序；并列时取创建时间较早、原始行号靠前的记录
    first_rows = (r.sort_values(["order_id", "answer_ts", "creation_ts", "_row"],
                                ascending=[True, True, True, True])
                  .drop_duplicates("order_id", keep="first")
                  .rename(columns={"answer_ts": "first_review_answer_timestamp",
                                   "creation_ts": "first_review_creation_date",
                                   "review_score": "first_review_score"}))
    first = (first_rows.groupby("order_id", as_index=False)
             .agg(first_review_answer_timestamp=("first_review_answer_timestamp", "min"),
                  first_review_creation_date=("first_review_creation_date", "min"),
                  first_review_score=("first_review_score", "first"),
                  n_reviews=("review_id", "size")))
    return first, r[["order_id", "answer_ts", "review_score"]]


def _dataset_reviews(db_path=DEFAULT_DB) -> pd.DataFrame:
    """从当前活动数据集读取评价表；只读演示基线使用版本绑定的只读事件源。"""
    con = load_duckdb(db_path)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "order_reviews" in tables:
            return con.execute('SELECT * FROM "order_reviews"').df()
    finally:
        con.close()
    if Path(db_path).resolve() == DEFAULT_DB.resolve():
        from analytics.overdue_warning import _demo_events_reviews
        return _demo_events_reviews()
    raise ValueError("当前数据集缺少 order_reviews 表，无法构建预测时点；原始演示 CSV 不会用于静默补充")


def build_timing_table(db_path=DEFAULT_DB, raw_path: Optional[Path] = None,
                       write_csv: bool = True, write_duckdb: bool = True,
                       raw_reviews_df=None, fact_orders_df=None) -> pd.DataFrame:
    """构建并持久化 fact_prediction_timing 表；
    raw_reviews_df / fact_orders_df 用于隔离数据集增量更新的候选层计算。
    业务调用默认从当前活动数据集读取评价，原始 CSV 仅用于显式研究复现与正式对账。
    """
    if raw_reviews_df is None and raw_path is None:
        raw_reviews_df = _dataset_reviews(db_path)
    first, reviews = load_review_timing(raw_path, raw_reviews_df)
    if fact_orders_df is not None:
        fo = fact_orders_df.copy()
    else:
        con = load_duckdb(db_path)
        try:
            fo = con.execute("SELECT * FROM fact_orders").df()
        finally:
            con.close()

    d = fo.merge(first, on="order_id", how="left")
    d["prediction_as_of"] = pd.to_datetime(d["order_delivered_customer_date"], errors="coerce")
    first_ts = pd.to_datetime(d["first_review_answer_timestamp"], errors="coerce")

    # 签收时已经提交过评价（严格按首次提交时间 <= 签收时间）
    d["already_reviewed_at_delivery"] = (
        (first_ts.notna() & d["prediction_as_of"].notna() & (first_ts <= d["prediction_as_of"]))
        .astype(int)
    )

    # 仅使用签收时可见的评价（answer_ts <= prediction_as_of），避免提前使用未来评价
    vis = reviews.merge(d[["order_id", "prediction_as_of"]], on="order_id", how="inner")
    vis = vis[vis["answer_ts"].notna() & vis["prediction_as_of"].notna()
              & (vis["answer_ts"] <= vis["prediction_as_of"])]
    visible_score = vis.groupby("order_id")["review_score"].min().rename("visible_review_score_at_delivery")
    d = d.merge(visible_score, on="order_id", how="left")

    d["review_status_as_of"] = np.where(
        d["already_reviewed_at_delivery"] == 0, "unreviewed_at_delivery",
        np.where(d["visible_review_score_at_delivery"] <= 2,
                 "negative_at_delivery", "other_review_at_delivery"))
    d["eligible_for_callback"] = (
        (d["already_reviewed_at_delivery"] == 0) & (d["is_valid_delivered"] == 1)
    ).astype(int)
    # 结果标签是否可观测：仅来自真实已评价订单；未评价订单不得默认标为好评
    d["label_observed"] = d["has_review"].astype(int)
    d["observed_negative"] = np.where(d["label_observed"] == 1, d["is_negative"], np.nan)

    # ---- P3.4 每日统一批次生成时点（签收日 23:59:59）与首次评价观察窗口 ----
    d["delivery_timestamp"] = d["prediction_as_of"]
    d["batch_generated_at"] = (d["delivery_timestamp"].dt.normalize()
                               + pd.Timedelta(days=1) - pd.Timedelta(seconds=1))
    vis_batch = reviews.merge(d[["order_id", "batch_generated_at"]], on="order_id", how="inner")
    vis_batch = vis_batch[vis_batch["answer_ts"].notna() & vis_batch["batch_generated_at"].notna()
                          & (vis_batch["answer_ts"] <= vis_batch["batch_generated_at"])]
    batch_score = vis_batch.groupby("order_id")["review_score"].min().rename("visible_review_score_at_batch")
    d = d.merge(batch_score, on="order_id", how="left")
    d["review_status_at_batch"] = np.where(
        d["visible_review_score_at_batch"].isna(), "unreviewed_at_batch",
        np.where(d["visible_review_score_at_batch"] <= 2,
                 "negative_at_batch", "other_review_at_batch"))
    d["eligible_at_batch"] = (
        (d["eligible_for_callback"] == 1) & (d["review_status_at_batch"] == "unreviewed_at_batch")
    ).astype(int)
    d["callback_execution_status"] = np.where(d["eligible_at_batch"] == 1, "pending", "not_eligible")

    first_ts = pd.to_datetime(d["first_review_answer_timestamp"], errors="coerce")
    first_score = pd.to_numeric(d["first_review_score"], errors="coerce")
    for days in (7, 14, 30):
        cutoff = d["batch_generated_at"] + pd.Timedelta(days=days)
        observed = (first_ts.notna() & cutoff.notna() & (first_ts <= cutoff)).astype(int)
        d[f"label_observed_{days}d"] = observed
        d[f"observed_negative_{days}d"] = np.where(observed == 1, (first_score <= 2).astype(float), np.nan)

    cols = ["order_id", "prediction_as_of", "first_review_answer_timestamp",
            "first_review_creation_date", "first_review_score",
            "already_reviewed_at_delivery", "visible_review_score_at_delivery",
            "review_status_as_of", "eligible_for_callback", "label_observed", "observed_negative",
            "delivery_timestamp", "batch_generated_at", "visible_review_score_at_batch",
            "review_status_at_batch", "eligible_at_batch", "callback_execution_status",
            "label_observed_7d", "label_observed_14d", "label_observed_30d",
            "observed_negative_7d", "observed_negative_14d", "observed_negative_30d"]
    out = d[cols].copy()
    for c in ["prediction_as_of", "first_review_answer_timestamp", "first_review_creation_date",
              "delivery_timestamp", "batch_generated_at"]:
        out[c] = pd.to_datetime(out[c]).dt.strftime("%Y-%m-%d %H:%M:%S").where(out[c].notna())
    if write_csv:
        out.to_csv(TIMING_CSV, index=False, encoding="utf-8")
    if write_duckdb:
        close_shared_connection()
        con = duckdb.connect(str(db_path), read_only=False)
        try:
            con.execute(f"CREATE OR REPLACE TABLE {TIMING_TABLE} AS SELECT * FROM out")
        finally:
            con.close()
    return out


def query_timing(filters: Optional[Dict[str, Any]] = None, db_path=DEFAULT_DB) -> pd.DataFrame:
    """读取带评估时点字段的订单表（供 P3 分流与回放使用）。"""
    where, params = _where(filters)
    con = load_duckdb(db_path)
    try:
        return con.execute(f"SELECT * FROM {TIMING_TABLE}{where}", params).df()
    except duckdb.CatalogException as e:
        raise FileNotFoundError(f"评估时点表尚未构建：{TIMING_TABLE}，请先运行 python analytics/prediction_timing.py") from e
    finally:
        con.close()


def audit_prediction_timing(db_path=DEFAULT_DB) -> Dict[str, Any]:
    """独立复算 Codex 的 9 项预测时点基准 + AUC/Top500 差异。"""
    from analytics import risk_prediction
    from sklearn.metrics import roc_auc_score

    con = load_duckdb(db_path)
    try:
        fo = con.execute("SELECT * FROM fact_orders").df()
        tm = con.execute(f"SELECT * FROM {TIMING_TABLE}").df()
    finally:
        con.close()
    d = fo.merge(tm, on="order_id", how="inner")
    te = d[(d["month"] >= "2018-01") & (d["has_review"] == 1)].copy()
    already = te["already_reviewed_at_delivery"] == 1
    unr = te[~already].copy()

    bundle = risk_prediction.load_bundle()
    base = te.drop(columns=[c for c in FORBIDDEN_INPUT_FIELDS if c in te.columns], errors="ignore")
    p_all = bundle["model"].predict_proba(
        bundle["preprocessor"].transform(enrich_features(base)))[:, 1]
    top500_idx = np.argsort(-p_all)[:500]
    n_top_already = int(already.to_numpy()[top500_idx].sum())

    base_u = unr.drop(columns=[c for c in FORBIDDEN_INPUT_FIELDS if c in unr.columns], errors="ignore")
    p_u = bundle["model"].predict_proba(
        bundle["preprocessor"].transform(enrich_features(base_u)))[:, 1]
    top500_u = np.argsort(-p_u)[:500]

    out = {
        "test_n": int(len(te)),
        "already_reviewed_at_delivery": int(already.sum()),
        "already_reviewed_negative": int(te.loc[already, "is_negative"].sum()),
        "already_reviewed_negative_rate_pct": round(float(te.loc[already, "is_negative"].mean() * 100), 2),
        "unreviewed_at_delivery": int(len(unr)),
        "unreviewed_negative": int(unr["is_negative"].sum()),
        "unreviewed_negative_rate_pct": round(float(unr["is_negative"].mean() * 100), 2),
        "auc_all": round(float(roc_auc_score(te["is_negative"], p_all)), 4),
        "auc_unreviewed": round(float(roc_auc_score(unr["is_negative"], p_u)), 4),
        "top500_already_reviewed": n_top_already,
        "top500_already_reviewed_pct": round(n_top_already / 500 * 100, 1),
        "top500_all_negative": int(te["is_negative"].to_numpy()[top500_idx].sum()),
        "top500_unreviewed_negative": int(unr["is_negative"].to_numpy()[top500_u].sum()),
        "top500_unreviewed_hit_rate_pct": round(float(unr["is_negative"].to_numpy()[top500_u].mean() * 100), 2),
        "v1_model_version": bundle["metadata"]["model_version"],
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    rows = [{"指标": k, "数值": v} for k, v in out.items()]
    pd.DataFrame(rows).to_csv(REPORTS / "prediction_timing_audit.csv", index=False, encoding="utf-8-sig")
    return out


def main():
    df = build_timing_table()
    print(f"评估时点表已写入：{len(df):,} 行")
    print(df["review_status_as_of"].value_counts().to_string())
    audit = audit_prediction_timing()
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

