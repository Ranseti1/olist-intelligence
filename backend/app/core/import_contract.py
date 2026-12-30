"""Olist 标准九表数据契约（P3.8A）。

契约来自原始九表实测审计：
- orders: order_id 全局唯一（99,441 行，0 重复）
- order_items: (order_id, order_item_id) 复合主键（112,650 行，0 重复）
- order_payments: (order_id, payment_sequential) 复合主键（103,886 行，0 重复）
- order_reviews: review_id 非全局唯一（99,224 行中有 814 个重复 review_id 分布在不同订单；
  547 笔订单存在多次评价），因此以 (order_id, review_id) 为事件键，并保留完整评价事件历史，
  按 review_creation_date 取最新可见评价；禁止假设 review_id 全局唯一。
- geolocation: 无天然唯一键（261,831 条完全重复行），使用全部字段的内容哈希作为代理行键，重复行按信息记录去重。

字段别名仅覆盖模板与常见中文/业务命名，不做任意企业数据自动识别。
"""
from __future__ import annotations

from typing import Dict, List

RAW_FILE_MAP: Dict[str, str] = {
    "orders": "olist_orders_dataset.csv",
    "order_items": "olist_order_items_dataset.csv",
    "order_payments": "olist_order_payments_dataset.csv",
    "order_reviews": "olist_order_reviews_dataset.csv",
    "customers": "olist_customers_dataset.csv",
    "products": "olist_products_dataset.csv",
    "sellers": "olist_sellers_dataset.csv",
    "geolocation": "olist_geolocation_dataset.csv",
    "category_translation": "product_category_name_translation.csv",
}

# 中文业务说明与字段别名（标准字段 -> 可接受别名）
FIELD_ALIASES: Dict[str, Dict[str, List[str]]] = {
    "orders": {
        "order_id": ["订单编号", "订单ID", "order_code", "order_no"],
        "customer_id": ["客户编号", "买家ID", "buyer_id"],
        "order_status": ["订单状态", "status"],
        "order_purchase_timestamp": ["下单时间", "purchase_time", "order_purchase_date"],
        "order_approved_at": ["审批时间", "approved_at"],
        "order_delivered_carrier_date": ["发货时间", "shipping_time", "carrier_date"],
        "order_delivered_customer_date": ["实际签收时间", "签收时间", "delivery_time", "delivered_at"],
        "order_estimated_delivery_date": ["预计送达日期", "承诺送达日期", "estimated_delivery", "promised_delivery_date"],
    },
    "order_items": {
        "order_id": ["订单编号", "订单ID"],
        "order_item_id": ["明细序号", "商品序号", "item_no"],
        "product_id": ["商品编号", "product_code"],
        "seller_id": ["商家编号", "卖家ID"],
        "shipping_limit_date": ["发货截止日期", "shipping_limit"],
        "price": ["商品价格", "单价", "item_price"],
        "freight_value": ["运费", "freight"],
    },
    "order_payments": {
        "order_id": ["订单编号", "订单ID"],
        "payment_sequential": ["支付序号", "pay_seq"],
        "payment_type": ["支付方式", "pay_type"],
        "payment_installments": ["分期数", "installments"],
        "payment_value": ["支付金额", "实付金额", "pay_amount"],
    },
    "order_reviews": {
        "review_id": ["评价编号", "评论ID"],
        "order_id": ["订单编号", "订单ID"],
        "review_score": ["买家评分", "评分", "score", "review_star"],
        "review_comment_title": ["评价标题", "comment_title"],
        "review_comment_message": ["评价内容", "评论内容", "review_text", "comment"],
        "review_creation_date": ["评价创建时间", "评价时间", "created_at"],
        "review_answer_timestamp": ["评价提交时间", "answer_at", "review_timestamp"],
    },
    "customers": {
        "customer_id": ["客户编号", "买家ID"],
        "customer_unique_id": ["客户唯一标识", "用户ID"],
        "customer_zip_code_prefix": ["邮编前缀", "zip_prefix"],
        "customer_city": ["收货城市", "城市"],
        "customer_state": ["收货州", "所在州", "state"],
    },
    "products": {
        "product_id": ["商品编号", "SKU"],
        "product_category_name": ["品类", "类目", "category"],
        "product_weight_g": ["重量(克)", "weight_g"],
    },
    "sellers": {
        "seller_id": ["商家编号", "卖家ID"],
        "seller_city": ["商家城市", "城市"],
        "seller_state": ["商家所在州", "州"],
    },
    "geolocation": {
        "geolocation_zip_code_prefix": ["邮编前缀", "zip_prefix"],
        "geolocation_lat": ["纬度", "lat"],
        "geolocation_lng": ["经度", "lng"],
        "geolocation_city": ["城市", "city"],
        "geolocation_state": ["州", "state"],
    },
    "category_translation": {
        "product_category_name": ["品类", "葡语品类", "category"],
        "product_category_name_english": ["英文品类", "category_en"],
    },
}

