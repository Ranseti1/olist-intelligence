"""预测接口输入输出模型（白名单，禁止评分与评论字段进入预测）。"""
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class OrderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_price: float = Field(..., ge=0, description="商品金额 BRL")
    freight_value: float = Field(..., ge=0, description="运费 BRL")
    item_n: int = Field(..., ge=1, description="商品件数")
    weight_kg: float = Field(..., ge=0, description="商品总重量 kg")
    seller_count: int = Field(..., ge=1, description="卖家数量")
    category: str = "unknown"
    customer_state: str = "unknown"
    seller_state: str = "unknown"
    payment_installments: int = Field(0, ge=0)
    order_purchase_timestamp: str
    order_approved_at: Optional[str] = None
    order_delivered_carrier_date: Optional[str] = None
    order_estimated_delivery_date: str
    order_delivered_customer_date: str


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_ids: Optional[List[str]] = Field(None, description="历史订单号列表（历史回放）")
    orders: Optional[List[OrderInput]] = Field(None, description="业务变量数组（模拟订单）")


class SingleAssessmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: OrderInput
    model_version: Literal["v1.0", "v1.1", "v1.2"] = "v1.2"
    scope_tag: str = "手动模拟订单"
    review_status_as_of: Optional[Literal[
        "unreviewed_at_delivery", "negative_at_delivery", "other_review_at_delivery"
    ]] = None


class CsvImportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: List[Dict[str, Any]] = Field(..., min_length=1, max_length=2000)
    model_version: Literal["v1.0", "v1.1", "v1.2"] = "v1.2"


class Filters(BaseModel):
    start_month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
    end_month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
    category: Optional[str] = None
    customer_state: Optional[str] = None
    seller_state: Optional[str] = None

