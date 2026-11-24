"""全局配置: 环境变量 / .env 注入 (pydantic-settings)。"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # ---- LLM 接入 (OpenAI 兼容端点) ----
    openai_api_key: str = ""
    openai_base_url: str | None = None  # 例: https://dashscope.aliyuncs.com/compatible-mode/v1

    # 模型分层: 意图路由用轻量模型, SQL 生成 / RAG 回答用强模型
    router_model: str = "gpt-4o-mini"
    strong_model: str = "gpt-4o"
    # 默认对齐智谱(国内直连); 换回 OpenAI 用 text-embedding-3-small 并同步维度
    embedding_model: str = "embed-3"

    # ---- 意图路由节点参数 ----
    router_temperature: float = 0.0
    router_timeout_s: float = 15.0     # 单次 LLM 调用超时(含网络)
    router_history_turns: int = 6      # 携带最近 N 条对话消息(约 N/2 轮)
    router_min_confidence: float = 0.6 # 低于该置信度降级为 semantic_query + 澄清
    router_max_parse_retries: int = 1  # 解析失败重试次数(规格: 重试一次)

    # ---- RAG ----
    embedding_dimensions: int = 1024  # embed-3/bge-m3 用 1024; text-embedding-3-small 用 1536
    rag_top_k: int = 6                # 最终注入 Prompt 的文档数
    rag_top_k_each: int = 4           # 每个来源(流水摘要/知识库)的初检数
    rag_max_distance: float = 0.45    # 余弦距离阈值, 超过视为不相关
    rag_grounding_retries: int = 1    # 数值未溯源时的重写次数
    rag_doc_max_chars: int = 400      # 单条上下文文档字符上限

    # ---- SQL Agent / sql_guard ----
    sql_default_limit: int = 500   # 校验归一时缺省补的 LIMIT
    sql_timeout_ms: int = 5000     # 单语句 statement_timeout
    sql_max_rows: int = 500        # 返回上层的行数上限
    sql_max_retries: int = 2       # reflect 空结果/异常时最多重试次数

    # ---- 记账 recorder ----
    record_max_retries: int = 1        # 抽取/校验失败回喂重写次数
    record_min_confidence: float = 0.35  # 低于此值仅提示(卡片仍可人工修正)
    record_max_amount: float = 1_000_000

    # ---- SSE ----
    sse_chunk_chars: int = 16          # 服务端 token 分片长度
    sse_flush_delay_s: float = 0.03

    # ---- 鉴权 / 微信 ----
    jwt_secret: str = "dev-secret-change-me-0123456789abcdef"  # HS256 要求 ≥32 字节
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24 * 7
    wx_app_id: str = ""
    wx_app_secret: str = ""

    # ---- 数据库 ----
    database_url: str = (
        "postgresql+asyncpg://billcount:billcount@localhost:5432/billcount"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
