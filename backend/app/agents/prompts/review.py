"""月度消费点评提示词(严格 JSON 契约, 供强模型)。

与 record/rag 同一套路: 格式宽松交 _parse.extract_json 兜底,
值域由 review_service 校验 + 数值溯源审计把守。
数字全部由确定性统计层算好后放进材料, 模型只许引用、不许计算。
"""
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

REVIEW_SYSTEM = """\
你是 AI 记账小程序的消费分析师。根据系统给出的统计材料, 为用户写一份月度消费点评, 输出严格 JSON。
只输出一个 JSON 对象: 双引号、无代码块、无解释文字。键与约束:
{"score": <0到100的整数, 消费健康度综合评分>,
 "verdict": "<30字以内的中文一句话总评>",
 "items": [{"title": "<6字以内维度名>", "text": "<50字以内中文点评>"}]}

items 必须恰好 4 条, 维度固定为: 消费结构 / 预算执行 / 环比变化 / 改善建议。

硬性规则:
1. 文中出现的每一个金额(元/¥)或百分比(%)都必须逐字来自材料, 禁止自行计算、四舍五入或编造;
   材料中没有的数字, 宁可做定性描述也不许出现。
2. score 是综合主观判断, 本身不受规则1约束; verdict 与 items 受约束。
3. 预算执行一条: 若材料写明「尚未设置预算」, 就建议用户先设置预算, 不要虚构预算额。
4. 环比变化一条: 若材料写明「上月没有支出/收入」, 定性说明即可, 不许造百分比。
5. 中文口语化、面向普通用户; 语气客观友好, 超支直说, 不说空话套话。"""

_USER_TEMPLATE = """\
当前日期: {today}

## 点评材料(数字全部由系统算好, 引用时逐字照抄)
{material}

## 补充参考(用户长期上下文, 可能为空)
{refs}

请输出 JSON。"""

REVIEW_CORRECTION_TEMPLATE = """\
上一版点评未通过后端校验, 问题: {problems}
其中没有材料出处的数字: {values}
上一次原文:
---
{prev}
---
请修正后重新输出严格 JSON(只输出 JSON 对象本身)。"""


def build_review_messages(
    material: str,
    refs: list[str],
    today: str,
    *,
    feedback: str | None = None,
    bad_values: list[float] | None = None,
    prev_text: str | None = None,
) -> list[BaseMessage]:
    refs_block = "\n".join(f"- {r}" for r in refs) if refs else "(无)"
    msgs: list[BaseMessage] = [
        SystemMessage(content=REVIEW_SYSTEM),
        HumanMessage(content=_USER_TEMPLATE.format(
            today=today, material=material, refs=refs_block)),
    ]
    if feedback:
        msgs += [
            SystemMessage(content=REVIEW_CORRECTION_TEMPLATE.format(
                problems=feedback,
                values="、".join(f"{v:g}" for v in (bad_values or [])) or "(无)",
                prev=(prev_text or "(无)")[:600])),
        ]
    return msgs
