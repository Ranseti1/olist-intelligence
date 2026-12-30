"""构建 Olist Intelligence 统一分析数据层（P1）。

完整复用 Olist 研究项目 的清洗与口径逻辑，
并新增 DuckDB 落库，供产品后端实时筛选与指标计算。

用法：
    python analytics/data_pipeline.py --raw "data/raw"
    python analytics/data_pipeline.py --raw data/raw --out data/processed

也可作为模块导入：from analytics.data_pipeline import build_tables, load_duckdb
"""
import argparse
import hashlib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RAW_DIR = Path(os.environ.get('OLIST_RAW_DIR', str(ROOT / 'data' / 'raw')))
DEFAULT_DB = ROOT / 'data' / 'processed' / 'olist_intelligence.duckdb'
RAW_FILES = [
    'olist_orders_dataset.csv', 'olist_order_reviews_dataset.csv',
    'olist_order_payments_dataset.csv', 'olist_order_items_dataset.csv',
    'olist_products_dataset.csv', 'olist_customers_dataset.csv',
    'olist_sellers_dataset.csv', 'olist_geolocation_dataset.csv',
    'product_category_name_translation.csv',
]

def parse_dt(s):
    s = (s or '').strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try: return datetime.strptime(s, fmt)
        except ValueError: pass
    return pd.NaT

def num(s):
    try: return float(s)
    except (TypeError, ValueError): return 0.0

THEMES = {
    'logistics': r'atras|demor|prazo|entrega|entregad|entregue|cheg|receb|aguard|esper|correios|transportadora|data de entrega|dias',
    'missing_items': r'nao recebi|nunca recebi|nao chegou|nunca chegou|falt|incomplet|parcial|metade|pecas? falt|sem receber',
    'quality': r'quebr|danific|avari|rasg|amassad|rachad|defeit|qualidade|pessimo|pessima|ruim|furad|manchad|sujo|suja|inutil|lixo',
    'mismatch': r'diferente|anunci|descri|esperav|foto|imagem|cor errada|tamanho|modelo|errad|errado|engana|gato por lebre',
    'service': r'contato|resposta|retorno|reembolso|dinheiro|estorno|cancel|atendimento|vendedor|suporte|resolver|devolv|devoluc|loja|site',
    'price': r'caro|preco|valor|paguei|cobrad|custo|parcela|frete',
}
_ACCENT = str.maketrans('áàãâéêíóôõúç', 'aaaaeeiooouc')
_RX = {k: re.compile(v) for k, v in THEMES.items()}

def norm_pt(s):
    return (s or '').lower().translate(_ACCENT)

def build_review_topics(reviews, delay_map):
    """评论六类主题命中标记（与 Notebook 第 8.2 节同一词典），供 Power BI 直接调用。"""
    rows = []
    for r in reviews.itertuples(index=False):
        txt = getattr(r, 'review_comment_message', '') or ''
        if not txt.strip():
            continue
        oid = r.order_id
        if oid not in delay_map:
            continue
        t = norm_pt(txt)
        hits = {k: int(bool(rx.search(t))) for k, rx in _RX.items()}
        rows.append({'review_id': r.review_id, 'order_id': oid,
                     'review_score': getattr(r, 'review_score', np.nan),
                     'is_delayed': int(delay_map[oid] > 0),
                     'delay_days': delay_map[oid], **hits,
                     'topic_count': sum(hits.values())})
    return pd.DataFrame(rows, columns=['review_id', 'order_id', 'review_score', 'is_delayed',
                                       'delay_days', *THEMES.keys(), 'topic_count'])

def build_raw_review_events(reviews: pd.DataFrame) -> pd.DataFrame:
    """从原始评价表保留全部评价事件（不做全量去重），供严格时点快照先筛选再去重。

    字段与 fact_reviews 对齐，另保留 _row 原始行序；review_creation_date /
    review_answer_timestamp 统一为 %%Y-%%m-%%d %%H:%%M:%%S 字符串或 None。
    """
    cols = ['review_id', 'order_id', 'review_score', 'review_creation_date',
            'review_answer_timestamp', 'comment_length', 'has_comment', 'is_negative', '_row']
    if reviews is None or reviews.empty:
        return pd.DataFrame(columns=cols)
    score = pd.to_numeric(reviews['review_score'], errors='coerce')
    if 'review_comment_message' in reviews.columns:
        length = reviews['review_comment_message'].fillna('').astype(str).str.len()
    else:
        length = pd.Series(0, index=reviews.index, dtype=int)
    out = pd.DataFrame({
        'review_id': reviews['review_id'].astype(str),
        'order_id': reviews['order_id'].astype(str),
        'review_score': score,
        'review_creation_date': pd.to_datetime(reviews['review_creation_date'], errors='coerce').dt.strftime('%Y-%m-%d %H:%M:%S'),
        'review_answer_timestamp': pd.to_datetime(reviews['review_answer_timestamp'], errors='coerce').dt.strftime('%Y-%m-%d %H:%M:%S'),
        'comment_length': length,
        'has_comment': (length > 0).astype(int),
        'is_negative': (score <= 2).astype(int),
        '_row': range(len(reviews)),
    })
    return out[cols]


