"""商家治理：P1.5 LOSO 逐品类逐州加权基准、Beta-Binomial 平滑与覆盖率策略。

算法完整复用 Olist 研究项目 的
wilson / seller_governance / coverage，保证 201 家商家排名与 1,058.9 / 61.9% 完全一致。
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


def wilson(k: int, n: int, z: float = 1.96):
    """Wilson 95% 置信区间，返回 (lo, hi) 比例。"""
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def seller_governance(fo: pd.DataFrame, min_n: int = 100) -> pd.DataFrame:
    """单卖家商家治理：按商家实际品类×州组合计算 LOSO 基准（P1.5 修正）。

    对商家 i 的每个 (category, seller_state) 组合：
        p_{-i,c,s} = (B_{c,s} - B_{i,c,s}) / (N_{c,s} - N_{i,c,s})
    剩余样本不足 min_n 时依次回退至同品类 LOSO、全局 LOSO；
    预期差评 E_i = Σ N_{i,c,s} × p_{-i,c,s}，Excess_i = B_i − E_i。
    全过程使用未四舍五入数值，仅展示字段在最后一步取整。
    """
    if fo is None or fo.empty:
        return empty_governance()
    s = fo[(fo["has_review"] == 1) & (fo["seller_count"] == 1)].copy()
    s = s[s["single_seller_id"].astype(str).str.len() > 0].copy()
    if s.empty:
        return empty_governance()
    s["category"] = s["category"].fillna("unknown")
    s["seller_state"] = s["seller_state"].fillna("unknown")

    seller_tot = s.groupby("single_seller_id")["is_negative"].agg(["sum", "size"])
    qual_ids = seller_tot.index[seller_tot["size"] >= min_n]
    sq = s[s["single_seller_id"].isin(qual_ids)].copy()
    if sq.empty:
        return empty_governance()

    def _mode_by_seller(df, col):
        cnt = (df.groupby([col, "single_seller_id"]).size().reset_index(name="_cnt")
                 .sort_values(["single_seller_id", "_cnt", col], ascending=[True, False, True])
                 .drop_duplicates("single_seller_id").set_index("single_seller_id")[col])
        return cnt

    main_cat = _mode_by_seller(sq, "category")
    main_state = _mode_by_seller(sq, "seller_state")

    cs_tot = s.groupby(["category", "seller_state"])["is_negative"].agg(["sum", "size"])
    cat_tot = s.groupby("category")["is_negative"].agg(["sum", "size"])
    cell_tot = s.groupby(["single_seller_id", "category", "seller_state"])["is_negative"].agg(["sum", "size"])
    own_cat = s.groupby(["single_seller_id", "category"])["is_negative"].agg(["sum", "size"])
    all_n, all_b = float(len(s)), float(s["is_negative"].sum())

    cs_d = {k: (float(v["sum"]), float(v["size"])) for k, v in cs_tot.iterrows()}
    cat_d = {k: (float(v["sum"]), float(v["size"])) for k, v in cat_tot.iterrows()}
    cell_d = {k: (float(v["sum"]), float(v["size"])) for k, v in cell_tot.iterrows()}
    own_cat_d = {k: (float(v["sum"]), float(v["size"])) for k, v in own_cat.iterrows()}
    seller_d = {k: (float(v["sum"]), float(v["size"])) for k, v in seller_tot.iterrows()}

    def _loso(tb, tn, ob, on):
        rem_n = tn - on
        if rem_n >= min_n and rem_n > 0:
            return (tb - ob) / rem_n
        return None

    rows = []
    for sid, grp in sq.groupby("single_seller_id"):
        n_i, b_i = float(len(grp)), float(grp["is_negative"].sum())
        expected, lvl = 0.0, {"cs": 0, "c": 0, "g": 0}
        n_cells = 0
        for (c, st), cg in grp.groupby(["category", "seller_state"]):
            n_cells += 1
            n_ics = float(len(cg))
            ob, on = cell_d.get((sid, c, st), (0.0, 0.0))
            tb, tn = cs_d.get((c, st), (0.0, 0.0))
            p = _loso(tb, tn, ob, on)
            if p is not None:
                lvl["cs"] += 1
            else:
                ob, on = own_cat_d.get((sid, c), (0.0, 0.0))
                tb, tn = cat_d.get(c, (0.0, 0.0))
                p = _loso(tb, tn, ob, on)
                if p is not None:
                    lvl["c"] += 1
                else:
                    ob, on = seller_d.get(sid, (0.0, 0.0))
                    p = _loso(all_b, all_n, ob, on)
                    if p is None:
                        rem = all_n - on
                        p = (all_b - ob) / rem if rem > 0 else all_b / all_n
                    lvl["g"] += 1
            expected += n_ics * p
        if lvl["g"] > 0:
            level = "分层LOSO(含全局回退)"
        elif lvl["c"] > 0:
            level = "分层LOSO(同品类×同州+同品类)"
        else:
            level = "同品类×同州LOSO"
        rows.append({
            "single_seller_id": sid, "seller_state": main_state[sid],
            "main_category": main_cat[sid], "n": int(n_i), "bad": int(b_i),
            "benchmark": expected / n_i * 100, "benchmark_level": level,
            "fallback_cells": lvl["c"] + lvl["g"], "n_cells": n_cells,
            "expected": expected, "_excess": b_i - expected,
        })

    g = pd.DataFrame(rows).sort_values("_excess", ascending=False).reset_index(drop=True)
    g["rank"] = range(1, len(g) + 1)
    g["rate"] = g["bad"] / g["n"] * 100
    a0, b0 = 1.0, 7.0
    g["rate_smooth"] = (g["bad"] + a0) / (g["n"] + a0 + b0) * 100
    g["excess_smooth"] = g["n"] * (g["rate_smooth"] / 100 - g["benchmark"] / 100)
    ci = [wilson(k, n) for k, n in zip(g["bad"], g["n"])]
    g["ci_lo"] = [a * 100 for a, _ in ci]
    g["ci_hi"] = [b * 100 for _, b in ci]
    cols = ["rank", "single_seller_id", "seller_state", "main_category", "n", "bad", "rate",
            "ci_lo", "ci_hi", "benchmark", "benchmark_level", "expected", "_excess",
            "rate_smooth", "excess_smooth", "fallback_cells", "n_cells"]
    return g[cols]


def empty_governance() -> pd.DataFrame:
    """无合格商家时的空结果，保留完整列结构，保证下游排序/覆盖率计算不报错。"""
    return pd.DataFrame({
        c: pd.Series(dtype="float64" if c in
                     {"rate", "ci_lo", "ci_hi", "benchmark", "expected", "_excess",
                      "rate_smooth", "excess_smooth"} else "object")
        for c in ["rank", "single_seller_id", "seller_state", "main_category", "n", "bad", "rate",
                  "ci_lo", "ci_hi", "benchmark", "benchmark_level", "expected", "_excess",
                  "rate_smooth", "excess_smooth", "fallback_cells", "n_cells"]
    })


def coverage(g: pd.DataFrame, k_list: Optional[List[int]] = None) -> pd.DataFrame:
    """按未四舍五入的 _excess 计算优先调查覆盖率。"""
    ex = g["_excess"] if "_excess" in g.columns else g["excess"]
    tot = ex[ex > 0].sum()
    out = []
    for k in (k_list or [5, 10, 20, 50]):
        t = g.head(k)
        ex_k = ex.iloc[:k]
        cov = ex_k[ex_k > 0].sum()
        out.append({
            "top_k": k,
            "orders": int(t["n"].sum()),
            "bad": int(t["bad"].sum()),
            "excess": round(cov, 1),
            "excess_coverage_pct": round(cov / tot * 100, 2) if tot else 0.0,
        })
    return pd.DataFrame(out)


SORT_COLUMNS = {
    "excess": "_excess",
    "excess_smooth": "excess_smooth",
    "rate": "rate",
    "bad": "bad",
}


def rank_by_strategy(g: pd.DataFrame, sort_by: str = "excess") -> pd.DataFrame:
    """按指定治理策略排序；返回带未四舍五入 _excess 的 DataFrame。"""
    if sort_by not in SORT_COLUMNS:
        raise ValueError(f"未知排序策略：{sort_by}，可选 {list(SORT_COLUMNS)}")
    return g.sort_values(SORT_COLUMNS[sort_by], ascending=False).reset_index(drop=True)


def strategy_comparison(g: pd.DataFrame, capacity: int = 20) -> pd.DataFrame:
    """在相同调查容量下比较四种排序策略的覆盖表现。"""
    if capacity < 1:
        raise ValueError("调查容量必须 ≥ 1")
    ex = g["_excess"] if "_excess" in g.columns else g["excess"]
    tot = ex[ex > 0].sum()
    rows = []
    for label, col in [("差评率排序", "rate"), ("差评数量排序", "bad"),
                       ("超额差评量排序", "_excess"), ("平滑超额差评量排序", "excess_smooth")]:
        src = "_excess" if col not in g.columns else col
        top = g.sort_values(src, ascending=False).head(capacity)
        # 覆盖率按选中商家在 _excess 上的正向超额之和计算（未四舍五入）
        ex_top = ex.loc[top.index]
        cov = ex_top[ex_top > 0].sum()
        rows.append({
            "strategy": label, "sort_by": col, "capacity": capacity,
            "orders": int(top["n"].sum()), "bad": int(top["bad"].sum()),
            "excess": round(cov, 1),
            "coverage_pct": round(cov / tot * 100, 2) if tot else 0.0,
        })
    return pd.DataFrame(rows)


def minimal_sellers_for_coverage(g: pd.DataFrame, target_coverage: float,
                                 sort_by: str = "excess") -> Dict[str, object]:
    """反推达到目标历史风险覆盖率所需的最少调查商家数与累计覆盖曲线。

    注意：目标是历史风险覆盖，不表示实际治理后必然消除同等数量差评。
    """
    if not (0 < target_coverage <= 1):
        raise ValueError("目标覆盖率应在 (0, 1] 之间")
    ranked = rank_by_strategy(g, sort_by)
    ex = ranked["_excess"] if "_excess" in ranked.columns else ranked["excess"]
    tot = ex[ex > 0].sum()
    cum = ex.clip(lower=0).cumsum()
    ratio = cum / tot if tot else cum * 0
    idx = int(ratio[ratio >= target_coverage].index.min()) if (ratio >= target_coverage).any() else len(ranked)
    curve = [
        {"top_n": k, "coverage_pct": round(float(ratio.iloc[k - 1]) * 100, 2),
         "marginal_excess": round(float(ex.iloc[k - 1]), 2)}
        for k in range(1, len(ranked) + 1)
    ]
    return {
        "sort_by": sort_by,
        "target_coverage_pct": round(target_coverage * 100, 1),
        "min_sellers": idx + 1 if (ratio >= target_coverage).any() else None,
        "achieved_coverage_pct": (round(float(ratio.iloc[idx]) * 100, 2)
                                  if (ratio >= target_coverage).any()
                                  else (0.0 if len(ranked) == 0 else 100.0)),
        "cumulative_curve": curve,
        "note": "历史风险覆盖，不等于治理后实际可消除差评量",
    }