TABLE_CONTRACTS: Dict[str, Dict] = {
    "orders": {
        "label": "订单主表",
        "primary_key": ["order_id"],
        "required": ["order_id", "customer_id", "order_status", "order_purchase_timestamp"],
        "datetime": ["order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
                     "order_delivered_customer_date", "order_estimated_delivery_date"],
        "numeric": [],
        "update_rule": "按 order_id 识别新增/更新；仅当新记录的状态时间依据不早于现有记录时允许更新，空字段不得覆盖已有有效值。",
        "duplicate_rule": "相同 order_id 视为同一订单；完全重复行跳过，冲突记录进入待处理。",
        "history_rule": "订单状态变更保留时间顺序，旧状态不得覆盖新状态。",
        "quality_rules": ["主键非空", "下单时间可解析", "状态与签收时间一致", "未签收订单允许签收时间为空"],
        "fields": ["order_id", "customer_id", "order_status", "order_purchase_timestamp", "order_approved_at",
                   "order_delivered_carrier_date", "order_delivered_customer_date", "order_estimated_delivery_date"],
    },
    "order_items": {
        "label": "订单商品明细",
        "primary_key": ["order_id", "order_item_id"],
        "required": ["order_id", "order_item_id", "product_id", "seller_id", "price"],
        "datetime": ["shipping_limit_date"],
        "numeric": ["price", "freight_value"],
        "update_rule": "按 (order_id, order_item_id) 增量追加或补齐空字段；金额非空时不得被空值覆盖。",
        "duplicate_rule": "完全重复行跳过；同主键不同金额/商品进入冲突待处理。",
        "history_rule": "跨卖家订单按明细行保留，金额按明细求和，不重复累加。",
        "quality_rules": ["复合主键非空", "单价与运费非负", "商品与商家编号可关联"],
        "fields": ["order_id", "order_item_id", "product_id", "seller_id", "shipping_limit_date",
                   "price", "freight_value"],
    },
    "order_payments": {
        "label": "支付记录",
        "primary_key": ["order_id", "payment_sequential"],
        "required": ["order_id", "payment_sequential", "payment_type", "payment_value"],
        "datetime": [],
        "numeric": ["payment_installments", "payment_value"],
        "update_rule": "按 (order_id, payment_sequential) 追加或补齐；一单多支付为正常业务现象，按订单聚合。",
        "duplicate_rule": "完全重复行跳过，冲突支付金额进入待处理。",
        "history_rule": "保留全部支付序号，汇总时按订单求和。",
        "quality_rules": ["复合主键非空", "支付金额非负", "分期数非负"],
        "fields": ["order_id", "payment_sequential", "payment_type", "payment_installments", "payment_value"],
    },
    "order_reviews": {
        "label": "评价记录",
        "primary_key": ["order_id", "review_id"],
        "required": ["review_id", "order_id", "review_score", "review_creation_date"],
        "datetime": ["review_creation_date", "review_answer_timestamp"],
        "numeric": ["review_score"],
        "update_rule": "以 (order_id, review_id) 为评价事件键保留历史；同一订单多次评价按创建时间取最新可见状态，可恢复指定时点可见评价。",
        "duplicate_rule": "review_id 实测存在 814 条跨订单重复，禁止以 review_id 单列去重；同 (order_id, review_id) 完全相同视为重复导入。",
        "history_rule": "保留评价事件及更新关系，不覆盖历史事件。",
        "quality_rules": ["评分介于 1–5", "评价创建时间可解析", "评价事件键唯一性审计"],
        "fields": ["review_id", "order_id", "review_score", "review_comment_title",
                   "review_comment_message", "review_creation_date", "review_answer_timestamp"],
    },
    "customers": {
        "label": "客户信息",
        "primary_key": ["customer_id"],
        "required": ["customer_id", "customer_unique_id"],
        "datetime": [],
        "numeric": [],
        "update_rule": "按 customer_id 新增或补齐空字段，不覆盖已有有效地区信息。",
        "duplicate_rule": "完全重复行跳过，冲突地区进入警告并记录。",
        "history_rule": "客户维度按当前快照保留。",
        "quality_rules": ["主键非空", "州代码非空"],
        "fields": ["customer_id", "customer_unique_id", "customer_zip_code_prefix", "customer_city", "customer_state"],
    },
    "products": {
        "label": "商品信息",
        "primary_key": ["product_id"],
        "required": ["product_id"],
        "datetime": [],
        "numeric": ["product_name_lenght", "product_description_lenght", "product_photos_qty",
                    "product_weight_g", "product_length_cm", "product_height_cm", "product_width_cm"],
        "update_rule": "按 product_id 新增或补齐空字段；未知品类以 unknown 标记并计入警告。",
        "duplicate_rule": "完全重复行跳过，冲突属性进入警告。",
        "history_rule": "商品属性按当前快照保留。",
        "quality_rules": ["主键非空", "尺寸重量非负"],
        "fields": ["product_id", "product_category_name", "product_name_lenght", "product_description_lenght",
                   "product_photos_qty", "product_weight_g", "product_length_cm", "product_height_cm", "product_width_cm"],
    },
    "sellers": {
        "label": "商家信息",
        "primary_key": ["seller_id"],
        "required": ["seller_id"],
        "datetime": [],
        "numeric": [],
        "update_rule": "按 seller_id 新增或补齐空字段。",
        "duplicate_rule": "完全重复行跳过，冲突地区进入警告。",
        "history_rule": "商家维度按当前快照保留。",
        "quality_rules": ["主键非空"],
        "fields": ["seller_id", "seller_zip_code_prefix", "seller_city", "seller_state"],
    },
    "geolocation": {
        "label": "地理邮编表",
        "primary_key": [],
        "surrogate_key": "content_hash",
        "required": ["geolocation_zip_code_prefix", "geolocation_state"],
        "datetime": [],
        "numeric": ["geolocation_lat", "geolocation_lng"],
        "update_rule": "无天然唯一键；以全部字段内容哈希作为代理键，完全重复行仅保留一条。",
        "duplicate_rule": "原始表实测 261,831 条完全重复行，按信息级去重，不作为业务错误。",
        "history_rule": "地理维度按当前快照保留。",
        "quality_rules": ["邮编前缀非空", "经纬度合法范围"],
        "fields": ["geolocation_zip_code_prefix", "geolocation_lat", "geolocation_lng",
                   "geolocation_city", "geolocation_state"],
    },
    "category_translation": {
        "label": "品类翻译表",
        "primary_key": ["product_category_name"],
        "required": ["product_category_name", "product_category_name_english"],
        "datetime": [],
        "numeric": [],
        "update_rule": "按 product_category_name 新增或补齐英文品类。",
        "duplicate_rule": "完全重复行跳过，冲突翻译进入警告。",
        "history_rule": "翻译表按当前快照保留。",
        "quality_rules": ["双语类目非空"],
        "fields": ["product_category_name", "product_category_name_english"],
    },
}