def build_tables(raw, expected_total_rows=None):
    """从 raw 目录构建统一分析数据层，返回 (tables: dict[str, DataFrame], raw_counts: dict)。

    expected_total_rows 仅用于完整原始数据包校验；增量更新场景传 None。
    """
    raw = Path(raw)
    d = {f: pd.read_csv(raw / f, dtype=str, keep_default_na=False, encoding='utf-8-sig') for f in RAW_FILES}
    raw_counts = {f: len(v) for f, v in d.items()}
    if expected_total_rows is not None:
        assert sum(raw_counts.values()) == expected_total_rows, f'unexpected raw row count {sum(raw_counts.values())}'

    orders, reviews, payments, items = (d['olist_orders_dataset.csv'], d['olist_order_reviews_dataset.csv'],
                                        d['olist_order_payments_dataset.csv'], d['olist_order_items_dataset.csv'])
    products, customers, sellers, trans = (d['olist_products_dataset.csv'], d['olist_customers_dataset.csv'],
                                           d['olist_sellers_dataset.csv'], d['product_category_name_translation.csv'])

    cat_en = dict(zip(trans['product_category_name'], trans['product_category_name_english']))
    prod_cat = dict(zip(products['product_id'], products['product_category_name']))
    prod_w = dict(zip(products['product_id'], products['product_weight_g'].map(num)))
    cust_state = dict(zip(customers['customer_id'], customers['customer_state']))
    cust_uid = dict(zip(customers['customer_id'], customers['customer_unique_id']))
    sell_state = dict(zip(sellers['seller_id'], sellers['seller_state']))

    dim_products = products.copy()
    dim_products['category_en'] = dim_products['product_category_name'].map(lambda x: cat_en.get(x, 'unknown' if not x else x))
    dim_products['weight_kg'] = dim_products['product_weight_g'].map(num) / 1000.0
    dim_products = dim_products[['product_id', 'product_category_name', 'category_en', 'weight_kg',
                                 'product_name_lenght', 'product_description_lenght', 'product_photos_qty',
                                 'product_length_cm', 'product_height_cm', 'product_width_cm']]
    dim_sellers = sellers.copy()
    dim_sellers['seller_city'] = dim_sellers['seller_city'].map(lambda x: x or 'unknown')

    # 原始评价事件（不去重）：严格时点快照必须在筛选后再按当时可见评价去重
    raw_review_events = build_raw_review_events(reviews)

    # 评分去重：按 review_creation_date 取最新；同创建时间取原始 CSV 中先出现的那条
    reviews['review_score'] = pd.to_numeric(reviews['review_score'], errors='coerce')
    reviews['_len'] = reviews['review_comment_message'].str.len().fillna(0)
    reviews['_row'] = range(len(reviews))
    rev_sorted = reviews.sort_values(['order_id', 'review_creation_date', '_row'],
                                     ascending=[True, False, True])
    fact_reviews = rev_sorted.drop_duplicates('order_id', keep='first')[
        ['review_id', 'order_id', 'review_score', 'review_creation_date', 'review_answer_timestamp', '_len']
    ].rename(columns={'_len': 'comment_length'})
    fact_reviews['has_comment'] = (fact_reviews['comment_length'] > 0).astype(int)
    fact_reviews['is_negative'] = (fact_reviews['review_score'] <= 2).astype(int)
    rev_map = fact_reviews.set_index('order_id')[['review_score', 'is_negative', 'has_comment']]

    from analytics.order_attributes import build_order_attributes

    # 统一订单级属性聚合层：fact_orders 与 fact_order_lifecycle 复用同一口径（P3.8A.1 补丁）
    raw_for_attrs = {
        'orders': orders, 'order_items': items, 'order_payments': payments,
        'products': products, 'sellers': sellers, 'customers': customers,
        'category_translation': trans,
    }
    order_attrs = build_order_attributes(raw_for_attrs)

    items['price'] = items['price'].map(num)
    items['freight_value'] = items['freight_value'].map(num)
    items['item_no'] = pd.to_numeric(items['order_item_id'], errors='coerce')
    items['category_en'] = items['product_id'].map(prod_cat).map(lambda x: cat_en.get(x, 'unknown' if not x else x))
    items['weight_kg'] = items['product_id'].map(prod_w).fillna(0.0) / 1000.0
    items['seller_state'] = items['seller_id'].map(sell_state)
    fact_order_items = items[['order_id', 'item_no', 'product_id', 'seller_id', 'seller_state',
                              'shipping_limit_date', 'price', 'freight_value', 'category_en', 'weight_kg']].copy()
    bridge_order_seller = (items.groupby(['order_id', 'seller_id'], as_index=False)
                           .agg(item_count=('item_no', 'size'), item_price=('price', 'sum'),
                                freight=('freight_value', 'sum')))
    bridge_order_seller['seller_state'] = bridge_order_seller['seller_id'].map(sell_state)

    for c in ['order_purchase_timestamp', 'order_approved_at', 'order_delivered_carrier_date',
              'order_delivered_customer_date', 'order_estimated_delivery_date']:
        orders[c] = orders[c].map(parse_dt)
    orders['is_valid_delivered'] = (
        (orders['order_status'] == 'delivered')
        & orders['order_purchase_timestamp'].notna()
        & orders['order_delivered_customer_date'].notna()
        & orders['order_estimated_delivery_date'].notna()
    )
    fo = orders[orders['is_valid_delivered']].copy()
    fo = fo.join(order_attrs.drop(columns=['month', 'attributes_known']).set_index('order_id'),
                 on='order_id').join(rev_map, on='order_id')
    fo['customer_unique_id'] = fo['customer_id'].map(cust_uid)

    fo['total_days'] = (fo['order_delivered_customer_date'] - fo['order_purchase_timestamp']).dt.total_seconds() / 86400
    fo['promised_days'] = (fo['order_estimated_delivery_date'].dt.normalize()
                           - fo['order_purchase_timestamp'].dt.normalize()).dt.days
    fo['delay_days'] = (fo['order_delivered_customer_date'].dt.normalize()
                        - fo['order_estimated_delivery_date'].dt.normalize()).dt.days
    fo['fulfillment_deviation'] = fo['delay_days']  # 履约偏差 = 实际送达日期 - 预计送达日期（自然日）
    fo['is_delayed'] = (fo['delay_days'] > 0).astype(int)
    fo['is_early'] = (fo['delay_days'] < 0).astype(int)
    fo['approve_ship_hours'] = (fo['order_delivered_carrier_date'] - fo['order_approved_at']).dt.total_seconds() / 3600
    fo['ship_deliver_days'] = (fo['order_delivered_customer_date'] - fo['order_delivered_carrier_date']).dt.total_seconds() / 86400
    fo['purchase_approve_hours'] = (fo['order_approved_at'] - fo['order_purchase_timestamp']).dt.total_seconds() / 3600
    fo['freight_ratio'] = np.where(fo['item_price'] > 0, fo['freight_value'] / fo['item_price'], np.nan)
    fo['month'] = fo['order_purchase_timestamp'].dt.strftime('%Y-%m')
    fo['month_num'] = fo['order_purchase_timestamp'].dt.month
    fo['has_review'] = fo['review_score'].notna().astype(int)

    fo['dq_approve_before_purchase'] = (fo['order_approved_at'] < fo['order_purchase_timestamp']).astype(int)
    fo['dq_carrier_before_approve'] = (fo['order_delivered_carrier_date'] < fo['order_approved_at']).astype(int)
    fo['dq_deliver_before_carrier'] = (fo['order_delivered_customer_date'] < fo['order_delivered_carrier_date']).astype(int)
    fo['dq_deliver_before_purchase'] = (fo['order_delivered_customer_date'] < fo['order_purchase_timestamp']).astype(int)
    fo['dq_negative_approve_ship'] = (fo['approve_ship_hours'] < 0).astype(int)
    fo['dq_any_time_anomaly'] = fo[['dq_approve_before_purchase', 'dq_carrier_before_approve',
                                    'dq_deliver_before_carrier', 'dq_deliver_before_purchase']].max(axis=1)

    cols = ['order_id', 'customer_id', 'customer_unique_id', 'customer_state', 'month',
            'order_status', 'order_purchase_timestamp', 'order_approved_at',
            'order_delivered_carrier_date', 'order_delivered_customer_date', 'order_estimated_delivery_date',
            'total_days', 'promised_days', 'delay_days', 'fulfillment_deviation', 'is_delayed', 'is_early',
            'month_num', 'purchase_approve_hours',
            'approve_ship_hours', 'ship_deliver_days',
            'item_price', 'freight_value', 'payment_value', 'freight_ratio',
            'payment_installments', 'payment_count', 'payment_types',
            'item_n', 'category', 'weight_kg', 'seller_count', 'is_cross_seller',
            'single_seller_id', 'seller_state', 'first_seller_id',
            'review_score', 'is_negative', 'has_comment', 'has_review',
            'dq_approve_before_purchase', 'dq_carrier_before_approve', 'dq_deliver_before_carrier',
            'dq_deliver_before_purchase', 'dq_negative_approve_ship', 'dq_any_time_anomaly',
            'is_valid_delivered']
    fact_orders = fo[cols].copy()
    for c in ['order_purchase_timestamp', 'order_approved_at', 'order_delivered_carrier_date', 'order_delivered_customer_date']:
        fact_orders[c] = fact_orders[c].dt.strftime('%Y-%m-%d %H:%M:%S')
    fact_orders['order_estimated_delivery_date'] = fact_orders['order_estimated_delivery_date'].dt.strftime('%Y-%m-%d')

    purchase_dates = orders['order_purchase_timestamp'].dropna()
    est_dates = orders['order_estimated_delivery_date'].dropna()
    date_end = max(pd.Timestamp('2018-12-31'),
                   (purchase_dates.max() if len(purchase_dates) else pd.Timestamp('2018-12-31')),
                   (est_dates.max() if len(est_dates) else pd.Timestamp('2018-12-31')))
    date_start = min(pd.Timestamp('2016-01-01'),
                     (purchase_dates.min() if len(purchase_dates) else pd.Timestamp('2016-01-01')))
    dim_date = pd.DataFrame({'date': pd.date_range(date_start.normalize(), date_end.normalize()).strftime('%Y-%m-%d')})
    dim_date['year'] = dim_date['date'].str[:4]
    dim_date['month'] = dim_date['date'].str[:7]
    dim_date['year_month'] = dim_date['date'].str[:7]

    # 评论主题事实表：与 Notebook 8.2 同词典，仅存主题标记，不含评论原文
    delay_map = dict(zip(fact_orders['order_id'], fact_orders['delay_days']))
    # 与 fact_reviews 使用同一去重规则，保证主题表与订单主分析 1:1 对齐
    rev_dedup = rev_sorted.drop_duplicates('order_id', keep='first')
    fact_review_topics = build_review_topics(rev_dedup, delay_map)

    return {
        'fact_orders.csv': fact_orders,
        'fact_order_items.csv': fact_order_items,
        'fact_reviews.csv': fact_reviews,
        'raw_review_events.csv': raw_review_events,
        'fact_review_topics.csv': fact_review_topics,
        'bridge_order_seller.csv': bridge_order_seller,
        'dim_products.csv': dim_products,
        'dim_sellers.csv': dim_sellers,
        'dim_date.csv': dim_date,
    }, raw_counts

