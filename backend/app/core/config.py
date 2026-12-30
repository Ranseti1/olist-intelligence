"""后端配置：路径、平台标识与本地运行环境参数。

开发期端口分配见 docs/development_environment.md：
- DecisionFlow 统一前端 5174 / Olist 后端 8000
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = ROOT / "data" / "processed" / "olist_intelligence.duckdb"
MODEL_ARTIFACT_PATH = ROOT / "models" / "artifacts" / "review_risk_model.joblib"
API_TITLE = "DecisionFlow API"
API_VERSION = "1.0.0"
PRODUCT_NAME = "DecisionFlow"
PRODUCT_SUBTITLE = "企业经营分析与策略决策平台"

BACKEND_HOST = os.environ.get("DECISIONFLOW_BACKEND_HOST", "127.0.0.1")
BACKEND_PORT = int(os.environ.get("DECISIONFLOW_BACKEND_PORT", "8000"))
_DEFAULT_ORIGINS = [
    "http://127.0.0.1:5174", "http://localhost:5174",
    "http://127.0.0.1:5173", "http://localhost:5173",
    "http://127.0.0.1:4173", "http://localhost:4173",
]
CORS_ORIGINS = [o.strip() for o in os.environ.get("DECISIONFLOW_CORS_ORIGINS", "").split(",") if o.strip()] or _DEFAULT_ORIGINS
