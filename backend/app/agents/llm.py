"""LLM 工厂: 按层级返回模型实例。

- get_router_llm(): 轻量模型,用于意图路由(低延迟、低成本)
- get_strong_llm(): 强模型,用于 SQL 生成 / RAG 回答(后续模块使用)

依赖 langchain-openai(OpenAI 兼容协议), 采用懒加载 import,
使离线单测在纯 langchain-core 环境下也能运行。
"""
from __future__ import annotations

from functools import lru_cache

from app.core.config import get_settings


@lru_cache
def get_router_llm():
    from langchain_openai import ChatOpenAI

    s = get_settings()
    return ChatOpenAI(
        model=s.router_model,
        temperature=s.router_temperature,
        timeout=s.router_timeout_s,
        max_retries=1,  # 网络层重试交给 SDK, 解析层重试在节点内控制
        api_key=s.openai_api_key or None,
        base_url=s.openai_base_url,
    )


@lru_cache
def get_strong_llm(streaming: bool = False):
    from langchain_openai import ChatOpenAI

    s = get_settings()
    return ChatOpenAI(
        model=s.strong_model,
        temperature=0,
        timeout=60,
        streaming=streaming,
        api_key=s.openai_api_key or None,
        base_url=s.openai_base_url,
    )