ROUND_MAP = {'total_days': 2, 'approve_ship_hours': 2, 'ship_deliver_days': 2,
             'purchase_approve_hours': 2, 'item_price': 2, 'freight_value': 2,
             'payment_value': 2, 'freight_ratio': 4, 'weight_kg': 3, 'price': 2}


def write_duckdb(tables, db_path=DEFAULT_DB):
    """把 8 张统一数据表落盘为 DuckDB，供产品后端实时筛选查询。"""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    for fn, df in tables.items():
        name = fn[:-4]
        con.register('_tmp_df', df)
        con.execute(f'CREATE TABLE "{name}" AS SELECT * FROM _tmp_df')
        con.unregister('_tmp_df')
    con.close()
    return db_path


_DB_LOCK = threading.RLock()
_SHARED_CONN = None
_SHARED_KEY = None


class _MaterializedResult:
    """在锁内完成物化的查询结果，兼容 .df() / .fetchone() / .fetchall()。"""

    def __init__(self, df=None, rows=None):
        self._df = df
        self._rows = rows

    def df(self):
        return self._df.copy() if self._df is not None else pd.DataFrame()

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows or [])


class _ThreadSafeDuckDB:
    """线程安全的只读连接代理：DuckDB 同进程多连接并发打开会死锁，
    因此每次查询在全局锁内独立打开、物化结果并关闭，调用方 API 保持不变。
    """

    def __init__(self, db_path, read_only):
        self._db_path = str(db_path)
        self._read_only = read_only

    def execute(self, sql, params=None):
        global _SHARED_CONN, _SHARED_KEY
        with _DB_LOCK:
            key = (self._db_path, self._read_only)
            if _SHARED_CONN is None or _SHARED_KEY != key:
                if _SHARED_CONN is not None:
                    try:
                        _SHARED_CONN.close()
                    except Exception:
                        pass
                # 单连接 + 全局锁：避免同进程多线程反复打开只读连接导致的 DuckDB 文件锁竞争
                _SHARED_CONN = duckdb.connect(self._db_path, read_only=self._read_only)
                _SHARED_KEY = key
            rel = _SHARED_CONN.execute(sql, [] if params is None else list(params))
            df = rel.df()
            rows = [tuple(r) for r in df.itertuples(index=False, name=None)]
            return _MaterializedResult(df=df, rows=rows)

    def close(self):
        pass


