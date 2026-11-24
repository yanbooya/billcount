"""Embedding 服务: 文本 → 向量(OpenAI 兼容端点; bge-m3 等同接口亦可)。

协议 Embedder: async (list[str]) -> list[list[float]], 测试注入假实现。
"""
from __future__ import annotations

from functools import lru_cache
from typing import Protocol, Sequence

from app.core.config import get_settings


class Embedder(Protocol):
    async def __call__(self, texts: Sequence[str]) -> list[list[float]]: ...


class OpenAIEmbedder:
    def __init__(self, *, model: str | None = None, api_key: str | None = None,
                 base_url: str | None = None, dimensions: int | None = None):
        from openai import AsyncOpenAI  # 惰性: 离线测试不需要该包

        s = get_settings()
        self.model = model or s.embedding_model
        self.dimensions = dimensions or s.embedding_dimensions
        self._client = AsyncOpenAI(
            api_key=api_key or s.openai_api_key or None,
            base_url=base_url or s.openai_base_url,
        )

    async def __call__(self, texts: Sequence[str]) -> list[list[float]]:
        kwargs = {}
        # dimensions: OpenAI text-embedding-3 与智谱 embed-3(256/512/1024/2048)
        # 均支持; 自建端点(bge-m3 等)不识别该参数, 不传, 防 400。
        # 不显式传的坑: embed-3 默认 2048 维, 与建库维度对不上必然写库失败。
        if "text-embedding-3" in self.model or self.model.startswith("embed-"):
            kwargs["dimensions"] = self.dimensions
        resp = await self._client.embeddings.create(
            model=self.model, input=list(texts), **kwargs
        )
        return [d.embedding for d in resp.data]


@lru_cache
def get_embedder() -> OpenAIEmbedder:
    return OpenAIEmbedder()


def to_vector_literal(vec: Sequence[float]) -> str:
    """list[float] → pgvector 文本格式 '[0.1,0.2,...]'(定点, 防科学计数法)。"""
    return "[" + ",".join(f"{float(x):.7f}" for x in vec) + "]"
