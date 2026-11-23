"""测试共用: 按脚本吐回复的假 LLM / 假 Embedder。"""
from __future__ import annotations

from langchain_core.messages import AIMessage


class SeqLLM:
    """按脚本顺序返回内容; 记录调用次数与每次的消息(供断言回喂内容)。"""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.n = 0
        self.msgs_log: list = []

    async def ainvoke(self, msgs):
        self.msgs_log.append(msgs)
        out = self.outputs[min(self.n, len(self.outputs) - 1)]
        self.n += 1
        return AIMessage(content=out)


class FakeEmbedder:
    def __init__(self, exc: Exception | None = None, dim: int = 4):
        self.exc = exc
        self.dim = dim
        self.n = 0

    async def __call__(self, texts):
        if self.exc:
            raise self.exc
        self.n += 1
        return [[0.1] * self.dim for _ in texts]