def close_shared_connection():
    """关闭共享只读连接（写入 DuckDB 前必须调用，避免同进程读写配置冲突）。"""
    global _SHARED_CONN, _SHARED_KEY
    with _DB_LOCK:
        if _SHARED_CONN is not None:
            try:
                _SHARED_CONN.close()
            except Exception:
                pass
            _SHARED_CONN = None
            _SHARED_KEY = None


def load_duckdb(db_path=DEFAULT_DB, read_only=True):
    """打开产品分析库（线程安全只读代理）；调用方可继续调用 close()，保持兼容。"""
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f'DuckDB 数据层尚未构建：{db_path}，请先运行 analytics/data_pipeline.py')
    return _ThreadSafeDuckDB(db_path, read_only)


def load_processed_csv(processed_dir=None):
    """从 CSV 读取统一数据层（与 DuckDB 内容一致）。"""
    d = Path(processed_dir or (ROOT / 'data' / 'processed'))
    return {p.stem: pd.read_csv(p) for p in sorted(d.glob('*.csv'))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--raw', default=str(DEFAULT_RAW_DIR))
    ap.add_argument('--out', default=str(ROOT / 'data' / 'processed'))
    ap.add_argument('--db', default=str(DEFAULT_DB))
    args = ap.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    tables, counts = build_tables(args.raw, expected_total_rows=1_550_922)
    print(f'[1/8] 原始数据 9 表合计 {sum(counts.values()):,} 行（geolocation {counts["olist_geolocation_dataset.csv"]:,} 行）')
    raw_dir = Path(args.raw)
    manifest = {'encoding': 'utf-8-sig', 'total_rows': sum(counts.values()), 'files': []}
    for f in RAW_FILES:
        b = (raw_dir / f).read_bytes()
        manifest['files'].append({'file': f, 'rows': counts[f], 'bytes': len(b),
                                  'sha256': hashlib.sha256(b).hexdigest()})
    (ROOT / 'docs').mkdir(exist_ok=True)
    (ROOT / 'docs' / 'raw_manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    rounded = {}
    for fn, df in tables.items():
        df = df.copy()
        for c, nd in ROUND_MAP.items():
            if c in df.columns: df[c] = df[c].round(nd)
        rounded[fn] = df
        df.to_csv(out / fn, index=False, encoding='utf-8')
        print(f'  {fn:28s} {len(df):>9,} 行  {df.shape[1]:>2} 列')
    write_duckdb(rounded, args.db)
    print(f'  DuckDB 已写入 {args.db}')
    fo = tables['fact_orders.csv']; s = fo[fo['has_review'] == 1]
    late, ontime = s[s['is_delayed'] == 1], s[s['is_delayed'] == 0]
    print(f'\n[口径核对] 有效订单 {len(fo):,} | 有评分 {len(s):,} | 差评 {int(s["is_negative"].sum()):,} ({s["is_negative"].mean()*100:.2f}%)')
    print(f'  延迟单 {len(late):,} 差评 {int(late["is_negative"].sum()):,} '
          f'({late["is_negative"].mean()*100:.2f}%, 占全部差评 {late["is_negative"].sum()/s["is_negative"].sum()*100:.2f}%)')
    print(f'  准时单 {len(ontime):,} 差评 {int(ontime["is_negative"].sum()):,} '
          f'({ontime["is_negative"].mean()*100:.2f}%, 占全部差评 {ontime["is_negative"].sum()/s["is_negative"].sum()*100:.2f}%)')
    print(f'  负 approve→ship: 全部有效订单 {int(fo["dq_negative_approve_ship"].sum()):,} | '
          f'有评分订单 {int(s["dq_negative_approve_ship"].sum()):,}')
    print('DONE')


if __name__ == '__main__':
    main()