# 首次全量初始化允许的导入类型及包含表
IMPORT_TYPES: Dict[str, List[str]] = {
    "full_init": list(RAW_FILE_MAP.keys()),
    "new_orders": ["orders", "customers"],
    "order_status_update": ["orders"],
    "order_items": ["order_items", "products", "sellers"],
    "payments": ["order_payments"],
    "reviews": ["order_reviews"],
    "sellers_products": ["products", "sellers", "category_translation"],
    "multi_table": list(RAW_FILE_MAP.keys()),
}

IMPORT_TYPE_LABELS: Dict[str, str] = {
    "full_init": "完整经营数据（九表初始化）",
    "new_orders": "新增订单",
    "order_status_update": "订单状态更新",
    "order_items": "商品明细增量",
    "payments": "支付记录补充",
    "reviews": "新增评价",
    "sellers_products": "商品与商家数据",
    "multi_table": "多表增量数据包（ZIP）",
}

FIELD_DESCRIPTIONS_ZH: Dict[str, str] = {
    "order_id": "订单编号（订单主表主键）",
    "customer_id": "客户编号（关联客户表）",
    "order_status": "订单状态（delivered/shipped/canceled 等）",
    "order_purchase_timestamp": "下单时间（YYYY-MM-DD HH:MM:SS）",
    "order_approved_at": "支付审批时间",
    "order_delivered_carrier_date": "物流交接时间",
    "order_delivered_customer_date": "实际签收时间（未签收可为空）",
    "order_estimated_delivery_date": "预计送达日期（YYYY-MM-DD）",
    "order_item_id": "订单内商品明细序号",
    "product_id": "商品编号",
    "seller_id": "商家编号",
    "shipping_limit_date": "发货截止日期",
    "price": "商品单价（BRL）",
    "freight_value": "运费（BRL）",
    "payment_sequential": "同一订单内支付序号",
    "payment_type": "支付方式",
    "payment_installments": "支付分期数",
    "payment_value": "支付金额（BRL）",
    "review_id": "评价编号（非全局唯一，需与 order_id 组合）",
    "review_score": "买家评分（1–5）",
    "review_comment_title": "评价标题（可空）",
    "review_comment_message": "评价内容（可空）",
    "review_creation_date": "评价创建时间",
    "review_answer_timestamp": "评价提交时间",
    "customer_unique_id": "客户唯一标识",
    "customer_zip_code_prefix": "客户邮编前缀",
    "customer_city": "客户城市",
    "customer_state": "客户所在州",
    "product_category_name": "原始商品品类",
    "product_category_name_english": "英文商品品类",
    "product_name_lenght": "商品名称长度",
    "product_description_lenght": "商品描述长度",
    "product_photos_qty": "商品图片数",
    "product_weight_g": "商品重量（克）",
    "product_length_cm": "商品长度（厘米）",
    "product_height_cm": "商品高度（厘米）",
    "product_width_cm": "商品宽度（厘米）",
    "seller_zip_code_prefix": "商家邮编前缀",
    "seller_city": "商家城市",
    "seller_state": "商家所在州",
    "geolocation_zip_code_prefix": "邮编前缀",
    "geolocation_lat": "纬度",
    "geolocation_lng": "经度",
    "geolocation_city": "城市",
    "geolocation_state": "州",
}


def canonicalize_columns(table: str, columns: List[str]) -> tuple[Dict[str, str], List[str], List[str]]:
    """返回 (原列->标准列 映射, 被忽略的列, 未知列)。"""
    aliases = FIELD_ALIASES.get(table, {})
    alias_lookup: Dict[str, str] = {}
    for standard, alts in aliases.items():
        for a in alts:
            alias_lookup[a.strip().lower()] = standard
    allowed = set(TABLE_CONTRACTS[table]["fields"])
    mapping, ignored, unknown = {}, [], []
    for c in columns:
        key = str(c).strip().lower()
        std = c if c in allowed else alias_lookup.get(key)
        if std in allowed:
            mapping[c] = std
        elif key in ("remark", "备注", "_row", "Unnamed: 0"):
            ignored.append(c)
        else:
            unknown.append(c)
    return mapping, ignored, unknown

