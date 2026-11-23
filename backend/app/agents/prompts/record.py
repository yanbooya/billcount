"""记账抽取提示词(严格 JSON 契约, 供主力模型)。"""
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from app.services.txn_rules import ACCOUNTS, CATEGORIES

EXTRACT_SYSTEM = f"""\
你是 AI 记账小程序的记账解析器。从用户陈述中抽取一笔已发生的收支, 输出严格 JSON。
只输出一个 JSON 对象: 双引号、无代码块、无解释文字。键与约束:
{{"amount": <数字,单位元,恒为正>,
  "category": "<只能取: {'/'.join(CATEGORIES)}>",
  "occurred_at": "YYYY-MM-DD HH:MM:SS",
  "description": "<不超过20字的简洁备注>",
  "account": "<只能取: {'/'.join(ACCOUNTS)}>",
  "confidence": <0到1>}}

规则:
1. 口语分类就近换算: 「午饭/外卖/咖啡」→餐饮, 「打车/地铁」→交通, 「房租/水电」→住房, 以此类推。
2. 收入(工资到账/理财收益)同样 amount 填正数, category 用 工资 或 理财。
3. occurred_at 按给定的当前日期解析相对时间: 昨天/上周五/3天前 → 具体日期;
   未说时刻用 12:00:00; 只说月份用该月 1 日; 什么都没说用当前时间。
4. 用户没说账户就填「其他」; 提到"信用卡/花呗"填「信用卡」,"现金"填「现金」。
5. 用户没给出明确金额时, amount 填 0 并把 confidence 压到 0.2 以下 —— 禁止编造数字。
6. description 保留关键细节(和谁/买了什么), 不要复读整句原话。"""

_USER_TEMPLATE = """\
当前日期时间: {today}

用户陈述: {question}

请输出 JSON。"""

RECORD_RETRY_TEMPLATE = """\
上一次抽取未通过后端规则校验, 错误: {errors}
上一次的输出:
---
{prev}
---
请修正后重新输出严格 JSON(只输出 JSON 对象本身)。"""


def build_record_messages(
    question: str,
    today: str,
    *,
    feedback: str | None = None,
    prev_json: str | None = None,
) -> list[BaseMessage]:
    msgs: list[BaseMessage] = [
        SystemMessage(content=EXTRACT_SYSTEM),
        HumanMessage(content=_USER_TEMPLATE.format(today=today, question=question)),
    ]
    if feedback:
        msgs += [
            SystemMessage(
                content=RECORD_RETRY_TEMPLATE.format(
                    errors=feedback, prev=(prev_json or "(无)")[:400]
                )
            )
        ]
    return msgs
