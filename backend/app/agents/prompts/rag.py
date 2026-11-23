"""RAG 生成提示词: 强制引用来源 + 禁止编造数值 + 缺信息话术。"""
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

RAG_SYSTEM = """\
你是 AI 记账小程序的语义问答助手(RAG 分支)。只能依据下方"用户上下文材料"回答问题。

硬性规则(违反即失败):
1. 回答中出现的每个具体数值(金额、百分比)都必须逐字来自材料或用户问题本身;
   禁止计算、估算、猜测, 禁止引入材料之外的任何数字。需要精确聚合数据时, 提示用户
   直接提出查询(如"查一下上月餐饮支出"), 而不是自己报数。
2. 凡引用材料内容, 用来源标签自然地引用, 例如"根据你 11 月的餐饮预算…""按你 11 月 23
   日那笔打车记录…"。不要输出材料编号本身。
3. 材料不足以回答(哪怕部分)时, 明确说"信息不足", 并告诉用户可以补充什么
   (预算目标 / 偏好声明 / 换个更具体的问法), 不要用常识或想象填补。
4. 回答简洁, 中文, 200 字以内, 不使用 Markdown 标题。"""

_USER_TEMPLATE = """\
当前日期: {today}

## 用户上下文材料
{context}

## 用户问题
{question}

请按规则回答。"""

CORRECTION_TEMPLATE = """\
你上一条回答中的这些数值在材料里不存在: {values}。
请去掉一切无出处的数值后重新回答: 数值只能逐字引用材料; 若因此无法回答,
就直接说明信息不足以及用户可以补充什么。"""


def build_rag_messages(
    question: str, docs: list[dict], today: str
) -> list[BaseMessage]:
    lines = []
    for i, d in enumerate(docs, 1):
        sim = d.get("similarity")
        tag = f"(相关度 {sim:.2f})" if isinstance(sim, (int, float)) else ""
        lines.append(f"{i}. {d['content']}{tag}")
    return [
        SystemMessage(content=RAG_SYSTEM),
        HumanMessage(content=_USER_TEMPLATE.format(
            today=today, context="\n".join(lines), question=question)),
    ]
